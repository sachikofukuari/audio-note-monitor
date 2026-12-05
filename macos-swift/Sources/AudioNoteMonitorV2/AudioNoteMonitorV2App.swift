import AppKit
import SwiftUI

final class AppDelegate: NSObject, NSApplicationDelegate {
    var onShutdown: (() -> Void)?

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.appearance = NSAppearance(named: .darkAqua)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }

    func applicationWillTerminate(_ notification: Notification) {
        onShutdown?()
    }
}

@main
struct AudioNoteMonitorV2App: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @State private var store: AppStore
    private let captureDir: URL?

    init() {
        let dirArg = CommandLine.arguments.first(where: { $0.hasPrefix("--capture-screenshots=") })
        if let dirArg {
            let path = String(dirArg.dropFirst("--capture-screenshots=".count))
            self.captureDir = URL(fileURLWithPath: path, isDirectory: true)
            NSApplication.shared.setActivationPolicy(.regular)
            NSApplication.shared.appearance = NSAppearance(named: .darkAqua)
            let demoStore = AppStore()
            demoStore.loadDemoShowcaseData()
            self._store = State(initialValue: demoStore)
        } else {
            self.captureDir = nil
            self._store = State(initialValue: AppStore())
        }
    }

    var body: some Scene {
        WindowGroup("Audio Note Monitor") {
            ContentView(store: store)
                .frame(minWidth: 960, minHeight: 660)
                .onAppear {
                    appDelegate.onShutdown = { [store] in
                        MainActor.assumeIsolated {
                            store.shutdown()
                        }
                    }
                    if let captureDir {
                        NSApp.activate(ignoringOtherApps: true)
                        Task { @MainActor in
                            await runScreenshotTour(into: captureDir)
                        }
                    }
                }
        }
        .defaultSize(width: 1280, height: 840)
        .windowStyle(.titleBar)
        .windowToolbarStyle(.unified)
        .commands {
            CommandGroup(after: .appSettings) {
                Button("System & Settings…") {
                    store.showSettingsSheet = true
                }
                .keyboardShortcut(",", modifiers: .command)
                Button("Check for Updates…") {
                    store.checkAppUpdates(force: true)
                }
            }
        }
    }

    @MainActor
    private func runScreenshotTour(into dir: URL) async {
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try? await Task.sleep(nanoseconds: 700_000_000)

        guard let win = NSApp.windows.first(where: { $0.title == "Audio Note Monitor" }) ?? NSApp.mainWindow else {
            NSApp.terminate(nil)
            return
        }
        win.setContentSize(NSSize(width: 1280, height: 840))
        win.center()
        win.makeKeyAndOrderFront(nil)

        // Warm NavigationSplitView split-layer backing once before capturing Live Monitor
        store.mode = .studio
        store.sidebarVisibility = .all
        try? await Task.sleep(nanoseconds: 500_000_000)
        store.mode = .live
        store.sidebarVisibility = .detailOnly
        try? await Task.sleep(nanoseconds: 500_000_000)

        let steps: [(String, @MainActor () -> Void)] = [
            ("mac_01_live_monitor.png", {
                store.showSettingsSheet = false
                store.showOutputPopover = false
                store.showTuningPopover = false
                store.mode = .live
                store.sidebarVisibility = .detailOnly
                store.spectrumVisible = true
            }),
            ("mac_02_live_output_popover.png", {
                store.mode = .live
                store.showTuningPopover = false
                store.showOutputPopover = true
            }),
            ("mac_03_live_tuning_popover.png", {
                store.mode = .live
                store.showOutputPopover = false
                store.showTuningPopover = true
            }),
            ("mac_04_song_studio.png", {
                store.showOutputPopover = false
                store.showTuningPopover = false
                store.mode = .studio
                store.sidebarVisibility = .all
            }),
            ("mac_05_settings_health.png", {
                store.settingsTab = 0
                store.showSettingsSheet = true
            }),
            ("mac_06_settings_auth.png", {
                store.settingsTab = 1
                store.showSettingsSheet = true
            }),
            ("mac_07_settings_help.png", {
                store.settingsTab = 2
                store.showSettingsSheet = true
            }),
        ]

        for (filename, configure) in steps {
            configure()
            try? await Task.sleep(nanoseconds: 850_000_000)
            captureWindowComposite(win, to: dir.appendingPathComponent(filename))
        }

        store.showSettingsSheet = false
        try? await Task.sleep(nanoseconds: 250_000_000)
        exit(0)
    }

    @MainActor
    private func captureWindowComposite(_ win: NSWindow, to url: URL) {
        guard let rootView = win.contentView?.superview ?? win.contentView else { return }
        let bounds = rootView.bounds
        guard let rep = rootView.bitmapImageRepForCachingDisplay(in: bounds) else { return }
        rootView.cacheDisplay(in: bounds, to: rep)

        let img = NSImage(size: bounds.size)
        img.lockFocus()
        NSColor(calibratedRed: 0.035, green: 0.027, blue: 0.051, alpha: 1.0).setFill()
        bounds.fill()
        rep.draw(in: bounds)

        // Composite any attached sheets & popovers (sheets are in NSApp.windows with sheetParent == win, or win.attachedSheet)
        var extras: [NSWindow] = []
        if let sheet = win.attachedSheet, sheet.isVisible {
            extras.append(sheet)
        }
        for child in win.childWindows ?? [] where child.isVisible && !extras.contains(child) {
            extras.append(child)
        }
        for other in NSApp.windows where other != win && other.isVisible && (other.sheetParent == win || other.parent == win) && !extras.contains(other) {
            extras.append(other)
        }

        for extra in extras {
            guard let ev = extra.contentView?.superview ?? extra.contentView,
                  let childRep = ev.bitmapImageRepForCachingDisplay(in: ev.bounds) else {
                continue
            }
            ev.cacheDisplay(in: ev.bounds, to: childRep)
            let relOrigin = NSPoint(
                x: extra.frame.origin.x - win.frame.origin.x,
                y: extra.frame.origin.y - win.frame.origin.y
            )
            let destRect = NSRect(origin: relOrigin, size: extra.frame.size)
            childRep.draw(in: destRect, from: .zero, operation: .sourceOver, fraction: 1.0, respectFlipped: false, hints: nil)
        }
        img.unlockFocus()

        if let tiff = img.tiffRepresentation,
           let bitmap = NSBitmapImageRep(data: tiff),
           let png = bitmap.representation(using: .png, properties: [:]) {
            try? png.write(to: url)
        }
    }
}
