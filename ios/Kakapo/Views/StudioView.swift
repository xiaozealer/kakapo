import SwiftUI

/// The studio this iPhone talks to: its address, what it is making, Generate Ahead, and how to take books away from home.
struct StudioView: View {
    @Environment(Studio.self) private var studio
    @State private var draft = ""
    @FocusState private var editing: Bool

    var body: some View {
        @Bindable var studio = studio
        NavigationStack {
            Form {
                Section {
                    TextField("http://your-mac.local:8770", text: $draft)
                        .keyboardType(.URL)
                        .textContentType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .focused($editing)
                        .submitLabel(.go)
                        .onSubmit(connect)
                    HStack(spacing: 8) {
                        status
                        Spacer()
                        if studio.connection != .connected || draft != studio.address {  // nothing to do when it is the studio connected to
                            Button("Connect", action: connect)
                                .disabled(draft.trimmingCharacters(in: .whitespaces).isEmpty || studio.connection == .connecting)
                        }
                    }
                } header: {
                    Text("Address")
                } footer: {
                    Text("The studio on your Mac, as this iPhone reaches it.")
                }

                Section("Now Making") {
                    if let job = studio.job, job.state != "idle" {
                        JobCard(job: job)
                        if let waiting = job.queue, !waiting.isEmpty {
                            Text("\(waiting.count) more waiting").font(.footnote).foregroundStyle(.secondary)
                        }
                    } else {
                        Text("Nothing is being made.").foregroundStyle(.secondary)
                    }
                }

                Section {
                    Toggle("Generate Ahead as You Listen", isOn: $studio.generateAhead)
                } footer: {
                    Text("When fewer than two chapters are ready after the one you're hearing, the studio makes the next three.")
                }

                Section {
                    VStack(alignment: .leading, spacing: 10) {
                        step(1, "On the same Wi-Fi as your Mac, open a book and tap ↓ to download its chapters.")
                        step(2, "Keep the app open until they are on this iPhone. They play anywhere, with no connection.")
                        step(3, "Chapters made later are downloaded the next time this iPhone reaches the studio.")
                    }
                    .font(.footnote)
                    .padding(.vertical, 4)
                } header: {
                    Text("Listen Away from Home")
                }

                if let info = studio.info, studio.connection == .connected {
                    Section {
                        if let engine = info.engine { LabeledContent("Speech Model", value: engine) }
                        if let version = info.version, !version.isEmpty { LabeledContent("Version", value: version) }
                    }
                }
            }
            .navigationTitle("Studio")
            .onAppear { draft = studio.address }
        }
    }

    @ViewBuilder private var status: some View {
        switch studio.connection {
        case .unknown:
            dot("Not connected", "circle", .secondary)
        case .connecting:
            HStack(spacing: 6) { ProgressView().controlSize(.small); Text("Connecting…").foregroundStyle(.secondary) }
        case .connected:
            dot("Connected", "circle.fill", .green)
        case .failed(let message):
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Image(systemName: "exclamationmark.circle.fill").font(.system(size: 12))
                Text(message).lineLimit(2)
            }
            .foregroundStyle(.red)
        }
    }

    /// A state with the small dot the Mac's status line has.
    private func dot(_ title: LocalizedStringKey, _ symbol: String, _ style: some ShapeStyle) -> some View {
        HStack(spacing: 8) {
            Image(systemName: symbol).font(.system(size: 10))
            Text(title)
        }
        .foregroundStyle(style)
    }

    private func step(_ n: Int, _ text: LocalizedStringKey) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text("\(n)").font(.footnote.weight(.semibold).monospacedDigit())
                .frame(width: 18, height: 18)
                .background(.tint.opacity(0.15), in: .circle)
                .foregroundStyle(.tint)
            Text(text).foregroundStyle(.secondary)
        }
    }

    private func connect() {
        editing = false
        studio.address = draft
        Task { await studio.connect() }
    }
}
