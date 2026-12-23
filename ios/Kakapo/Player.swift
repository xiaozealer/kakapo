import AVFoundation
import MediaPlayer
import UIKit

/// Plays a book chapter by chapter from the studio, with the Lock Screen, Control Center and AirPods controls. Where
/// each book was left is kept on the phone; when the next chapter is not made yet, it waits for it (and asks the studio
/// to make it, with Generate Ahead on).
@MainActor @Observable
final class Player {
    enum Sleep: Equatable {
        case at(Date), endOfChapter
    }

    private(set) var bookID: String?
    private(set) var chapterN: Int?
    private(set) var isPlaying = false
    private(set) var position: Double = 0
    private(set) var duration: Double = 0
    /// The chapter after this one is not made yet: the player waits for it.
    private(set) var waitingFor: Int?
    private(set) var sleep: Sleep?
    private(set) var artwork: UIImage?
    var rate: Float = UserDefaults.standard.object(forKey: "player.rate") as? Float ?? 1 {
        didSet {
            UserDefaults.standard.set(rate, forKey: "player.rate")
            player.defaultRate = rate
            if player.rate > 0 { player.rate = rate }
            nowPlaying()
        }
    }

    static let rates: [Float] = [0.75, 1, 1.1, 1.25, 1.5, 1.75, 2]
    static let back: Double = 15, forward: Double = 30

    @ObservationIgnored private let studio: Studio
    @ObservationIgnored private let player = AVPlayer()
    @ObservationIgnored private var observers: [Any] = []
    @ObservationIgnored private var statusObservation: NSKeyValueObservation?
    @ObservationIgnored private var endObserver: NSObjectProtocol?
    @ObservationIgnored private var sleepTask: Task<Void, Never>?
    @ObservationIgnored private var waitTask: Task<Void, Never>?
    @ObservationIgnored private var lastSaved = Date.distantPast

    var book: Book? { bookID.flatMap { studio.loaded[$0] } }
    var chapter: Chapter? { chapterN.flatMap { book?.chapter($0) } }

    init(studio: Studio) {
        self.studio = studio
        player.defaultRate = rate
        observers.append(player.addPeriodicTimeObserver(forInterval: CMTime(seconds: 0.5, preferredTimescale: 600), queue: .main) { [weak self] time in
            MainActor.assumeIsolated { self?.tick(time.seconds) }
        })
        statusObservation = player.observe(\.timeControlStatus, options: [.new]) { [weak self] p, _ in
            let playing = p.timeControlStatus != .paused
            Task { @MainActor [weak self] in
                guard let self, self.isPlaying != playing else { return }
                self.isPlaying = playing
                self.save()
                self.nowPlaying()
            }
        }
        observers.append(NotificationCenter.default.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] note in
            let info = note.userInfo ?? [:]
            let ended = (info[AVAudioSessionInterruptionTypeKey] as? UInt).flatMap(AVAudioSession.InterruptionType.init) == .ended
            let resume = AVAudioSession.InterruptionOptions(rawValue: info[AVAudioSessionInterruptionOptionKey] as? UInt ?? 0).contains(.shouldResume)
            MainActor.assumeIsolated { if ended && resume { self?.player.play() } }
        })
        remoteCommands()
    }

    // MARK: - Where each book was left

    struct Place: Codable {
        var n: Int
        var t: Double
    }

    func place(_ book: String) -> Place? {
        UserDefaults.standard.data(forKey: "place.\(book)").flatMap { try? JSONDecoder().decode(Place.self, from: $0) }
    }

    private func save() {
        guard let bookID, let chapterN else { return }
        lastSaved = .now
        let t = duration > 0 && position >= duration - 1 ? 0 : position  // a chapter heard to the end: the next starts at 0
        UserDefaults.standard.set(try? JSONEncoder().encode(Place(n: chapterN, t: t)), forKey: "place.\(bookID)")
        UserDefaults.standard.set(bookID, forKey: "player.book")
    }

    /// At launch: the book last heard, ready where it was left (not playing).
    func restore() async {
        guard let id = UserDefaults.standard.string(forKey: "player.book"), let place = place(id) else { return }
        for _ in 0..<30 {
            if let book = try? await studio.load(id) {
                if book.chapter(place.n)?.isMade == true { open(book, chapter: place.n, at: place.t, play: false) }
                return
            }
            try? await Task.sleep(for: .seconds(2))
        }
    }

    #if DEBUG
    /// Checking the player in the simulator, without sound from the Mac's speakers.
    func debugMute() { player.isMuted = true }
    #endif

    // MARK: - Playing

    /// Plays a chapter (from where it was left when it is the book's place, else from its start).
    func play(_ book: Book, chapter n: Int) {
        let p = place(book.id)
        open(book, chapter: n, at: p?.n == n ? p?.t : 0, play: true)
    }

    /// The book from where it was left, or its first chapter that is made.
    func playBook(_ book: Book) {
        if let p = place(book.id), book.chapter(p.n)?.isMade == true {
            open(book, chapter: p.n, at: p.t, play: true)
        } else if let first = book.read.first(where: \.isMade) {
            open(book, chapter: first.n, at: 0, play: true)
        }
    }

    private func open(_ book: Book, chapter n: Int, at start: Double?, play: Bool) {
        // the chapter from the iPhone when it is downloaded (it plays with no connection), else from the studio
        guard let c = book.chapter(n), let url = studio.downloads.file(book.id, c) ?? studio.url(c.audioPath(book: book.id)) else { return }
        waitTask?.cancel()
        waitingFor = nil
        if bookID != book.id {
            artwork = nil
            loadArtwork(book)
        }
        bookID = book.id
        chapterN = n
        let item = AVPlayerItem(url: url)
        item.audioTimePitchAlgorithm = .timeDomain  // speech at other speeds without the chipmunk
        if let endObserver { NotificationCenter.default.removeObserver(endObserver) }
        endObserver = NotificationCenter.default.addObserver(forName: AVPlayerItem.didPlayToEndTimeNotification, object: item, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.ended() }
        }
        player.replaceCurrentItem(with: item)
        duration = c.progress.audioS
        position = start ?? 0
        if position > 1 { player.seek(to: CMTime(seconds: position, preferredTimescale: 600), toleranceBefore: .zero, toleranceAfter: .zero) }
        if play {
            activate()
            player.play()
        }
        save()
        nowPlaying()
        keepAhead()
    }

    func toggle() {
        isPlaying ? pause() : resume()
    }

    func pause() {
        player.pause()
        save()
    }

    func resume() {
        if waitingFor != nil {
            stopWaiting()
            return
        }
        guard player.currentItem != nil else {
            if let book { playBook(book) }
            return
        }
        if duration > 0 && position >= duration - 0.5 {
            next()
            return
        }
        activate()
        player.play()
    }

    func skip(_ seconds: Double) {
        seek(to: position + seconds)
    }

    func seek(to t: Double) {
        let t = max(0, duration > 0 ? min(t, duration - 0.5) : t)
        position = t
        player.seek(to: CMTime(seconds: t, preferredTimescale: 600), toleranceBefore: .zero, toleranceAfter: .zero)
        save()
        nowPlaying()
    }

    func next() {
        guard let book, let n = chapterN, let c = book.read.first(where: { $0.n > n }) else { return }
        c.isMade ? open(book, chapter: c.n, at: 0, play: true) : wait(for: c.n)
    }

    /// Back to the start of the chapter, or (in its first seconds) to the chapter before.
    func previous() {
        guard let book, let n = chapterN else { return }
        if position > 5 {
            seek(to: 0)
        } else if let c = book.read.last(where: { $0.n < n && $0.isMade }) {
            open(book, chapter: c.n, at: 0, play: true)
        }
    }

    private func ended() {
        position = duration
        if sleep == .endOfChapter {
            cancelSleep()
            save()
            return
        }
        // the book as last read may not know of chapters made since: read it again when the next one is not made
        if let book, let n = chapterN, let c = book.read.first(where: { $0.n > n }), c.isMade {
            open(book, chapter: c.n, at: 0, play: true)
        } else if let id = bookID {
            Task {
                _ = try? await studio.load(id)
                next()
            }
        }
    }

    /// The next chapter is not made: wait for it when the studio is making it (or is asked to, with Generate Ahead on).
    private func wait(for n: Int) {
        guard let book else { return }
        player.pause()
        let making = studio.job?.covers(book: book.id, [n]) ?? false
        guard making || studio.generateAhead else { return }
        waitingFor = n
        if !making {
            let todo = book.unmade(after: n - 1, count: 3)
            Task { try? await studio.make(book, chapters: todo) }
        }
        waitTask?.cancel()
        waitTask = Task {
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(8))
                if let fresh = try? await studio.load(book.id), fresh.chapter(n)?.isMade == true, !Task.isCancelled {
                    open(fresh, chapter: n, at: 0, play: true)
                    return
                }
            }
        }
    }

    func stopWaiting() {
        waitTask?.cancel()
        waitingFor = nil
    }

    /// With Generate Ahead on: fewer than two made chapters after this one, and the studio not on them: the next
    /// three are made.
    private func keepAhead() {
        guard studio.generateAhead, let book, let n = chapterN else { return }
        let after = book.read.filter { $0.n > n }
        guard after.prefix(while: \.isMade).count < 2 else { return }
        let todo = Array(after.filter { !$0.isMade }.prefix(3).map(\.n))
        guard !todo.isEmpty, !(studio.job?.covers(book: book.id, todo) ?? false) else { return }
        Task { try? await studio.make(book, chapters: todo) }
    }

    private func tick(_ t: Double) {
        guard t.isFinite, player.currentItem != nil else { return }
        position = t
        if let d = player.currentItem?.duration.seconds, d.isFinite, d > 0, abs(d - duration) > 0.5 {
            duration = d
            nowPlaying()
        }
        if Date.now.timeIntervalSince(lastSaved) > 5 { save() }
    }

    private func activate() {
        let session = AVAudioSession.sharedInstance()
        try? session.setCategory(.playback, mode: .spokenAudio, policy: .longFormAudio)
        try? session.setActive(true)
    }

    // MARK: - Sleep timer

    func sleep(minutes: Int) {
        sleepTask?.cancel()
        let end = Date.now.addingTimeInterval(Double(minutes) * 60)
        sleep = .at(end)
        sleepTask = Task {
            try? await Task.sleep(until: .now + .seconds(Double(minutes) * 60), clock: .continuous)
            guard !Task.isCancelled else { return }
            for step in 0..<20 {  // fade out over five seconds
                player.volume = 1 - Float(step) / 20
                try? await Task.sleep(for: .milliseconds(250))
            }
            pause()
            player.volume = 1
            sleep = nil
        }
    }

    func sleepAtEndOfChapter() {
        sleepTask?.cancel()
        sleep = .endOfChapter
    }

    func cancelSleep() {
        sleepTask?.cancel()
        player.volume = 1
        sleep = nil
    }

    // MARK: - Lock Screen and Control Center

    private func loadArtwork(_ book: Book) {
        Task {
            guard let image = await studio.image(book.coverSquare ?? book.cover), bookID == book.id else { return }
            artwork = image
            nowPlaying()
        }
    }

    private func nowPlaying() {
        guard let book, let c = chapter else {
            MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
            return
        }
        var info: [String: Any] = [
            MPMediaItemPropertyTitle: c.name,
            MPMediaItemPropertyAlbumTitle: book.title,
            MPMediaItemPropertyPlaybackDuration: duration,
            MPNowPlayingInfoPropertyElapsedPlaybackTime: position,
            MPNowPlayingInfoPropertyPlaybackRate: isPlaying ? Double(rate) : 0,
            MPNowPlayingInfoPropertyDefaultPlaybackRate: Double(rate),
            MPNowPlayingInfoPropertyMediaType: MPNowPlayingInfoMediaType.audio.rawValue,
        ]
        if let author = book.author { info[MPMediaItemPropertyArtist] = author }
        if let i = book.read.firstIndex(where: { $0.n == c.n }) {
            info[MPNowPlayingInfoPropertyChapterNumber] = i
            info[MPNowPlayingInfoPropertyChapterCount] = book.read.count
        }
        if let artwork { info[MPMediaItemPropertyArtwork] = Self.artwork(artwork) }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = info
    }

    /// The system asks for the image on a queue of its own.
    nonisolated private static func artwork(_ image: UIImage) -> MPMediaItemArtwork {
        MPMediaItemArtwork(boundsSize: image.size) { _ in image }
    }

    private func remoteCommands() {
        let center = MPRemoteCommandCenter.shared()
        center.playCommand.addTarget { [weak self] _ in self?.resume(); return .success }
        center.pauseCommand.addTarget { [weak self] _ in self?.pause(); return .success }
        center.togglePlayPauseCommand.addTarget { [weak self] _ in self?.toggle(); return .success }
        center.skipForwardCommand.preferredIntervals = [NSNumber(value: Self.forward)]
        center.skipForwardCommand.addTarget { [weak self] _ in self?.skip(Self.forward); return .success }
        center.skipBackwardCommand.preferredIntervals = [NSNumber(value: Self.back)]
        center.skipBackwardCommand.addTarget { [weak self] _ in self?.skip(-Self.back); return .success }
        center.nextTrackCommand.addTarget { [weak self] _ in self?.next(); return .success }
        center.previousTrackCommand.addTarget { [weak self] _ in self?.previous(); return .success }
        center.changePlaybackPositionCommand.addTarget { [weak self] event in
            guard let e = event as? MPChangePlaybackPositionCommandEvent else { return .commandFailed }
            self?.seek(to: e.positionTime)
            return .success
        }
        center.changePlaybackRateCommand.supportedPlaybackRates = Self.rates.map { NSNumber(value: $0) }
        center.changePlaybackRateCommand.addTarget { [weak self] event in
            guard let e = event as? MPChangePlaybackRateCommandEvent else { return .commandFailed }
            self?.rate = e.playbackRate
            return .success
        }
    }
}
