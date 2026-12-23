import Foundation

// What the studio's book routes answer (src/kakapo/studio/server.py, books.py), decoded with snake_case keys.

struct BookList: Decodable {
    var books: [BookSummary]
    var job: Job?
}

struct Totals: Decodable, Hashable {
    var chapters: Int  // chapters that are read
    var done: Int  // of them, finished
    var audioS: Double  // audio made so far
    var estS: Double  // the whole book, estimated from its text
}

struct BookSummary: Decodable, Identifiable, Hashable {
    var id: String
    var title: String
    var author: String?
    var format: String?
    var totals: Totals
    var cover: String?
    var coverSquare: String?
}

struct Book: Decodable, Identifiable, Hashable {
    var id: String
    var title: String
    var author: String?
    var format: String?
    var totals: Totals
    var cover: String?
    var coverSquare: String?
    var chapters: [Chapter]

    /// The chapters that are read (front matter, contents and the like are left out, as on the Mac).
    var read: [Chapter] { chapters.filter(\.include) }

    func chapter(_ n: Int) -> Chapter? { chapters.first { $0.n == n } }

    /// Up to `count` read chapters that are not made yet, the first after chapter `after` (from the start when none is).
    func unmade(after: Int?, count: Int) -> [Int] {
        let pending = read.filter { !$0.isMade }
        let ahead = pending.filter { $0.n > (after ?? Int.min) }
        return Array((ahead.isEmpty ? pending : ahead).prefix(count).map(\.n))
    }
}

struct Chapter: Decodable, Identifiable, Hashable {
    var n: Int
    var title: String?
    var chars: Int
    var include: Bool
    var minutes: Double?
    var progress: ChapterProgress
    var exportUrl: String?

    var id: Int { n }
    var name: String { (title?.isEmpty == false ? title : nil) ?? String(localized: "Chapter \(n)") }
    /// Its MP3 is there and up to date: it can be played.
    var isMade: Bool { audioPath(book: "") != nil }

    /// The steps a job from the phone runs on this chapter: only what it lacks, so that work done on the Mac is kept.
    /// Every line made: only exported. Some lines made: the others generated, the lines as they are (a job's cast step
    /// would give the book's voices to lines the narrator reads, and its direct step would direct lines never directed:
    /// both make lines that have audio again). Split, nothing made: cast, directed and generated. Not split: every step.
    var steps: [String] {
        if progress.state == "done" { return ["export"] }
        if progress.lines == 0 { return ["split", "cast", "direct", "generate", "export"] }
        if progress.done == 0 && progress.failed == 0 { return ["cast", "direct", "generate", "export"] }
        return ["generate", "export"]
    }

    /// The chapter's MP3 on the studio: the URL the studio gives (newer studios), else made from its file name as the
    /// studio's /audio route takes it (studio/books/<id>/export/<file>).
    func audioPath(book: String) -> String? {
        if let exportUrl { return exportUrl }
        guard let file = progress.exported else { return nil }
        var allowed = CharacterSet.alphanumerics
        allowed.insert(charactersIn: "-._~/")
        let path = "studio/books/\(book)/export/\(file)"
        return "/audio?path=" + (path.addingPercentEncoding(withAllowedCharacters: allowed) ?? path)
    }
}

struct ChapterProgress: Decodable, Hashable {
    var state: String  // new | split | partial | done | failed
    var lines: Int
    var done: Int
    var failed: Int
    var audioS: Double
    var exported: String?
}

/// The book job: the studio makes one book's chapters at a time, in the background.
struct Job: Decodable, Equatable {
    var state: String  // idle | running | paused | done | failed
    var job: String?
    var book: String?
    var chapters: [Int]?
    var chapter: Int?
    var step: String?  // split | cast | design | direct | generate | export
    var steps: [String]?  // the steps the job runs on each of its chapters
    var done: Int?
    var total: Int?
    var etaS: Double?
    var chaptersDone: Int?
    var error: String?
    var message: String?
    var queue: [QueuedJob]?

    var isRunning: Bool { state == "running" }

    /// Whether any of these chapters of the book is being made or waits to be.
    func covers(book id: String, _ ns: [Int]) -> Bool {
        if isRunning, book == id, let chapters, chapters.contains(where: ns.contains) { return true }
        return (queue ?? []).contains { $0.book == id && $0.chapters.contains(where: ns.contains) }
    }
}

struct QueuedJob: Decodable, Equatable {
    var book: String
    var chapters: [Int]
}

struct StudioInfo: Decodable {
    var engine: String?
    var version: String?
}
