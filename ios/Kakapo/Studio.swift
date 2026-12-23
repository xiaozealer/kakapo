import CryptoKit
import Foundation
import Observation
import UIKit

/// The studio on the Mac, over its HTTP API: the books, the book job, and what the app asks of them.
@MainActor @Observable
final class Studio {
    enum Connection: Equatable {
        case unknown, connecting, connected, failed(String)
    }

    /// The address typed in the Studio tab; until one is, the one the app was built with (scripts/make_iphone.sh: the
    /// Mac on the home Wi-Fi, or its Tailscale address).
    var address: String = UserDefaults.standard.string(forKey: "studio.address")
        ?? (Bundle.main.object(forInfoDictionaryKey: "VSStudioAddress") as? String ?? "") {
        didSet { UserDefaults.standard.set(address, forKey: "studio.address") }
    }
    /// The studio's phone key, built into the app by scripts/make_iphone.sh: a studio that serves the Wi-Fi answers
    /// another device only with it.
    @ObservationIgnored let key: String = Bundle.main.object(forInfoDictionaryKey: "VSStudioKey") as? String ?? ""
    /// When fewer than two chapters are ready after the one playing, the next ones are made.
    var generateAhead: Bool = UserDefaults.standard.object(forKey: "studio.ahead") as? Bool ?? true {
        didSet { UserDefaults.standard.set(generateAhead, forKey: "studio.ahead") }
    }
    private(set) var connection = Connection.unknown
    private(set) var info: StudioInfo?
    private(set) var books: [BookSummary] = []
    private(set) var job: Job?
    /// Books opened in full, with their chapters: kept up to date while the job works on them.
    private(set) var loaded: [String: Book] = [:]
    /// An ebook being sent to the studio (its file name), and what went wrong with the last one.
    private(set) var adding: String?
    var addError: String?
    /// A book just added: the library opens it.
    var opened: String?

    /// The chapters kept on the iPhone.
    @ObservationIgnored let downloads = Downloads()
    /// The books and covers as last read from the studio: the library, a book and the player work with no connection.
    @ObservationIgnored private let cache = URL.applicationSupportDirectory.appending(path: "Studio", directoryHint: .isDirectory)
    @ObservationIgnored private let session: URLSession
    @ObservationIgnored private let decoder: JSONDecoder = {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return d
    }()

    init() {
        let config = URLSessionConfiguration.default
        config.timeoutIntervalForRequest = 20
        session = URLSession(configuration: config)
        try? FileManager.default.createDirectory(at: cache, withIntermediateDirectories: true)
        if let d = try? Data(contentsOf: cache.appending(path: "books.json")), let list = try? decoder.decode(BookList.self, from: d) {
            books = list.books
        }
        downloads.studio = self
    }

    /// The studio could not be reached: what is on the iPhone still plays.
    var isOffline: Bool {
        if case .failed = connection { return true }
        return false
    }

    // MARK: - Address

    /// The studio's address: as typed, with a scheme added (https for a Tailscale name, else http) and no trailing slash.
    var base: URL? {
        var s = address.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !s.isEmpty else { return nil }
        if !s.contains("://") { s = (s.hasSuffix(".ts.net") || s.contains(".ts.net/") ? "https://" : "http://") + s }
        while s.hasSuffix("/") { s.removeLast() }
        return URL(string: s)
    }

    /// A path the studio gave ("/api/books/…/cover?…", "/audio?path=…") as a URL on it; kept as the studio encoded it,
    /// with the phone key (in the query, so that the player's and the images' requests bring it too).
    func url(_ path: String?) -> URL? {
        guard let path, let base else { return nil }
        if path.hasPrefix("http://") || path.hasPrefix("https://") { return URL(string: path) }
        var s = base.absoluteString + (path.hasPrefix("/") ? path : "/" + path)
        if !key.isEmpty {
            s += (s.contains("?") ? "&" : "?") + "key=" + (key.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? key)
        }
        return URL(string: s)
    }

    /// An image the studio gives (a cover): from the iPhone when it was fetched before, else fetched and kept.
    func image(_ path: String?) async -> UIImage? {
        guard let path else { return nil }
        let name = SHA256.hash(data: Data(path.utf8)).prefix(12).map { String(format: "%02x", $0) }.joined()
        let file = cache.appending(path: "image-\(name)")
        if let image = UIImage(contentsOfFile: file.path) { return image }
        guard let url = url(path), let (data, response) = try? await session.data(from: url),
              (response as? HTTPURLResponse)?.statusCode == 200, let image = UIImage(data: data) else { return nil }
        try? data.write(to: file)
        return image
    }

    // MARK: - Requests

    enum Failure: LocalizedError {
        case noAddress, key, server(String), status(Int)
        var errorDescription: String? {
            switch self {
            case .noAddress: String(localized: "Give the studio's address first.")
            case .key: String(localized: "The studio didn't take this iPhone's key. Install the app again from the Mac (scripts/make_iphone.sh).")
            case .server(let detail): detail
            case .status(let code): String(localized: "The studio answered with error \(code).")
            }
        }
    }

    private struct Detail: Decodable { var detail: String }

    private func data(_ path: String, method: String = "GET", body: Data? = nil, type: String = "application/json",
                      timeout: TimeInterval? = nil) async throws -> Data {
        guard let url = url(path) else { throw Failure.noAddress }
        var r = URLRequest(url: url)
        r.httpMethod = method
        if let body {
            r.httpBody = body
            r.setValue(type, forHTTPHeaderField: "Content-Type")
        }
        if let timeout { r.timeoutInterval = timeout }
        let (data, response) = try await session.data(for: r)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else {
            if code == 401 { throw Failure.key }
            if let d = try? decoder.decode(Detail.self, from: data) { throw Failure.server(d.detail) }
            throw Failure.status(code)
        }
        return data
    }

    private func get<T: Decodable>(_ path: String) async throws -> T {
        try decoder.decode(T.self, from: try await data(path))
    }

    private func post<T: Decodable>(_ path: String, _ body: some Encodable) async throws -> T {
        try decoder.decode(T.self, from: try await data(path, method: "POST", body: try JSONEncoder().encode(body)))
    }

    // MARK: - Books and the job

    func connect() async {
        guard base != nil else {
            connection = .unknown
            books = []
            return
        }
        connection = .connecting
        do {
            info = try await get("/api/info")
            connection = .connected
            await refresh()
            for id in downloads.kept { _ = try? await load(id) }  // back on the Wi-Fi: chapters made meanwhile come down
        } catch {
            connection = .failed(error.localizedDescription)
        }
    }

    func refresh() async {
        do {
            let d = try await data("/api/books")
            let list = try decoder.decode(BookList.self, from: d)
            books = list.books
            try? d.write(to: cache.appending(path: "books.json"))
            connection = .connected
            if let job = list.job { setJob(job) }
        } catch {
            if books.isEmpty { connection = .failed(error.localizedDescription) }
        }
    }

    /// A book with its chapters, from the studio (and kept on the iPhone); with no connection, as it was last read.
    /// A book whose chapters are kept on the iPhone downloads the ones made since.
    @discardableResult
    func load(_ id: String) async throws -> Book {
        let file = cache.appending(path: "book-\(id).json")
        let book: Book
        do {
            let d = try await data("/api/books/\(id)")
            book = try decoder.decode(Book.self, from: d)
            try? d.write(to: file)
            if downloads.kept.contains(id) { Task { await downloads.sync(book) } }
        } catch {
            guard let d = try? Data(contentsOf: file), let cached = try? decoder.decode(Book.self, from: d) else { throw error }
            book = loaded[id] ?? cached
        }
        loaded[id] = book
        return book
    }

    /// Asks after the job every two seconds while it runs, else every ten; the books it works on are read again
    /// when a chapter of theirs is finished.
    func watch() async {
        await connect()
        while !Task.isCancelled {
            try? await Task.sleep(for: .seconds(job?.isRunning == true ? 2 : 10))
            guard base != nil else { continue }
            if case .failed = connection {
                await connect()
            } else if let j: Job = try? await get("/api/books/job") {
                setJob(j)
            }
        }
    }

    private func setJob(_ new: Job) {
        let old = job
        job = new
        guard let id = new.book, old != nil else { return }
        if old?.job != new.job || old?.chapter != new.chapter || old?.state != new.state || old?.chaptersDone != new.chaptersDone {
            Task {
                if loaded[id] != nil { _ = try? await load(id) }
                await refresh()
            }
        }
    }

    /// Makes these chapters of the book in the background, each with only the steps it lacks (Chapter.steps), in their
    /// order: chapters next to each other that need the same steps go in one job, and the studio queues the jobs.
    func make(_ book: Book, chapters: [Int]) async throws {
        var runs: [(steps: [String], chapters: [Int])] = []
        for c in chapters.compactMap(book.chapter) where !c.isMade {
            if runs.last?.steps == c.steps {
                runs[runs.count - 1].chapters.append(c.n)
            } else {
                runs.append((c.steps, [c.n]))
            }
        }
        for r in runs { try await run(book.id, chapters: r.chapters, steps: r.steps) }
    }

    /// A character with fewer lines in the book than this gets the closest voice the studio has, never one designed for
    /// them: designing takes minutes a voice, and a part this small does not need its own.
    static let designLines = 20

    private func run(_ book: String, chapters: [Int], steps: [String]) async throws {
        struct Run: Encodable {
            var book: String, chapters: [Int], steps: [String], designLines: Int
            enum CodingKeys: String, CodingKey { case book, chapters, steps, designLines = "design_lines" }
        }
        setJob(try await post("/api/books/run", Run(book: book, chapters: chapters, steps: steps, designLines: Self.designLines)))
    }

    /// Pause after the line being made; stop: that line is stopped too.
    func pause(stop: Bool) async {
        if let j: Job = try? decoder.decode(Job.self, from: try await data("/api/books/job/pause?stop=\(stop)", method: "POST")) {
            setJob(j)
        }
    }

    /// Runs a paused or failed job's chapters that are not made, with the job's own steps: the studio goes on where it
    /// stopped (as running it again on the Mac does).
    func resume(_ job: Job) async throws {
        guard let id = job.book, let chapters = job.chapters, let steps = job.steps else { return }
        let book = try await load(id)
        let todo = chapters.filter { book.chapter($0)?.isMade == false }
        if !todo.isEmpty { try await run(id, chapters: todo, steps: steps) }
    }

    /// Sends an ebook to the studio, which finds its chapters; the library then opens it.
    func addBook(from file: URL) async {
        let name = file.lastPathComponent
        adding = name
        addError = nil
        defer { adding = nil }
        let scoped = file.startAccessingSecurityScopedResource()
        defer { if scoped { file.stopAccessingSecurityScopedResource() } }
        do {
            let bytes = try Data(contentsOf: file)
            let boundary = "kakapo-\(UUID().uuidString)"
            var body = Data()
            let safe = name.replacingOccurrences(of: "\"", with: "_")
            body.append(Data("--\(boundary)\r\nContent-Disposition: form-data; name=\"file\"; filename=\"\(safe)\"\r\nContent-Type: application/octet-stream\r\n\r\n".utf8))
            body.append(bytes)
            body.append(Data("\r\n--\(boundary)--\r\n".utf8))
            let d = try await data("/api/books", method: "POST", body: body, type: "multipart/form-data; boundary=\(boundary)", timeout: 600)
            let book = try decoder.decode(Book.self, from: d)
            loaded[book.id] = book
            await refresh()
            opened = book.id
        } catch {
            addError = error.localizedDescription
        }
    }

    func title(of id: String?) -> String? {
        guard let id else { return nil }
        return loaded[id]?.title ?? books.first { $0.id == id }?.title
    }
}
