// The Finder editor is a native Services provider. The web page never gets a file path, a request capability
// or a way to invoke it. It can only receive a project ID after an explicit Open in Studio.
import Cocoa
import CryptoKit
import Security
import UniformTypeIdentifiers
import WebKit

func fileText(_ english: String, _ chinese: String) -> String { AppLanguage.code == "zh" ? chinese : english }

struct EditedFile: Decodable, Identifiable {
    let id: String
    let name: String
    var state: String
    var detail: String?
    var original: String?
    var preview: String?
    var review: [String]?
    var saved: String?
    var project: String?
    var ext: String?
    var report: Report?

    // Optional review/1 evidence lets the transport show the available audition length before pressing Play.
    struct Report: Decodable {
        struct Evidence: Decodable {
            struct Duration: Decodable { var after_s: Double? }
            var duration: Duration?
        }
        var evidence: Evidence?
    }
    var excerpt: Double { min(30, max(0, report?.evidence?.duration?.after_s ?? 0)) }
    var ready: Bool { preview != nil && ["ready", "saved", "opened"].contains(state) }
    var retryable: Bool { state == "failed" || state == "cancelled" }
    var title: String {
        switch state {
        case "queued": return fileText("Queued", "已排队")
        case "working": return fileText("Working", "正在处理")
        case "ready": return fileText("Ready", "可预览")
        case "saved": return fileText("Saved", "已保存")
        case "opened": return fileText("Opened", "已打开")
        case "failed": return fileText("Failed", "失败")
        case "cancelled": return fileText("Cancelled", "已取消")
        default: return fileText("Selected", "已选择")
        }
    }
}

struct FileSession: Decodable {
    let id: String
    let state: String
    let items: [EditedFile]
    var detail: String?
}

struct FileProblem: LocalizedError {
    let message: String
    var errorDescription: String? { message }
    let status: Int?
    init(_ message: String, status: Int? = nil) { self.message = message; self.status = status }
    static var unavailable: FileProblem {
        FileProblem(fileText("This window needs the Studio started by this app. Quit and reopen Kakapo.",
                             "此窗口需要由本应用启动的工作室。请退出并重新打开 Kakapo。"))
    }
}

private final class NoRedirect: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

final class FileService {
    static let root = "/api/assistant/files/"
    private let config: StudioConfig
    private(set) var token: String?
    private var proof: String?
    private(set) var generation = UUID()
    private let connection: URLSession

    init(config: StudioConfig) {
        self.config = config
        let options = URLSessionConfiguration.ephemeral
        options.httpShouldSetCookies = false
        options.httpCookieStorage = nil
        options.urlCache = nil
        options.urlCredentialStorage = nil
        options.connectionProxyDictionary = [:]
        options.timeoutIntervalForRequest = 30
        connection = URLSession(configuration: options, delegate: NoRedirect(), delegateQueue: nil)
        renew()
    }

    func invalidate() {
        generation = UUID()
        token = nil
        proof = nil
    }

    private static func randomHex() -> String? {
        var bytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess else { return nil }
        return bytes.map { String(format: "%02x", $0) }.joined()
    }

    func renew() {
        invalidate()
        if let value = Self.randomHex() {
            token = value
            proof = SHA256.hash(data: Data(("Kakapo-files-v1:" + value).utf8)).map { String(format: "%02x", $0) }.joined()
        }
    }

    // /api/info is public. A saved copy of it must never authorize a different server.
    // Use a fresh challenge before navigation and every native request, including each poll.
    @MainActor private func verify() async throws {
        guard let url = destination(Self.root + "auth/proof"), let token = token, let challenge = Self.randomHex()
        else { throw FileProblem.unavailable }
        var probe = URLRequest(url: url)
        probe.timeoutInterval = 4
        probe.setValue(challenge, forHTTPHeaderField: "X-Kakapo-Challenge")
        let (data, response) = try await connection.data(for: probe)
        try Task.checkCancellation()
        let expected = HMAC<SHA256>.authenticationCode(for: Data(("Kakapo-files-v2:" + challenge).utf8),
                                                       using: SymmetricKey(data: Data(token.utf8)))
        guard self.token == token, (response as? HTTPURLResponse)?.statusCode == 200,
              let fields = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              fields["proof"] as? String == expected.map({ String(format: "%02x", $0) }).joined()
        else { throw FileProblem.unavailable }
    }

    @MainActor func checkServer(_ complete: @escaping ([String:Any]?, Bool, Bool) -> Void) {
        guard let proof = proof else { complete(nil, true, false); return }
        var probe = URLRequest(url: config.infoURL)
        probe.timeoutInterval = 4
        Task { [weak self, connection] in
            do {
                try await self?.verify()
                let (data, response) = try await connection.data(for: probe)
                guard self?.proof == proof else { complete(nil, false, false); return }
                let fields = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
                let verified = (response as? HTTPURLResponse)?.statusCode == 200 && fields?["filesProof"] as? String == proof
                complete(verified ? fields : nil, !verified, !verified)
            } catch is FileProblem {
                complete(nil, true, true)
            } catch {
                complete(nil, studioIsGone(status: nil, error: error), false)
            }
        }
    }

    deinit { connection.invalidateAndCancel() }

    // The only permitted destinations are plain paths beneath this native namespace on our literal IPv4 loopback.
    // In particular, URLs from the response must never become absolute URLs, redirects or paths with "..".
    func destination(_ path: String) -> URL? {
        guard path.hasPrefix(Self.root), path.count > Self.root.count,
              path.dropFirst(Self.root.count).split(separator: "/", omittingEmptySubsequences: false).allSatisfy({
                  !$0.isEmpty && $0 != "." && $0 != ".." && $0.allSatisfy { c in
                      c.isASCII && (c.isLetter || c.isNumber || "_-.".contains(c))
                  }
              }) else { return nil }
        return config.pageURL.appendingPathComponent(String(path.dropFirst()))
    }

    // A different program on this port must not receive the user's file names or the token. Check the
    // launch-specific proof first, including when an old Studio was replaced while this window stayed open.
    @MainActor private func request(_ path: String, method: String, body: [String: Any]? = nil) async throws -> URLRequest {
        guard let url = destination(path), path != Self.root + "auth/proof", let token = token else { throw FileProblem.unavailable }
        try await verify()
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.setValue(token, forHTTPHeaderField: "X-Kakapo-Files")
        if let body = body {
            request.httpBody = try JSONSerialization.data(withJSONObject: body)
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return request
    }

    @MainActor func run(_ action: String, body: [String: Any]? = nil, allowed: () -> Bool = { true }) async throws -> FileSession {
        let owner = generation
        let req = try await request(Self.root + action, method: body == nil ? "GET" : "POST", body: body)
        guard owner == generation else { throw FileProblem.unavailable }
        // Verification can take several seconds. Recheck authorization on the main actor just before dispatch.
        guard allowed() else { throw FileProblem(fileText("Cancelled.", "已取消。"), status: 499) }
        let (data, response) = try await connection.data(for: req)
        guard owner == generation else { throw FileProblem.unavailable }
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else {
            let details = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
            throw FileProblem(details?["detail"] as? String ?? fileText("The edit failed (\(status)).", "处理失败（\(status)）。"), status: status)
        }
        return try JSONDecoder().decode(FileSession.self, from: data)
    }

    @MainActor func discard(_ id: String) async {
        let owner = generation
        guard let req = try? await request(Self.root + id, method: "DELETE"), owner == generation else { return }
        _ = try? await connection.data(for: req)
    }

    /// The server supplies a bounded excerpt. Keep it in memory, out of Downloads and disk caches.
    @MainActor func audio(_ path: String) async throws -> Data {
        let owner = generation
        let req = try await request(path, method: "GET")
        guard owner == generation else { throw FileProblem.unavailable }
        let (data, response) = try await connection.data(for: req)
        guard owner == generation else { throw FileProblem.unavailable }
        let status = (response as? HTTPURLResponse)?.statusCode
        guard status == 200, !Task.isCancelled else {
            throw FileProblem(fileText("Preview unavailable. Try again.", "无法试听，请重试。"), status: status)
        }
        return data
    }

    static func selection(_ pasteboard: NSPasteboard) -> [URL] {
        let files = pasteboard.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL] ?? []
        let modern = local(files)
        // AppKit bridges the filenames list to URL items. Setting public.file-url afterwards can
        // replace the first bridged item with a duplicate. Recover the complete, ordered selection
        // only when the two representations agree. Never combine independent lists.
        guard files.allSatisfy(isLocal), files.count <= 1 || modern.count < files.count,
              let names = pasteboard.propertyList(forType: .init("NSFilenamesPboardType")) as? [String],
              names.count > modern.count, names.allSatisfy({ $0.hasPrefix("/") }) else { return modern }
        let legacy = local(names.map { URL(fileURLWithPath: $0) })
        let paths = Set(legacy.map { $0.standardizedFileURL.path })
        guard legacy.count > modern.count, modern.allSatisfy({ paths.contains($0.standardizedFileURL.path) })
        else { return modern }
        return legacy
    }

    private static func isLocal(_ url: URL) -> Bool {
        url.isFileURL && ["", "localhost"].contains(url.host?.lowercased() ?? "") && !url.hasDirectoryPath
    }

    static func local(_ files: [URL]) -> [URL] {
        var seen = Set<String>()
        return files.filter { isLocal($0) && seen.insert($0.standardizedFileURL.path).inserted }
    }
}

extension AppDelegate {
    @objc(editWithKakapo:userData:error:)
    func editWithKakapo(_ pasteboard: NSPasteboard, userData: String?, error: AutoreleasingUnsafeMutablePointer<NSString?>) {
        guard phase != .stopping else {
            error.pointee = fileText("Studio is quitting. Wait for it to close.", "工作室正在退出，请等待关闭。") as NSString
            return
        }
        let files = FileService.selection(pasteboard)
        guard !files.isEmpty else {
            error.pointee = fileText("Select one or more audio or video files.", "请选择一个或多个音频或视频文件。") as NSString
            return
        }
        presentFiles(files)
    }

    func application(_ application: NSApplication, open urls: [URL]) { presentFiles(FileService.local(urls)) }

    @objc func chooseFiles() {
        let panel = NSOpenPanel()
        panel.title = L("Edit with Kakapo…")
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = true
        panel.allowedContentTypes = [.audio, .movie, .video]
        panel.begin { [weak self] result in
            if result == .OK { self?.presentFiles(FileService.local(panel.urls)) }
        }
    }

    @objc func setupFileService() {
        let alert = NSAlert()
        alert.messageText = L("Set Up Finder Service…")
        alert.informativeText = fileText(
            "Select audio or video files in Finder, then choose Services → Edit with Kakapo… from the shortcut menu.\n\nIf missing, refresh Services and enable it under Keyboard → Keyboard Shortcuts → Services → Files and Folders. You can also use Open With or ⇧⌘O here.",
            "在访达中选择音频或视频文件，右键选择“服务”→“使用 Kakapo 编辑…”。\n\n若未显示，请刷新服务并在“键盘”→“键盘快捷键”→“服务”→“文件和文件夹”中启用。也可以在访达中选择“打开方式”或在此按 ⇧⌘O。")
        if !providesFinderService {
            let note = fileText("Finder opens the installed Kakapo app. Use ⇧⌘O to edit files in this copy.",
                                "访达会打开已安装的 Kakapo。按 ⇧⌘O 可在当前副本中编辑文件。")
            alert.informativeText = note + "\n\n" + alert.informativeText
        }
        alert.addButton(withTitle: fileText("Refresh Services", "刷新服务"))
        alert.addButton(withTitle: fileText("Keyboard Settings…", "键盘设置…"))
        alert.addButton(withTitle: fileText("Done", "完成"))
        switch alert.runModal() {
        case .alertFirstButtonReturn: NSUpdateDynamicServices()
        case .alertSecondButtonReturn:
            NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.keyboard?Shortcuts")!)
        default: break
        }
    }

    func presentFiles(_ urls: [URL]) {
        guard !urls.isEmpty, phase != .stopping else { return }
        // Every Finder invocation has its own editor so a second selection never discards an unsaved preview.
        let editor = FileEditor(urls, owner: self)
        fileEditors.append(editor)
        editor.show()
    }

    func openEditedProject(_ id: String) {
        pendingProject = id
        bringStudioForward()
        deliverOpenedProject()
    }

    func deliverOpenedProject() {
        guard phase == .running, studio.running, pageReady, !webView.isLoading, let id = pendingProject,
              webView.url?.host == "127.0.0.1", webView.url?.port == config.port else { return }
        pendingProject = nil
        webView.callAsyncJavaScript("window.dispatchEvent(new CustomEvent('studio:openProject', {detail: {project}}))",
            arguments: ["project": id], in: nil, in: .page) { [weak self] response in
            if case .failure = response {
                self?.flash(fileText("Project saved. Open it from Projects.", "项目已保存，请从项目列表打开。"), file: nil)
            }
        }
    }
}

func fileServiceChecks(_ check: (Bool, String) -> Void) {
    for ext in ["wav", "mp3", "m4a", "mp4", "mov"] {
        let type = UTType(filenameExtension: ext)
        check([UTType.audio, .movie, .video].contains { type?.conforms(to: $0) == true }, "file service handles ." + ext)
    }
    let c = StudioConfig(home: "/tmp", port: 18999)
    let client = FileService(config: c)
    check(client.token?.count == 64 && client.token != FileService(config: c).token, "independent, random file capabilities")
    let good = FileService.root + "session/clip/preview.wav"
    check(client.destination(good)?.absoluteString == "http://127.0.0.1:18999" + good, "local preview path")
    for bad in ["/api/info", "//example.org" + good, "http://localhost" + good, good + "/..", good + "/%2e%2e", good + "?key=a", good + "#a"] {
        check(client.destination(bad) == nil, "reject untrusted preview path")
    }
    let one = URL(fileURLWithPath: "/tmp/音频 one.wav"), two = URL(fileURLWithPath: "/tmp/two.m4a")
    check(FileService.local([one, one, two, URL(string: "file://elsewhere/clip.wav")!, c.infoURL]) == [one, two], "only local, distinct files")
    let board = NSPasteboard.withUniqueName()
    defer { board.releaseGlobally() }
    board.writeObjects([one as NSURL, two as NSURL])
    check(FileService.selection(board) == [one, two], "modern Finder multi-file selection")
    board.clearContents()
    board.setPropertyList([one.path, two.path], forType: .init("NSFilenamesPboardType"))
    check(FileService.selection(board) == [one, two], "legacy Finder multi-file selection")
}
