import SwiftUI

/// The full player: the cover, the chapter and book, the scrubber, back 15 s · play · forward 30 s, previous and next
/// chapter, and speed, sleep timer, AirPlay and the chapter list underneath, as audiobook players have them.
struct PlayerView: View {
    @Environment(Player.self) private var player
    @Environment(Studio.self) private var studio
    @State private var scrubbing: Double?
    @State private var showChapters = false

    var body: some View {
        VStack(spacing: 0) {
            Spacer(minLength: 20)
            Cover(path: player.book?.coverSquare ?? player.book?.cover, image: player.artwork, radius: 14)
                .shadow(color: .black.opacity(player.isPlaying ? 0.3 : 0.15), radius: player.isPlaying ? 24 : 12, y: 10)
                .scaleEffect(player.isPlaying ? 1 : 0.86)
                .animation(.smooth(duration: 0.4), value: player.isPlaying)
                .padding(.horizontal, 12)
            Spacer(minLength: 20)
            titles
            if let n = player.waitingFor {
                waiting(n).padding(.top, 12)
            }
            scrubber.padding(.top, 18)
            transport.padding(.top, 14)
            Spacer(minLength: 20)
            options
        }
        .padding(.horizontal, 28)
        .padding(.bottom, 8)
        .background { background }
        .presentationDragIndicator(.visible)
        .sheet(isPresented: $showChapters) { ChapterSheet() }
    }

    private var titles: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(player.chapter?.name ?? "")
                .font(.title3.bold())
                .lineLimit(2)
                .accessibilityAddTraits(.isHeader)
            Text([player.book?.title, player.book?.author].compactMap { $0 }.joined(separator: " · "))
                .foregroundStyle(.secondary)
                .lineLimit(1)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func waiting(_ n: Int) -> some View {
        HStack(spacing: 10) {
            ProgressView().controlSize(.small)
            Text("\(player.book?.chapter(n)?.name ?? String(localized: "Chapter \(n)")) is being made on your Mac…")
                .font(.footnote)
                .foregroundStyle(.secondary)
            Spacer(minLength: 0)
        }
        .padding(12)
        .glassEffect(in: .rect(cornerRadius: 16))
    }

    private var scrubber: some View {
        let shown = scrubbing ?? player.position
        let length = max(player.duration, 1)
        return VStack(spacing: 4) {
            Slider(value: Binding(get: { min(shown, length) }, set: { scrubbing = $0 }), in: 0...length) { editing in
                if !editing, let t = scrubbing {
                    player.seek(to: t)
                    scrubbing = nil
                }
            }
            .tint(.primary)
            .accessibilityLabel(Text("Position"))
            .accessibilityValue(Text(Format.clock(shown)))
            HStack {
                Text(Format.clock(shown))
                Spacer()
                Text("-" + Format.clock(max(0, player.duration - shown)))
            }
            .font(.caption.monospacedDigit())
            .foregroundStyle(.secondary)
        }
    }

    private var transport: some View {
        HStack {
            Button("Previous Chapter", systemImage: "backward.end.fill", action: player.previous)
                .font(.title3)
            Spacer()
            Button("Back 15 Seconds", systemImage: "gobackward.15") { player.skip(-Player.back) }
                .font(.title)
            Spacer()
            Button(player.isPlaying ? LocalizedStringKey("Pause") : "Play", systemImage: player.isPlaying ? "pause.fill" : "play.fill", action: player.toggle)
                .font(.system(size: 50))
                .contentTransition(.symbolEffect(.replace))
                .frame(width: 70)
            Spacer()
            Button("Forward 30 Seconds", systemImage: "goforward.30") { player.skip(Player.forward) }
                .font(.title)
            Spacer()
            Button("Next Chapter", systemImage: "forward.end.fill", action: player.next)
                .font(.title3)
        }
        .labelStyle(.iconOnly)
        .buttonStyle(.plain)
        .foregroundStyle(.primary)
        .sensoryFeedback(.impact(weight: .light), trigger: player.isPlaying)
    }

    private var options: some View {
        @Bindable var player = player
        return HStack {
            Menu {
                Section("Speed") {
                    Picker("Speed", selection: $player.rate) {
                        ForEach(Player.rates, id: \.self) { r in Text(Self.rate(r)).tag(r) }
                    }
                }
            } label: {
                Text(Self.rate(player.rate)).font(.callout.weight(.semibold).monospacedDigit()).frame(minWidth: 44, minHeight: 44)
            }
            .accessibilityLabel(Text("Speed"))
            Spacer()
            Menu {
                if player.sleep != nil {
                    Section {
                        Button("Turn Off Timer", systemImage: "xmark", role: .destructive, action: player.cancelSleep)
                    }
                }
                Section("Sleep Timer") {
                    Button("End of Chapter", systemImage: "book.closed", action: player.sleepAtEndOfChapter)
                    ForEach([60, 45, 30, 15], id: \.self) { m in
                        Button("\(m) min", systemImage: "timer") { player.sleep(minutes: m) }
                    }
                }
            } label: {
                HStack(spacing: 4) {
                    Image(systemName: player.sleep == nil ? "moon.zzz" : "moon.zzz.fill")
                    switch player.sleep {
                    case .at(let end): Text(timerInterval: Date.now...max(end, .now), countsDown: true).monospacedDigit()
                    case .endOfChapter: Text("Chapter end")
                    case nil: EmptyView()
                    }
                }
                .font(.callout)
                .frame(minHeight: 44)
            }
            .accessibilityLabel(Text("Sleep Timer"))
            Spacer()
            RoutePicker().frame(width: 44, height: 44)
            Spacer()
            Button("Chapters", systemImage: "list.bullet") { showChapters = true }
                .labelStyle(.iconOnly)
                .font(.title3)
                .frame(minWidth: 44, minHeight: 44)
        }
        .foregroundStyle(.primary)
        .tint(.primary)
    }

    private var background: some View {
        ZStack {
            Color(.systemBackground)
            if let art = player.artwork {
                Image(uiImage: art).resizable().scaledToFill().blur(radius: 70).opacity(0.45).saturation(1.3)
            }
        }
        .ignoresSafeArea()
    }

    static func rate(_ r: Float) -> String {
        (r == r.rounded() ? String(format: "%.0f", r) : r * 10 == (r * 10).rounded() ? String(format: "%.1f", r) : String(format: "%.2f", r)) + "×"
    }
}

/// The book's chapters from the player: a made one plays, the one playing is marked.
private struct ChapterSheet: View {
    @Environment(Player.self) private var player
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            ScrollViewReader { proxy in
                List(player.book?.read ?? []) { c in
                    Button {
                        if let book = player.book { player.play(book, chapter: c.n) }
                        dismiss()
                    } label: {
                        HStack(spacing: 12) {
                            Text("\(c.n)").font(.subheadline.monospacedDigit()).foregroundStyle(.tertiary).frame(minWidth: 30, alignment: .trailing)
                            Text(c.name)
                                .foregroundStyle(player.chapterN == c.n ? AnyShapeStyle(.tint) : c.isMade ? AnyShapeStyle(.primary) : AnyShapeStyle(.tertiary))
                                .lineLimit(2)
                            Spacer()
                            if c.isMade { Text(Format.clock(c.progress.audioS)).font(.caption.monospacedDigit()).foregroundStyle(.secondary) }
                            if player.chapterN == c.n {
                                // the one playing, as the book's chapter list marks it
                                Image(systemName: player.isPlaying ? "waveform" : "speaker.wave.2.fill")
                                    .symbolEffect(.variableColor.iterative, isActive: player.isPlaying)
                                    .foregroundStyle(.tint)
                                    .font(.footnote)
                                    .accessibilityLabel(Text("Now Playing"))
                            } else {
                                StatusDot(chapter: c)
                            }
                        }
                    }
                    .buttonStyle(.plain)
                    .disabled(!c.isMade)
                    .id(c.n)
                }
                .onAppear { if let n = player.chapterN { proxy.scrollTo(n, anchor: .center) } }
            }
            .navigationTitle("Chapters")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done", systemImage: "checkmark") { dismiss() } } }
        }
        .presentationDetents([.medium, .large])
    }
}

/// What is playing, above the tab bar: tap for the player. Inline with a minimised tab bar it keeps only play/pause.
struct MiniPlayer: View {
    var open: () -> Void
    @Environment(Player.self) private var player
    @Environment(\.tabViewBottomAccessoryPlacement) private var placement

    var body: some View {
        HStack(spacing: 12) {
            Cover(path: player.book?.coverSquare, image: player.artwork, radius: 6)
                .frame(width: 32, height: 32)
            VStack(alignment: .leading, spacing: 0) {
                Text(player.chapter?.name ?? player.book?.title ?? "").font(.subheadline.weight(.medium)).lineLimit(1)
                if placement != .inline {
                    Text(player.waitingFor != nil ? String(localized: "Waiting for the next chapter…") : player.book?.title ?? "")
                        .font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }
            }
            Spacer(minLength: 0)
            if player.waitingFor != nil {
                ProgressView().controlSize(.small)
            } else {
                Button(player.isPlaying ? LocalizedStringKey("Pause") : "Play", systemImage: player.isPlaying ? "pause.fill" : "play.fill", action: player.toggle)
                    .font(.title3)
                    .contentTransition(.symbolEffect(.replace))
            }
            if placement != .inline {
                Button("Forward 30 Seconds", systemImage: "goforward.30") { player.skip(Player.forward) }
                    .font(.title3)
            }
        }
        .labelStyle(.iconOnly)
        .buttonStyle(.plain)
        .padding(.leading, 10)
        .padding(.trailing, 16)
        .contentShape(.rect)
        .onTapGesture(perform: open)
        .accessibilityAction(named: Text("Open Player"), open)
    }
}
