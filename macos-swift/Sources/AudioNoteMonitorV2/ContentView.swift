import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct ContentView: View {
    @Bindable var store: AppStore
    @Namespace private var glassNS

    var body: some View {
        NavigationSplitView(columnVisibility: $store.sidebarVisibility) {
            LibrarySidebarView(store: store)
                .navigationSplitViewColumnWidth(min: 260, ideal: 290, max: 360)
        } detail: {
            ZStack {
                // Dark translucent window backdrop under full-bleed transparent titlebar/toolbar
                AppTheme.canvasTop.opacity(0.88)
                    .overlay(.ultraThinMaterial.opacity(0.35))
                    .overlay(
                        LinearGradient(
                            colors: [
                                AppTheme.canvasTop.opacity(0.45),
                                AppTheme.canvasBottom.opacity(0.82)
                            ],
                            startPoint: .top,
                            endPoint: .bottom
                        )
                    )
                    .ignoresSafeArea(.container, edges: .top)

                VStack(spacing: 0) {
                    PitchTimelineCanvas(store: store)

                    if store.mode == .live && store.spectrumVisible {
                        SpectrumCanvasView(
                            freqs: store.spectrumFreqs,
                            mags: store.spectrumMags
                        )
                        .transition(.move(edge: .bottom).combined(with: .opacity))
                    }
                }
                .onDrop(of: [.fileURL], isTargeted: nil) { providers in
                    guard let first = providers.first else { return false }
                    _ = first.loadObject(ofClass: URL.self) { url, _ in
                        guard let url else { return }
                        Task { @MainActor in
                            store.openLocalFile(url)
                        }
                    }
                    return true
                }

                // Floating Navigation Layer: Title+Duration+Hero Note HUD (top-center) + Morphing Control Dock (bottom)
                VStack {
                    TopFloatingNoteHUD(store: store, glassNS: glassNS)
                    Spacer()
                    BottomFloatingControlDock(store: store, glassNS: glassNS)
                }
            }
            .background(WindowTranslucencyBridge())
            .toolbarBackgroundVisibility(.hidden, for: .windowToolbar)
            .toolbar {
                ToolbarItem(placement: .principal) {
                    Picker("Mode", selection: Binding(
                        get: { store.mode },
                        set: { next in
                            store.dismissTextFocus()
                            withAnimation(.smooth(duration: 0.36)) {
                                store.mode = next
                            }
                        }
                    )) {
                        ForEach(AppMode.allCases) { m in
                            Text(m.rawValue).tag(m)
                        }
                    }
                    .pickerStyle(.segmented)
                    .frame(width: 210)
                }

                ToolbarSpacer(.flexible)

                // Full-line Output display (clickable plain label, no dropdown chrome) opening a Liquid Glass popover picker
                ToolbarItem(placement: .automatic) {
                    let outName = store.outputDevices.first(where: { $0.key == store.selectedOutputKey })?.name ?? "Default"
                    Button {
                        store.showOutputPopover.toggle()
                    } label: {
                        HStack(spacing: 6) {
                            Text("OUT")
                                .font(.caption2.weight(.semibold))
                                .foregroundStyle(.secondary)
                            Text(outName)
                                .font(.subheadline.weight(.medium))
                                .lineLimit(1)
                                .fixedSize(horizontal: true, vertical: false)
                        }
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .popover(isPresented: $store.showOutputPopover, arrowEdge: .bottom) {
                        VStack(alignment: .leading, spacing: 6) {
                            HStack {
                                Text("Playback Output")
                                    .font(.headline)
                                Spacer()
                                Button {
                                    store.refreshDevices()
                                } label: {
                                    Image(systemName: "arrow.clockwise")
                                }
                                .buttonStyle(.borderless)
                                .help("Refresh Output Devices")
                            }
                            .padding(.bottom, 4)

                            Divider()

                            ForEach(store.outputDevices) { dev in
                                Button {
                                    store.switchOutputDevice(dev.key)
                                    store.showOutputPopover = false
                                } label: {
                                    HStack(spacing: 8) {
                                        Image(systemName: dev.key == store.selectedOutputKey ? "checkmark.circle.fill" : "circle")
                                            .foregroundStyle(dev.key == store.selectedOutputKey ? AppTheme.roseAccent : Color.secondary)
                                        Text(dev.name)
                                            .lineLimit(1)
                                        Spacer()
                                    }
                                    .padding(.vertical, 4)
                                    .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(14)
                        .frame(minWidth: 280, maxWidth: 420)
                    }
                    .help("Click to change playback output device")
                }

                // Direct inline Volume Slider in the top bar (no step ticks — clean continuous track)
                ToolbarItem(placement: .automatic) {
                    HStack(spacing: 6) {
                        Button {
                            store.setVolume(store.outputVolume > 0 ? 0 : 80)
                        } label: {
                            Image(systemName: store.outputVolume <= 1 ? "speaker.slash.fill" : "speaker.wave.2.fill")
                                .foregroundStyle(store.outputVolume <= 1 ? Color.secondary : AppTheme.roseAccent)
                        }
                        .buttonStyle(.plain)
                        .help("Toggle Mute")

                        Slider(
                            value: Binding(
                                get: { store.outputVolume },
                                set: { store.setVolume($0.rounded()) }
                            ),
                            in: 0...100
                        )
                        .frame(width: 100)
                        .tint(AppTheme.roseAccent)

                        Text("\(Int(store.outputVolume))%")
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.secondary)
                            .frame(width: 34, alignment: .trailing)
                    }
                    .padding(.horizontal, 6)
                    .help("Master Output Volume")
                }

                ToolbarItem(placement: .primaryAction) {
                    Button {
                        if ["update_available", "downloading", "verifying", "installing", "restarting"].contains(store.appUpdateInfo.state) {
                            store.showAppUpdatePrompt = true
                        } else {
                            store.showSettingsSheet = true
                        }
                    } label: {
                        HStack(spacing: 6) {
                            Circle()
                                .fill(statusDotColor)
                                .frame(width: 8, height: 8)
                            Text(statusPillLabel)
                                .font(.caption.weight(.medium))
                        }
                    }
                    .help("System Health, Updates & Download Auth")
                }
            }
        }
        .sheet(isPresented: $store.showSettingsSheet) {
            SettingsSheet(store: store)
        }
        .sheet(isPresented: $store.showAppUpdatePrompt) {
            AppUpdatePromptSheet(store: store)
        }
        .alert(
            item: $store.activeErrorAdvice,
            content: { advice in
                let detailText = ([advice.summary] + advice.steps.map { "• \($0)" })
                    .joined(separator: "\n")
                if let urlStr = advice.settingsURL, !urlStr.isEmpty {
                    return Alert(
                        title: Text(advice.title),
                        message: Text(detailText),
                        primaryButton: .default(Text("Open System Settings")) {
                            store.openSettingsURL(urlStr)
                        },
                        secondaryButton: .cancel(Text("OK"))
                    )
                }
                return Alert(
                    title: Text(advice.title),
                    message: Text(detailText),
                    dismissButton: .default(Text("OK"))
                )
            }
        )
        .onChange(of: store.mode) { _, newMode in
            // Auto-reveal Library sidebar in Song Studio, keep Live Monitor clean by default
            withAnimation(.smooth(duration: 0.32)) {
                store.sidebarVisibility = (newMode == .studio) ? .all : .detailOnly
            }
        }
        .onAppear {
            store.sidebarVisibility = .detailOnly
            store.boot()
        }
        .preferredColorScheme(.dark)
    }

    private var statusDotColor: Color {
        if !store.bridgeConnected { return AppTheme.amberWarn }
        if ["downloading", "verifying", "installing", "restarting"].contains(store.appUpdateInfo.state) {
            return AppTheme.roseAccent
        }
        if store.appUpdateInfo.state == "update_available" {
            return AppTheme.roseAccent
        }
        if store.healthItems.contains(where: { $0.status == "error" }) { return AppTheme.coralError }
        switch store.updateInfo.state {
        case "checking", "updating": return AppTheme.amberWarn
        case "offline", "error", "outdated": return AppTheme.amberWarn
        default: return AppTheme.emeraldGood
        }
    }

    private var statusPillLabel: String {
        if !store.bridgeConnected { return "Starting…" }
        if ["downloading", "verifying", "installing", "restarting"].contains(store.appUpdateInfo.state) {
            return "Updating \(Int(store.appUpdateInfo.progress))%"
        }
        if store.appUpdateInfo.state == "update_available", !store.appUpdateInfo.latestVersion.isEmpty {
            return "Update v\(store.appUpdateInfo.latestVersion)"
        }
        switch store.updateInfo.state {
        case "checking", "updating": return "Updating"
        case "offline": return "Offline · Ready"
        default: return "Ready"
        }
    }
}

private struct WindowTranslucencyBridge: NSViewRepresentable {
    func makeNSView(context: Context) -> TranslucencyHostView {
        TranslucencyHostView()
    }

    func updateNSView(_ nsView: TranslucencyHostView, context: Context) {}

    final class TranslucencyHostView: NSView {
        override func hitTest(_ point: NSPoint) -> NSView? { nil }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            guard let window else { return }
            window.appearance = NSAppearance(named: .darkAqua)
            window.titlebarAppearsTransparent = true
            window.isOpaque = false
            window.backgroundColor = NSColor(calibratedRed: 0.035, green: 0.027, blue: 0.051, alpha: 0.92)
            window.styleMask.insert(.fullSizeContentView)
        }
    }
}
