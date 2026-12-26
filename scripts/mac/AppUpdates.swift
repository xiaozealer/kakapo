// Only the packaged app links Sparkle. Browser clients cannot supply URLs or initiate installation.
import Cocoa
import Sparkle
import WebKit

struct PublishedBuild: Decodable {
    let tag_name: String
    let draft: Bool
    let prerelease: Bool
    struct Asset: Decodable { let name: String; let state: String }
    let assets: [Asset]

    static func build(_ tag: String) -> String? {
        let pattern = #"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-preview(?:\.[1-9][0-9]*)?)?\z"#
        guard tag.utf8.count <= 64, tag.range(of: pattern, options: .regularExpression) != nil else { return nil }
        let parts = tag.dropFirst().split(separator: "-")
        if parts.count == 1 { return String(parts[0]) }
        return String(parts[0]) + "b" + String(parts[1].split(separator: ".").dropFirst().first ?? "0")
    }

    static func newest(_ releases: [Self], after current: String, preview: Bool) -> Self? {
        var best = current
        var found: Self?
        for item in releases where !item.draft && (!item.prerelease || preview) {
            guard item.prerelease == item.tag_name.contains("-"),
                  let build = build(item.tag_name),
                  SUStandardVersionComparator.default.compareVersion(build, toVersion: best) == .orderedDescending,
                  item.assets.contains(where: { $0.name == "kakapo-appcast.xml" && $0.state == "uploaded" }) else { continue }
            best = build
            found = item
        }
        return found
    }

    var root: String { "https://github.com/xiaozealer/kakapo/releases/download/\(tag_name)/" }
}

@MainActor
final class AppUpdates: NSObject, SPUUpdaterDelegate {
    private weak var app: AppDelegate?
    private let defaults = UserDefaults.standard
    private var automatic: Bool { defaults.object(forKey: "checkUpdatesDaily") as? Bool ?? true }
    private var preview: Bool { defaults.bool(forKey: "previewUpdates") }
    private var timer: Timer?
    private var checking = false
    private var target: PublishedBuild?
    private var pending: (() -> Void)?
    private var checkingRestart = false
    private var backedUp = false
    private let tag: String
    private lazy var controller = SPUStandardUpdaterController(startingUpdater: true, updaterDelegate: self, userDriverDelegate: nil)

    init?(_ app: AppDelegate) {
        guard app.config.runtimeRoot != nil, let tag = Bundle.main.infoDictionary?["KakapoReleaseTag"] as? String,
              PublishedBuild.build(tag) == Bundle.main.infoDictionary?["CFBundleVersion"] as? String else { return nil }
        self.app = app
        self.tag = tag
        super.init()
    }

    func start() {
        _ = controller
        timer = Timer.scheduledTimer(withTimeInterval: 3600, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.check(manual: false) }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 30) { [weak self] in self?.check(manual: false) }
    }

    func request(_ body: Any, reply: @escaping @MainActor (Any?, String?) -> Void) {
        guard let request = body as? [String: Any] else { return reply(nil, "Invalid update request") }
        switch request["action"] as? String {
        case "status": break
        case "preferences":
            guard let daily = request["automatic"] as? Bool, let previews = request["preview"] as? Bool else {
                return reply(nil, "Invalid update preferences")
            }
            defaults.set(daily, forKey: "checkUpdatesDaily")
            if !previews && preview && target?.prerelease == true && controller.updater.sessionInProgress {
                // Sparkle can already have a user-approved install staged for the next quit.
                alert(fileText("Finish or dismiss the current preview update before turning off previews.",
                               "请先完成或关闭当前预览版更新，然后再关闭预览版选项。"))
            } else {
                defaults.set(previews, forKey: "previewUpdates")
            }
        case "check": check(manual: true)
        default: return reply(nil, "Unknown update request")
        }
        reply(["version": String(tag.dropFirst()), "automatic": automatic, "preview": preview], nil)
    }

    private func alert(_ message: String) {
        let dialog = NSAlert()
        dialog.messageText = fileText("Kakapo Updates", "Kakapo 更新")
        dialog.informativeText = message
        dialog.runModal()
    }

    func check(manual: Bool) {
        if pending != nil {
            if manual { resumeWhenReady() }
            return
        }
        guard !checking, controller.updater.canCheckForUpdates else { return }
        if !manual {
            let elapsed = Date().timeIntervalSince1970 - defaults.double(forKey: "lastUpdateCheck")
            guard automatic, elapsed >= 86400 || elapsed < 0 else { return }
        }
        checking = true
        Task {
            defer { checking = false }
            if !manual {
                guard await ready(save: false), automatic else { return }
            }
            do {
                // The listing is only a locator. Sparkle verifies the signed feed, bundle ID and DMG.
                let url = URL(string: "https://api.github.com/repos/xiaozealer/kakapo/releases?per_page=50")!
                var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15)
                request.setValue("Kakapo-Update", forHTTPHeaderField: "User-Agent")
                let session = URLSession(configuration: .ephemeral)
                defer { session.finishTasksAndInvalidate() }
                let (data, response) = try await session.data(for: request)
                guard (response as? HTTPURLResponse)?.statusCode == 200, data.count <= 16 * 1024 * 1024 else {
                    throw URLError(.badServerResponse)
                }
                let releases = try JSONDecoder().decode([PublishedBuild].self, from: data)
                guard manual || automatic else { return }
                defaults.set(Date().timeIntervalSince1970, forKey: "lastUpdateCheck")
                target = PublishedBuild.newest(releases, after: PublishedBuild.build(tag)!, preview: preview)
                guard target != nil else {
                    if manual { alert(fileText("No newer signed update is available.", "目前没有更新的已签名版本。")) }
                    return
                }
                if manual { controller.updater.checkForUpdates() }
                else { controller.updater.checkForUpdatesInBackground() }
            } catch {
                if manual { alert(fileText("Couldn’t check for updates. Try again later.", "无法检查更新，请稍后再试。")) }
            }
        }
    }

    func feedURLString(for updater: SPUUpdater) -> String? {
        target.map { $0.root + "kakapo-appcast.xml" }
    }

    func allowedChannels(for updater: SPUUpdater) -> Set<String> { preview ? ["preview"] : [] }

    func updater(_ updater: SPUUpdater, shouldProceedWithUpdate item: SUAppcastItem, updateCheck: SPUUpdateCheck) throws {
        if updateCheck == .updatesInBackground && !automatic { throw URLError(.cancelled) }
        guard let target, item.versionString == PublishedBuild.build(target.tag_name),
              item.channel == (target.prerelease ? "preview" : nil), !target.prerelease || preview,
              item.fileURL?.absoluteString == target.root + "Kakapo-\(target.tag_name)-macOS-arm64.dmg" else {
            throw URLError(.badServerResponse)
        }
    }

    private func ready(save: Bool) async -> Bool {
        guard let app, app.setupProcess == nil, app.downloads.isEmpty, app.fileEditors.isEmpty else { return false }
        if !app.ownsStudio { return app.phase == .failed || app.phase == .lost || app.phase == .checking }
        guard app.phase == .running, app.pageReady, app.webView.url == app.config.pageURL else { return false }
        let safe: Bool = await withCheckedContinuation { continuation in
            var completed = false
            let finish: (Bool) -> Void = { value in
                if !completed { completed = true; continuation.resume(returning: value) }
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 12) { finish(false) }
            app.webView.callAsyncJavaScript("return await window.kakapoCanRestartForUpdate(save)",
                                            arguments: ["save": save], in: nil, in: .page) { result in
                if case .success(let value) = result { finish(value as? Bool == true) } else { finish(false) }
            }
        }
        return safe && app.webView.url == app.config.pageURL && app.phase == .running &&
            app.fileEditors.isEmpty && app.setupProcess == nil && app.downloads.isEmpty
    }

    // Sparkle can finish a prepared update on a later quit. Keep a recoverable copy
    // from before extraction, even if the user defers the immediate restart.
    func updater(_ updater: SPUUpdater, willExtractUpdate item: SUAppcastItem) {
        try? backUp()
    }

    private func backUp() throws {
        if !backedUp {
            let root = try FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask,
                                                   appropriateFor: nil, create: true)
            try Self.keepPrevious(Bundle.main.bundleURL, in: root.appendingPathComponent("Kakapo/Backups"))
            backedUp = true
        }
        if let runtime = app?.config.installedRuntime, let target {
            defaults.set(["tag": target.tag_name, "mode": (runtime as NSString).lastPathComponent],
                         forKey: "resumeRuntimeAfterUpdate")
        }
    }

    nonisolated static func keepPrevious(_ app: URL, in folder: URL) throws {
        let fm = FileManager.default
        try fm.createDirectory(at: folder, withIntermediateDirectories: true)
        let destination = folder.appendingPathComponent("Kakapo.app.bak")
        let temporary = folder.appendingPathComponent(UUID().uuidString)
        defer { try? fm.removeItem(at: temporary) }
        try fm.copyItem(at: app, to: temporary)
        if fm.fileExists(atPath: destination.path) {
            _ = try fm.replaceItemAt(destination, withItemAt: temporary, options: .usingNewMetadataOnly)
        } else {
            try fm.moveItem(at: temporary, to: destination)
        }
    }

    func updater(_ updater: SPUUpdater, shouldPostponeRelaunchForUpdate item: SUAppcastItem,
                 untilInvokingBlock installHandler: @escaping () -> Void) -> Bool {
        pending = installHandler
        resumeWhenReady()
        return true
    }

    private func resumeWhenReady() {
        guard !checkingRestart else { return }
        checkingRestart = true
        Task {
            defer { checkingRestart = false }
            guard let install = pending else { return }
            guard await ready(save: true) else {
                alert(fileText("Finish active jobs, save edits, clear unsent messages and close dialogs and file editors. Choose Check for Updates again when ready.",
                               "请完成任务、保存更改、清空未发送的消息并关闭对话框和文件编辑器，然后再次选择“检查更新”。"))
                return
            }
            do {
                try backUp()
            } catch {
                alert(fileText("Couldn’t back up Kakapo. Free some disk space and try again.", "无法备份 Kakapo。请释放磁盘空间后重试。"))
                return
            }
            pending = nil
            install()
        }
    }
}

func checkUpdateSupport(_ check: (Bool, String) -> Void) {
    for selector in [#selector(SPUUpdaterDelegate.feedURLString(for:)),
                     #selector(SPUUpdaterDelegate.updater(_:willExtractUpdate:)),
                     #selector(SPUUpdaterDelegate.allowedChannels(for:)),
                     #selector(SPUUpdaterDelegate.updater(_:shouldProceedWithUpdate:updateCheck:)),
                     #selector(SPUUpdaterDelegate.updater(_:shouldPostponeRelaunchForUpdate:untilInvokingBlock:))] {
        check(AppUpdates.instancesRespond(to: selector), "Sparkle hook " + NSStringFromSelector(selector))
    }
    do {
        let fm = FileManager.default
        let dir = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? fm.removeItem(at: dir) }
        let app = dir.appendingPathComponent("Test.app")
        try fm.createDirectory(at: app, withIntermediateDirectories: true)
        let folder = dir.appendingPathComponent("Backups")
        for contents in ["one", "two"] {
            try contents.write(to: app.appendingPathComponent("version"), atomically: true, encoding: .utf8)
            try AppUpdates.keepPrevious(app, in: folder)
            let version = try String(contentsOf: folder.appendingPathComponent("Kakapo.app.bak/version"), encoding: .utf8)
            check(version == contents, "previous app backup")
        }
    } catch { check(false, "app backup: " + error.localizedDescription) }
    let feed = PublishedBuild.Asset(name: "kakapo-appcast.xml", state: "uploaded")
    func release(_ tag: String, draft: Bool = false) -> PublishedBuild {
        PublishedBuild(tag_name: tag, draft: draft, prerelease: tag.contains("-"), assets: [feed])
    }
    let builds = [release("v1.0.2-preview.10"), release("v1.0.2-preview.2"), release("v1.0.1"),
                  release("v1.0.4", draft: true), release("v2.0.0/invalid")]
    check(PublishedBuild.newest(builds, after: "1.0.1b1", preview: false)?.tag_name == "v1.0.1", "stable after preview")
    check(PublishedBuild.newest(builds, after: "1.0.2b3", preview: true)?.tag_name == "v1.0.2-preview.10", "preview order")
    check(PublishedBuild.newest(builds, after: "1.0.1", preview: false) == nil, "no downgrade")
}
