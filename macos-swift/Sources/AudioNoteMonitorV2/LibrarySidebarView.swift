import SwiftUI

struct LibrarySidebarView: View {
    @Bindable var store: AppStore

    var body: some View {
        VStack(spacing: 0) {
            // Search & storage header (no glass-on-glass inside native macOS Tahoe glass sidebar!)
            VStack(spacing: 8) {
                HStack(spacing: 6) {
                    Image(systemName: "magnifyingglass")
                        .foregroundStyle(.secondary)
                        .font(.caption)
                    TextField("Filter saved songs…", text: $store.historyQuery)
                        .textFieldStyle(.plain)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .background(Color.white.opacity(0.08), in: .capsule)

                HStack {
                    Text("\(store.history.count) songs · \(store.storageLabel)")
                        .font(.caption)
                        .foregroundStyle(Color.white.opacity(0.62))
                    Spacer()
                    Button("Import V1") {
                        store.importV1Library()
                    }
                    .buttonStyle(.borderless)
                    .foregroundStyle(.white)
                    .font(.caption)

                    Button("Clear") {
                        store.clearAllLibrary()
                    }
                    .buttonStyle(.borderless)
                    .foregroundStyle(AppTheme.coralError)
                    .font(.caption)
                }
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)

            Divider()

            // Content list — zero glassEffect on individual list rows (WWDC25 rule!)
            if store.filteredHistory.isEmpty {
                ContentUnavailableView(
                    "No Saved Songs",
                    systemImage: "music.note.list",
                    description: Text("Track a YouTube URL or local audio file in Song Studio to save it here.")
                )
                .frame(maxHeight: .infinity)
            } else {
                List(store.filteredHistory) { item in
                    Button {
                        store.openHistoryEntry(item)
                    } label: {
                        HStack(spacing: 8) {
                            Image(systemName: item.hasAcapella ? "person.wave.2.fill" : "music.note")
                                .foregroundStyle(AppTheme.roseAccent)
                                .font(.subheadline)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(item.title)
                                    .font(.subheadline.weight(.medium))
                                    .foregroundStyle(.white)
                                    .lineLimit(1)
                                HStack(spacing: 6) {
                                    Text(MusicMath.formatSeconds(item.duration))
                                    if item.hasAcapella {
                                        Text("· Acapella")
                                    }
                                    if let cs = item.clipStart {
                                        let ceTxt = item.clipEnd.map { MusicMath.formatSeconds($0) } ?? "end"
                                        Text("· \(MusicMath.formatSeconds(cs))–\(ceTxt)")
                                    }
                                }
                                .font(.caption)
                                .foregroundStyle(Color.white.opacity(0.58))
                            }
                            Spacer()
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .padding(.vertical, 4)
                    .contextMenu {
                        Button("Open in Song Studio") {
                            store.openHistoryEntry(item)
                        }
                        Divider()
                        Button("Delete Song", role: .destructive) {
                            store.removeHistoryEntry(item)
                        }
                    }
                }
                .listStyle(.sidebar)
                .scrollEdgeEffectStyle(.soft, for: .top)
            }
        }
        .navigationTitle("Saved Library")
    }
}
