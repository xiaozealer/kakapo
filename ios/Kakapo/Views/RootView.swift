import SwiftUI

/// Books and Studio tabs (Books, as the Mac studio calls them); what is playing sits above the tab bar, as in Music and Podcasts, and opens the player.
struct RootView: View {
    @Environment(Studio.self) private var studio
    @Environment(Player.self) private var player
    @State private var tab = Section.library
    @State private var showPlayer = false
    @Namespace private var transition

    enum Section { case library, studio }

    var body: some View {
        TabView(selection: $tab) {
            Tab("Books", systemImage: "books.vertical", value: Section.library) {
                LibraryView(openStudio: { tab = .studio })
            }
            Tab("Studio", systemImage: "macbook", value: Section.studio) {
                StudioView()
            }
            .badge(chaptersLeft)
        }
        .tabBarMinimizeBehavior(.onScrollDown)
        .tabViewBottomAccessory(isEnabled: player.bookID != nil) {
            MiniPlayer { showPlayer = true }
                .matchedTransitionSource(id: "player", in: transition)
        }
        .sheet(isPresented: $showPlayer) {
            PlayerView()
                .navigationTransition(.zoom(sourceID: "player", in: transition))
        }
        #if DEBUG
        .task { await debugLaunch() }
        #endif
    }

    #if DEBUG
    /// Screens to check without tapping, as launch arguments: -debugTab studio; -debugPlay <book id> plays the book
    /// muted and opens the player (with -debugMini YES, not: the mini player shows) (-debugOpen <book id> in LibraryView opens a book).
    private func debugLaunch() async {
        let args = UserDefaults.standard
        if args.string(forKey: "debugTab") == "studio" { tab = .studio }
        if let id = args.string(forKey: "debugPlay"), let book = try? await studio.load(id) {
            player.debugMute()
            player.playBook(book)
            showPlayer = !args.bool(forKey: "debugMini")
        }
    }
    #endif

    /// The chapters the book job has still to make.
    private var chaptersLeft: Int {
        guard let job = studio.job, job.isRunning else { return 0 }
        return (job.chapters?.count ?? 0) - (job.chaptersDone ?? 0)
    }
}
