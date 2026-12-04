import SwiftUI

struct SettingsSheet: View {
    @Bindable var store: AppStore
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("System & Settings")
                    .font(.title3.weight(.semibold))
                Spacer()
                Picker("", selection: $store.settingsTab) {
                    Text("Updates & Health").tag(0)
                    Text("Download Auth").tag(1)
                    Text("Troubleshooting").tag(2)
                }
                .pickerStyle(.segmented)
                .frame(width: 380)

                Spacer()
                Button("Done") {
                    dismiss()
                }
                .keyboardShortcut(.defaultAction)
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 14)

            Divider()

            Group {
                switch store.settingsTab {
                case 0:
                    updatesAndHealthTab
                case 1:
                    authTab
                default:
                    troubleshootingTab
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .frame(width: 680, height: 480)
    }

    private var updatesAndHealthTab: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                GroupBox("yt-dlp & Remote Challenge Auto-Updater") {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack {
                            Label(store.updateInfo.summary, systemImage: updateIcon)
                                .font(.headline)
                            Spacer()
                            Button("Check Now") {
                                store.checkUpdatesNow(autoInstall: false)
                            }
                            Button("Upgrade yt-dlp") {
                                store.upgradeYtDlp()
                            }
                        }

                        if !store.updateInfo.details.isEmpty {
                            Text(store.updateInfo.details)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }

                        Toggle("Automatically update yt-dlp at launch", isOn: $store.autoUpdateEnabled)
                            .onChange(of: store.autoUpdateEnabled) { _, _ in
                                store.saveAuthSettings()
                            }
                    }
                    .padding(6)
                }

                GroupBox {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack {
                            Text("Runtime Dependencies")
                                .font(.headline)
                            Spacer()
                            if store.isCheckingHealth {
                                ProgressView()
                                    .controlSize(.small)
                            }
                            Button("Run Deep Probe") {
                                store.runHealthCheck(probeHeavy: true)
                            }
                        }

                        if store.healthItems.isEmpty {
                            Text("No diagnostic data yet.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        } else {
                            ForEach(store.healthItems) { item in
                                HStack(alignment: .top, spacing: 10) {
                                    Circle()
                                        .fill(statusColor(item.status))
                                        .frame(width: 9, height: 9)
                                        .padding(.top, 5)
                                    VStack(alignment: .leading, spacing: 2) {
                                        HStack(spacing: 6) {
                                            Text(item.name)
                                                .font(.subheadline.weight(.medium))
                                            if !item.version.isEmpty {
                                                Text(item.version)
                                                    .font(.caption.monospaced())
                                                    .foregroundStyle(.secondary)
                                            }
                                        }
                                        Text(item.detail)
                                            .font(.caption)
                                            .foregroundStyle(.secondary)
                                    }
                                    Spacer()
                                }
                                .padding(.vertical, 2)
                            }
                        }
                    }
                    .padding(6)
                }
            }
            .padding(20)
        }
    }

    private var authTab: some View {
        Form {
            Section("YouTube Cookies & PO Token") {
                Picker("Browser Cookies", selection: $store.cookiesBrowser) {
                    Text("None").tag("")
                    Text("Safari").tag("safari")
                    Text("Chrome").tag("chrome")
                    Text("Firefox").tag("firefox")
                    Text("Edge").tag("edge")
                    Text("Brave").tag("brave")
                }

                HStack {
                    TextField("Optional cookies.txt path", text: $store.cookiesFile)
                    Button("Choose File…") {
                        store.chooseCookiesFile()
                    }
                }

                TextField("Optional YouTube PO Token", text: $store.ytdlpToken)
            }

            Section {
                HStack {
                    Spacer()
                    Button("Save Auth Settings") {
                        store.saveAuthSettings()
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(AppTheme.roseAccent)
                }
            }
        }
        .formStyle(.grouped)
        .padding(10)
    }

    private var troubleshootingTab: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                GroupBox("System Audio Capture (macOS Core Audio Tap)") {
                    Text("If System Audio returns silence or fails to start, open System Settings → Privacy & Security → Screen & System Audio Recording and allow Audio Note Monitor.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .padding(6)
                }

                GroupBox("Bluetooth Headphones & Low-Quality Mic Mode") {
                    Text("Selecting a Bluetooth headset microphone switches macOS Core Audio into low-bandwidth 16 kHz SCO/HFP mode. For crystal-clear pitch tracking, pick MacBook Mic or System Audio as Input.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .padding(6)
                }

                GroupBox("Local App Storage & Logs") {
                    HStack {
                        Text("Preferences, cached mixes, pitch sidecars, and logs live in ~/Library/Application Support/AudioNoteMonitor.")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                        Spacer()
                        Button("Open in Finder") {
                            store.revealAppSupportFolder()
                        }
                    }
                    .padding(6)
                }
            }
            .padding(20)
        }
    }

    private var updateIcon: String {
        switch store.updateInfo.state {
        case "up_to_date": return "checkmark.seal.fill"
        case "updated": return "arrow.up.circle.fill"
        case "checking", "updating": return "arrow.triangle.2.circlepath"
        default: return "exclamationmark.triangle.fill"
        }
    }

    private func statusColor(_ status: String) -> Color {
        switch status {
        case "ok": return AppTheme.emeraldGood
        case "warn": return AppTheme.amberWarn
        default: return AppTheme.coralError
        }
    }
}
