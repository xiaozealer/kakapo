// One compact preview window per Finder selection. No project or output file is created by opening it.
import AVFoundation
import Cocoa
import SwiftUI
import UniformTypeIdentifiers

@MainActor final class FileEditor: NSObject, ObservableObject, NSWindowDelegate {
    private weak var owner: AppDelegate?
    private let service: FileService
    let sources: [URL]
    let showFolders: Bool
    var window: NSWindow?
    private var closed = false
    private var cancelRequested = false
    private var pause: Task<Void, Never>?
    private var pendingProjectItem: String?
    @Published var phase: AppDelegate.Phase
    @Published var prompt = ""
    @Published private(set) var instruction = ""
    @Published private(set) var session: FileSession?
    @Published private(set) var selected = 0
    @Published private(set) var busy = false
    @Published private(set) var uncertain = false
    @Published private(set) var cancelling = false
    @Published private(set) var notice = ""
    @Published private(set) var operation = ""

    init(_ files: [URL], owner: AppDelegate) {
        self.owner = owner
        service = owner.studio.files
        sources = files
        showFolders = Set(files.map { $0.deletingLastPathComponent() }).count > 1
        phase = owner.phase
        super.init()
    }

    var files: [EditedFile] {
        session?.items ?? sources.enumerated().map { EditedFile(id: String($0.offset), name: $0.element.lastPathComponent, state: "selected") }
    }
    var current: EditedFile? { files.indices.contains(selected) ? files[selected] : nil }
    var ready: [String] { files.filter(\.ready).map(\.id) }
    var issues: [Int] { files.enumerated().compactMap { $0.element.retryable ? $0.offset : nil } }
    var active: Bool { session?.state == "working" }
    var hasDraft: Bool { !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    var requestLimit: String? {
        if sources.count > 200 { return fileText("Select up to 200 files per batch.", "每批最多可选 200 个文件。") }
        if prompt.unicodeScalars.count > 65_536 { return fileText("Shorten the request to 65,536 characters.", "请将要求缩短至 65536 字以内。") }
        return nil
    }
    var canPreview: Bool { phase == .running && !busy && !active && !uncertain && hasDraft && !closed && requestLimit == nil }
    // The field can contain a new request, including one the assistant rejected. The visible review still
    // belongs to the last successful preview. Require an explicit choice before publishing either version.
    var canPublish: Bool { phase == .running && !busy && !active && !uncertain && !hasDraft && session != nil && !closed }
    var canListen: Bool { phase == .running && (!busy || active) && !closed }
    func canListen(after edited: Bool) -> Bool {
        guard canListen, let item = current, !(loading && after == edited) else { return false }
        return (edited ? item.preview : item.original) != nil
    }

    func keepPreview() {
        guard session != nil, !busy, !active else { return }
        prompt = ""
        notice = ""
    }

    private func failed(_ error: Error) {
        if (error as? FileProblem)?.status == 404, session != nil {
            stopAudio()
            session = nil
            uncertain = false
            pendingProjectItem = nil
            instruction = ""
            notice = fileText("Preview expired. Enter the full request to start again with these originals.",
                              "预览已过期。请重新输入完整要求，从这些原件开始。")
        } else { notice = error.localizedDescription }
    }

    func show() {
        let size = NSSize(width: 606, height: sources.count > 1 ? 544 : 408)
        let window = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                              styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = fileText("Edit with Kakapo", "使用 Kakapo 编辑")
        window.isReleasedWhenClosed = false
        window.tabbingMode = .disallowed
        window.contentView = NSHostingView(rootView: FileEditorView(editor: self))
        window.contentMinSize = size
        window.setContentSize(size)
        window.center()
        window.delegate = self
        self.window = window
        #if APPTEST
        if ProcessInfo.processInfo.environment["APPTEST_BACKGROUND"] != nil { window.orderBack(nil); return }
        #endif
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func showStudio() { owner?.window?.makeKeyAndOrderFront(nil) }
    func windowWillClose(_ notification: Notification) { dismiss() }

    func dismiss() {
        guard !closed else { return }
        closed = true
        pendingProjectItem = nil
        pause?.cancel()
        stopAudio()
        window?.delegate = nil
        window?.orderOut(nil)
        window = nil
        owner?.fileEditors.removeAll { $0 === self }
        // A request in flight will clean up its newly returned ID too. Never leave a preview job orphaned.
        if let session = session {
            let generation = service.generation
            Task { await dispose(session, generation: generation) }
        }
    }

    func serverEnded() {
        pendingProjectItem = nil
        pause?.cancel()
        stopAudio()
        if session != nil || busy {
            notice = fileText("Studio stopped. Check existing exports and projects, then preview your full request again.",
                              "工作室已停止。请先检查已保存的副本和项目，再重新预览完整请求。")
        }
        session = nil
        instruction = ""
        busy = false
        cancelling = false
        cancelRequested = false
        uncertain = false
    }

    private func dispose(_ value: FileSession, generation: UUID) async {
        guard generation == service.generation else { return }
        if value.state == "working" { _ = try? await service.run(value.id + "/cancel", body: [:]) }
        if generation == service.generation { await service.discard(value.id) }
    }

    func select(_ index: Int) {
        guard index != selected, files.indices.contains(index) else { return }
        pendingProjectItem = nil
        stopAudio()
        selected = index
    }

    func nextIssue() {
        if let next = issues.first(where: { $0 > selected }) ?? issues.first { select(next) }
    }

    func preview(fromOriginal: Bool = false) {
        guard canPreview else { return }
        let text = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        var body: [String: Any] = ["message": text, "lang": AppLanguage.code]
        if let session = session, !fromOriginal { body["previous"] = session.id } else { body["paths"] = sources.map(\.path) }
        submit("preview", body: body, message: text)
    }

    func retry() {
        guard canPublish, let session = session, let item = current, item.retryable else { return }
        submit(session.id + "/retry", body: ["items": [item.id]])
    }

    func refresh() {
        if let session = session, active || uncertain { submit(session.id, body: nil) }
    }

    func cancel() {
        guard (busy || active), !cancelling, phase == .running else { return }
        pendingProjectItem = nil
        cancelling = true
        if busy {
            cancelRequested = true
            pause?.cancel()
        } else if let session = session { submit(session.id + "/cancel", body: [:]) }
    }

    // There is only one writer and one poll in flight per editor. A cancel goes to the same session on the
    // next poll, so a delayed poll cannot replace its final state or reopen a cancelled project.
    private func submit(_ action: String, body: [String: Any]?, message: String? = nil) {
        guard !busy, !closed, phase == .running else { return }
        busy = true
        if message != nil { operation = fileText("Preparing preview", "正在准备预览") }
        else if action.hasSuffix("/save") { operation = fileText("Saving copies", "正在保存副本") }
        else if action.hasSuffix("/open") { operation = fileText("Creating project", "正在创建项目") }
        else if action.hasSuffix("/retry") { operation = fileText("Retrying preview", "正在重新预览") }
        notice = ""
        stopAudio()
        let previous = session?.id
        let generation = service.generation
        Task {
            defer {
                if generation == service.generation {
                    busy = false
                    cancelling = false
                    cancelRequested = false
                }
            }
            guard !closed, generation == service.generation, !cancelRequested || active else { return }
            do {
                var value = try await service.run(action, body: body) {
                    !closed && (!cancelRequested || active)
                }
                guard generation == service.generation else { return }
                uncertain = false
                if closed { await dispose(value, generation: generation); return }
                if let message = message {
                    instruction = message
                    prompt = ""
                    if let previous = previous, previous != value.id {
                        Task { if generation == service.generation { await service.discard(previous) } }
                    }
                }
                while true {
                    session = value
                    if !value.items.indices.contains(selected) { selected = 0 }
                    guard value.state == "working" else { break }
                    if !cancelRequested {
                        pause = Task { try? await Task.sleep(nanoseconds: 500_000_000) }
                        await pause?.value
                        pause = nil
                    }
                    guard !closed, generation == service.generation else { return }
                    if cancelRequested {
                        cancelRequested = false
                        value = try await service.run(value.id + "/cancel", body: [:])
                    } else {
                        value = try await service.run(value.id)
                    }
                    guard !closed, generation == service.generation else { return }
                }
                if let id = pendingProjectItem {
                    pendingProjectItem = nil
                    if !cancelling, let project = value.items.first(where: { $0.id == id })?.project {
                        owner?.openEditedProject(project)
                    }
                }
            } catch {
                guard !closed, generation == service.generation else { return }
                if !active { pendingProjectItem = nil }
                failed(error)
                // A dropped POST response is not proof that a save failed. Poll the same session before
                // allowing another publication, even if the previous locally cached state was ready.
                let status = (error as? FileProblem)?.status ?? 0
                if session != nil && (status == 0 || status >= 500) && (action.hasSuffix("/save") || action.hasSuffix("/open")) {
                    uncertain = true
                    notice = fileText("Could not confirm the result. Refresh before saving or opening again.",
                                      "未能确认结果。请刷新后再保存或打开。")
                }
            }
        }
    }

    func openInStudio() {
        guard canPublish, let session = session, let item = current, item.ready else { return }
        if let id = item.project { owner?.openEditedProject(id); return }
        pendingProjectItem = item.id
        submit(session.id + "/open", body: ["items": [item.id]])
    }

    func reveal() {
        if let path = current?.saved { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)]) }
    }

    // Bind the panel to exactly what was approved, even if the selected file or the review changes
    // before AppKit delivers its completion handler.
    struct SaveChoice: Equatable {
        let session: String
        let items: [String]
        let ext: String?  // nil for multiple files saved into a directory
    }

    func choice(folder: Bool) -> SaveChoice? {
        guard canPublish, let session = session, !ready.isEmpty else { return nil }
        if folder { return SaveChoice(session: session.id, items: ready, ext: nil) }
        guard let item = current, item.ready, let ext = item.ext else { return nil }
        return SaveChoice(session: session.id, items: [item.id], ext: ext)
    }

    func saveAs() {
        guard let window = window, let approval = choice(folder: false), sources.indices.contains(selected), let ext = approval.ext else { return }
        let dialog = NSSavePanel()
        dialog.title = fileText("Save Edited Copy", "另存编辑副本")
        let name = sources[selected].lastPathComponent
        dialog.message = fileText("Save a new \(ext.uppercased()) copy of \(name).", "将“\(name)”另存为 \(ext.uppercased()) 副本。")
        dialog.canCreateDirectories = true
        dialog.isExtensionHidden = false
        if let type = UTType(filenameExtension: ext) { dialog.allowedContentTypes = [type] }
        let folder = sources[selected].deletingLastPathComponent()
        dialog.directoryURL = folder
        dialog.nameFieldStringValue = uniqueDownload(in: folder, suggested: sources[selected].deletingPathExtension().lastPathComponent + " - Edited." + ext).lastPathComponent
        dialog.beginSheetModal(for: window) { [weak self] answer in
            guard answer == .OK, let url = dialog.url else { return }
            self?.save(to: url, approval: approval)
        }
    }

    func chooseDirectory() {
        guard let window = window, let approval = choice(folder: true) else { return }
        let dialog = NSOpenPanel()
        dialog.canChooseFiles = false
        dialog.canChooseDirectories = true
        dialog.canCreateDirectories = true
        dialog.title = fileText("Save Ready Copies", "保存已完成的副本")
        dialog.prompt = fileText("Save Copies", "保存副本")
        let count = approval.items.count
        dialog.message = fileText("Save all \(count) ready copies, including any you already saved. Existing names receive a number.",
                                  "保存全部 \(count) 个已完成的副本，包括之前已保存的副本。重名时会自动编号。")
        dialog.beginSheetModal(for: window) { [weak self] answer in
            guard answer == .OK, let folder = dialog.url else { return }
            self?.save(to: folder, approval: approval)
        }
    }

    func save(to url: URL, approval: SaveChoice?) {
        guard let approval = approval, canPublish else { return }
        guard approval == choice(folder: approval.ext == nil) else {
            notice = fileText("The preview or selection changed. Check it and choose a destination again.",
                              "预览或所选文件已改变。请检查后重新选择保存位置。")
            return
        }
        guard url.isFileURL && ["", "localhost"].contains(url.host?.lowercased() ?? "") else {
            notice = fileText("Choose a local destination.", "请选择本地保存位置。")
            return
        }
        let folder = approval.ext == nil ? url : url.deletingLastPathComponent()
        guard let info = try? FileManager.default.attributesOfItem(atPath: folder.path),
              info[.type] as? FileAttributeType == .typeDirectory,
              let device = info[.systemNumber] as? NSNumber, let inode = info[.systemFileNumber] as? NSNumber else {
            notice = fileText("Choose an available local folder.", "请选择可用的本地文件夹。")
            return
        }
        var body: [String: Any] = ["items": approval.items, "directory_device": device, "directory_inode": inode]
        if let ext = approval.ext {
            guard url.pathExtension.lowercased() == ext.lowercased() else {
                notice = fileText("Choose a filename ending in .\(ext). Preview another format before changing the extension.",
                                  "请选择以 .\(ext) 结尾的文件名。要更改格式，请先预览新格式。")
                return
            }
            // Even a confirmation in NSSavePanel cannot make this editor replace an existing file.
            guard !FileManager.default.fileExists(atPath: url.path),
                  !sources.contains(where: { $0.resolvingSymlinksInPath() == url.resolvingSymlinksInPath() }) else {
                notice = fileText("Choose a new filename. The original and other files are protected.", "请使用新文件名。原件和其他文件受保护。")
                return
            }
            body["path"] = url.path
        } else {
            body["directory"] = url.path
        }
        submit(approval.session + "/save", body: body)
    }

    // Switching Before/After preserves the listening position. Selecting a different file resets the clock.
    private var audio: AVAudioPlayer?
    private var load: Task<Void, Never>?
    private var timer: Timer?
    @Published private(set) var after: Bool?
    @Published private(set) var playing = false
    @Published private(set) var loading = false
    @Published private(set) var duration = 0.0
    @Published private(set) var position = 0.0

    func seek(_ seconds: Double) {
        let length = duration > 0 ? duration : current?.excerpt ?? 0
        position = min(length, max(0, seconds))
        audio?.currentTime = position
    }

    private func stopAudio() {
        load?.cancel()
        load = nil
        timer?.invalidate()
        timer = nil
        audio?.stop()
        audio = nil
        loading = false
        playing = false
        after = nil
        duration = 0
        position = 0
    }

    private func startAudio() {
        guard let player = audio else { return }
        if player.currentTime >= player.duration { player.currentTime = 0 }
        #if FILES_TEST
        player.volume = 0 // Exercise real playback and seeking without sending sound to the speakers.
        #endif
        guard player.play() else {
            notice = fileText("Playback could not start.", "无法开始播放。")
            return
        }
        playing = true
        timer?.invalidate()
        timer = Timer.scheduledTimer(timeInterval: 0.15, target: self, selector: #selector(updateClock), userInfo: nil, repeats: true)
    }

    @objc private func updateClock() {
        guard let player = audio else { return }
        position = player.currentTime
        if !player.isPlaying {
            playing = false
            timer?.invalidate()
            seek(0)
        }
    }

    func listen(after edited: Bool) {
        guard canListen(after: edited), let item = current, let path = edited ? item.preview : item.original else { return }
        if after == edited, let player = audio {
            if player.isPlaying {
                timer?.invalidate()
                player.pause()
                position = player.currentTime
                playing = false
            } else { startAudio() }
            return
        }
        let offset = audio?.currentTime ?? position
        stopAudio()
        position = offset
        loading = true
        after = edited
        notice = ""
        load = Task {
            defer { if !Task.isCancelled { loading = false } }
            do {
                let data = try await service.audio(path)
                try Task.checkCancellation()
                let player = try AVAudioPlayer(data: data, fileTypeHint: AVFileType.wav.rawValue)
                #if APPTEST
                player.volume = 0
                #endif
                audio = player
                duration = player.duration
                seek(offset < duration ? offset : 0)
                startAudio()
            } catch {
                if !Task.isCancelled { failed(error); after = nil }
            }
        }
    }
}

@MainActor private struct FileEditorView: View {
    @ObservedObject var editor: FileEditor
    @FocusState private var typing: Bool
    @Environment(\.colorScheme) private var scheme
    private var errorColor: Color { scheme == .dark ? .red : Color(red: 0.71, green: 0.12, blue: 0.15) }
    private var readyColor: Color { scheme == .dark ? .green : Color(red: 0.03, green: 0.40, blue: 0.22) }
    private var example: String {
        editor.session == nil ? fileText("Reduce background noise and match loudness", "清理这些录音，统一响度")
                              : fileText("Try “2 dB quieter”", "试试“再调低 2 分贝”")
    }
    private var multiple: Bool { editor.sources.count > 1 }
    private var unavailable: Bool { !editor.canPublish }
    private var primaryText: String {
        editor.session == nil ? fileText("Preview", "预览") : fileText("Refine", "调整")
    }
    private var progress: String {
        if let limit = editor.requestLimit { return limit }
        if !editor.notice.isEmpty { return editor.notice }
        if editor.phase == .failed || editor.phase == .lost { return fileText("Studio is unavailable.", "工作室暂时无法连接。") }
        if editor.phase != .running { return L("Starting Kakapo") }
        if editor.cancelling { return fileText("Cancelling…", "正在取消…") }
        if editor.busy {
            let remaining = editor.files.filter { ["working", "queued"].contains($0.state) }.count
            return remaining > 0 ? editor.operation + fileText(" · \(remaining) left", " · 还剩 \(remaining) 个") : editor.operation + "…"
        }
        if editor.session != nil && editor.hasDraft {
            return fileText("You’re hearing the last preview. Preview the new request or clear it to save.",
                            "当前试听的是上次预览。请预览新要求，或清除新要求后保存。")
        }
        if let summary = editor.session?.detail, !summary.isEmpty { return summary }
        return fileText("On this Mac. Originals stay untouched.", "在本机处理，保留原件。")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                if multiple {
                    Label(fileText("\(editor.sources.count) files", "\(editor.sources.count) 个文件"), systemImage: "square.stack")
                        .font(.headline)
                    if !editor.issues.isEmpty {
                        Button {
                            editor.nextIssue()
                        } label: {
                            Label(fileText("Check \(editor.issues.count)", "查看 \(editor.issues.count) 个问题"), systemImage: "exclamationmark.circle")
                        }
                        .buttonStyle(.link)
                    }
                } else {
                    Label(editor.sources[0].lastPathComponent, systemImage: "waveform")
                        .font(.headline).lineLimit(1).truncationMode(.middle).help(editor.sources[0].path)
                    if let item = editor.current, editor.session != nil { status(item) }
                }
                Spacer()
                Label(fileText("Keep originals", "保留原件"), systemImage: "lock")
                    .font(.callout).foregroundColor(.secondary).fixedSize()
            }
            if multiple { selection }
            VStack(alignment: .leading, spacing: 5) {
                Text(multiple ? fileText("What should change in all \(editor.sources.count) files?", "如何编辑全部 \(editor.sources.count) 个文件？")
                              : fileText("What would you like to change?", "想如何编辑？")).font(.headline)
                HStack {
                    TextField(example, text: $editor.prompt)
                        .textFieldStyle(.roundedBorder).focused($typing).onSubmit { editor.preview() }
                        .disabled(editor.busy || editor.active)
                    Button(primaryText) { editor.preview() }.disabled(!editor.canPreview)
                        .buttonStyle(.borderedProminent).keyboardShortcut(.defaultAction)
                    if editor.session != nil {
                        Button(fileText("From originals", "从原件开始")) { editor.preview(fromOriginal: true) }
                            .disabled(!editor.canPreview)
                    }
                }
                if !editor.instruction.isEmpty {
                    Text(fileText("Last request  ", "上次请求  ") + editor.instruction)
                        .font(.callout).foregroundColor(.secondary).lineLimit(1).help(editor.instruction)
                }
            }
            HStack {
                if editor.busy || editor.phase == .starting { ProgressView().controlSize(.small) }
                Text(progress).foregroundColor(editor.notice.isEmpty ? .secondary : errorColor)
                    .lineLimit(2).help(progress)
                Spacer()
                if [.lost, .failed].contains(editor.phase) { Button(fileText("Show Studio", "显示工作室")) { editor.showStudio() } }
                if editor.session != nil && editor.hasDraft && !editor.active && !editor.busy {
                    Button(fileText("Clear request", "清除新要求")) { editor.keepPreview() }
                }
                if (editor.active || editor.uncertain) && !editor.busy { Button(fileText("Refresh", "刷新")) { editor.refresh() } }
                if editor.active || editor.busy { Button(L("Cancel")) { editor.cancel() }.disabled(editor.cancelling) }
            }
            Divider()
            if let item = editor.current {
                let length = editor.duration > 0 ? editor.duration : item.excerpt
                HStack {
                    listen(false)
                    listen(true)
                    Slider(value: Binding(get: { editor.position }, set: { editor.seek($0) }), in: 0...max(length, 0.1))
                        .accessibilityLabel(fileText("Preview position", "试听位置"))
                        .disabled(length == 0 || editor.loading)
                    Text(length > 0 ? clock(editor.position) + " / " + clock(length) : "–:––")
                        .font(.callout).monospacedDigit().foregroundColor(.secondary)
                }
                HStack {
                    Text(fileText("Review", "检查结果")).font(.headline)
                    if multiple { Text(item.name).foregroundColor(.secondary).lineLimit(1).truncationMode(.middle) }
                    Spacer()
                    if let ext = item.ext { Text(ext.uppercased()).font(.callout).foregroundColor(.secondary) }
                    if item.retryable {
                        Button(fileText("Retry preview", "重新预览")) { editor.retry() }.disabled(unavailable)
                    }
                }
                ScrollView {
                    VStack(alignment: .leading, spacing: 4) {
                        if let message = item.detail, !message.isEmpty {
                            Text(message).foregroundColor(item.state == "failed" ? errorColor : .primary)
                        }
                        if let reasons = item.review, !reasons.isEmpty {
                            ForEach(Array(reasons.enumerated()), id: \.offset) { row in Text("•  " + row.element) }
                        } else if (item.detail ?? "").isEmpty {
                            Text(fileText("Preview to compare the audio and check the changes before saving.",
                                          "预览后可对比音频，检查更改，再决定是否保存。")).foregroundColor(.secondary)
                        }
                        if let saved = item.saved {
                            Button(fileText("Show in Finder", "在访达中显示") + "  ·  " + saved) { editor.reveal() }
                                .buttonStyle(.link).lineLimit(1).truncationMode(.middle).help(saved)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .textSelection(.enabled)
                }.frame(minHeight: 44, maxHeight: .infinity)
                Divider()
                HStack {
                    Button(fileText("Open in Studio", "在工作室中打开")) { editor.openInStudio() }
                        .help(fileText("Open the selected file as a project.", "将所选文件作为项目打开。"))
                        .disabled(!item.ready || unavailable)
                    Spacer()
                    if multiple {
                        Button(fileText("Save \(editor.ready.count) to Folder…", "保存 \(editor.ready.count) 个到文件夹…")) {
                            editor.chooseDirectory()
                        }.disabled(editor.ready.isEmpty || unavailable)
                    }
                    Button(multiple ? fileText("Save Selected As…", "所选文件另存为…") : fileText("Save As…", "另存为…")) { editor.saveAs() }
                        .disabled(!item.ready || item.ext == nil || unavailable)
                }
            }
        }
        .padding(18)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color(nsColor: .windowBackgroundColor))
        .onAppear { typing = true }
    }

    private var selection: some View {
        ScrollViewReader { reader in
            ScrollView {
                LazyVStack(spacing: 1) {
                    ForEach(Array(editor.files.enumerated()), id: \.offset) { index, item in
                        Button {
                            editor.select(index)
                        } label: {
                            HStack {
                                Image(systemName: editor.selected == index ? "checkmark.circle.fill" : "circle")
                                    .foregroundColor(editor.selected == index ? .accentColor : .secondary)
                                Text(item.name).lineLimit(1).truncationMode(.middle)
                                if editor.showFolders, editor.sources.indices.contains(index) {
                                    Text(editor.sources[index].deletingLastPathComponent().lastPathComponent)
                                        .foregroundColor(.secondary).lineLimit(1).truncationMode(.middle)
                                }
                                Spacer()
                                status(item)
                            }
                            .padding(.horizontal, 9).frame(height: 26).contentShape(Rectangle())
                            .background(editor.selected == index ? Color.accentColor.opacity(0.13) : Color.clear)
                        }
                        .buttonStyle(.plain)
                        .accessibilityAddTraits(editor.selected == index ? .isSelected : [])
                        .help(editor.sources.indices.contains(index) ? editor.sources[index].path : item.name)
                        .id(index)
                    }
                }
            }
            .onChange(of: editor.selected) { index in reader.scrollTo(index) }
        }
        .frame(height: min(137, CGFloat(editor.files.count * 27 + 2)))
        .background(Color(nsColor: .textBackgroundColor))
        .clipShape(RoundedRectangle(cornerRadius: 7))
        .overlay(RoundedRectangle(cornerRadius: 7).stroke(Color.secondary.opacity(0.22)))
    }

    private func status(_ item: EditedFile) -> some View {
        Text(item.title).font(.callout).fixedSize()
            .foregroundColor(item.state == "failed" ? errorColor : item.ready ? readyColor : .secondary)
    }

    private func listen(_ edited: Bool) -> some View {
        let active = editor.after == edited
        let enabled = editor.canListen(after: edited)
        return Button { editor.listen(after: edited) } label: {
            Label(edited ? fileText("After", "处理后") : fileText("Before", "处理前"),
                  systemImage: active && editor.loading ? "hourglass" : active && editor.playing ? "pause.fill" : "play.fill")
                .foregroundColor(enabled ? (active ? .accentColor : nil) : Color(nsColor: .disabledControlTextColor))
        }
        .disabled(!enabled)
    }

    private func clock(_ value: Double) -> String { String(format: "%d:%02d", Int(value) / 60, Int(value) % 60) }
}
