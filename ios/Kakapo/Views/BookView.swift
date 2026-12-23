import SwiftUI

/// A book: Play or Resume, Generate (the next chapters, or all that remain), the job when it works on this book, and the
/// chapters that are read, each with its state as the Mac shows it. A chapter that is made plays; one that is not
/// offers to make it.
struct BookView: View {
    let id: String
    @Environment(Studio.self) private var studio
    @Environment(Player.self) private var player
    @State private var error: String?
    @State private var asking: Int?  // the unmade chapter whose row offers to make it
    @State private var confirmRemaining = false
    @State private var started = 0

    private var book: Book? { studio.loaded[id] }

    var body: some View {
        Group {
            if let book {
                list(book)
            } else if let error {
                ContentUnavailableView("Can't Open the Book", systemImage: "exclamationmark.triangle", description: Text(error))
            } else {
                ProgressView()
            }
        }
        .navigationTitle(book?.title ?? "")
        .navigationBarTitleDisplayMode(.inline)
        .task {
            do { try await studio.load(id) } catch { self.error = error.localizedDescription }
        }
        .sensoryFeedback(.success, trigger: started)
    }

    private func list(_ book: Book) -> some View {
        ScrollViewReader { proxy in
            List {
                Section { header(book) }
                    .listRowBackground(Color.clear)
                    .listRowInsets(EdgeInsets(top: 8, leading: 4, bottom: 8, trailing: 4))
                if let job = studio.job, job.book == id, job.state != "idle", job.state != "done" {
                    Section { JobCard(job: job, showBook: false) }
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red).font(.footnote) }
                }
                Section {
                    ForEach(book.read) { c in
                        ChapterRow(book: book, chapter: c) { tap(book, c) }
                            .id(c.n)
                            .contextMenu { menu(book, c) }
                            .confirmationDialog(c.name, isPresented: Binding(get: { asking == c.n }, set: { if !$0 { asking = nil } }),
                                                titleVisibility: .visible) {
                                Button("Generate This Chapter") { generate(book, [c.n]) }
                                Button("Generate 5 Chapters From Here") { generate(book, book.unmade(after: c.n - 1, count: 5)) }
                                Button("Cancel", role: .cancel) {}
                            } message: {
                                Text("This chapter is not made yet. The studio on your Mac makes it in the background; lines already made are kept as they are.")
                            }
                    }
                } header: {
                    HStack {
                        Text("Chapters")
                        Spacer()
                        Text("\(book.totals.done) of \(book.totals.chapters) made").monospacedDigit()
                    }
                }
            }
            .listStyle(.insetGrouped)
            .refreshable { _ = try? await studio.load(id) }
            .toolbar { ToolbarItem(placement: .topBarTrailing) { downloadMenu(book) } }
            .onAppear {
                // Down to where the book was left, when it is further than the first rows (the header stays in view).
                if let n = player.place(id)?.n, let i = book.read.firstIndex(where: { $0.n == n }), i > 5 {
                    proxy.scrollTo(n, anchor: .center)
                }
            }
        }
    }

    private func header(_ book: Book) -> some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(alignment: .top, spacing: 16) {
                Cover(path: book.coverSquare ?? book.cover, radius: 8)
                    .frame(width: 116)  // with the hairline edge and no shadow, as the Mac's book header shows it
                VStack(alignment: .leading, spacing: 4) {
                    Text(book.title).font(.title3.bold()).lineLimit(3)
                    if let author = book.author, !author.isEmpty {
                        Text(author).foregroundStyle(.secondary)
                    }
                    Text(meta(book)).font(.footnote).foregroundStyle(.secondary).padding(.top, 2)
                    Spacer(minLength: 6)
                    ProgressView(value: Double(book.totals.done), total: Double(max(book.totals.chapters, 1))).tint(.green)
                    Text("\(Format.length(book.totals.audioS)) made").font(.caption).foregroundStyle(.secondary)
                    if studio.downloads.kept.contains(book.id) { DownloadStatus(book: book).padding(.top, 2) }
                }
            }
            HStack(spacing: 12) {
                playButton(book)
                Menu {
                    generateMenu(book)
                } label: {
                    ButtonLabel("Generate", systemImage: "waveform.badge.plus").frame(maxWidth: .infinity)
                }
                .buttonStyle(.glass)
                .confirmationDialog(Text("Generate the remaining \(remaining(book).count) chapters?"), isPresented: $confirmRemaining,
                                    titleVisibility: .visible) {
                    Button("Generate \(remaining(book).count) Chapters") { generateRemaining(book) }
                    Button("Cancel", role: .cancel) {}
                } message: {
                    Text("About \(Format.length(remaining(book).reduce(0) { $0 + ($1.minutes ?? 0) * 60 })) of audio, made one after another in the background. Lines already made are kept as they are.")
                }
            }
            .controlSize(.large)
        }
    }

    /// Download: the chapters made, and the ones made later, kept on the iPhone (they play with no connection).
    private func downloadMenu(_ book: Book) -> some View {
        let d = studio.downloads
        return Menu {
            if d.kept.contains(book.id) {
                Section {
                    Button("Remove Downloads", systemImage: "trash", role: .destructive) { d.remove(book.id) }
                } header: {
                    Text("\(d.size(book.id)) on this iPhone")
                }
            } else {
                Button {
                    d.keep(book)
                } label: {
                    Label("Download Chapters", systemImage: "arrow.down.circle")
                    Text("Finished ones now, new ones as they're made")
                }
                .disabled(studio.isOffline)
            }
        } label: {
            if let p = d.active[book.id] {
                ProgressView(value: Double(p.done), total: Double(max(p.total, 1))).progressViewStyle(.circular)
            } else {
                Image(systemName: d.kept.contains(book.id) ? "arrow.down.circle.fill" : "arrow.down.circle")
            }
        }
        .accessibilityLabel(Text("Downloads"))
    }

    /// "EPUB · 353 chapters · about 80 hr of audio", as the Mac's book header.
    private func meta(_ book: Book) -> String {
        [book.format, String(localized: "\(book.totals.chapters) chapters"), String(localized: "about \(Format.length(book.totals.estS)) of audio")]
            .compactMap { $0 }.joined(separator: " · ")
    }

    @ViewBuilder private func playButton(_ book: Book) -> some View {
        let here = player.bookID == id
        let resumes = player.place(id).map { p in book.chapter(p.n)?.isMade == true } ?? false
        Button {
            if here && player.isPlaying { player.pause() } else if here && player.chapter != nil { player.resume() } else { player.playBook(book) }
        } label: {
            Group {
                if here && player.isPlaying {
                    ButtonLabel("Pause", systemImage: "pause.fill")
                } else if resumes {
                    ButtonLabel("Resume", systemImage: "play.fill")
                } else {
                    ButtonLabel("Play", systemImage: "play.fill")
                }
            }
            .frame(maxWidth: .infinity)
        }
        .buttonStyle(.glassProminent)
        .disabled(!book.read.contains(where: \.isMade))
    }

    @ViewBuilder private func generateMenu(_ book: Book) -> some View {
        let from = player.place(id)?.n
        Section("After the chapter you're on") {
            ForEach([1, 5, 20], id: \.self) { k in
                Button(k == 1 ? LocalizedStringKey("Generate Next Chapter") : "Generate Next \(k) Chapters", systemImage: "\(k).circle") {
                    generate(book, book.unmade(after: from, count: k))
                }
            }
        }
        Button("Remaining Chapters…", systemImage: "ellipsis.circle") { confirmRemaining = true }
            .disabled(remaining(book).isEmpty)
        if let job = studio.job, job.book == id, job.isRunning {
            Divider()
            Button("Pause", systemImage: "pause") { Task { await studio.pause(stop: false) } }
        }
    }

    @ViewBuilder private func menu(_ book: Book, _ c: Chapter) -> some View {
        if c.isMade {
            Button("Play", systemImage: "play") { player.play(book, chapter: c.n) }
        }
        if !c.isMade || c.progress.failed > 0 {
            Button("Generate This Chapter", systemImage: "waveform") { generate(book, [c.n]) }
        }
        Button("Generate 5 Chapters From Here", systemImage: "waveform.badge.plus") { generate(book, book.unmade(after: c.n - 1, count: 5)) }
    }

    private func tap(_ book: Book, _ c: Chapter) {
        if studio.isOffline && studio.downloads.file(book.id, c) == nil { return }  // only what is on the iPhone plays
        if c.isMade {
            if player.bookID == id && player.chapterN == c.n { player.toggle() } else { player.play(book, chapter: c.n) }
        } else if studio.job?.covers(book: id, [c.n]) != true {
            asking = c.n
        }
    }

    /// The read chapters not made yet.
    private func remaining(_ book: Book) -> [Chapter] { book.read.filter { !$0.isMade } }

    private func generate(_ book: Book, _ chapters: [Int]) {
        guard !chapters.isEmpty else {
            error = String(localized: "Every chapter is made.")
            return
        }
        Task {
            do {
                error = nil
                try await studio.make(book, chapters: chapters)
                started += 1
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func generateRemaining(_ book: Book) {
        Task {
            do {
                error = nil
                try await studio.make(book, chapters: book.read.map(\.n))
                started += 1
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}

/// How much of the book is on the iPhone, or how far its download is.
private struct DownloadStatus: View {
    @Environment(Studio.self) private var studio
    var book: Book

    var body: some View {
        let d = studio.downloads
        HStack(spacing: 4) {
            if let p = d.active[book.id] {
                Image(systemName: "arrow.down.circle")
                Text("Downloading \(p.done + 1) of \(p.total)…")
            } else if let error = d.failed[book.id] {
                Image(systemName: "exclamationmark.circle")
                Text("Download stopped: \(error)").lineLimit(2)
            } else {
                Image(systemName: "arrow.down.circle.fill")
                Text("\(d.count(book)) chapters on this iPhone")
            }
        }
        .font(.caption)
        .foregroundStyle(d.failed[book.id] != nil && d.active[book.id] == nil ? AnyShapeStyle(.red) : AnyShapeStyle(.secondary))
    }
}

private struct ChapterRow: View {
    @Environment(Studio.self) private var studio
    @Environment(Player.self) private var player
    var book: Book
    var chapter: Chapter
    var action: () -> Void

    var body: some View {
        let current = player.bookID == book.id && player.chapterN == chapter.n
        let making = studio.job.flatMap { $0.isRunning && $0.book == book.id && $0.chapter == chapter.n ? $0 : nil }
        let local = studio.downloads.file(book.id, chapter) != nil
        let playable = chapter.isMade && (local || !studio.isOffline)
        Button(action: action) {
            HStack(spacing: 12) {
                Text("\(chapter.n)")
                    .font(.subheadline.monospacedDigit())
                    .foregroundStyle(.tertiary)
                    .frame(minWidth: 30, alignment: .trailing)
                VStack(alignment: .leading, spacing: 2) {
                    Text(chapter.name)
                        .foregroundStyle(current ? AnyShapeStyle(.tint) : playable ? AnyShapeStyle(.primary) : AnyShapeStyle(.secondary))
                        .lineLimit(2)
                    HStack(spacing: 4) {
                        if local {
                            Image(systemName: "arrow.down.circle.fill").accessibilityLabel(Text("Downloaded"))
                        }
                        if let making {
                            JobStep(job: making)
                        } else if chapter.isMade {
                            Text(detail(current))
                        } else {
                            Text("~\(max(1, Int((chapter.minutes ?? 0).rounded()))) min")
                        }
                    }
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(.secondary)
                }
                Spacer(minLength: 8)
                if current && player.isPlaying {
                    Image(systemName: "waveform").symbolEffect(.variableColor.iterative).foregroundStyle(.tint)
                } else if let making {
                    ProgressView(value: Double(making.done ?? 0), total: Double(max(making.total ?? 0, 1)))
                        .progressViewStyle(.circular)
                        .controlSize(.small)
                } else {
                    StatusDot(chapter: chapter)
                }
            }
            .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .accessibilityHint(chapter.isMade ? Text("Plays the chapter") : Text("Offers to make the chapter"))
    }

    /// Its length, and how much is left where the book was left in it.
    private func detail(_ current: Bool) -> String {
        let length = Format.clock(chapter.progress.audioS)
        if let p = player.place(book.id), p.n == chapter.n, p.t > 5 {
            let left = (current ? player.duration - player.position : chapter.progress.audioS - p.t)
            return String(localized: "\(length) · \(Format.clock(max(0, left))) left")
        }
        return length
    }
}
