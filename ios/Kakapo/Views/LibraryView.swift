import SwiftUI
import UniformTypeIdentifiers

/// The books on the studio, as covers; + adds an ebook, which the studio splits into chapters.
struct LibraryView: View {
    var openStudio: () -> Void
    @Environment(Studio.self) private var studio
    @State private var path: [String] = []
    @State private var importing = false

    /// What the studio opens (ebook.py): EPUB, PDF, DOCX, TXT, Markdown, HTML, FB2, RTF/DOC/ODT, MOBI/AZW3.
    static let ebooks: [UTType] = [.epub, .pdf, .plainText, .html, .rtf]
        + ["docx", "doc", "odt", "md", "markdown", "fb2", "mobi", "azw", "azw3", "prc", "zip"].compactMap { UTType(filenameExtension: $0) }

    var body: some View {
        @Bindable var studio = studio
        NavigationStack(path: $path) {
            content
                .navigationTitle("Books")
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button("Add Book", systemImage: "plus") { importing = true }
                            .disabled(studio.connection != .connected || studio.adding != nil)  // the studio reads the book: it has to be reached
                    }
                }
                .navigationDestination(for: String.self) { BookView(id: $0) }
                .fileImporter(isPresented: $importing, allowedContentTypes: Self.ebooks) { result in
                    if case .success(let url) = result { Task { await studio.addBook(from: url) } }
                }
                .alert("This book could not be opened", isPresented: Binding(get: { studio.addError != nil }, set: { if !$0 { studio.addError = nil } })) {
                    Button("OK", role: .cancel) {}
                } message: {
                    Text(studio.addError ?? "")
                }
                #if DEBUG
                .task { if let id = UserDefaults.standard.string(forKey: "debugOpen") { path = [id] } }
                #endif
                .onChange(of: studio.opened) {
                    if let id = studio.opened {
                        path = [id]
                        studio.opened = nil
                    }
                }
        }
    }

    @ViewBuilder private var content: some View {
        if studio.base == nil {
            ContentUnavailableView {
                Label("Connect to Your Studio", systemImage: "macbook")
            } description: {
                Text("Books are made on your Mac. Give this iPhone the studio's address to see them here.")
            } actions: {
                Button("Set Up", action: openStudio).buttonStyle(.glassProminent)
            }
        } else if studio.books.isEmpty {
            switch studio.connection {
            case .failed(let message):
                ContentUnavailableView {
                    Label("Can't Reach the Studio", systemImage: "wifi.exclamationmark")
                } description: {
                    Text(message)
                } actions: {
                    Button("Try Again") { Task { await studio.connect() } }.buttonStyle(.glassProminent)
                    Button("Studio Settings", action: openStudio)
                }
            case .connected:
                ContentUnavailableView {
                    Label("No Books Yet", systemImage: "books.vertical")
                } description: {
                    Text("Add an ebook: EPUB, PDF, DOCX, TXT and more. Chapters found, front matter left out.")
                } actions: {
                    Button("Add Book") { importing = true }.buttonStyle(.glassProminent)
                }
            default:
                ProgressView()
            }
        } else {
            ScrollView {
                VStack(spacing: 20) {
                    if studio.isOffline {
                        Label("Can't reach the studio. Downloaded chapters still play.", systemImage: "wifi.slash")
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    if let adding = studio.adding {
                        HStack(spacing: 12) {
                            ProgressView()
                            VStack(alignment: .leading) {
                                Text(adding).font(.subheadline.weight(.semibold)).lineLimit(1)
                                Text("Reading the book: its chapters, cover and text…").font(.footnote).foregroundStyle(.secondary)
                            }
                            Spacer(minLength: 0)
                        }
                        .padding()
                        .glassEffect(in: .rect(cornerRadius: 20))
                    }
                    if let job = studio.job, job.isRunning, let id = job.book {
                        NavigationLink(value: id) {
                            JobCard(job: job).padding(.horizontal, 16).padding(.vertical, 10)
                        }
                        .buttonStyle(.plain)
                        .glassEffect(in: .rect(cornerRadius: 20))
                    }
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 150), spacing: 18, alignment: .top)], spacing: 26) {
                        ForEach(studio.books) { book in
                            NavigationLink(value: book.id) { BookCard(book: book) }
                                .buttonStyle(.plain)
                        }
                    }
                }
                .padding(.horizontal)
                .padding(.bottom)
            }
            .refreshable { await studio.refresh() }
        }
    }
}

private struct BookCard: View {
    @Environment(Studio.self) private var studio
    var book: BookSummary

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Cover(path: book.coverSquare ?? book.cover, radius: 10)
                .shadow(color: .black.opacity(0.14), radius: 10, y: 5)
                .padding(.bottom, 4)
            Text(book.title).font(.subheadline.weight(.semibold)).lineLimit(2)
            if let author = book.author, !author.isEmpty {
                Text(author).font(.footnote).foregroundStyle(.secondary).lineLimit(1)
            }
            ProgressView(value: Double(book.totals.done), total: Double(max(book.totals.chapters, 1)))
                .tint(.green)
            HStack(spacing: 4) {
                if studio.job?.isRunning == true && studio.job?.book == book.id {
                    Image(systemName: "waveform").symbolEffect(.variableColor.iterative).foregroundStyle(.tint)
                }
                if studio.downloads.kept.contains(book.id) {
                    Image(systemName: "arrow.down.circle.fill").accessibilityLabel(Text("Downloaded"))
                }
                Text("\(book.totals.done) of \(book.totals.chapters) chapters made")
            }
            .font(.caption.monospacedDigit())
            .foregroundStyle(.secondary)
        }
        .contentShape(.rect)
    }
}
