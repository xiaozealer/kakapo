import AVKit
import SwiftUI

enum Format {
    /// 4:05, or 1:02:03.
    static func clock(_ seconds: Double) -> String {
        guard seconds.isFinite else { return "0:00" }
        let t = Int(max(0, seconds).rounded(.down))
        return t >= 3600 ? String(format: "%d:%02d:%02d", t / 3600, t / 60 % 60, t % 60) : String(format: "%d:%02d", t / 60, t % 60)
    }

    /// 3 hr 24 min, 45 min (in the phone's language).
    static func length(_ seconds: Double) -> String {
        let s = max(60, (seconds / 60).rounded() * 60)
        let units: Set<Duration.UnitsFormatStyle.Unit> = s >= 36000 ? [.hours] : [.hours, .minutes]
        return Duration.seconds(s).formatted(.units(allowed: units, width: .abbreviated, maximumUnitCount: 2))
    }
}

/// A book's cover: the square one the studio makes for the MP3 tags, with the hairline edge the Mac shows covers with.
/// Kept on the iPhone once fetched, so it shows with no connection.
struct Cover: View {
    @Environment(Studio.self) private var studio
    var path: String?
    var image: UIImage? = nil
    var radius: CGFloat = 8
    @State private var fetched: UIImage?

    var body: some View {
        Color.clear
            .aspectRatio(1, contentMode: .fit)
            .overlay {
                if let image = image ?? fetched {
                    Image(uiImage: image).resizable().scaledToFill()
                } else {
                    placeholder
                }
            }
            .clipShape(.rect(cornerRadius: radius))
            .overlay(RoundedRectangle(cornerRadius: radius).strokeBorder(.separator, lineWidth: 0.5))
            .accessibilityHidden(true)
            .task(id: path) { if image == nil { fetched = await studio.image(path) } }
    }

    private var placeholder: some View {
        ZStack {
            Rectangle().fill(.fill.tertiary)
            Image(systemName: "book.closed").font(.title2).foregroundStyle(.tertiary)
        }
    }
}

/// A chapter's state as the Mac's chapter list shows it: a hollow circle when nothing is made, grey when some lines
/// are, green when it is finished, red when lines failed.
struct StatusDot: View {
    var chapter: Chapter

    var body: some View {
        Group {
            if chapter.isMade {
                Image(systemName: "circle.fill").foregroundStyle(.green)
            } else if chapter.progress.state == "failed" {
                Image(systemName: "exclamationmark.circle.fill").foregroundStyle(.red)
            } else if chapter.progress.done > 0 {
                Image(systemName: "circle.fill").foregroundStyle(.quaternary)
            } else {
                Image(systemName: "circle").foregroundStyle(.tertiary)
            }
        }
        .font(.system(size: 12))
        .accessibilityLabel(chapter.isMade ? Text("Made") : chapter.progress.done > 0 ? Text("Partly made") : Text("Not made yet"))
    }
}

/// What the book job is doing, in the Mac studio's words.
struct JobStep: View {
    var job: Job

    var body: some View {
        let done = job.done ?? 0, total = job.total ?? 0
        switch job.state {
        case "paused": Text("Paused.")
        case "failed": Text("The book job stopped: \(job.error ?? "")")
        case "done": Text("The chapters are done")
        case "idle": Text("Nothing is being made.")
        default:
            switch job.step {
            case "split": Text("Splitting into lines…")
            case "cast": Text("Casting…")
            case "design": Text("Designing voices…")
            case "direct": total > 0 ? Text("Directing · \(done) of \(total)") : Text("Directing…")
            case "generate": Text("Generate \(done) / \(total)")
            case "export": Text("Exporting the chapter…")
            default: Text("Starting…")
            }
        }
    }
}

/// The book job: its book and chapter, its step, how far it got, and Pause / Stop / Resume.
struct JobCard: View {
    @Environment(Studio.self) private var studio
    var job: Job
    var showBook = true
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 12) {
                Image(systemName: job.state == "failed" ? "exclamationmark.triangle.fill" : job.state == "paused" ? "pause.circle.fill" : "waveform")
                    .font(.title3)
                    .foregroundStyle(job.state == "failed" ? AnyShapeStyle(.red) : job.isRunning ? AnyShapeStyle(.tint) : AnyShapeStyle(.secondary))
                    .symbolEffect(.variableColor.iterative, isActive: job.isRunning)
                    .frame(width: 26)
                VStack(alignment: .leading, spacing: 2) {
                    if showBook, let title = studio.title(of: job.book) {
                        Text(title).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                    }
                    Text(chapterTitle).font(.subheadline.weight(.semibold)).lineLimit(2)
                    JobStep(job: job).font(.footnote).foregroundStyle(.secondary)
                }
                Spacer(minLength: 0)
                if job.isRunning, let n = job.chapters?.count, n > 1 {
                    Text("Chapter \((job.chaptersDone ?? 0) + 1) of \(n)")
                        .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                }
            }
            if job.isRunning {
                ProgressView(value: Double(job.done ?? 0), total: Double(max(job.total ?? 0, 1)))
                if let eta = job.etaS, eta > 0 {
                    Text("about \(Format.length(eta)) left").font(.caption).foregroundStyle(.secondary)
                }
            }
            if let error {
                Text(error).font(.footnote).foregroundStyle(.red)
            }
            controls
        }
        .padding(.vertical, 4)
    }

    private var chapterTitle: String {
        guard let n = job.chapter ?? job.chapters?.first else { return studio.title(of: job.book) ?? "" }
        return job.book.flatMap { studio.loaded[$0]?.chapter(n)?.name } ?? String(localized: "Chapter \(n)")
    }

    @ViewBuilder private var controls: some View {
        if job.isRunning {
            HStack(spacing: 10) {
                Button { Task { await studio.pause(stop: false) } } label: { ButtonLabel("Pause", systemImage: "pause.fill") }
                Button { Task { await studio.pause(stop: true) } } label: { ButtonLabel("Stop", systemImage: "stop.fill") }
            }
            .buttonStyle(.glass)
            .controlSize(.small)
        } else if job.state == "paused" || job.state == "failed" {
            Button {
                Task {
                    do { try await studio.resume(job) } catch { self.error = error.localizedDescription }
                }
            } label: {
                ButtonLabel("Resume", systemImage: "play.fill")
            }
            .buttonStyle(.glass)
            .controlSize(.small)
        }
    }
}

/// A button's icon and title, both in the button's own colour. (A Label in a list row has its icon tinted with the
/// accent, which hides it on a prominent button: blue on blue.)
struct ButtonLabel: View {
    var title: LocalizedStringKey
    var systemImage: String

    init(_ title: LocalizedStringKey, systemImage: String) {
        self.title = title
        self.systemImage = systemImage
    }

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: systemImage).accessibilityHidden(true)
            Text(title)
        }
    }
}

/// The AirPlay button: a system view.
struct RoutePicker: UIViewRepresentable {
    func makeUIView(context: Context) -> AVRoutePickerView {
        let v = AVRoutePickerView()
        v.tintColor = .label
        v.prioritizesVideoDevices = false
        return v
    }

    func updateUIView(_ view: AVRoutePickerView, context: Context) {}
}
