import SwiftUI

/// Kakapo on the iPhone: a remote for the studio on your Mac. Add an ebook, have the studio make it, and listen to
/// each chapter as it is finished. Books are made on the Mac (the studio, src/kakapo/studio); nothing is made here.
@main
struct KakapoApp: App {
    @State private var studio: Studio
    @State private var player: Player

    init() {
        let studio = Studio()
        _studio = State(initialValue: studio)
        _player = State(initialValue: Player(studio: studio))
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(studio)
                .environment(player)
                .task { await studio.watch() }
                .task { await player.restore() }
                .onOpenURL { url in  // an ebook shared to the app from Files, Safari or Mail
                    Task { await studio.addBook(from: url) }
                }
        }
    }
}
