import Foundation
import Observation

/// Chapters kept on the iPhone. A book set to download has every chapter that is made copied here, and the ones made
/// later whenever the studio is reached again (on the home Wi-Fi): the player plays them from here, with no connection.
@MainActor @Observable
final class Downloads {
    struct Saved: Codable {
        var file: String
        var audioS: Double  // the chapter's length when it was downloaded: made again, it is downloaded again
    }

    struct Progress: Equatable {
        var done: Int
        var total: Int
    }

    /// The books whose chapters are kept on the iPhone.
    private(set) var kept: Set<String> = Set(UserDefaults.standard.stringArray(forKey: "downloads.kept") ?? [])
    private(set) var saved: [String: [Int: Saved]] = [:]
    /// Books downloading now, and how far.
    private(set) var active: [String: Progress] = [:]
    /// What stopped a book's last download.
    private(set) var failed: [String: String] = [:]

    @ObservationIgnored weak var studio: Studio?
    @ObservationIgnored private let root: URL
    @ObservationIgnored private var syncing: Set<String> = []

    init() {
        root = URL.applicationSupportDirectory.appending(path: "Downloads", directoryHint: .isDirectory)
        try? FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        var dir = root
        var values = URLResourceValues()
        values.isExcludedFromBackup = true  // they are on the Mac: not copied to iCloud
        try? dir.setResourceValues(values)
        for id in kept {
            saved[id] = (try? JSONDecoder().decode([Int: Saved].self, from: Data(contentsOf: manifest(id)))) ?? [:]
        }
    }

    private func folder(_ id: String) -> URL { root.appending(path: id, directoryHint: .isDirectory) }
    private func manifest(_ id: String) -> URL { folder(id).appending(path: "chapters.json") }

    /// The chapter's MP3 on the iPhone, when it is the chapter as made now.
    func file(_ book: String, _ c: Chapter) -> URL? {
        guard let s = saved[book]?[c.n], abs(s.audioS - c.progress.audioS) < 0.5 else { return nil }
        let url = folder(book).appending(path: s.file)
        return FileManager.default.fileExists(atPath: url.path) ? url : nil
    }

    func count(_ book: Book) -> Int { book.read.filter { file(book.id, $0) != nil }.count }

    /// The space the book's chapters take on the iPhone.
    func size(_ id: String) -> String {
        let files = (try? FileManager.default.contentsOfDirectory(at: folder(id), includingPropertiesForKeys: [.fileSizeKey])) ?? []
        let bytes = files.reduce(0) { $0 + ((try? $1.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0) }
        return ByteCountFormatter.string(fromByteCount: Int64(bytes), countStyle: .file)
    }

    /// Keeps the book on the iPhone: its chapters that are made now, then the ones made later.
    func keep(_ book: Book) {
        kept.insert(book.id)
        UserDefaults.standard.set(Array(kept), forKey: "downloads.kept")
        failed[book.id] = nil
        Task { await sync(book) }
    }

    func remove(_ id: String) {
        kept.remove(id)
        UserDefaults.standard.set(Array(kept), forKey: "downloads.kept")
        saved[id] = nil
        failed[id] = nil
        try? FileManager.default.removeItem(at: folder(id))
    }

    /// Downloads the book's chapters that are made and not on the iPhone yet (or made again since), one at a time.
    func sync(_ book: Book) async {
        guard kept.contains(book.id), !syncing.contains(book.id), let studio else { return }
        let todo = book.read.filter { $0.isMade && file(book.id, $0) == nil }
        guard !todo.isEmpty else { return }
        syncing.insert(book.id)
        defer {
            syncing.remove(book.id)
            active[book.id] = nil
        }
        try? FileManager.default.createDirectory(at: folder(book.id), withIntermediateDirectories: true)
        failed[book.id] = nil
        for (i, c) in todo.enumerated() {
            active[book.id] = Progress(done: i, total: todo.count)
            guard kept.contains(book.id), let url = studio.url(c.audioPath(book: book.id)) else { return }
            do {
                let (tmp, response) = try await URLSession.shared.download(from: url)
                let code = (response as? HTTPURLResponse)?.statusCode ?? 0
                guard code == 200 else { throw code == 401 ? Studio.Failure.key : Studio.Failure.status(code) }
                guard kept.contains(book.id) else { return }  // removed meanwhile
                let name = "\(c.n).mp3", dest = folder(book.id).appending(path: name)
                try? FileManager.default.removeItem(at: dest)
                try FileManager.default.moveItem(at: tmp, to: dest)
                var list = saved[book.id] ?? [:]
                list[c.n] = Saved(file: name, audioS: c.progress.audioS)
                saved[book.id] = list
                try? JSONEncoder().encode(list).write(to: manifest(book.id))
            } catch {
                failed[book.id] = error.localizedDescription  // tried again the next time the book is read from the studio
                return
            }
        }
    }
}
