// Kakapo.app: the studio in its own window. Built by scripts/make_app.sh with the Xcode command-line tools
// (swiftc; no Xcode project). Each launch owns a foreground studio process via scripts/launch.sh native.
// A launch-specific proof identifies its page. Quit stops only this app's child. The studio also watches its parent
// process so it can stop itself after a crash or a force quit.
// The page's own top bars (sidebar, toolbar, inspector) are the window's title bar: the window has no separate one, its
// buttons sit over the sidebar. The app tells the page so (class "macapp" on <html>, --app-bar and --app-lights in CSS)
// and the page asks for a window drag or zoom through window.webkit.messageHandlers.app (index.html, "in Kakapo.app").
//   Kakapo --self-test          checks the parts that need no window, prints what failed, exits 1 if any did
//   Kakapo --render-icon <png>  draws the app icon (1024 px), used by make_app.sh
// Settings: the install folder is KakapoHome in Info.plist (KAKAPO_HOME overrides it), the port is
// KAKAPO_PORT (default 8770), as for launch.sh.
import Cocoa
import WebKit

// MARK: - the parts without a window

struct StudioConfig: Equatable {
    var home: String
    var port: Int
    var dataHome: String? = nil  // Only the DMG separates immutable application resources from user data.

    var runtimeKey: String? = nil

    var runtimeRoot: String? {
        guard let root = dataHome, let key = runtimeKey else { return nil }
        return root + "/work/runtimes/kakapo/" + key
    }

    var installedRuntime: String? {
        guard let root = runtimeRoot else { return nil }
        for kind in ["ai", "editor"] {
            let path = root + "/" + kind
            if FileManager.default.fileExists(atPath: path + "/.ready") &&
                FileManager.default.isExecutableFile(atPath: path + "/bin/python") { return path }
        }
        return nil
    }

    static func resolve(env: [String: String], info: [String: Any]) -> StudioConfig {
        let home = env["KAKAPO_HOME"].flatMap { $0.isEmpty ? nil : $0 }
            ?? (info["KakapoHome"] as? String) ?? NSHomeDirectory() + "/Kakapo"
        var port = 8770
        if let p = info["KakapoPort"] as? Int, (1...65535).contains(p) { port = p }
        if let p = env["KAKAPO_PORT"].flatMap({ Int($0.trimmingCharacters(in: .whitespaces)) }), (1...65535).contains(p) { port = p }
        if let key = info["KakapoRuntime"] as? String, let resources = Bundle.main.resourceURL {
            let root = env["KAKAPO_WORKSPACE"].flatMap { $0.isEmpty ? nil : $0 }
                ?? NSHomeDirectory() + "/.local/share/kakapo"
            return StudioConfig(home: resources.appendingPathComponent("Studio").path, port: port,
                                dataHome: (root as NSString).expandingTildeInPath, runtimeKey: key)
        }
        return StudioConfig(home: (home as NSString).expandingTildeInPath, port: port)
    }

    var launchScript: String { home + "/scripts/launch.sh" }
    var logFile: String { (dataHome ?? home) + "/work/studio.log" }
    // 127.0.0.1, like launch.sh: another program on localhost's IPv6 address is not taken for the studio
    var pageURL: URL { URL(string: "http://127.0.0.1:\(port)/")! }
    var infoURL: URL { URL(string: "http://127.0.0.1:\(port)/api/info")! }
    var browserURL: URL { URL(string: "http://localhost:\(port)/")! }
}

enum Route: Equatable { case studio, external, ignore }

/// Where a link goes: the studio's own pages stay in the window, the web opens in the default browser.
func route(_ url: URL?, port: Int) -> Route {
    guard let url = url, let scheme = url.scheme?.lowercased() else { return .ignore }
    if ["blob", "data", "about"].contains(scheme) { return .studio }
    if scheme == "http" || scheme == "https" {
        let host = (url.host ?? "").lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
        if ["127.0.0.1", "localhost", "::1"].contains(host) && url.port == port { return .studio }
        return .external
    }
    if ["mailto", "tel", "x-apple.systempreferences"].contains(scheme) { return .external }
    return .ignore
}

/// A file name for a download in `dir` that does not overwrite anything: "name.ext", then "name (1).ext", ...
func uniqueDownload(in dir: URL, suggested: String, exists: (String) -> Bool = { FileManager.default.fileExists(atPath: $0) }) -> URL {
    var name = suggested.replacingOccurrences(of: "/", with: "-").replacingOccurrences(of: ":", with: "-")
        .trimmingCharacters(in: .whitespacesAndNewlines)
    while name.hasPrefix(".") { name.removeFirst() }
    if name.isEmpty { name = "download" }
    let ext = (name as NSString).pathExtension, base = (name as NSString).deletingPathExtension
    var url = dir.appendingPathComponent(name)
    var n = 1
    while exists(url.path) {
        url = dir.appendingPathComponent(ext.isEmpty ? "\(base) (\(n))" : "\(base) (\(n)).\(ext)")
        n += 1
    }
    return url
}

/// The last `lines` lines of a log.
func tail(_ text: String, lines: Int) -> String {
    let all = text.split(separator: "\n", omittingEmptySubsequences: false)
    let trimmed = all.last == "" ? all.dropLast() : all[...]
    return trimmed.suffix(lines).joined(separator: "\n")
}

/// Whether the studio that answers now is another process than the one whose page is shown: it tells when it started
/// (/api/info "started"). An older studio does not tell; then nothing is known and the page stays.
func studioRestarted(shown: Double?, now: Double?) -> Bool {
    guard let shown = shown, let now = now else { return false }
    return shown != now
}

/// Whether a probe of /api/info means the studio is gone. A slow answer is a busy studio, not a stopped one.
func studioIsGone(status: Int?, error: Error?) -> Bool {
    if let e = error as? URLError { return e.code != .timedOut }
    if error != nil { return true }
    return status != 200
}

func selfTest() -> Int32 {
    var failed = 0
    func check(_ ok: Bool, _ what: String) { if !ok { failed += 1; print("FAILED: " + what) } }
    #if KAKAPO_UPDATES
    checkUpdateSupport(check)
    #endif
    let p = 8790
    check(route(URL(string: "http://127.0.0.1:8790/api/info"), port: p) == .studio, "the studio's own address")
    check(route(URL(string: "http://localhost:8790/"), port: p) == .studio, "localhost")
    check(route(URL(string: "http://[::1]:8790/"), port: p) == .studio, "IPv6 loopback")
    check(route(URL(string: "http://127.0.0.1:8770/"), port: p) == .external, "another port is another program")
    check(route(URL(string: "https://huggingface.co"), port: p) == .external, "the web opens in the browser")
    check(route(URL(string: "blob:http://127.0.0.1:8790/1234"), port: p) == .studio, "blob: (a recording)")
    check(route(URL(string: "about:blank"), port: p) == .studio, "about:blank")
    check(route(URL(string: "mailto:someone@example.com"), port: p) == .external, "mailto")
    check(route(URL(string: "file:///etc/passwd"), port: p) == .ignore, "file: is ignored")
    check(route(nil, port: p) == .ignore, "no URL")

    let dir = URL(fileURLWithPath: "/tmp/d")
    let taken: Set<String> = ["/tmp/d/a.zip", "/tmp/d/a (1).zip", "/tmp/d/rec"]
    let has = { (path: String) in taken.contains(path) }
    check(uniqueDownload(in: dir, suggested: "b.mp3", exists: has).path == "/tmp/d/b.mp3", "a free name is kept")
    check(uniqueDownload(in: dir, suggested: "a.zip", exists: has).path == "/tmp/d/a (2).zip", "a taken name gets a number")
    check(uniqueDownload(in: dir, suggested: "rec", exists: has).path == "/tmp/d/rec (1)", "a name without an extension")
    check(uniqueDownload(in: dir, suggested: "../x/y.wav", exists: has).path == "/tmp/d/-x-y.wav", "no folders in a name")
    check(uniqueDownload(in: dir, suggested: "  ", exists: has).path == "/tmp/d/download", "an empty name")

    let portable = StudioConfig.resolve(env: ["KAKAPO_WORKSPACE": "/tmp/Kakapo Test"], info: ["KakapoRuntime": "preview"])
    check(portable.runtimeRoot == "/tmp/Kakapo Test/work/runtimes/kakapo/preview", "runtime storage is separate from the app")
    check(portable.home.hasSuffix("/Studio") && portable.logFile == "/tmp/Kakapo Test/work/studio.log", "portable launcher uses its writable workspace")
    let info: [String: Any] = ["KakapoHome": "/Users/x/Kakapo"]
    check(StudioConfig.resolve(env: [:], info: info) == StudioConfig(home: "/Users/x/Kakapo", port: 8770), "Info.plist and the default port")
    check(StudioConfig.resolve(env: ["KAKAPO_PORT": "8790"], info: info).port == 8790, "KAKAPO_PORT")
    let isolated: [String: Any] = ["KakapoPort": 38928]
    check(StudioConfig.resolve(env: [:], info: isolated).port == 38928, "alternate app port")
    check(StudioConfig.resolve(env: ["KAKAPO_PORT": "8790"], info: isolated).port == 8790, "port override")
    check(StudioConfig.resolve(env: [:], info: ["KakapoPort": -1]).port == 8770, "bad app port")
    check(StudioConfig.resolve(env: ["KAKAPO_PORT": "nope"], info: info).port == 8770, "a bad port is ignored")
    check(StudioConfig.resolve(env: ["KAKAPO_HOME": "/srv/vs"], info: info).home == "/srv/vs", "KAKAPO_HOME")
    check(StudioConfig.resolve(env: ["KAKAPO_HOME": ""], info: info).home == "/Users/x/Kakapo", "an empty KAKAPO_HOME")
    check(StudioConfig.resolve(env: [:], info: info).infoURL.absoluteString == "http://127.0.0.1:8770/api/info", "asks 127.0.0.1")

    check(studioRestarted(shown: 1764490000.5, now: 1764490321.25), "another start time: restarted")
    check(!studioRestarted(shown: 1764490000.5, now: 1764490000.5), "the same studio")
    check(!studioRestarted(shown: nil, now: 1764490000.5) && !studioRestarted(shown: 1764490000.5, now: nil), "an older studio does not tell")
    check(tail("a\nb\nc\n", lines: 2) == "b\nc", "the end of a log")
    check(tail("a", lines: 5) == "a", "a short log")
    check(studioIsGone(status: nil, error: URLError(.cannotConnectToHost)), "refused: gone")
    check(!studioIsGone(status: nil, error: URLError(.timedOut)), "slow: busy, not gone")
    check(studioIsGone(status: 404, error: nil), "another program on the port")
    check(!studioIsGone(status: 200, error: nil), "it answers")
    check(AppLanguage.resolve(["en-US", "zh-Hans-US"]) == "en", "English first")
    check(AppLanguage.resolve(["zh-Hans-CN", "en-US"]) == "zh", "Chinese first")
    check(AppLanguage.resolve(["zh-Hant-TW"]) == "zh", "any Chinese")
    check(AppLanguage.resolve(["fr-FR", "zh-Hans"]) == "zh", "the first language the studio has")
    check(AppLanguage.resolve(["de-DE"]) == "en" && AppLanguage.resolve([]) == "en", "anything else is English")
    AppLanguage.code = "zh"
    check(L("Saved “%@” in Downloads", "a.mp3") == "已将“a.mp3”存入“下载”", "a phrase with a name in it")
    check(L("Kakapo") == "Kakapo", "the app's name stays")
    AppLanguage.code = "en"
    check(L("Could not save the file: %@", "disk full") == "Could not save the file: disk full", "English is the phrase itself")
    // every command in the menu bar has its Chinese
    NSApplication.shared.setActivationPolicy(.prohibited)
    func titles(_ m: NSMenu) -> [String] { m.items.flatMap { [$0.title] + ($0.submenu.map(titles) ?? []) }.filter { !$0.isEmpty } }
    let commands = AppDelegate().makeMenu()
    let shortcut = commands.item(withTitle: "View")?.submenu?.item(withTitle: "Show or Hide AI Kakapo")
    check(shortcut?.keyEquivalent == "j" && shortcut?.keyEquivalentModifierMask == .command, "the assistant is on Command-J")
    let palette = commands.item(withTitle: "View")?.submenu?.item(withTitle: "Studio Actions…")
    check(palette?.keyEquivalent == "k" && palette?.keyEquivalentModifierMask == .command, "Studio Actions is on Command-K")
    let missing = titles(commands).filter { ZH[$0] == nil && $0 != "Kakapo" }
    check(missing.isEmpty, "menu titles without Chinese: \(missing)")
    let menu = NSMenu()
    for (title, id) in [("Reload", "WKMenuItemIdentifierReload"), ("-", ""), ("Look Up", "WKMenuItemIdentifierLookUp"), ("-", ""), ("-", ""),
                        ("Copy", "WKMenuItemIdentifierCopy"), ("Download Linked File", "WKMenuItemIdentifierDownloadLinkedFile"), ("-", ""),
                        ("Inspect Element", "WKMenuItemIdentifierInspectElement")] {
        let i = title == "-" ? NSMenuItem.separator() : NSMenuItem(title: title, action: nil, keyEquivalent: "")
        if !id.isEmpty { i.identifier = NSUserInterfaceItemIdentifier(id) }
        menu.addItem(i)
    }
    StudioWebView.trim(menu, developer: false)
    check(menu.items.map { $0.isSeparatorItem ? "-" : $0.title } == ["Look Up", "-", "Copy"], "the right-click menu keeps Look Up and Copy only")
    fileServiceChecks(check)
    print(failed == 0 ? "ok" : "\(failed) failed")
    return failed == 0 ? 0 : 1
}

// MARK: - language: the system's by default (also the one set for this app in System Settings), or the one chosen in Settings

enum AppLanguage {
    /// The page's languages: "en" and "zh".
    static var code = "en"

    /// The first of the user's languages the studio has: any Chinese is "zh", any English "en"; nothing known is "en".
    static func resolve(_ preferred: [String]) -> String {
        for p in preferred.map({ $0.lowercased() }) {
            if p.hasPrefix("zh") { return "zh" }
            if p.hasPrefix("en") { return "en" }
        }
        return "en"
    }

    /// What Settings shows: "system", or the language chosen for this app. Kept where macOS keeps an app's language
    /// (AppleLanguages in the app's own defaults), so System Settings > Language & Region shows the same choice and the
    /// system's own panels (the file chooser) follow it when the app is opened again.
    static var choice: String {
        get {
            let own = Bundle.main.bundleIdentifier.flatMap { UserDefaults.standard.persistentDomain(forName: $0) }?["AppleLanguages"] as? [String]
            return own.map { resolve($0) } ?? "system"
        }
        set {
            switch newValue {
            case "zh": UserDefaults.standard.set(["zh-Hans"], forKey: "AppleLanguages")
            case "en": UserDefaults.standard.set(["en"], forKey: "AppleLanguages")
            default: UserDefaults.standard.removeObject(forKey: "AppleLanguages")
            }
            code = current()
        }
    }

    static func system() -> String {
        resolve(UserDefaults.standard.persistentDomain(forName: UserDefaults.globalDomain)?["AppleLanguages"] as? [String] ?? Locale.preferredLanguages)
    }

    static func current() -> String { choice == "system" ? system() : choice }
}

/// The app's own words in Chinese (the page has its own, in index.html; the same terms are used here).
let ZH: [String: String] = [
    "Check for Updates…": "检查更新…", "Download AI Tools…": "下载 AI 工具…",
    "About Kakapo": "关于 Kakapo", "Settings…": "设置…", "Models…": "模型…", "Hide Kakapo": "隐藏 Kakapo",
    "Hide Others": "隐藏其他", "Show All": "全部显示", "Quit Kakapo": "退出 Kakapo",
    "File": "文件", "Open Book…": "打开书籍…", "Export MP3": "导出 MP3", "Open in Browser": "在浏览器中打开", "Show Log": "显示日志",
    "Close Window": "关闭窗口",
    "Edit with Kakapo…": "使用 Kakapo 编辑…", "Set Up Finder Service…": "设置访达服务…",
    "Edit": "编辑", "Undo": "撤销", "Redo": "重做", "Cut": "剪切", "Copy": "拷贝", "Paste": "粘贴", "Paste and Match Style": "粘贴并匹配样式",
    "Delete": "删除", "Select All": "全选",
    "View": "显示", "Studio Actions…": "工作室操作…", "Show or Hide Sidebar": "显示或隐藏边栏", "Show or Hide Inspector": "显示或隐藏检查器", "Show or Hide AI Kakapo": "显示或隐藏 AI Kakapo", "Reload": "重新载入",
    "Actual Size": "实际大小", "Zoom In": "放大", "Zoom Out": "缩小", "Enter Full Screen": "进入全屏幕",
    "Chapter": "章节", "Split into Lines": "拆分成句", "Speakers…": "说话人…", "Direct": "导演", "Generate All": "全部生成", "Stop": "停止",
    "Play All": "全部播放",
    "Cast": "演员表", "Record a Voice…": "录制声音…", "Add a Voice from Files…": "从文件添加声音…", "Voice Bank Actions…": "声音库操作…",
    "Window": "窗口", "Minimize": "最小化", "Zoom": "缩放", "Bring All to Front": "前置全部窗口",
    "Help": "帮助", "Keyboard Shortcuts": "键盘快捷键", "Kakapo Help": "Kakapo 帮助",
    "Starting Kakapo": "正在启动 Kakapo", "A few seconds; up to a minute the first time.": "需要几秒钟；第一次最多一分钟。",
    "Kakapo did not start": "Kakapo 未能启动", "See the startup details below. Open Log shows the server log.": "下方显示启动详情。“打开日志”可查看服务器日志。",
    "Try Again": "重试", "Open Log": "打开日志", "Quit": "退出",
    "Kakapo stopped": "Kakapo 已停止",
    "This app lost its connection to %@. Start Kakapo again if it does not reconnect.": "应用已与 %@ 断开连接。如果未自动恢复，请重新启动工作室。",
    "Start Kakapo": "启动 Kakapo", "Stopping Kakapo": "正在停止 Kakapo",
    "Its jobs and models are stopped too.": "它的任务和模型也会一并停止。",
    "Show in Finder": "在访达中显示", "Saved “%@” in Downloads": "已将“%@”存入“下载”", "Could not save the file: %@": "无法保存文件：%@",
    "OK": "好", "Cancel": "取消",
    "Settings": "设置", "Language:": "语言：", "System Default": "跟随系统",
    "Kakapo uses the Mac's language unless you choose one here. File dialogs follow when Kakapo is opened again.":
        "Kakapo 使用这台 Mac 的语言，除非你在这里另选一种。文件对话框在下次打开 Kakapo 时跟随。",
]

/// A phrase of the app in the current language; %@ is replaced by `args` in order.
func L(_ s: String, _ args: String...) -> String {
    var out = AppLanguage.code == "zh" ? (ZH[s] ?? s) : s
    for a in args { if let r = out.range(of: "%@") { out.replaceSubrange(r, with: a) } }
    return out
}

// MARK: - the icon

func drawIcon(size: CGFloat) -> NSImage {
    NSImage(size: NSSize(width: size, height: size), flipped: false) { _ in
        let s = size / 1024
        func rgb(_ r: CGFloat, _ g: CGFloat, _ b: CGFloat, _ a: CGFloat = 1) -> NSColor { NSColor(srgbRed: r / 255, green: g / 255, blue: b / 255, alpha: a) }
        // the macOS icon grid: an 824 pt rounded square in a 1024 canvas, with a soft shadow
        let box = NSRect(x: 100 * s, y: 100 * s, width: 824 * s, height: 824 * s)
        let shape = NSBezierPath(roundedRect: box, xRadius: 186 * s, yRadius: 186 * s)
        NSGraphicsContext.saveGraphicsState()
        let shadow = NSShadow()
        shadow.shadowColor = NSColor.black.withAlphaComponent(0.25)
        shadow.shadowOffset = NSSize(width: 0, height: -12 * s)
        shadow.shadowBlurRadius = 26 * s
        shadow.set()
        rgb(8, 117, 138).setFill()
        shape.fill()
        NSGraphicsContext.restoreGraphicsState()

        NSGraphicsContext.saveGraphicsState()
        shape.addClip()
        // The flat icon the web page uses: the same tile and bird as scripts/mac/Kakapo.icon.
        if let url = Bundle.main.url(forResource: "kakapo", withExtension: "svg"),
           let bird = NSImage(contentsOf: url) {
            bird.draw(in: box)
        }
        NSGraphicsContext.restoreGraphicsState()
        let rim = NSBezierPath(roundedRect: box.insetBy(dx: 3 * s, dy: 3 * s), xRadius: 183 * s, yRadius: 183 * s)
        rim.lineWidth = 6 * s
        NSGraphicsContext.saveGraphicsState()
        shape.addClip()
        NSGradient(colors: [NSColor.white.withAlphaComponent(0.9), NSColor.white.withAlphaComponent(0.2), rgb(143, 150, 171, 0.35)],
                   atLocations: [0, 0.5, 1], colorSpace: .sRGB)?.draw(in: rim.strokedOutline(), angle: -90)
        NSGraphicsContext.restoreGraphicsState()
        return true
    }
}

extension NSBezierPath {
    /// The outline of this path's stroke, so the stroke can be filled with a gradient.
    func strokedOutline() -> NSBezierPath {
        let cg = CGMutablePath()
        var pts = [NSPoint](repeating: .zero, count: 3)
        for i in 0..<elementCount {
            switch element(at: i, associatedPoints: &pts) {
            case .moveTo: cg.move(to: pts[0])
            case .lineTo: cg.addLine(to: pts[0])
            case .curveTo, .cubicCurveTo: cg.addCurve(to: pts[2], control1: pts[0], control2: pts[1])
            case .quadraticCurveTo: cg.addQuadCurve(to: pts[1], control: pts[0])
            case .closePath: cg.closeSubpath()
            @unknown default: break
            }
        }
        let outline = cg.copy(strokingWithWidth: lineWidth, lineCap: .round, lineJoin: .round, miterLimit: 10)
        let out = NSBezierPath()
        outline.applyWithBlock { e in
            let p = e.pointee.points
            switch e.pointee.type {
            case .moveToPoint: out.move(to: p[0])
            case .addLineToPoint: out.line(to: p[0])
            case .addQuadCurveToPoint: out.curve(to: p[1], controlPoint1: p[0], controlPoint2: p[0])
            case .addCurveToPoint: out.curve(to: p[2], controlPoint1: p[0], controlPoint2: p[1])
            case .closeSubpath: out.close()
            @unknown default: break
            }
        }
        return out
    }
}

func renderIcon(to path: String) -> Int32 {
    let px = 1024
    guard let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8,
                                     samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                                     bytesPerRow: 0, bitsPerPixel: 0) else { return 1 }
    rep.size = NSSize(width: px, height: px)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    drawIcon(size: CGFloat(px)).draw(in: NSRect(x: 0, y: 0, width: px, height: px))
    NSGraphicsContext.restoreGraphicsState()
    guard let png = rep.representation(using: .png, properties: [:]) else { return 1 }
    do { try png.write(to: URL(fileURLWithPath: path)) } catch { print(error); return 1 }
    return 0
}

// MARK: - the studio: start, stop, ask

// The GUI owns only the foreground native launcher it actually started. The CLI's
// replace/stop operations deliberately have broader semantics and never run here.
@MainActor final class Studio {
    let config: StudioConfig
    let files: FileService
    private var process: Process?
    private var ready: ((Bool, String) -> Void)?
    private var afterStop: (() -> Void)?
    private var startupError: String?
    private var mismatches = 0
    private var startupDeadline: TimeInterval = 0
    private(set) var started: Double?
    private(set) var verified = false
    var onExit: (() -> Void)?
    var ownsProcess: Bool { process != nil }
    var running: Bool { verified && process?.isRunning == true && afterStop == nil }

    init(config: StudioConfig) {
        self.config = config
        files = FileService(config: config)
    }

    /// Only the current child may authenticate. A slow probe can mean that Studio is busy.
    func probe(_ done: @escaping (_ up: Bool, _ gone: Bool) -> Void) {
        guard let child = process, child.isRunning, afterStop == nil else { done(false, true); return }
        files.checkServer { [weak self] fields, gone, mismatch in
            guard let self = self, self.process === child, child.isRunning, self.afterStop == nil else {
                done(false, false)
                return
            }
            self.mismatches = mismatch ? self.mismatches + 1 : 0
            if let fields = fields {
                self.started = fields["started"] as? Double
                self.verified = true
            } else if gone { self.verified = false }
            done(fields != nil, gone)
        }
    }

    func start(_ done: @escaping (Bool, String) -> Void) {
        guard process == nil else {
            done(false, fileText("The previous session is still running. Check its status before trying again.",
                                 "上一个会话仍在运行，请先检查其状态。"))
            return
        }
        guard FileManager.default.fileExists(atPath: config.launchScript) else {
            done(false, fileText("The Studio launch script is missing. Check the app's installation folder.",
                                 "找不到工作室启动脚本，请检查应用的安装文件夹。"))
            return
        }
        files.renew()
        guard let token = files.token else { done(false, FileProblem.unavailable.message); return }
        let child = Process()
        child.executableURL = URL(fileURLWithPath: "/bin/bash")
        child.arguments = [config.launchScript, "native"]
        var env = ProcessInfo.processInfo.environment
        env["KAKAPO_PORT"] = String(config.port)
        env["KAKAPO_NO_BROWSER"] = "1"
        env["KAKAPO_PARENT_PID"] = String(getpid())
        env["KAKAPO_FILES_TOKEN"] = token
        if let root = config.dataHome { env["KAKAPO_WORKSPACE"] = root }
        env["KAKAPO_RUNTIME"] = config.installedRuntime
        child.environment = env
        child.currentDirectoryURL = URL(fileURLWithPath: config.home)
        let output = Pipe()
        child.standardOutput = output
        child.standardError = output
        child.standardInput = FileHandle.nullDevice
        do { try child.run() } catch {
            files.invalidate()
            done(false, fileText("Could not start Studio. Check the installation folder.",
                                 "无法启动工作室，请检查安装文件夹。"))
            return
        }
        process = child
        ready = done
        verified = false
        started = nil
        startupError = nil
        mismatches = 0
        startupDeadline = ProcessInfo.processInfo.systemUptime + 120
        DispatchQueue.global().async { [weak self] in
            let log = output.fileHandleForReading.readDataToEndOfFile()
            child.waitUntilExit()
            DispatchQueue.main.async { [weak self] in
                self?.exited(child, String(decoding: log, as: UTF8.self))
            }
        }
        waitForReady(child)
    }

    private func waitForReady(_ child: Process) {
        guard process === child, child.isRunning, ready != nil else { return }
        probe { [weak self] up, _ in
            guard let self = self, self.process === child, child.isRunning, let callback = self.ready else { return }
            if up {
                self.ready = nil
                callback(true, "")
            } else if self.mismatches >= 3 || ProcessInfo.processInfo.systemUptime >= self.startupDeadline {
                self.startupError = fileText("Could not verify the server started by this app. Check the port and Studio log.",
                                             "无法验证本应用启动的服务器。请检查端口和工作室日志。")
                child.terminate()
            } else {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { [weak self] in self?.waitForReady(child) }
            }
        }
    }

    private func exited(_ child: Process, _ output: String) {
        guard process === child else { return }
        let startup = ready, stopping = afterStop
        ready = nil
        afterStop = nil
        process = nil
        verified = false
        started = nil
        files.invalidate()
        if let stopping = stopping { stopping(); return }
        if let startup = startup {
            let conflict = fileText("The Studio port or workspace may already be in use. Existing sessions were left running.",
                                    "工作室端口或工作区可能已被占用。已有会话仍在运行。")
            let stopped = fileText("The app's server stopped before it could be verified. Check the installation and log.",
                                   "应用启动的服务器在验证前已停止。请检查安装和日志。")
            startup(false, startupError ?? ((child.terminationStatus == 73 ? conflict : stopped) + "\n" + output))
        } else { onExit?() }
    }

    func stop(_ done: @escaping () -> Void) {
        guard let child = process else { done(); return }
        ready = nil
        afterStop = done
        verified = false
        if child.isRunning { child.terminate() }
    }

    func logTail(_ lines: Int) -> String {
        guard let data = FileManager.default.contents(atPath: config.logFile) else { return "" }
        return tail(String(decoding: data, as: UTF8.self), lines: lines)
    }
}

// MARK: - the overlay shown while the page is not

final class StatusView: NSVisualEffectView {
    let title = NSTextField(labelWithString: "")
    let message = NSTextField(wrappingLabelWithString: "")
    let spinner = NSProgressIndicator()
    let logView = NSTextView()
    let logScroll = NSScrollView()
    let buttons = NSStackView()

    override init(frame: NSRect) {
        super.init(frame: frame)
        material = .windowBackground
        blendingMode = .withinWindow
        state = .active
        let icon = NSImageView(image: NSApp.applicationIconImage ?? drawIcon(size: 128))
        icon.translatesAutoresizingMaskIntoConstraints = false
        icon.widthAnchor.constraint(equalToConstant: 96).isActive = true
        icon.heightAnchor.constraint(equalToConstant: 96).isActive = true
        title.font = .systemFont(ofSize: 20, weight: .semibold)
        title.alignment = .center
        message.font = .systemFont(ofSize: 13)
        message.textColor = .secondaryLabelColor
        message.alignment = .center
        message.preferredMaxLayoutWidth = 520
        spinner.style = .spinning
        spinner.controlSize = .regular
        logView.isEditable = false
        logView.font = .monospacedSystemFont(ofSize: 11, weight: .regular)
        logView.textContainerInset = NSSize(width: 8, height: 8)
        logView.isVerticallyResizable = true
        logView.autoresizingMask = [.width]
        logScroll.documentView = logView
        logScroll.hasVerticalScroller = true
        logScroll.borderType = .bezelBorder
        logScroll.translatesAutoresizingMaskIntoConstraints = false
        logScroll.widthAnchor.constraint(equalToConstant: 640).isActive = true
        logScroll.heightAnchor.constraint(equalToConstant: 240).isActive = true
        buttons.orientation = .horizontal
        buttons.spacing = 12
        let stack = NSStackView(views: [icon, title, message, spinner, logScroll, buttons])
        stack.orientation = .vertical
        stack.alignment = .centerX
        stack.spacing = 14
        stack.setCustomSpacing(18, after: icon)
        stack.translatesAutoresizingMaskIntoConstraints = false
        addSubview(stack)
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: centerYAnchor, constant: -20),
            stack.leadingAnchor.constraint(greaterThanOrEqualTo: leadingAnchor, constant: 24),
        ])
    }

    required init?(coder: NSCoder) { fatalError() }

    func show(title t: String, message m: String, busy: Bool, log: String? = nil, buttons list: [NSButton] = []) {
        title.stringValue = t
        message.stringValue = m
        message.isHidden = m.isEmpty
        spinner.isHidden = !busy
        if busy { spinner.startAnimation(nil) } else { spinner.stopAnimation(nil) }
        logScroll.isHidden = log == nil
        logView.string = log ?? ""
        logView.scrollToEndOfDocument(nil)
        buttons.arrangedSubviews.forEach { $0.removeFromSuperview() }
        list.forEach { buttons.addArrangedSubview($0) }
        buttons.isHidden = list.isEmpty
        isHidden = false
    }
}

// MARK: - the app

/// The page's view. Its right-click menu keeps what suits an app (copy, paste, look up, spelling) and drops what suits a
/// browser (Reload, Back, Open Link in New Window, Download Linked File).
final class StudioWebView: WKWebView {
    static let browserOnly: Set<String> = [
        "WKMenuItemIdentifierReload", "WKMenuItemIdentifierGoBack", "WKMenuItemIdentifierGoForward", "WKMenuItemIdentifierStop",
        "WKMenuItemIdentifierOpenLinkInNewWindow", "WKMenuItemIdentifierOpenLink", "WKMenuItemIdentifierDownloadLinkedFile",
        "WKMenuItemIdentifierOpenImageInNewWindow", "WKMenuItemIdentifierDownloadImage", "WKMenuItemIdentifierOpenFrameInNewWindow",
        "WKMenuItemIdentifierOpenMediaInNewWindow", "WKMenuItemIdentifierDownloadMedia", "WKMenuItemIdentifierAddHighlightToCurrentQuickNote",
        "WKMenuItemIdentifierAddHighlightToNewQuickNote",
    ]

    override func willOpenMenu(_ menu: NSMenu, with event: NSEvent) {
        StudioWebView.trim(menu, developer: UserDefaults.standard.bool(forKey: "DeveloperMenu"))  // defaults write ... DeveloperMenu -bool true
        super.willOpenMenu(menu, with: event)
    }

    static func trim(_ menu: NSMenu, developer: Bool) {
        for item in menu.items {
            let id = item.identifier?.rawValue ?? ""
            if StudioWebView.browserOnly.contains(id) || (id == "WKMenuItemIdentifierInspectElement" && !developer) { menu.removeItem(item) }
        }
        while let first = menu.items.first, first.isSeparatorItem { menu.removeItem(first) }
        while let last = menu.items.last, last.isSeparatorItem { menu.removeItem(last) }
        for (i, item) in menu.items.enumerated().reversed() where item.isSeparatorItem && i > 0 && menu.items[i - 1].isSeparatorItem { menu.removeItem(item) }
    }
}

/// AppKit supplies data only. A current editor consumes the cancelable event;
/// an older editor falls back to the same local button or fixed handler.
struct StudioMenuCommand {
    enum Legacy { case handler, press(String) }

    let name: String
    let legacy: Legacy

    var arguments: [String: Any] {
        var button = ""
        if case let .press(id) = legacy { button = id }
        return ["name": name, "button": button]
    }

    static let script = """
    if (document.querySelector('dialog[open]')) return;
    const splitSource = name === 'generate_missing_lines' && document.activeElement?.id === 'src';
    const command = splitSource ? 'split_text_into_lines' : name;
    const detail = command ? {command} : {};
    // Current pages own both availability and execution. Do not click an
    // editor button during a remount, or after the registry denies an action.
    const registered = document.querySelector('button[data-studio-command]')?.dataset?.studioCommand;
    if (!window.dispatchEvent(new CustomEvent('studio:actions', {detail, cancelable: true})) || registered) return;
    if (splitSource) {
        if (typeof split === 'function') split();
    } else if (button) {
        const node = document.getElementById(button);
        if (node instanceof HTMLButtonElement && !node.disabled) node.click();
    } else {
        switch (command) {
        case '': document.querySelector('#studio-tools button.launch')?.click(); break;
        case 'open_models': if (typeof openSetup === 'function') openSetup(); break;
        case 'toggle_sidebar': if (typeof toggleSidebar === 'function') toggleSidebar(); break;
        case 'toggle_inspector': if (typeof toggleInspector === 'function') toggleInspector(); break;
        case 'toggle_assistant': window.dispatchEvent(new Event('studio:assistant')); break;
        case 'stop_all': if (typeof stopAll === 'function') stopAll(); break;
        case 'show_keyboard_shortcuts': if (typeof openSheet === 'function') openSheet('keys'); break;
        }
    }
    """
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate, WKScriptMessageHandler, WKScriptMessageHandlerWithReply, NSMenuItemValidation {
    enum Phase: Equatable { case checking, starting, running, failed, lost, stopping }

    let config = StudioConfig.resolve(env: ProcessInfo.processInfo.environment, info: Bundle.main.infoDictionary ?? [:])
    lazy var studio = Studio(config: config)
    #if KAKAPO_UPDATES
    lazy var appUpdates = AppUpdates(self)
    @objc func checkForAppUpdates() { appUpdates?.check(manual: true) }
    #endif
    var window: NSWindow!
    var webView: WKWebView!
    var status: StatusView!
    var banner: NSView!
    var bannerText: NSTextField!
    var bannerButton: NSButton!
    var settings: NSWindow?
    var bannerFile: URL?
    var bannerHide: DispatchWorkItem?
    var phase = Phase.checking {
        didSet { for editor in fileEditors { editor.phase = phase } }
    }
    var ownsStudio: Bool { studio.ownsProcess }
    var misses = 0
    var shownStarted: Double?  // when the studio whose page is shown started
    var loaded = false
    var monitor: Timer?
    var downloads: [ObjectIdentifier: URL] = [:]

    var fileEditors: [FileEditor] = []
    var pendingProject: String?
    var pageReady = false
    private var pendingPalette = false

    var providesFinderService: Bool {
        guard let services = Bundle.main.infoDictionary?["NSServices"] as? [[String: Any]] else { return false }
        return services.contains { $0["NSMessage"] as? String == "editWithKakapo" }
    }

    func applicationWillFinishLaunching(_ note: Notification) {
        AppLanguage.code = AppLanguage.current()
        #if !APPTEST
        // A disposable preview must never take the installed app's Services port.
        if providesFinderService { NSApp.servicesProvider = self }
        #endif
    }

    func applicationDidFinishLaunching(_ note: Notification) {
        NSApp.mainMenu = makeMenu()
        makeWindow()
        #if APPTEST
        if ProcessInfo.processInfo.environment["APPTEST_BACKGROUND"] != nil { window.orderBack(nil) } else { window.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true) }
        #else
        // Launch Services can deliver a Service just after didFinishLaunching, or files just before it.
        if fileEditors.isEmpty && (note.userInfo?[NSApplication.launchIsDefaultUserInfoKey] as? Bool ?? true) {
            window.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
        } else if fileEditors.isEmpty {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) { [weak self] in
                guard let self = self, self.fileEditors.isEmpty, !self.window.isVisible else { return }
                self.window.makeKeyAndOrderFront(nil)
            }
        }
        #endif
        studio.onExit = { [weak self] in
            guard let self = self, self.phase != .stopping else { return }
            self.pageReady = false
            self.pendingPalette = false
            self.pendingProject = nil
            self.webView.stopLoading()
            for editor in self.fileEditors { editor.serverEnded() }
            self.lost()
        }
        start()
        #if KAKAPO_UPDATES
        appUpdates?.start()
        #endif
        quitOnSignals()
        monitor = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in self?.tick() }
        #if APPTEST
        startTestHook()
        #endif
    }

    // MARK: the studio's state

    // The small DMG carries only the app. Downloads go into versioned, user-owned environments.
    var setupProcess: Process?

    func offerRuntime(_ error: String? = nil) {
        phase = .checking
        status.show(title: fileText("Set up Kakapo", "设置 Kakapo"),
                    message: fileText("Download the editor (about 80 MB) to start mixing. Add AI tools now or later\nfrom the Kakapo menu. Choose models separately in Models.",
                                      "下载编辑器（约 80 MB）即可开始混音。现在或稍后从 Kakapo 菜单添加 AI 工具。\n模型可在「模型」中按需下载。"),
                    busy: false, log: error,
                    buttons: [button("Quit", #selector(NSApplication.terminate(_:))),
                              button(fileText("Editor + AI Tools", "编辑器和 AI 工具"), #selector(downloadAI)),
                              button(fileText("Download Editor", "下载编辑器"), #selector(downloadEditor), primary: true)])
    }

    @objc func downloadEditor() { installRuntime("editor") }

    @objc func downloadAI() {
        if phase == .running {
            let alert = NSAlert()
            alert.messageText = fileText("Download AI tools?", "下载 AI 工具？")
            alert.informativeText = fileText("Allow about 1.5 GB of disk space. Keep editing while the tools download. Reopen Kakapo to use them.",
                                             "请预留约 1.5 GB 磁盘空间。下载时可继续编辑，重新打开 Kakapo 后即可使用。")
            alert.addButton(withTitle: fileText("Download", "下载"))
            alert.addButton(withTitle: fileText("Cancel", "取消"))
            guard alert.runModal() == .alertFirstButtonReturn else { return }
        }
        installRuntime("ai")
    }

    func installRuntime(_ mode: String) {
        guard setupProcess == nil, let root = config.runtimeRoot, phase != .stopping else { return }
        let inEditor = studio.running
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/bin/bash")
        task.arguments = [config.home + "/scripts/setup_runtime.sh", mode, root]
        task.standardInput = FileHandle.nullDevice
        let output = Pipe()
        task.standardOutput = output
        task.standardError = output
        func finish(_ problem: String?) {
            setupProcess = nil
            guard phase != .stopping else { return }
            if inEditor {
                let alert = NSAlert()
                alert.messageText = problem == nil ? fileText("AI tools are ready", "AI 工具已就绪") : fileText("Download failed", "下载失败")
                alert.informativeText = problem ?? fileText("Reopen Kakapo to use the new tools. Download individual models in Models.",
                                                             "重新打开 Kakapo 以使用新工具。在「模型」中下载需要的模型。")
                alert.beginSheetModal(for: window)
            } else if let problem = problem {
                offerRuntime(problem)
            } else {
                NSApp.mainMenu = makeMenu()
                start()
            }
        }
        do { try task.run() } catch { finish(error.localizedDescription); return }
        setupProcess = task
        if inEditor {
            flash(fileText("Downloading AI tools…", "正在下载 AI 工具…"), file: nil)
        } else {
            status.show(title: mode == "editor" ? fileText("Downloading the editor", "正在下载编辑器") :
                                                    fileText("Downloading the editor and AI tools", "正在下载编辑器和 AI 工具"),
                        message: fileText("Keep Kakapo open while setup finishes.", "安装期间请保持 Kakapo 打开。"), busy: true,
                        buttons: [button("Quit", #selector(NSApplication.terminate(_:)))])
        }
        DispatchQueue.global().async { [self] in
            var data = Data()
            while true {
                let chunk = output.fileHandleForReading.availableData
                if chunk.isEmpty { break }
                data.append(chunk)
                let steps = String(decoding: chunk, as: UTF8.self).split(separator: "\n").map(String.init)
                DispatchQueue.main.async { [weak self] in
                    guard let self = self, self.setupProcess === task, !inEditor else { return }
                    for step in steps {
                        switch step {
                        case "Downloading the package manager": self.status.message.stringValue = fileText("Getting the downloader…", "正在获取下载工具…")
                        case "Preparing Python": self.status.message.stringValue = fileText("Preparing Python…", "正在准备 Python…")
                        case "Installing audio tools": self.status.message.stringValue = fileText("Installing audio tools…", "正在安装音频工具…")
                        case "Checking installation": self.status.message.stringValue = fileText("Checking the installation…", "正在检查安装…")
                        default: break
                        }
                    }
                }
            }
            task.waitUntilExit()
            DispatchQueue.main.async {
                let details = tail(String(decoding: data, as: UTF8.self), lines: 10)
                finish(task.terminationStatus == 0 ? nil : fileText("Setup failed. Check your connection and try again.", "安装失败，请检查网络连接并重试。") + "\n" + details)
            }
        }
    }


    func start() {
        guard phase != .starting && phase != .stopping && setupProcess == nil else { return }
        if config.runtimeRoot != nil && config.installedRuntime == nil {
            #if KAKAPO_UPDATES
            if let saved = UserDefaults.standard.dictionary(forKey: "resumeRuntimeAfterUpdate"),
               let tag = saved["tag"] as? String, tag == Bundle.main.infoDictionary?["KakapoReleaseTag"] as? String,
               let mode = saved["mode"] as? String, ["ai", "editor"].contains(mode) {
                UserDefaults.standard.removeObject(forKey: "resumeRuntimeAfterUpdate")
                installRuntime(mode)
                return
            }
            #endif
            offerRuntime()
            return
        }
        if studio.ownsProcess {
            studio.probe { [weak self] up, _ in
                guard let self = self, self.phase == .lost || self.phase == .failed else { return }
                if up { self.showPage() } else { self.failed(FileProblem.unavailable.message) }
            }
            return
        }
        phase = .starting
        status.show(title: L("Starting Kakapo"), message: L("A few seconds; up to a minute the first time."), busy: true)
        studio.start { [weak self] ok, output in
            guard let self = self, self.phase == .starting else { return }
            if ok {
                self.showPage()
            } else {
                self.failed(output)
            }
        }
    }

    func failed(_ output: String) {
        phase = .failed
        var log = output.trimmingCharacters(in: .whitespacesAndNewlines)
        if log.isEmpty { log = studio.logTail(30) }
        status.show(title: L("Kakapo did not start"),
                    message: L("See the startup details below. Open Log shows the server log."),
                    busy: false, log: log,
                    buttons: [button("Try Again", #selector(tryAgain), primary: true),
                              button("Open Log", #selector(openLog)),
                              button("Quit", #selector(NSApplication.terminate(_:)))])
    }

    func lost() {
        phase = .lost
        status.show(title: L("Kakapo stopped"),
                    message: L("This app lost its connection to %@. Start Kakapo again if it does not reconnect.", config.browserURL.absoluteString),
                    busy: true,
                    buttons: [button("Start Kakapo", #selector(tryAgain), primary: true), button("Open Log", #selector(openLog))])
    }

    func showPage() {
        guard studio.running, phase != .stopping else { return }
        let resume = pageReady && !studioRestarted(shown: shownStarted, now: studio.started)
        phase = .running
        misses = 0
        shownStarted = studio.started
        status.isHidden = true
        // A transient outage of the same verified server must not erase drafts in the open document.
        if resume { deliverOpenedProject(); return }
        if loaded { webView.reload() } else { loaded = true; webView.load(URLRequest(url: config.pageURL)) }
    }

    func tick() {
        switch phase {
        case .running:
            studio.probe { [weak self] up, gone in
                guard let self = self, self.phase == .running else { return }
                self.misses = gone ? self.misses + 1 : 0
                if self.misses >= 2 {
                    self.lost()
                } else if up, studioRestarted(shown: self.shownStarted, now: self.studio.started) {
                    self.showPage()  // a new start time from the authenticated child
                } else if up, self.shownStarted == nil {
                    self.shownStarted = self.studio.started
                }
            }
        case .lost, .failed:
            guard studio.ownsProcess else { return }
            studio.probe { [weak self] up, _ in
                guard let self = self, up, self.phase == .lost || self.phase == .failed else { return }
                self.showPage()  // only a verified response from this launch can reconnect
            }
        default: break
        }
    }

    @objc func tryAgain() { start() }  // a new studio, as when the app opens

    @objc func openLog() {
        let url = URL(fileURLWithPath: config.logFile)
        if FileManager.default.fileExists(atPath: url.path) { NSWorkspace.shared.open(url) } else { NSSound.beep() }
    }

    @objc func openInBrowser() {
        studio.probe { [weak self] up, _ in
            if let self = self, up, self.phase == .running { NSWorkspace.shared.open(self.config.pageURL) }
        }
    }

    @objc func reloadPage() {
        if phase == .running { webView.reload() } else { tryAgain() }
    }

    @objc func openHelp() { NSWorkspace.shared.open(URL(fileURLWithPath: config.home).appendingPathComponent("README.md")) }

    @objc func zoomIn() { setZoom(webView.pageZoom * 1.1) }
    @objc func zoomOut() { setZoom(webView.pageZoom / 1.1) }
    @objc func actualSize() { setZoom(1) }
    func setZoom(_ z: CGFloat) {
        webView.pageZoom = min(3, max(0.5, z))
        UserDefaults.standard.set(Double(webView.pageZoom), forKey: "PageZoom")
        syncChrome()
    }

    // Quit waits for the native launcher and its own server to shut down.
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if phase == .stopping { return .terminateLater }  // already stopping: Quit again waits for it too
        if let setup = setupProcess, setup.isRunning { setup.terminate() }
        guard ownsStudio else { return .terminateNow }
        phase = .stopping
        for editor in fileEditors { editor.dismiss() }
        monitor?.invalidate()
        webView.stopLoading()
        bringStudioForward()
        status.show(title: L("Stopping Kakapo"), message: L("Its jobs and models are stopped too."), busy: true)
        studio.stop { NSApp.reply(toApplicationShouldTerminate: true) }
        return .terminateLater
    }

    /// `kill`, a closed Terminal or the system shutting down: quit as with Cmd-Q, so the studio is stopped too.
    var signalSources: [DispatchSourceSignal] = []
    func quitOnSignals() {
        for sig in [SIGTERM, SIGINT, SIGHUP] {
            signal(sig, SIG_IGN)
            let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
            // through the run loop, not in this block: Quit waits for launch.sh on the main queue, which is busy while
            // this block runs
            src.setEventHandler { NSApp.perform(#selector(NSApplication.terminate(_:)), with: nil, afterDelay: 0) }
            src.resume()
            signalSources.append(src)
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        window.makeKeyAndOrderFront(nil)
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }  // the Dock brings it back

    // MARK: the window

    func bringStudioForward() {
        #if APPTEST
        if ProcessInfo.processInfo.environment["APPTEST_BACKGROUND"] != nil { window.orderBack(nil); return }
        #endif
        window.makeKeyAndOrderFront(nil)
    }

    func makeWindow() {
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1320, height: 860),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView], backing: .buffered, defer: false)
        window.title = Bundle.main.infoDictionary?["CFBundleDisplayName"] as? String ?? "Kakapo"
        setBars(unified: UserDefaults.standard.object(forKey: "UnifiedBars") as? Bool ?? true)
        window.minSize = NSSize(width: 900, height: 560)
        window.isReleasedWhenClosed = false
        window.tabbingMode = .disallowed
        window.collectionBehavior = [.fullScreenPrimary]
        window.delegate = self
        window.center()
        window.setFrameAutosaveName("Kakapo")  // remembers its size and place

        let conf = WKWebViewConfiguration()
        conf.websiteDataStore = .default()  // localStorage is kept between launches
        conf.mediaTypesRequiringUserActionForPlayback = []  // Play All goes on to the next line by itself
        conf.applicationNameForUserAgent = "Kakapo"
        conf.userContentController.add(self, name: "app")
        #if KAKAPO_UPDATES
        if appUpdates != nil {
            conf.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "updates")
        }
        #endif
        conf.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "pickModelFolder")
        webConf = conf
        installPageScript()
        webView = StudioWebView(frame: .zero, configuration: conf)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.allowsBackForwardNavigationGestures = false
        webView.underPageBackgroundColor = .windowBackgroundColor
        if #available(macOS 13.3, *) { webView.isInspectable = true }  // Develop menu in Safari, for bug reports
        let zoom = UserDefaults.standard.double(forKey: "PageZoom")
        if zoom > 0 { webView.pageZoom = CGFloat(zoom) }

        let content = NSView()
        webView.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(webView)
        pin(webView, to: content)
        status = StatusView()
        status.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(status)
        pin(status, to: content)
        makeBanner(in: content)
        window.contentView = content
    }

    /// One bar, as in Mail or Notes: the page reaches the top of the window and its own top bars are the title bar. Only
    /// with a page that knows this (it says so when it loads, "bars"): under an older studio's page the window keeps its
    /// own title bar, or its buttons would cover the page and nothing would move the window.
    var barsUnified: Bool?
    var webConf: WKWebViewConfiguration!

    /// What the page is told before its first paint: the window it is in (kept current by syncChrome) and the language
    /// (its own setting for the language, studio.lang, which it reads when it starts).
    func installPageScript() {
        let js = chromeScript() + " window.studioLanguage = '\(AppLanguage.choice)'; try { localStorage.setItem('studio.lang', '\(AppLanguage.code)'); } catch (e) {}"
        webConf.userContentController.removeAllUserScripts()
        webConf.userContentController.addUserScript(WKUserScript(source: js, injectionTime: .atDocumentStart, forMainFrameOnly: true))
    }

    // MARK: Settings

    @objc func showSettings() {
        guard phase == .running else { showLanguageSettings(); return }
        window.makeKeyAndOrderFront(nil)
        let script = """
        (() => {
          if (typeof openSetup !== 'function' || !document.getElementById('settings-nav')) return false;
          if (!document.querySelector('dialog[open]')) openSetup(undefined, 'general');
          return true;
        })()
        """
        webView.evaluateJavaScript(script) { [weak self] value, _ in
            if value as? Bool != true { self?.showLanguageSettings() }
        }
    }

    // Startup, offline, and older server fallback.
    func showLanguageSettings() {
        settings?.close()
        let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 440, height: 130), styleMask: [.titled, .closable], backing: .buffered, defer: false)
        w.title = L("Settings")
        w.isReleasedWhenClosed = false
        let label = NSTextField(labelWithString: L("Language:"))
        let pop = NSPopUpButton()
        for (title, value) in [(L("System Default"), "system"), ("English", "en"), ("简体中文", "zh")] {
            pop.addItem(withTitle: title)
            pop.lastItem?.representedObject = value
        }
        pop.selectItem(at: ["system", "en", "zh"].firstIndex(of: AppLanguage.choice) ?? 0)
        pop.target = self
        pop.action = #selector(languageChosen(_:))
        let note = NSTextField(wrappingLabelWithString: L("Kakapo uses the Mac's language unless you choose one here. File dialogs follow when Kakapo is opened again."))
        note.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
        note.textColor = .secondaryLabelColor
        note.preferredMaxLayoutWidth = 400
        let row = NSStackView(views: [label, pop])
        row.spacing = 8
        let stack = NSStackView(views: [row, note])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 12
        stack.edgeInsets = NSEdgeInsets(top: 20, left: 20, bottom: 20, right: 20)
        w.contentView = stack
        w.center()
        w.makeKeyAndOrderFront(nil)
        settings = w
    }

    @objc func languageChosen(_ sender: NSPopUpButton) {
        setLanguage(sender.selectedItem?.representedObject as? String ?? "system")
        showLanguageSettings()  // in the new language
    }

    /// The menus, the page and the app's own words change at once; the system's panels when the app is opened again.
    func setLanguage(_ choice: String) {
        AppLanguage.choice = choice
        NSApp.mainMenu = makeMenu()
        bannerButton.title = L("Show in Finder")
        installPageScript()
        webView.evaluateJavaScript("window.studioLanguage = '\(AppLanguage.choice)'; typeof setLang === 'function' && setLang('\(AppLanguage.code)')", completionHandler: nil)
        switch phase {  // an overlay that is showing, in the new language
        case .lost: lost()
        case .checking where config.runtimeRoot != nil && setupProcess == nil: offerRuntime()
        case .starting: status.title.stringValue = L("Starting Kakapo"); status.message.stringValue = L("A few seconds; up to a minute the first time.")
        default: break
        }
    }
    var pageHasBars = false
    func setBars(unified: Bool) {
        guard unified != barsUnified else { return }
        barsUnified = unified
        if unified {
            window.styleMask.insert(.fullSizeContentView)
            window.titlebarAppearsTransparent = true
            window.titleVisibility = .hidden
            let bar = NSToolbar(identifier: "Kakapo")  // empty: it only makes the title bar as tall as a toolbar, which centres the window's buttons in it
            bar.showsBaselineSeparator = false
            window.toolbar = bar
            window.toolbarStyle = .unified
            window.titlebarSeparatorStyle = .none
        } else {
            window.toolbar = nil
            window.styleMask.remove(.fullSizeContentView)
            window.titlebarAppearsTransparent = false
            window.titleVisibility = .visible
            window.titlebarSeparatorStyle = .automatic
        }
        UserDefaults.standard.set(unified, forKey: "UnifiedBars")
        syncChrome()
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard ownsStudio, phase == .running else { return }
        pageReady = true
        deliverOpenedProject()
        if pendingPalette {
            pendingPalette = false
            sendToStudio(StudioMenuCommand(name: "", legacy: .handler))
        }
        if !pageHasBars { setBars(unified: false) }  // an older page
    }

    /// How tall the title bar is and how far the window's buttons reach, measured from this window (they differ between
    /// macOS versions), for the page to fit its top bars to.
    func chromeMetrics() -> (bar: CGFloat, lights: CGFloat) {
        let bar = max(28, window.frame.height - window.contentLayoutRect.height)
        var lights: CGFloat = 78
        if let zoom = window.standardWindowButton(.zoomButton), let host = zoom.superview {
            lights = host.convert(zoom.frame, to: nil).maxX + 12
        }
        return (bar.rounded(), lights.rounded())
    }

    /// Tells the page it is in the app and how large the title bar is, in the page's own units (a zoomed page has
    /// larger ones). Full screen has no window buttons: .fullscreen lets the page give their room back.
    func chromeScript(zoom: CGFloat = 1, fullScreen: Bool = false) -> String {
        guard barsUnified == true else { return "document.documentElement.classList.remove('macapp', 'glass', 'fullscreen');" }
        var m = chromeMetrics()
        let z = max(0.1, zoom)
        if fullScreen { m.bar = 52 }  // no title bar to match: the page's own height
        var glass = false  // macOS 26 and later: the page draws its sidebar and toolbar as Liquid Glass, like the system's
        if #available(macOS 26.0, *) { glass = true }
        return "(function () { var r = document.documentElement; r.classList.add('macapp'); r.classList.toggle('glass', \(glass)); r.classList.toggle('fullscreen', \(fullScreen)); "
            + "r.style.setProperty('--app-bar', '\(Double(m.bar / z))px'); r.style.setProperty('--app-lights', '\(Double(m.lights / z))px'); })();"
    }

    func syncChrome() {
        guard webView != nil else { return }
        webView.evaluateJavaScript(chromeScript(zoom: webView.pageZoom, fullScreen: window.styleMask.contains(.fullScreen)), completionHandler: nil)
    }
    // Full screen: the window's (empty) toolbar would lie over the page's own top bar there, so it is hidden; the page's
    // bars go back to their own height and give up the room of the window's buttons.
    func windowWillEnterFullScreen(_ notification: Notification) { window.toolbar?.isVisible = false }
    func windowDidEnterFullScreen(_ notification: Notification) { syncChrome() }
    func windowWillExitFullScreen(_ notification: Notification) { window.toolbar?.isVisible = true }
    func windowDidExitFullScreen(_ notification: Notification) { window.toolbar?.isVisible = true; syncChrome() }
    func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) { pageReady = false; pageHasBars = false; syncChrome() }

    // Reply to the requesting document only. The picker never accepts a starting path from the page.
    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage,
                               replyHandler: @escaping @MainActor (Any?, String?) -> Void) {
        guard message.webView === webView, message.frameInfo.isMainFrame,
              message.frameInfo.request.url == config.pageURL, webView.url == config.pageURL,
              studio.running, phase == .running, pageReady, window.isVisible, window.attachedSheet == nil
        else { return replyHandler(NSNull(), nil) }
        #if KAKAPO_UPDATES
        if message.name == "updates", let appUpdates {
            return appUpdates.request(message.body, reply: replyHandler)
        }
        #endif
        guard message.name == "pickModelFolder" else { return replyHandler(NSNull(), nil) }
        let panel = NSOpenPanel()
        panel.message = fileText("Choose a model folder", "选择模型目录")
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.canCreateDirectories = false
        panel.allowsMultipleSelection = false
        panel.beginSheetModal(for: window) { [weak self] result in
            guard let self = self, result == .OK, let url = panel.url, url.isFileURL,
                  self.studio.running, self.phase == .running, self.webView.url == self.config.pageURL
            else { return replyHandler(NSNull(), nil) }
            replyHandler(url.path, nil)
        }
    }

    /// From the page: a press on one of its top bars moves the window, a double click zooms it (or what the user chose in
    /// System Settings for a double click on a title bar).
    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame, route(message.frameInfo.request.url, port: config.port) == .studio,
              let body = message.body as? [String: Any], let what = body["do"] as? String else { return }
        #if APPTEST
        testLog("page: \(what)")
        #endif
        switch what {
        case "language":
            if let choice = body["value"] as? String, ["system", "en", "zh"].contains(choice) {
                setLanguage(choice)
            }
        case "bars":
            pageHasBars = true
            setBars(unified: true)
        case "drag":
            if let e = NSApp.currentEvent, e.type == .leftMouseDown || e.type == .leftMouseDragged { window.performDrag(with: e) }
        case "zoom":
            switch UserDefaults.standard.string(forKey: "AppleActionOnDoubleClick") {
            case "Minimize": window.performMiniaturize(nil)
            case "None": break
            default: window.performZoom(nil)
            }
        default: break
        }
    }

    func pin(_ v: NSView, to p: NSView) {
        NSLayoutConstraint.activate([v.leadingAnchor.constraint(equalTo: p.leadingAnchor), v.trailingAnchor.constraint(equalTo: p.trailingAnchor),
                                     v.topAnchor.constraint(equalTo: p.topAnchor), v.bottomAnchor.constraint(equalTo: p.bottomAnchor)])
    }

    func makeBanner(in content: NSView) {  // "Saved x in Downloads  [Show in Finder]", for a few seconds after a download
        let holder = NSView()  // the row's parent
        if #available(macOS 26.0, *) {  // the system's glass, a capsule
            let glass = NSGlassEffectView()
            glass.cornerRadius = 20
            glass.contentView = holder
            banner = glass
        } else {
            let box = NSBox()
            box.boxType = .custom
            box.fillColor = .windowBackgroundColor
            box.borderColor = .separatorColor
            box.borderWidth = 1
            box.cornerRadius = 10
            box.contentViewMargins = .zero
            box.wantsLayer = true
            box.shadow = { let s = NSShadow(); s.shadowBlurRadius = 16; s.shadowOffset = NSSize(width: 0, height: -4)
                           s.shadowColor = NSColor.black.withAlphaComponent(0.35); return s }()
            box.contentView = holder
            banner = box
        }
        banner.translatesAutoresizingMaskIntoConstraints = false
        banner.isHidden = true
        bannerText = NSTextField(labelWithString: "")
        bannerText.lineBreakMode = .byTruncatingMiddle
        bannerText.setContentCompressionResistancePriority(.defaultHigh, for: .horizontal)  // shortened only when the window is too narrow for it (the width limit below is required)
        bannerButton = NSButton(title: L("Show in Finder"), target: self, action: #selector(showDownload))
        let show = bannerButton!
        show.bezelStyle = .rounded
        show.controlSize = .small
        let row = NSStackView(views: [bannerText, show])
        row.spacing = 12
        row.translatesAutoresizingMaskIntoConstraints = false
        holder.addSubview(row)
        content.addSubview(banner)
        NSLayoutConstraint.activate([
            row.leadingAnchor.constraint(equalTo: banner.leadingAnchor, constant: 14),
            row.trailingAnchor.constraint(equalTo: banner.trailingAnchor, constant: -10),
            row.topAnchor.constraint(equalTo: banner.topAnchor, constant: 8),
            row.bottomAnchor.constraint(equalTo: banner.bottomAnchor, constant: -8),
            banner.centerXAnchor.constraint(equalTo: content.centerXAnchor),
            banner.bottomAnchor.constraint(equalTo: content.bottomAnchor, constant: -68),  // above the page's own messages
            banner.widthAnchor.constraint(lessThanOrEqualTo: content.widthAnchor, constant: -48),
        ])
    }

    func flash(_ text: String, file: URL?) {
        bannerText.stringValue = text
        bannerFile = file
        banner.isHidden = false
        bannerHide?.cancel()
        let hide = DispatchWorkItem { [weak self] in self?.banner.isHidden = true }
        bannerHide = hide
        DispatchQueue.main.asyncAfter(deadline: .now() + 6, execute: hide)
    }

    @objc func showDownload() {
        if let f = bannerFile { NSWorkspace.shared.activateFileViewerSelecting([f]) }
        banner.isHidden = true
    }

    func button(_ title: String, _ action: Selector, primary: Bool = false) -> NSButton {
        let b = NSButton(title: L(title), target: action == #selector(NSApplication.terminate(_:)) ? NSApp : self, action: action)
        b.bezelStyle = .rounded
        if primary { b.keyEquivalent = "\r" }
        return b
    }

    // MARK: the menu bar

    func makeMenu() -> NSMenu {
        let main = NSMenu()
        func sub(_ title: String, _ items: [NSMenuItem]) -> NSMenu {
            let m = NSMenu(title: L(title))
            items.forEach { m.addItem($0) }
            let holder = NSMenuItem(title: L(title), action: nil, keyEquivalent: "")
            holder.submenu = m
            main.addItem(holder)
            return m
        }
        func item(_ title: String, _ action: Selector?, _ key: String = "", _ mods: NSEvent.ModifierFlags = .command, target: AnyObject? = nil) -> NSMenuItem {
            let i = NSMenuItem(title: L(title), action: action, keyEquivalent: key)
            i.keyEquivalentModifierMask = mods
            if let t = target { i.target = t }
            return i
        }
        let sep = { NSMenuItem.separator() }
        func page(_ title: String, _ name: String, _ key: String = "", _ mods: NSEvent.ModifierFlags = .command,
                  fallback: StudioMenuCommand.Legacy = .handler) -> NSMenuItem {
            let i = item(title, #selector(pageCommand(_:)), key, mods, target: self)
            i.representedObject = StudioMenuCommand(name: name, legacy: fallback)
            return i
        }
        let appMenu = sub("Kakapo", [
            item("About Kakapo", #selector(NSApplication.orderFrontStandardAboutPanel(_:))), sep(),
            item("Settings…", #selector(showSettings), ",", target: self),
            page("Models…", "open_models", "m", [.command, .option]), sep(),
            item("Hide Kakapo", #selector(NSApplication.hide(_:)), "h"),
            item("Hide Others", #selector(NSApplication.hideOtherApplications(_:)), "h", [.command, .option]),
            item("Show All", #selector(NSApplication.unhideAllApplications(_:))), sep(),
            item("Quit Kakapo", #selector(NSApplication.terminate(_:)), "q"),
        ])
        if config.runtimeRoot != nil && config.installedRuntime?.hasSuffix("/editor") == true {
            appMenu.insertItem(item("Download AI Tools…", #selector(downloadAI), target: self), at: 4)
        }
        #if KAKAPO_UPDATES
        if appUpdates != nil {
            appMenu.insertItem(item("Check for Updates…", #selector(checkForAppUpdates), target: self), at: 1)
        }
        #endif
        _ = sub("File", [
            item("Edit with Kakapo…", #selector(chooseFiles), "o", [.command, .shift], target: self),
            item("Set Up Finder Service…", #selector(setupFileService), target: self), sep(),
            page("Open Book…", "import_book", "o", fallback: .press("new-book")),  // the Projects list's + menu: Open a Book…
            page("Export MP3", "export_chapter_mp3", "e", fallback: .press("export")), sep(),
            item("Open in Browser", #selector(openInBrowser), target: self),
            item("Show Log", #selector(openLog), target: self), sep(),
            item("Close Window", #selector(NSWindow.performClose(_:)), "w"),
        ])
        _ = sub("Edit", [
            item("Undo", Selector(("undo:")), "z"),
            item("Redo", Selector(("redo:")), "z", [.command, .shift]), sep(),
            item("Cut", #selector(NSText.cut(_:)), "x"),
            item("Copy", #selector(NSText.copy(_:)), "c"),
            item("Paste", #selector(NSText.paste(_:)), "v"),
            item("Paste and Match Style", #selector(NSTextView.pasteAsPlainText(_:)), "v", [.command, .option, .shift]),
            item("Delete", #selector(NSText.delete(_:))),
            item("Select All", #selector(NSText.selectAll(_:)), "a"),
        ])
        _ = sub("View", [
            page("Studio Actions…", "", "k"), sep(),
            page("Show or Hide Sidebar", "toggle_sidebar", "s", [.command, .control]),
            page("Show or Hide Inspector", "toggle_inspector", "i", [.command, .control]),
            page("Show or Hide AI Kakapo", "toggle_assistant", "j"), sep(),
            item("Reload", #selector(reloadPage), "r", target: self), sep(),
            item("Actual Size", #selector(actualSize), "0", target: self),
            item("Zoom In", #selector(zoomIn), "+", target: self),
            item("Zoom Out", #selector(zoomOut), "-", target: self), sep(),
            item("Enter Full Screen", #selector(NSWindow.toggleFullScreen(_:)), "f", [.command, .control]),
        ])
        _ = sub("Chapter", [
            page("Split into Lines", "split_text_into_lines", fallback: .press("split")),
            page("Speakers…", "open_speaker_casting", fallback: .press("speakersbtn")),
            page("Direct", "direct_all_lines", fallback: .press("direct")), sep(),
            // in the chapter's text the page gives Cmd-Return to Split into Lines
            page("Generate All", "generate_missing_lines", "\r", fallback: .press("genall")),
            page("Stop", "stop_all", "."), sep(),
            page("Play All", "play_chapter_from_cursor", fallback: .press("playall")),
        ])
        _ = sub("Cast", [
            page("Record a Voice…", "open_voice_recorder", fallback: .press("recvoice2")),
            page("Add a Voice from Files…", "import_voice", fallback: .press("addvoice2")), sep(),
            page("Voice Bank Actions…", "open_voice_library_menu", fallback: .press("bankmenubtn")),
        ])
        let windowMenu = sub("Window", [
            item("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"),
            item("Zoom", #selector(NSWindow.performZoom(_:))), sep(),
            item("Bring All to Front", #selector(NSApplication.arrangeInFront(_:))),
        ])
        NSApp.windowsMenu = windowMenu
        let help = sub("Help", [page("Keyboard Shortcuts", "show_keyboard_shortcuts"), item("Kakapo Help", #selector(openHelp), target: self)])
        NSApp.helpMenu = help
        return main
    }

    private var acceptsPageCommands: Bool {
        phase == .running && (NSApp.keyWindow == nil || NSApp.keyWindow === window)
    }

    @objc func pageCommand(_ sender: NSMenuItem) {
        guard acceptsPageCommands, let command = sender.representedObject as? StudioMenuCommand else { return }
        if !window.isVisible { window.makeKeyAndOrderFront(nil) }
        if !pageReady || webView.isLoading {
            // Opening the palette is safe to defer. Never replay an edit on another document.
            if command.name.isEmpty { pendingPalette = true }
            return
        }
        sendToStudio(command)
    }

    private func sendToStudio(_ command: StudioMenuCommand) {
        guard acceptsPageCommands, pageReady, webView.url?.host == "127.0.0.1", webView.url?.port == config.port else { return }
        webView.callAsyncJavaScript(StudioMenuCommand.script, arguments: command.arguments, in: nil, in: .page) { result in
            if case .failure = result { NSSound.beep() }
        }
    }

    func validateMenuItem(_ item: NSMenuItem) -> Bool {
        if item.action == #selector(downloadAI) {
            return phase == .running && setupProcess == nil && config.installedRuntime?.hasSuffix("/editor") == true
        }
        guard item.action == #selector(pageCommand(_:)) else { return true }
        guard acceptsPageCommands, let command = item.representedObject as? StudioMenuCommand else { return false }
        return command.name.isEmpty || (pageReady && !webView.isLoading)
    }

    // MARK: the page: links, panels, files, the microphone

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if action.shouldPerformDownload { return decisionHandler(.download) }
        switch route(action.request.url, port: config.port) {
        case .studio:
            guard let url = action.request.url, ["https", "http"].contains(url.scheme) else {
                decisionHandler(.allow)
                return
            }
            guard url.scheme == "http", url.host == "127.0.0.1", phase == .running else {
                decisionHandler(.cancel)
                return
            }
            guard action.targetFrame?.isMainFrame == true else { decisionHandler(.allow); return }
            studio.probe { [weak self] up, _ in
                decisionHandler(up && self?.phase == .running ? .allow : .cancel)
            }
        case .external:
            if action.targetFrame?.isMainFrame ?? true, let url = action.request.url {
                NSWorkspace.shared.open(url)  // the web opens in the default browser
                decisionHandler(.cancel)
            } else {
                decisionHandler(.allow)  // a frame inside the page
            }
        case .ignore:
            decisionHandler(.cancel)
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse, decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        let disposition = (response.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition") ?? ""
        if !response.canShowMIMEType || disposition.lowercased().hasPrefix("attachment") { return decisionHandler(.download) }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = self }
    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = self }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        if (error as NSError).code == NSURLErrorCancelled { return }
        studio.probe { [weak self] up, _ in
            guard let self = self, self.phase == .running else { return }
            if up { DispatchQueue.main.asyncAfter(deadline: .now() + 1) { if self.studio.running { self.webView.reload() } } } else { self.lost() }
        }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { if studio.running { webView.reload() } }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        // target="_blank" and window.open: the web in the browser, the studio's own pages in this window
        if let url = action.request.url {
            switch route(url, port: config.port) {
            case .external: NSWorkspace.shared.open(url)
            case .studio where url.scheme == "http": webView.load(action.request)
            default: break
            }
        }
        return nil
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping () -> Void) {
        let a = NSAlert()
        a.messageText = message
        a.addButton(withTitle: L("OK"))
        present(a) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping (Bool) -> Void) {
        let a = NSAlert()
        a.messageText = message
        a.addButton(withTitle: L("OK"))
        a.addButton(withTitle: L("Cancel"))
        present(a) { completionHandler($0 == .alertFirstButtonReturn) }
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (String?) -> Void) {
        let a = NSAlert()
        a.messageText = prompt
        let field = NSTextField(string: defaultText ?? "")
        field.frame = NSRect(x: 0, y: 0, width: 300, height: 24)
        a.accessoryView = field
        a.addButton(withTitle: L("OK"))
        a.addButton(withTitle: L("Cancel"))
        a.window.initialFirstResponder = field
        present(a) { completionHandler($0 == .alertFirstButtonReturn ? field.stringValue : nil) }
    }

    func present(_ alert: NSAlert, _ done: @escaping (NSApplication.ModalResponse) -> Void) {
        if window.isVisible { alert.beginSheetModal(for: window, completionHandler: done) } else { done(alert.runModal()) }
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping ([URL]?) -> Void) {
        #if APPTEST
        if let files = ProcessInfo.processInfo.environment["APPTEST_FILES"] {
            testLog("open panel: multiple=\(parameters.allowsMultipleSelection)")
            return completionHandler(files.split(separator: ":").map { URL(fileURLWithPath: String($0)) })
        }
        #endif
        let panel = NSOpenPanel()  // <input type=file>: voices, books, recordings, banks
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.canChooseFiles = true
        panel.beginSheetModal(for: window) { completionHandler($0 == .OK ? panel.urls : nil) }
    }

    @available(macOS 12.0, *)
    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin, initiatedByFrame frame: WKFrameInfo,
                 type: WKMediaCaptureType, decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        // recording a voice: the studio's own page may use the microphone (macOS asks the user once, for the app)
        let ours = studio.running && phase == .running && origin.host == "127.0.0.1" && origin.port == config.port && type == .microphone
        #if APPTEST
        testLog("microphone for \(origin.host):\(origin.port): \(ours ? "granted" : "denied")")
        #endif
        decisionHandler(ours ? .grant : .deny)
    }

    // MARK: downloads: into ~/Downloads, never over another file

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let dir = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Downloads")
        let dest = uniqueDownload(in: dir, suggested: suggestedFilename)
        downloads[ObjectIdentifier(download)] = dest
        completionHandler(dest)
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard let dest = downloads.removeValue(forKey: ObjectIdentifier(download)) else { return }
        DistributedNotificationCenter.default().post(name: .init("com.apple.DownloadFileFinished"), object: dest.path)  // the Dock's Downloads stack bounces
        flash(L("Saved “%@” in Downloads", dest.lastPathComponent), file: dest)
        #if APPTEST
        testLog("downloaded: \(dest.path)")
        #endif
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        downloads.removeValue(forKey: ObjectIdentifier(download))
        flash(L("Could not save the file: %@", error.localizedDescription), file: nil)
    }

}

#if APPTEST
// Only in a test build (swiftc -D APPTEST; make_app.sh never builds it): runs commands from $APPTEST_DIR/cmd, one per
// file, and appends what happened to $APPTEST_DIR/log. "js <code>" runs code in the page (await works), "menu <title>"
// picks a menu item, "state" prints the phase.
extension AppDelegate {
    var testDir: String { ProcessInfo.processInfo.environment["APPTEST_DIR"] ?? "/tmp" }
    func testLog(_ s: String) {
        let path = testDir + "/log"
        if !FileManager.default.fileExists(atPath: path) { FileManager.default.createFile(atPath: path, contents: nil) }
        if let h = FileHandle(forWritingAtPath: path) { h.seekToEndOfFile(); h.write((s + "\n").data(using: .utf8)!); h.closeFile() }
    }
    func startTestHook() {
        Timer.scheduledTimer(withTimeInterval: 0.3, repeats: true) { [weak self] _ in
            guard let self = self, let raw = try? String(contentsOfFile: self.testDir + "/cmd", encoding: .utf8) else { return }
            let cmd = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            try? FileManager.default.removeItem(atPath: self.testDir + "/cmd")
            if cmd.hasPrefix("js ") {
                self.webView.callAsyncJavaScript(String(cmd.dropFirst(3)), arguments: [:], in: nil, in: .page) { r in
                    switch r {
                    case .success(let v): self.testLog("js: \(v)")
                    case .failure(let e): self.testLog("js error: \(e)")
                    }
                }
            } else if cmd.hasPrefix("menu ") {
                let title = cmd.dropFirst(5).trimmingCharacters(in: .whitespacesAndNewlines)
                for top in NSApp.mainMenu?.items ?? [] {
                    if let m = top.submenu, let i = m.items.firstIndex(where: { $0.title == title || $0.title == L(title) }) {
                        m.performActionForItem(at: i); self.testLog("menu: \(title)"); return
                    }
                }
                self.testLog("menu: no \(title)")
            } else if cmd.hasPrefix("language ") {  // "language system|en|zh"
                self.setLanguage(String(cmd.dropFirst(9)))
                self.testLog("language: choice=\(AppLanguage.choice) code=\(AppLanguage.code) menus=\(NSApp.mainMenu?.items.map { $0.title }.joined(separator: " ") ?? "")")
            } else if cmd.hasPrefix("settings") {
                self.showLanguageSettings()
                self.settings?.orderBack(nil)
                func texts(_ v: NSView) -> [String] {
                    ((v as? NSPopUpButton).map { ["[" + $0.itemTitles.joined(separator: " / ") + "] selected: " + ($0.titleOfSelectedItem ?? "")] }
                        ?? (v as? NSTextField).map { [$0.stringValue] } ?? []) + ((v is NSPopUpButton) ? [] : v.subviews.flatMap(texts))
                }
                self.testLog("settings: \(self.settings?.title ?? "") | " + texts(self.settings!.contentView!).joined(separator: " | "))
            } else if cmd.hasPrefix("appearance ") {  // "appearance light|dark|system"
                NSApp.appearance = cmd.hasSuffix("light") ? NSAppearance(named: .aqua) : cmd.hasSuffix("dark") ? NSAppearance(named: .darkAqua) : nil
                self.testLog(cmd)
            } else if cmd.hasPrefix("banner") {
                self.flash(L("Saved “%@” in Downloads", "chapter 12.mp3"), file: nil)
            } else if cmd.hasPrefix("resize ") {  // "resize w h"
                let n = cmd.split(separator: " ").compactMap { Double($0) }
                if n.count == 2 { var f = self.window.frame; f.size = NSSize(width: n[0], height: n[1]); self.window.setFrame(f, display: true) }
            } else if cmd.hasPrefix("snap ") {  // "snap <png>": the page as WebKit draws it, also when the window is behind others
                let path = String(cmd.dropFirst(5))
                self.webView.takeSnapshot(with: nil) { image, error in
                    guard let tiff = image?.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff), let png = rep.representation(using: .png, properties: [:]) else {
                        return self.testLog("snap failed: \(String(describing: error))")
                    }
                    try? png.write(to: URL(fileURLWithPath: path))
                    self.testLog("snap \(path)")
                }
            } else if cmd.hasPrefix("fullscreen") {
                self.window.toggleFullScreen(nil)
            } else if cmd.hasPrefix("fsinfo") {
                let m = self.chromeMetrics()
                self.testLog("fsinfo: full=\(self.window.styleMask.contains(.fullScreen)) bar=\(m.bar) lights=\(m.lights) frame=\(NSStringFromRect(self.window.frame)) layout=\(NSStringFromRect(self.window.contentLayoutRect)) toolbarVisible=\(String(describing: self.window.toolbar?.isVisible)) web=\(NSStringFromRect(self.webView.frame))")
            } else if cmd.hasPrefix("show") {  // on screen for a moment, without taking the keyboard, for a picture of the whole window
                self.window.orderFrontRegardless()
            } else if cmd.hasPrefix("hide") {
                self.window.orderBack(nil)
            } else if cmd.hasPrefix("chrome") {
                let m = self.chromeMetrics()
                let top = NSPoint(x: 600, y: self.window.frame.height - 20)  // in the title bar's band
                let hit = self.window.contentView?.superview?.hitTest(top)
                self.testLog("chrome: unified=\(String(describing: self.barsUnified)) bar=\(m.bar) lights=\(m.lights) hit=\(hit.map { String(describing: type(of: $0)) } ?? "nil") content=\(NSStringFromRect(self.window.contentLayoutRect))")
            } else if cmd.hasPrefix("click ") || cmd.hasPrefix("rclick ") {  // "click x y" in page coordinates (from the top left)
                let n = cmd.split(separator: " ").compactMap { Double($0) }
                guard n.count == 2 else { return }
                let p = NSPoint(x: n[0], y: Double(self.window.contentView!.bounds.height) - n[1])
                let right = cmd.hasPrefix("r")
                for (t, clicks) in [(right ? NSEvent.EventType.rightMouseDown : .leftMouseDown, 1), (right ? .rightMouseUp : .leftMouseUp, 1)] {
                    if let e = NSEvent.mouseEvent(with: t, location: p, modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime,
                                                  windowNumber: self.window.windowNumber, context: nil, eventNumber: 0, clickCount: clicks, pressure: 1) {
                        self.window.sendEvent(e)
                    }
                }
                self.testLog("\(right ? "rclick" : "click") \(n[0]) \(n[1])")
            } else if cmd.hasPrefix("key ") {  // "key cmd+ctrl s"
                let parts = cmd.split(separator: " ").map(String.init)
                guard parts.count == 3 else { return }
                var flags: NSEvent.ModifierFlags = []
                if parts[1].contains("cmd") { flags.insert(.command) }
                if parts[1].contains("ctrl") { flags.insert(.control) }
                let ch = parts[2] == "return" ? "\r" : parts[2]
                for t in [NSEvent.EventType.keyDown, .keyUp] {
                    if let e = NSEvent.keyEvent(with: t, location: .zero, modifierFlags: flags, timestamp: ProcessInfo.processInfo.systemUptime,
                                                windowNumber: self.window.windowNumber, context: nil, characters: ch, charactersIgnoringModifiers: ch,
                                                isARepeat: false, keyCode: parts[2] == "return" ? 36 : 0) {
                        NSApp.sendEvent(e)
                    }
                }
                self.testLog("key \(parts[1]) \(parts[2])")
            } else if cmd == "setup-editor" {
                let buttons = self.status.buttons.arrangedSubviews.compactMap { $0 as? NSButton }
                self.testLog("setup: " + buttons.map { $0.title }.joined(separator: " | "))
                buttons.first { $0.action == #selector(AppDelegate.downloadEditor) }?.performClick(nil)
            } else if cmd == "setup-status" {
                self.testLog(self.status.title.stringValue + " " + self.status.message.stringValue + " " + self.status.logView.string)
                self.testLog("AI menu: " + String(NSApp.mainMenu?.items.first?.submenu?.items.contains { $0.action == #selector(AppDelegate.downloadAI) } == true))
            } else if cmd.hasPrefix("state") {
                self.testLog("state: \(self.phase) owns=\(self.ownsStudio) title=\(self.status.title.stringValue) hidden=\(self.status.isHidden) banner=\(self.banner.isHidden ? "" : self.bannerText.stringValue) frame=\(NSStringFromRect(self.window.frame)) zoom=\(self.webView.pageZoom)")
            }
        }
    }
}
#endif

// MARK: - main

#if !FILES_TEST
@main
enum KakapoApp {
    @MainActor static func main() {
        let args = CommandLine.arguments
        if args.count > 1 && args[1] == "--self-test" { exit(selfTest()) }
        if args.count > 2 && args[1] == "--render-icon" { exit(renderIcon(to: args[2])) }
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        app.setActivationPolicy(.regular)
        withExtendedLifetime(delegate) { app.run() }
    }
}
#endif
