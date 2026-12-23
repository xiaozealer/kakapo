// Compiled only by test_mac_file_service.py. Exercise the real AppKit delegates, SwiftUI windows and URLSession
// in a second process, with a disposable home and a model-free local server. No Finder registration is changed.
import Cocoa
import WebKit

@main @MainActor enum NativeFileChecks {
    static let app = NSApplication.shared
    static let delegate = AppDelegate()
    static let home = URL(fileURLWithPath: delegate.config.home)
    static func check(_ ok: Bool, _ action: String) {
        guard ok else {
            let notice = delegate.fileEditors.last?.notice ?? ""
            print("FAILED: \(action) \(notice) phase=\(delegate.phase) owned=\(delegate.ownsStudio) verified=\(delegate.studio.verified) page=\(delegate.pageReady) log=\(delegate.status?.logView.string ?? "")")
            exit(1)
        }
    }
    static func wait(_ action: String, _ test: () -> Bool) async {
        for _ in 0..<200 {
            if test() { return }
            try? await Task.sleep(nanoseconds: 50_000_000)
        }
        check(false, "timeout: \(action)")
    }
    static func snapshot(_ editor: FileEditor, _ title: String) {
        guard ProcessInfo.processInfo.environment["SAVE_TEST_SNAPSHOTS"] != nil,
              let view = editor.window?.contentView, let bitmap = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return }
        view.cacheDisplay(in: view.bounds, to: bitmap)
        try? bitmap.representation(using: .png, properties: [:])?.write(to: home.appendingPathComponent(title + ".png"))
    }
    static func main() {
        app.delegate = delegate
        app.setActivationPolicy(.accessory)
        // Open With can arrive before applicationDidFinishLaunching. The user can already type while it starts.
        delegate.application(app, open: [home.appendingPathComponent("Clip.mov")])
        check(delegate.fileEditors.first?.sources.count == 1, "cold launch with one movie")
        delegate.fileEditors[0].prompt = "Reduce background noise"
        check(!delegate.fileEditors[0].canPreview, "wait for owned Studio")
        // Exercise the Services selector before launch finishes, without registering a provider.
        let board = NSPasteboard.withUniqueName()
        let paths = ["Take 1.wav", "客人.m4a", "Notes.mp3"].map { home.appendingPathComponent($0) }
        board.writeObjects(paths.map { $0 as NSURL })
        var problem: NSString?
        delegate.editWithKakapo(board, userData: nil, error: &problem)
        board.releaseGlobally()
        check(problem == nil && delegate.fileEditors.count == 2, "cold batch retains the existing editor")
        let batch = delegate.fileEditors[1]
        batch.select(2)
        batch.prompt = "统一响度"
        check(batch.sources.map(\.path) == paths.map(\.path) && !batch.canPreview, "keep the complete pending batch")
        Task { await run() }
        app.run()
    }

    static func exerciseRetrySelection() async {
        let original = home.appendingPathComponent("Take 1.wav")
        let fixture = home.appendingPathComponent("Retry fixture.wav")
        let destination = home.appendingPathComponent("Stale.wav")
        let samples = try! Data(contentsOf: original)
        try! samples.write(to: fixture, options: .withoutOverwriting)
        let board = NSPasteboard.withUniqueName()
        defer { board.releaseGlobally() }
        board.setPropertyList([original.path, fixture.path], forType: .init("NSFilenamesPboardType"))
        var problem: NSString?
        delegate.editWithKakapo(board, userData: nil, error: &problem)
        check(problem == nil && delegate.fileEditors.count == 2, "legacy multi-selection on a warm launch")
        let batch = delegate.fileEditors[1]
        batch.prompt = "3 dB quieter"
        batch.preview()
        await wait("two actual previews") { !batch.busy }
        check(batch.ready.count == 2, "two files available for review")
        batch.select(1)
        let selected = batch.choice(folder: false), folder = batch.choice(folder: true)
        let untouched = batch.files[0].id
        // Simulate replacing only a disposable fixture after approval, without changing its contents.
        try! samples.write(to: fixture, options: .atomic)
        batch.save(to: destination, approval: selected)
        await wait("changed source refused") { !batch.busy }
        check(batch.current?.retryable == true, "retry the changed source")
        batch.retry()
        await wait("revised preview") { !batch.busy }
        check(batch.ready.count == 2 && batch.selected == 1 && batch.files[0].id == untouched &&
              batch.current?.id != selected?.items.first, "retry preserves selection and the other approved item")
        batch.save(to: destination, approval: selected)
        check(!batch.busy && !batch.notice.isEmpty, "stale single approval rejected")
        batch.save(to: home, approval: folder)
        check(!batch.busy && !batch.notice.isEmpty, "stale folder approval rejected")
        check(!FileManager.default.fileExists(atPath: destination.path) &&
              (try? Data(contentsOf: fixture)) == samples && (try? Data(contentsOf: original)) == samples,
              "retry leaves both originals intact")
        batch.window?.close()
    }

    static func exerciseFileAPI() async {
        await exerciseRetrySelection()
        let board = NSPasteboard.withUniqueName()
        defer { board.releaseGlobally() }
        board.writeObjects([home.appendingPathComponent("Take 1.wav") as NSURL])
        var problem: NSString?
        delegate.editWithKakapo(board, userData: nil, error: &problem)
        check(problem == nil && delegate.fileEditors.count == 2, "service with the real native launcher")
        let editor = delegate.fileEditors[1]
        editor.prompt = "Make this recording 3 dB quieter"
        editor.preview()
        await wait("actual file preview") { !editor.busy }
        check(editor.current?.ready == true && editor.current?.ext == "wav", "real file preview ready")
        let saved = home.appendingPathComponent("Saved.wav")
        editor.save(to: saved, approval: editor.choice(folder: false))
        await wait("actual file save") { !editor.busy }
        check(editor.current?.saved == saved.path, "approve and save one real copy")
        editor.openInStudio()
        await wait("actual project") { !editor.busy }
        let id = try? await delegate.webView.evaluateJavaScript("window.receivedProject || ''")
        check((id as? String)?.hasPrefix("p-") == true && id as? String == editor.current?.project, "real project handoff")
        print("dispatched " + (id as? String ?? ""))
        app.perform(#selector(NSApplication.terminate(_:)), with: nil, afterDelay: 0)
    }

    static func run() async {
        if ProcessInfo.processInfo.environment["APPTEST_MISMATCH"] != nil {
            await wait("unverified Studio refused") { delegate.phase == .failed }
            check(!delegate.ownsStudio && !delegate.loaded && !delegate.pageReady, "never attach to an unrelated server")
            check(!delegate.fileEditors[0].canPreview && !delegate.status.logView.string.isEmpty, "failure explained")
            print("refused")
            app.perform(#selector(NSApplication.terminate(_:)), with: nil, afterDelay: 0)
            return
        }
        await wait("owned Studio") { delegate.phase == .running && delegate.pageReady }
        let cold = delegate.fileEditors[1]
        check(cold.canPreview && cold.current?.name == "Notes.mp3" && cold.prompt == "统一响度", "cold selection survives launch")
        cold.window?.close()
        check(delegate.fileEditors.count == 1 && delegate.fileEditors[0].prompt == "Reduce background noise",
              "closing one selection preserves the other editor’s draft")
        if ProcessInfo.processInfo.environment["APPTEST_FILE_API"] != nil {
            await exerciseFileAPI()
            return
        }
        _ = try? await delegate.webView.evaluateJavaScript("window.testDraft = 'draft'")
        delegate.lost()
        delegate.tryAgain()
        await wait("recover the same verified page") { delegate.phase == .running && !delegate.webView.isLoading }
        let draft = try? await delegate.webView.evaluateJavaScript("window.testDraft || ''")
        check(draft as? String == "draft", "a temporary outage preserves an unsaved document")
        let first = delegate.fileEditors[0]
        check(first.canPreview, "cold launch retained the prompt")
        check(!first.canListen(after: false) && !first.canListen(after: true), "no audition before the first preview")
        let tooMany = FileEditor((1...201).map { home.appendingPathComponent("Test-\($0).wav") }, owner: delegate)
        tooMany.prompt = "Normalize"
        check(!tooMany.canPreview && tooMany.requestLimit != nil, "explain the batch limit without sending a partial batch")
        first.prompt = String(repeating: "声音", count: 32_768)
        check(first.canPreview && first.requestLimit == nil, "accept long briefs through the shared limit")
        first.prompt += "音"
        check(!first.canPreview && first.requestLimit != nil, "explain long requests before submission")
        first.prompt = "Reduce background noise"
        let board = NSPasteboard.withUniqueName()
        defer { board.releaseGlobally() }
        let paths = ["Take 1.wav", "客人.m4a", "Notes.mp3"].map { home.appendingPathComponent($0) }
        let filenames = NSPasteboard.PasteboardType("NSFilenamesPboardType")
        board.declareTypes([.fileURL, filenames], owner: nil)
        board.setPropertyList(paths.map(\.path), forType: filenames)
        board.setString(paths[1].absoluteString, forType: .fileURL)
        check(FileService.selection(board).map(\.path) == paths.map(\.path), "recover all bridged files in selection order")
        board.clearContents()
        board.writeObjects(paths.map { $0 as NSURL })
        check(app.servicesProvider == nil, "test builds never claim the installed app’s service")
        let menu = app.mainMenu?.item(withTitle: L("File"))?.submenu
        let setup = menu?.item(withTitle: L("Set Up Finder Service…"))
        let choose = menu?.item(withTitle: L("Edit with Kakapo…"))
        check(setup?.action == #selector(AppDelegate.setupFileService) && setup?.target === delegate, "Finder setup in File")
        check(choose?.action == #selector(AppDelegate.chooseFiles) && choose?.keyEquivalent == "o" &&
              choose?.keyEquivalentModifierMask == [.command, .shift], "menu fallback for Finder")

        check(delegate.responds(to: NSSelectorFromString("editWithKakapo:userData:error:")), "Services selector")
        var problem: NSString?
        delegate.editWithKakapo(board, userData: nil, error: &problem)
        check(problem == nil && delegate.fileEditors.count == 2, "warm Finder Service preserves existing window")
        let batch = delegate.fileEditors[1]
        check(batch.sources.map(\.path) == paths.map(\.path), "multiple audio selections in order")

        // No paths or tokens may be sent to a server without the proof. Approved requests cannot be redirected.
        let marker = home.appendingPathComponent("untrusted")
        try! Data().write(to: marker)
        first.preview()
        await wait("proof rejection") { !first.busy }
        check(!first.notice.isEmpty && first.session == nil && first.canPreview, "untrusted Studio")
        try! FileManager.default.removeItem(at: marker)
        first.preview()
        await wait("redirect rejected") { !first.busy }
        check(!first.notice.isEmpty && first.session == nil, "redirect")
        snapshot(first, "single")
        first.prompt = "Normalize"
        first.preview()
        await wait("expired preview") { !first.busy }
        check(!first.active && first.session == nil && !first.notice.isEmpty, "stale job retired")
        first.prompt = "3 dB quieter"
        check(first.canPreview && !first.canPublish, "restart with the original after an expired job")
        first.window?.close()
        check(delegate.fileEditors.count == 1, "closed window released")

        batch.prompt = "Normalize the voices"
        batch.preview()
        await wait("preview") { !batch.busy }
        check(batch.ready.count == 2 && batch.files[1].retryable, "partial failure")
        check(batch.current?.review?.first == "Peak −3 dB", "review evidence")
        snapshot(batch, "batch")
        batch.listen(after: false)
        await wait("before") { batch.duration > 0 && !batch.loading }
        batch.seek(0.65)
        batch.listen(after: true)
        await wait("after") { batch.duration > 0 && !batch.loading }
        check(batch.after == true && batch.position >= 0.6, "matched playhead")
        check(batch.issues == [1], "issue summary")
        batch.nextIssue()
        check(batch.selected == 1 && !batch.playing && batch.position == 0 && batch.current?.retryable == true, "selection changes")
        check(batch.canListen(after: false) && !batch.canListen(after: true), "only the available original can play")
        batch.retry()
        await wait("retry") { !batch.busy }
        check(batch.ready.count == 3, "retry only failed file")
        check(batch.canListen(after: false) && batch.canListen(after: true), "both auditions available after retry")
        let approved = batch.choice(folder: false)
        check(approved?.items == ["x1"] && approved?.ext == "wav", "selection tied to the chosen format")
        batch.save(to: paths[0], approval: approved)
        check(!batch.notice.isEmpty && !batch.busy, "protect original")
        let output = home.appendingPathComponent("New.wav")
        batch.prompt = "Translate these files"
        check(!batch.canPublish && batch.choice(folder: true) == nil, "an unsent request cannot publish the last batch")
        batch.preview()
        check(!batch.canListen, "an old take cannot start during a replacement request")
        await wait("rejected edit") { !batch.busy }
        check(!batch.notice.isEmpty && batch.current?.ready == true, "rejected edit retains existing audition")
        batch.save(to: output, approval: approved)
        check(!batch.busy, "cannot accidentally save the previous preview after a rejected edit")
        batch.openInStudio()
        check(!batch.busy, "cannot accidentally publish the previous preview")
        batch.keepPreview()
        check(batch.canPublish && batch.notice.isEmpty, "explicitly return to the previous preview")
        batch.select(0)
        batch.save(to: output, approval: approved)
        check(!batch.busy && !batch.notice.isEmpty, "a stale Save As panel cannot save a different file")
        batch.select(1)
        batch.save(to: home.appendingPathComponent("BadFormat.mp3"), approval: batch.choice(folder: false))
        check(!batch.busy && batch.notice.contains(".wav"), "an extension change is not a conversion")
        let hold = home.appendingPathComponent("hold")
        try! Data().write(to: hold)
        batch.save(to: home.appendingPathComponent("Abandoned.wav"), approval: batch.choice(folder: false))
        await wait("save verification") { FileManager.default.fileExists(atPath: home.appendingPathComponent("verifying").path) }
        batch.cancel()
        try! FileManager.default.removeItem(at: hold)
        await wait("cancel before posting a save") { !batch.busy }
        check(batch.canPublish && batch.current?.saved == nil, "cancelling during verification never posts the save")
        let lost = home.appendingPathComponent("Lost.wav")
        batch.save(to: lost, approval: batch.choice(folder: false))
        await wait("missing save reply") { !batch.busy }
        check(batch.uncertain && !batch.canPublish && batch.choice(folder: false) == nil, "ambiguous result blocks duplicate publication")
        batch.refresh()
        await wait("save reconciled") { !batch.busy }
        check(batch.current?.saved == lost.path && !batch.uncertain && batch.canPublish, "refresh recovers an already saved file")
        batch.save(to: output, approval: batch.choice(folder: false))
        check(batch.busy && batch.operation == fileText("Saving copies", "正在保存副本"), "save progress label")
        await wait("save") { !batch.busy }
        check(batch.current?.saved == output.path, "save only selected file")
        batch.save(to: home, approval: batch.choice(folder: true))
        await wait("folder") { !batch.busy }
        check(batch.files.allSatisfy { $0.saved != nil }, "save ready copies")
        batch.select(0)
        batch.openInStudio()
        await wait("opening project") { batch.active }
        batch.cancel()
        await wait("lost cancellation reply") { !batch.busy }
        check(!batch.canPublish && batch.active, "reconcile a cancellation even when the reply was lost")
        batch.refresh()
        await wait("refresh cancelled open") { !batch.busy }
        let cancelled = try? await delegate.webView.evaluateJavaScript("window.receivedProject || ''")
        check(batch.current?.project == "p-cancelled" && cancelled as? String == "", "a cancelled project never opens on refresh")
        batch.select(1)
        batch.openInStudio()
        await wait("project") { !batch.busy }
        let id = try? await delegate.webView.evaluateJavaScript("window.receivedProject || ''")
        check(id as? String == "p'1", "project handed to Studio as structured data")
        batch.prompt = "And make it softer"
        batch.preview()
        await wait("follow-up") { batch.active }
        batch.cancel()
        await wait("cancel") { !batch.busy }
        check(batch.session?.state == "cancelled", "cancel follow-up")
        batch.window?.close()
        await wait("discard previews") { FileManager.default.fileExists(atPath: home.appendingPathComponent("discarded").path) }
        check(delegate.fileEditors.isEmpty, "no stale file windows")
        print("ok")
        app.perform(#selector(NSApplication.terminate(_:)), with: nil, afterDelay: 0)
    }
}
