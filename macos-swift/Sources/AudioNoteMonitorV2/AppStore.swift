import AppKit
import Foundation
import Observation
import QuartzCore
import SwiftUI

@Observable
@MainActor
public final class AppStore {
    // MARK: - Navigation & Chrome
    public var mode: AppMode = .live
    public var sidebarVisibility: NavigationSplitViewVisibility = .automatic
    public var showSettingsSheet: Bool = false
    public var settingsTab: Int = 0 // 0=Updates&Health, 1=Auth, 2=Troubleshooting
    public var showOutputPopover: Bool = false
    public var showTuningPopover: Bool = false
    public var activeErrorAdvice: ErrorAdviceDTO?

    // MARK: - Bridge Lifecycle
    public var bridgeConnected: Bool = false
    public var crepeReadyText: String = "CREPE MPS warming…"
    public var backendSummary: String = "Initializing…"

    // MARK: - Shared Devices & Output
    public var inputDevices: [AudioDevice] = []
    public var outputDevices: [AudioDevice] = []
    public var selectedInputKey: String = "__system__"
    public var selectedOutputKey: String = "default"
    public var outputVolume: Double = 80.0
    public var systemAudioAvailable: Bool = true
    public var crepeAvailable: Bool = true
    public var demucsAvailable: Bool = true

    // MARK: - Live Monitor State
    public var isRecording: Bool = false
    public var isLivePlaying: Bool = false
    public var livePoints: [PitchSample] = []
    public var livePlayhead: Double = 0.0
    public var liveAudioMin: Double = 0.0
    public var liveAudioMax: Double = 0.0
    public var liveNote: NoteReadout = .empty
    public var rmsLevel: Double = 0.0
    public var btWarning: Bool = false
    public var demucsStatus: String = "off"
    public var acapellaMode: Bool = true
    public var sensitivity: Double = 20.0
    public var highpassHz: Double = 90.0
    public var spectrumVisible: Bool = true
    public var spectrumFreqs: [Double] = []
    public var spectrumMags: [Double] = []
    public var liveFollow: Bool = true
    public var liveLockZoom: Bool = false
    public var liveXRange: ClosedRange<Double> = 0.0...15.0
    public var liveYRange: ClosedRange<Double> = 45.0...81.0
    public var liveCaptureWarning: String? = nil
    public var liveCaptureWarningKind: CaptureWarningKind? = nil

    // MARK: - Song Studio State
    public var urlInput: String = ""
    public var clipStart: String = ""
    public var clipEnd: String = ""
    public var crepeSensitivity: Double = 55.0
    public var offlineSession: OfflineSessionData?
    public var useAcapella: Bool = true
    public var offlinePlaying: Bool = false
    public var offlinePlayhead: Double = 0.0
    public var studioFollow: Bool = true
    public var studioLockZoom: Bool = false
    public var studioXRange: ClosedRange<Double> = 0.0...30.0
    public var studioYRange: ClosedRange<Double> = 45.0...81.0
    public var studioReadout: NoteReadout = .empty
    public var jobBusy: Bool = false
    public var jobStage: String = "idle"
    public var jobPercent: Double = 0.0
    public var jobMessage: String = "Paste a YouTube URL, drop an audio file, or pick from Saved Library"

    // MARK: - 120Hz Playhead Interpolation Anchors
    private var livePlayAnchorT: Double = 0.0
    private var livePlayAnchorWall: TimeInterval = 0.0
    private var offlinePlayAnchorT: Double = 0.0
    private var offlinePlayAnchorWall: TimeInterval = 0.0

    // MARK: - Saved Library
    public var history: [HistoryItem] = []
    public var historyQuery: String = ""
    public var storageLabel: String = "0 MB"

    // MARK: - Auth & Updater Prefs
    public var cookiesBrowser: String = ""
    public var cookiesFile: String = ""
    public var ytdlpToken: String = ""
    public var autoUpdateEnabled: Bool = true
    public var updateInfo: UpdateInfo = .initial
    public var autoCheckAppUpdates: Bool = true
    public var appUpdateInfo: AppUpdateInfo = .initial
    public var showAppUpdatePrompt: Bool = false
    private var dismissedPromptVersion: String = ""
    public var healthItems: [HealthItem] = []
    public var isCheckingHealth: Bool = false

    private let bridge = PythonBridge()
    private let macCapture = MacLiveAudioCapture()
    private var liveStartInFlight = false
    private var reqCounter: Int = 0
    private var jobTokenCounter: Int = 0
    private var activeJobToken: String?
    private var started = false
    public var disableBridgeForShowcase = false
    private var keyMonitor: Any?
    private var mouseMonitor: Any?

    public init() {}

    isolated deinit {
        if let m = keyMonitor {
            NSEvent.removeMonitor(m)
        }
        if let m = mouseMonitor {
            NSEvent.removeMonitor(m)
        }
        bridge.shutdown()
    }

    public func boot() {
        guard !started, !disableBridgeForShowcase else { return }
        started = true
        installSpacebarMonitor()
        do {
            try bridge.start { [weak self] msg in
                self?.handleEvent(msg)
            }
            send("init")
            send("health_check", ["probe_heavy": false])
        } catch {
            activeErrorAdvice = ErrorAdviceDTO(
                context: "Startup",
                title: "Audio Engine Bridge Failed",
                summary: "Could not start the local Python audio worker.",
                steps: ["Restart the app or run an integrity check on the bundled runtime."],
                raw: error.localizedDescription
            )
        }
    }

    public func shutdown() {
        macCapture.stop()
        if let keyMonitor {
            NSEvent.removeMonitor(keyMonitor)
            self.keyMonitor = nil
        }
        if let mouseMonitor {
            NSEvent.removeMonitor(mouseMonitor)
            self.mouseMonitor = nil
        }
        bridge.shutdown()
    }

    public func dismissTextFocus() {
        if let win = NSApp.keyWindow, win.firstResponder is NSTextView {
            win.makeFirstResponder(nil)
        }
    }

    private func installSpacebarMonitor() {
        if let old = keyMonitor {
            NSEvent.removeMonitor(old)
            keyMonitor = nil
        }
        if let oldMouse = mouseMonitor {
            NSEvent.removeMonitor(oldMouse)
            mouseMonitor = nil
        }
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard let self else { return event }
            if event.keyCode == 53,
               let win = NSApp.keyWindow,
               win.firstResponder is NSTextView {
                win.makeFirstResponder(nil)
                return nil
            }
            if event.keyCode == 49, event.modifierFlags.intersection([.command, .control, .option]).isEmpty {
                if let responder = NSApp.keyWindow?.firstResponder,
                   responder is NSTextView {
                    return event
                }
                Task { @MainActor in
                    self.toggleActivePlayback()
                }
                return nil
            }
            return event
        }
        mouseMonitor = NSEvent.addLocalMonitorForEvents(matching: .leftMouseDown) { event in
            guard let win = event.window,
                  win.firstResponder is NSTextView else {
                return event
            }
            var view = win.contentView?.hitTest(event.locationInWindow)
            var inTextControl = false
            while let cur = view {
                if cur is NSTextField || cur is NSTextView {
                    inTextControl = true
                    break
                }
                view = cur.superview
            }
            if !inTextControl {
                win.makeFirstResponder(nil)
            }
            return event
        }
    }

    private func nextId() -> String {
        reqCounter += 1
        return "r\(reqCounter)"
    }

    private func nextJobToken() -> String {
        jobTokenCounter += 1
        return "j\(jobTokenCounter)"
    }

    private func send(_ cmd: String, _ extra: [String: Any] = [:]) {
        var payload = extra
        payload["cmd"] = cmd
        payload["id"] = nextId()
        bridge.send(payload)
    }

    // MARK: - Active Viewport Helpers (Live vs Studio)

    public var activeNoteReadout: NoteReadout {
        mode == .live ? liveNote : studioReadout
    }

    public var activeFollow: Bool {
        get { mode == .live ? liveFollow : studioFollow }
        set {
            if mode == .live { liveFollow = newValue } else { studioFollow = newValue }
        }
    }

    public var activeLockZoom: Bool {
        get { mode == .live ? liveLockZoom : studioLockZoom }
        set {
            if mode == .live { liveLockZoom = newValue } else { studioLockZoom = newValue }
            savePrefPatch(["lock_zoom": newValue])
        }
    }

    public var activeXRange: ClosedRange<Double> {
        get { mode == .live ? liveXRange : studioXRange }
        set {
            if mode == .live { liveXRange = newValue } else { studioXRange = newValue }
        }
    }

    public var activeYRange: ClosedRange<Double> {
        get { mode == .live ? liveYRange : studioYRange }
        set {
            if mode == .live { liveYRange = newValue } else { studioYRange = newValue }
        }
    }

    public var activePoints: [PitchSample] {
        mode == .live ? livePoints : (offlineSession?.points ?? [])
    }

    public var activePlayhead: Double {
        mode == .live ? livePlayhead : offlinePlayhead
    }

    public var isAnimatingPlayback: Bool {
        if mode == .live {
            return isRecording || isLivePlaying
        }
        return offlinePlaying
    }

    public func displayPlayhead(at now: TimeInterval = CACurrentMediaTime()) -> Double {
        if mode == .live {
            guard isRecording || isLivePlaying, livePlayAnchorWall > 0 else {
                return livePlayhead
            }
            let dt = min(0.05, max(0.0, now - livePlayAnchorWall))
            let t = livePlayAnchorT + dt
            return isLivePlaying ? min(max(liveAudioMax, t), t) : t
        } else {
            guard offlinePlaying, offlinePlayAnchorWall > 0 else {
                return offlinePlayhead
            }
            let dt = min(0.05, max(0.0, now - offlinePlayAnchorWall))
            let dur = offlineSession?.duration ?? (offlinePlayAnchorT + dt)
            return min(dur, offlinePlayAnchorT + dt)
        }
    }

    public func effectiveXRange(at now: TimeInterval = CACurrentMediaTime()) -> ClosedRange<Double> {
        let base = activeXRange
        if activeFollow && (isAnimatingPlayback || (mode == .studio && offlineSession != nil && offlinePlayhead > 0.01)) {
            let t = displayPlayhead(at: now)
            return MusicMath.centeredFollowRange(playhead: t, span: base.upperBound - base.lowerBound)
        }
        return base
    }

    public var activeBoundsMaxT: Double {
        if mode == .live {
            return max(15.0, max(liveAudioMax, (livePoints.last?.t ?? 0.0) + 2.0))
        }
        return max(1.0, offlineSession?.duration ?? 30.0)
    }

    public var filteredHistory: [HistoryItem] {
        let q = historyQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !q.isEmpty else { return history }
        return history.filter {
            $0.title.lowercased().contains(q) || $0.url.lowercased().contains(q)
        }
    }

    // MARK: - User Actions

    public func toggleLiveMonitor() {
        if isRecording {
            stopLiveCapture()
        } else {
            let dev = inputDevices.first(where: { $0.key == selectedInputKey })
            let devKey = dev?.key ?? selectedInputKey
            let devName = dev?.name ?? ""
            Task { @MainActor in
                await self.startLiveCapture(deviceKey: devKey, deviceName: devName)
            }
        }
    }

    public func switchInputDevice(_ key: String) {
        selectedInputKey = key
        let dev = inputDevices.first(where: { $0.key == key })
        let devName = dev?.name ?? ""
        savePrefPatch([
            "device_id": key,
            "device_name": devName
        ])
        if isRecording {
            stopLiveCapture()
            Task { @MainActor in
                await self.startLiveCapture(deviceKey: key, deviceName: devName)
            }
        }
    }

    public func openCapturePrivacySettings() {
        let kind = liveCaptureWarningKind ?? ((selectedInputKey == "__system__" || selectedInputKey == "system_audio") ? .systemAudio : .microphone)
        MacLiveAudioCapture.openSystemSettings(for: kind)
    }

    public func openSettingsURL(_ urlString: String) {
        if let url = URL(string: urlString) {
            NSWorkspace.shared.open(url)
        }
    }

    private func stopLiveCapture() {
        macCapture.stop()
        liveCaptureWarning = nil
        liveCaptureWarningKind = nil
        send("live_stop")
    }

    private func startLiveCapture(deviceKey: String, deviceName: String) async {
        guard !liveStartInFlight else { return }
        liveStartInFlight = true
        defer { liveStartInFlight = false }

        macCapture.stop()
        liveCaptureWarning = nil
        liveCaptureWarningKind = nil

        let isSystem = (deviceKey == "__system__" || deviceKey == "system_audio")
        if !isSystem {
            let granted = await MacLiveAudioCapture.ensureMicrophoneAccess()
            if !granted {
                activeErrorAdvice = ErrorAdviceDTO(
                    context: "Microphone Permission",
                    title: "Microphone Access Required",
                    summary: "Audio Note Monitor needs Microphone permission to analyze live mic pitch.",
                    steps: [
                        "Open System Settings → Privacy & Security → Microphone.",
                        "Enable Audio Note Monitor, then click Start again."
                    ],
                    raw: "AVCaptureDevice.authorizationStatus(.audio) denied",
                    settingsURL: "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"
                )
                return
            }
        }

        do {
            let cfg = try macCapture.start(
                deviceKey: deviceKey,
                deviceName: deviceName
            ) { [weak self] msg, kind in
                Task { @MainActor [weak self] in
                    self?.liveCaptureWarning = msg
                    self?.liveCaptureWarningKind = kind
                }
            }
            livePoints.removeAll(keepingCapacity: true)
            livePlayhead = 0
            liveAudioMin = 0
            liveAudioMax = 0
            liveNote = .empty
            send("live_start", [
                "device_id": deviceKey,
                "device_name": deviceName,
                "acapella_mode": acapellaMode,
                "sensitivity": sensitivity,
                "highpass_hz": highpassHz,
                "pcm_socket": cfg.socketPath,
                "pcm_sample_rate": cfg.sampleRate,
                "pcm_channels": cfg.channels
            ])
        } catch {
            macCapture.stop()
            let settingsURL = isSystem
                ? "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
                : "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"
            let steps: [String] = isSystem
                ? [
                    "Open System Settings → Privacy & Security → Screen & System Audio Recording (under System Audio Recording Only).",
                    "Enable Audio Note Monitor, then try System Audio again."
                ]
                : [
                    "Check that your microphone is connected and selected in System Settings → Sound → Input.",
                    "Ensure Audio Note Monitor is allowed in System Settings → Privacy & Security → Microphone."
                ]
            activeErrorAdvice = ErrorAdviceDTO(
                context: "Live Monitor",
                title: isSystem ? "System Audio Capture Failed" : "Microphone Capture Failed",
                summary: error.localizedDescription,
                steps: steps,
                raw: error.localizedDescription,
                settingsURL: settingsURL
            )
        }
    }

    public func switchOutputDevice(_ key: String) {
        selectedOutputKey = key
        let dev = outputDevices.first(where: { $0.key == key })
        send("set_output_device", [
            "device_id": key,
            "device_name": dev?.name ?? ""
        ])
    }

    public func setVolume(_ value: Double) {
        outputVolume = max(0, min(100, value))
        send("set_volume", ["volume": outputVolume / 100.0])
    }

    public func refreshDevices() {
        send("list_devices", ["refresh": true])
    }

    public func setLiveAcapella(_ value: Bool) {
        acapellaMode = value
        savePrefPatch(["acapella_mode": value])
        send("live_config", ["acapella_mode": value])
    }

    public func setLiveSensitivity(_ value: Double) {
        sensitivity = value
        savePrefPatch(["sensitivity": Int(value.rounded())])
        send("live_config", ["sensitivity": value])
    }

    public func setLiveHighpass(_ value: Double) {
        highpassHz = value
        savePrefPatch(["bass_reject": Int(value.rounded())])
        send("live_config", ["highpass_hz": value])
    }

    public func clearLiveSession() {
        livePoints.removeAll(keepingCapacity: true)
        livePlayhead = 0
        liveAudioMin = 0
        liveAudioMax = 0
        liveNote = .empty
        liveXRange = 0.0...15.0
        send("live_clear")
    }

    public func toggleActivePlayback() {
        if mode == .live {
            toggleLivePlayback()
        } else {
            toggleOfflinePlayback()
        }
    }

    public func toggleLivePlayback() {
        dismissTextFocus()
        if isLivePlaying {
            send("live_pause")
        } else {
            guard liveAudioMax > 0.05 else { return }
            macCapture.stop()
            liveCaptureWarning = nil
            liveCaptureWarningKind = nil
            let dev = outputDevices.first(where: { $0.key == selectedOutputKey })
            send("live_play", [
                "t": max(liveAudioMin, min(liveAudioMax, livePlayhead)),
                "volume": outputVolume / 100.0,
                "output_device_id": selectedOutputKey,
                "output_device_name": dev?.name ?? ""
            ])
        }
    }

    public func toggleOfflinePlayback() {
        dismissTextFocus()
        if offlinePlaying {
            send("offline_pause")
        } else {
            guard offlineSession != nil else { return }
            macCapture.stop()
            liveCaptureWarning = nil
            liveCaptureWarningKind = nil
            let dev = outputDevices.first(where: { $0.key == selectedOutputKey })
            send("offline_play", [
                "t": offlinePlayhead,
                "volume": outputVolume / 100.0,
                "output_device_id": selectedOutputKey,
                "output_device_name": dev?.name ?? ""
            ])
        }
    }

    public func scrubPlayhead(to t: Double) {
        let clamped = max(0.0, min(activeBoundsMaxT, t))
        if mode == .live {
            livePlayhead = clamped
            livePlayAnchorT = clamped
            livePlayAnchorWall = CACurrentMediaTime()
            if isLivePlaying {
                send("live_seek", ["t": clamped])
            }
            if liveFollow {
                liveXRange = MusicMath.centeredFollowRange(playhead: clamped, span: liveXRange.upperBound - liveXRange.lowerBound)
            }
            liveNote = readoutAt(t: clamped, in: livePoints)
        } else {
            offlinePlayhead = clamped
            offlinePlayAnchorT = clamped
            offlinePlayAnchorWall = CACurrentMediaTime()
            if offlinePlaying {
                send("offline_seek", ["t": clamped])
            }
            if studioFollow {
                studioXRange = MusicMath.centeredFollowRange(playhead: clamped, span: studioXRange.upperBound - studioXRange.lowerBound)
            }
            studioReadout = readoutAt(t: clamped, in: offlineSession?.points ?? [])
        }
    }

    public func fitAll() {
        if mode == .live {
            liveFollow = false
            let maxT = max(12.0, livePoints.last?.t ?? liveAudioMax)
            liveXRange = 0.0...maxT
            fitYRange(to: livePoints, xRange: liveXRange, into: &liveYRange)
        } else if let s = offlineSession {
            studioFollow = false
            studioXRange = 0.0...max(1.0, s.duration)
            fitYRange(to: s.points, xRange: studioXRange, into: &studioYRange)
        }
    }

    public func jumpToFollow() {
        if mode == .live {
            liveFollow = true
            let span = max(4.0, liveXRange.upperBound - liveXRange.lowerBound)
            liveXRange = MusicMath.centeredFollowRange(playhead: livePlayhead, span: span)
        } else {
            studioFollow = true
            let span = max(4.0, min(30.0, studioXRange.upperBound - studioXRange.lowerBound))
            studioXRange = MusicMath.centeredFollowRange(playhead: offlinePlayhead, span: span)
        }
    }

    public func runOfflineUrl(forceRedownload: Bool = false) {
        dismissTextFocus()
        let trimmed = urlInput.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        let token = nextJobToken()
        activeJobToken = token
        jobBusy = true
        jobPercent = 2
        jobMessage = "Starting Song Studio…"
        savePrefPatch(["crepe_sensitivity": Int(crepeSensitivity.rounded())])
        send("offline_run_url", [
            "url": trimmed,
            "start_text": clipStart,
            "end_text": clipEnd,
            "sensitivity": crepeSensitivity,
            "skip_separate": false,
            "force_redownload": forceRedownload,
            "client_job_id": token
        ])
    }

    public func openLocalFilePanel() {
        dismissTextFocus()
        let panel = NSOpenPanel()
        panel.title = "Open Audio File for Song Studio"
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        if panel.runModal() == .OK, let url = panel.url {
            openLocalFile(url)
        }
    }

    public func openLocalFile(_ url: URL) {
        dismissTextFocus()
        withAnimation(.smooth(duration: 0.35)) {
            mode = .studio
        }
        urlInput = url.path
        let token = nextJobToken()
        activeJobToken = token
        jobBusy = true
        jobPercent = 5
        jobMessage = "Loading \(url.lastPathComponent)…"
        savePrefPatch(["crepe_sensitivity": Int(crepeSensitivity.rounded())])
        send("offline_run_file", [
            "path": url.path,
            "start_text": clipStart,
            "end_text": clipEnd,
            "sensitivity": crepeSensitivity,
            "skip_separate": false,
            "client_job_id": token
        ])
    }

    public func retrackCurrentSession() {
        dismissTextFocus()
        guard offlineSession != nil else { return }
        let token = nextJobToken()
        activeJobToken = token
        jobBusy = true
        jobPercent = 4
        jobMessage = "Re-tracking CREPE at \(Int(crepeSensitivity))%…"
        savePrefPatch(["crepe_sensitivity": Int(crepeSensitivity.rounded())])
        send("offline_retrack", ["sensitivity": crepeSensitivity, "client_job_id": token])
    }

    public func cancelOfflineJob() {
        dismissTextFocus()
        activeJobToken = nil
        jobBusy = false
        jobStage = "cancelled"
        jobPercent = 0
        jobMessage = "Cancelled"
        send("offline_cancel")
    }

    public func toggleOfflineSource(_ acapella: Bool) {
        dismissTextFocus()
        useAcapella = acapella
        savePrefPatch(["acapella_mode": acapella])
        if !acapella {
            let token = nextJobToken()
            activeJobToken = token
            send("offline_set_source", ["use_acapella": acapella, "client_job_id": token])
        } else {
            send("offline_set_source", ["use_acapella": acapella])
        }
    }

    public func openHistoryEntry(_ entry: HistoryItem) {
        dismissTextFocus()
        withAnimation(.smooth(duration: 0.35)) {
            mode = .studio
        }
        urlInput = entry.url
        send("history_open", ["entry_id": entry.entryId])
    }

    public func removeHistoryEntry(_ entry: HistoryItem) {
        send("history_remove", ["entry_id": entry.entryId, "delete_files": true])
    }

    public func importV1Library() {
        send("history_import_v1")
    }

    public func clearAllLibrary() {
        send("history_clear")
    }

    public func newStudioSession() {
        dismissTextFocus()
        offlineSession = nil
        offlinePlaying = false
        offlinePlayhead = 0
        studioReadout = .empty
        urlInput = ""
        clipStart = ""
        clipEnd = ""
        jobMessage = "Ready for a new track"
        jobPercent = 0
        send("offline_new_session")
    }

    public func runHealthCheck(probeHeavy: Bool = true) {
        isCheckingHealth = true
        send("health_check", ["probe_heavy": probeHeavy])
    }

    public func checkUpdatesNow(autoInstall: Bool = false) {
        updateInfo.state = "checking"
        updateInfo.summary = "Checking PyPI for yt-dlp…"
        send("update_check", ["auto_install": autoInstall, "force": true])
    }

    public func upgradeYtDlp() {
        updateInfo.state = "updating"
        updateInfo.summary = "Upgrading yt-dlp & EJS…"
        send("update_upgrade")
    }

    public func checkAppUpdates(force: Bool = true) {
        appUpdateInfo.state = "checking"
        appUpdateInfo.summary = "Checking GitHub for updates…"
        appUpdateInfo.error = ""
        send("app_update_check", ["force": force, "allow_prompt": true])
    }

    public func installAppUpdate() {
        appUpdateInfo.state = "downloading"
        appUpdateInfo.progress = max(1, appUpdateInfo.progress)
        appUpdateInfo.error = ""
        appUpdateInfo.summary = "Preparing update…"
        showAppUpdatePrompt = true
        send("app_update_install")
    }

    public func cancelAppUpdate() {
        send("app_update_cancel")
    }

    public func skipAppUpdate() {
        let ver = appUpdateInfo.latestVersion
        dismissedPromptVersion = ver
        showAppUpdatePrompt = false
        send("app_update_skip", ["version": ver])
    }

    public func dismissAppUpdatePrompt() {
        if !appUpdateInfo.latestVersion.isEmpty {
            dismissedPromptVersion = appUpdateInfo.latestVersion
        }
        showAppUpdatePrompt = false
    }

    public func openAppReleasePage() {
        send("app_update_open_release", ["url": appUpdateInfo.releaseUrl])
    }

    public func saveAuthSettings() {
        savePrefPatch([
            "cookies_browser": cookiesBrowser,
            "cookies_file": cookiesFile,
            "ytdlp_token": ytdlpToken,
            "auto_update_enabled": autoUpdateEnabled,
            "auto_check_app_updates": autoCheckAppUpdates
        ])
    }

    public func chooseCookiesFile() {
        let panel = NSOpenPanel()
        panel.title = "Select cookies.txt"
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        if panel.runModal() == .OK, let url = panel.url {
            cookiesFile = url.path
            saveAuthSettings()
        }
    }

    public func revealAppSupportFolder() {
        let dir = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/AudioNoteMonitor")
        NSWorkspace.shared.activateFileViewerSelecting([dir])
    }

    private func savePrefPatch(_ patch: [String: Any]) {
        send("save_prefs", ["patch": patch])
    }

    // MARK: - Bridge Event Decoder

    private func handleEvent(_ msg: [String: Any]) {
        guard let event = msg["event"] as? String else { return }

        switch event {
        case "ready":
            bridgeConnected = true
            backendSummary = msg["backend"] as? String ?? "Ready"
            systemAudioAvailable = msg["system_audio_available"] as? Bool ?? true
            crepeAvailable = msg["crepe_available"] as? Bool ?? true
            demucsAvailable = msg["demucs_available"] as? Bool ?? true
            applyDevicePayload(msg)
            applyHistoryPayload(msg)
            if let v = msg["app_version"] as? String, !v.isEmpty {
                appUpdateInfo.currentVersion = v
                if appUpdateInfo.summary.hasPrefix("v") {
                    appUpdateInfo.summary = "v\(v)"
                }
            }
            if let prefs = msg["prefs"] as? [String: Any] {
                applyPrefs(prefs)
            }
            if autoUpdateEnabled {
                send("update_check", ["auto_install": true, "force": false])
            } else {
                send("update_check", ["auto_install": false, "force": false])
            }
            if autoCheckAppUpdates {
                send("app_update_check", ["force": false, "allow_prompt": true])
            }

        case "devices":
            applyDevicePayload(msg)

        case "crepe_ready":
            let ok = msg["ok"] as? Bool ?? false
            let detail = msg["detail"] as? String ?? ""
            crepeReadyText = ok ? (detail.isEmpty ? "CREPE Ready" : detail) : "YIN fallback"

        case "live_state":
            let run = msg["running"] as? Bool ?? false
            isRecording = run
            if !run {
                macCapture.stop()
                liveCaptureWarning = nil
                liveCaptureWarningKind = nil
            }
            if let b = msg["backend"] as? String, !b.isEmpty { backendSummary = b }
            if let bt = msg["bt_warning"] as? Bool { btWarning = bt }
            if let d = msg["demucs_status"] as? String { demucsStatus = d }
            if let range = msg["audio_range"] as? [Double], range.count == 2 {
                liveAudioMin = range[0]
                liveAudioMax = range[1]
            }

        case "live_tick":
            let t = msg["t"] as? Double ?? 0.0
            rmsLevel = msg["level"] as? Double ?? 0.0
            btWarning = msg["bt_warning"] as? Bool ?? false
            demucsStatus = msg["demucs_status"] as? String ?? "off"
            if let b = msg["backend"] as? String, !b.isEmpty { backendSummary = b }
            if let range = msg["audio_range"] as? [Double], range.count == 2 {
                liveAudioMin = range[0]
                liveAudioMax = range[1]
            }

            let midiF = msg["midi_f"] as? Double
            let hz = msg["freq_hz"] as? Double
            let noteName = msg["note"] as? String ?? "—"
            let octave = msg["octave"] as? Int
            let cents = msg["cents"] as? Double ?? 0.0
            liveNote = NoteReadout(note: noteName, octave: octave, cents: cents, freqHz: hz, midiF: midiF)

            if let last = livePoints.last, t < last.t - 0.05 {
                livePoints.removeAll(keepingCapacity: true)
            }
            livePoints.append(PitchSample(t: t, midi: midiF))
            if livePoints.count > 18000 {
                livePoints.removeFirst(livePoints.count - 18000)
            }
            livePlayhead = t
            livePlayAnchorT = t
            livePlayAnchorWall = CACurrentMediaTime()

            if liveFollow {
                let span = max(4.0, liveXRange.upperBound - liveXRange.lowerBound)
                liveXRange = MusicMath.centeredFollowRange(playhead: t, span: span)
            }

            if let spec = msg["spectrum"] as? [String: Any],
               let fs = spec["freqs"] as? [Double],
               let ms = spec["mags"] as? [Double] {
                spectrumFreqs = fs
                spectrumMags = ms
            }

        case "live_playhead":
            let t = msg["t"] as? Double ?? 0.0
            isLivePlaying = msg["playing"] as? Bool ?? false
            livePlayhead = t
            livePlayAnchorT = t
            livePlayAnchorWall = CACurrentMediaTime()
            liveNote = readoutAt(t: t, in: livePoints)
            if liveFollow && isLivePlaying {
                let span = max(4.0, liveXRange.upperBound - liveXRange.lowerBound)
                liveXRange = MusicMath.centeredFollowRange(playhead: t, span: span)
            }

        case "live_cleared":
            livePoints.removeAll(keepingCapacity: true)
            livePlayhead = 0
            liveAudioMin = 0
            liveAudioMax = 0
            liveNote = .empty

        case "job_progress":
            if let cid = msg["client_job_id"] as? String {
                guard cid == activeJobToken else { return }
            } else {
                guard jobBusy else { return }
            }
            jobBusy = true
            jobStage = msg["stage"] as? String ?? "working"
            jobPercent = min(100.0, max(0.0, msg["percent"] as? Double ?? 0.0))
            jobMessage = msg["message"] as? String ?? ""

        case "job_cancelled":
            if let cid = msg["client_job_id"] as? String,
               let active = activeJobToken,
               cid != active {
                return
            }
            activeJobToken = nil
            jobBusy = false
            jobStage = "cancelled"
            jobPercent = 0
            jobMessage = "Cancelled"

        case "job_rejected":
            jobMessage = msg["message"] as? String ?? "Job busy"

        case "offline_loaded":
            if let cid = msg["client_job_id"] as? String {
                guard cid == activeJobToken else { return }
            }
            activeJobToken = nil
            jobBusy = false
            jobStage = "ready"
            jobPercent = 100.0
            if let sDict = msg["session"] as? [String: Any],
               let session = parseOfflineSession(sDict) {
                offlineSession = session
                useAcapella = session.useAcapella
                offlinePlaying = false
                offlinePlayhead = 0
                offlinePlayAnchorT = 0
                offlinePlayAnchorWall = CACurrentMediaTime()
                studioFollow = true
                studioXRange = 0.0...min(30.0, max(6.0, session.duration))
                fitYRange(to: session.points, xRange: 0.0...max(1.0, session.duration), into: &studioYRange)
                studioReadout = readoutAt(t: 0.0, in: session.points)
                let srcDesc = session.hasAcapella ? "acapella" : "full mix"
                jobMessage = "\(session.title) · \(String(format: "%.1fs", session.duration)) · \(srcDesc) · \(session.voicedCount) pitch pts"
            }

        case "offline_curve":
            guard var s = offlineSession else { return }
            let pts = parsePoints(tRaw: msg["t"], midiRaw: msg["midi"])
            s.points = pts
            s.useAcapella = msg["use_acapella"] as? Bool ?? useAcapella
            s.duration = msg["duration"] as? Double ?? s.duration
            s.voicedCount = msg["voiced_count"] as? Int ?? s.voicedCount
            offlineSession = s
            useAcapella = s.useAcapella
            studioReadout = readoutAt(t: offlinePlayhead, in: pts)

        case "offline_playhead":
            let t = msg["t"] as? Double ?? 0.0
            offlinePlaying = msg["playing"] as? Bool ?? false
            offlinePlayhead = t
            offlinePlayAnchorT = t
            offlinePlayAnchorWall = CACurrentMediaTime()
            if let pts = offlineSession?.points {
                studioReadout = readoutAt(t: t, in: pts)
                if studioFollow && offlinePlaying {
                    let span = max(4.0, studioXRange.upperBound - studioXRange.lowerBound)
                    studioXRange = MusicMath.centeredFollowRange(playhead: t, span: span)
                }
            }

        case "offline_cleared":
            offlineSession = nil
            offlinePlaying = false
            offlinePlayhead = 0
            studioReadout = .empty

        case "history_updated":
            applyHistoryPayload(msg)

        case "v1_imported":
            applyHistoryPayload(msg)
            if let stats = msg["stats"] as? [String: Any] {
                let imported = stats["imported"] as? Int ?? 0
                jobMessage = "Imported \(imported) song(s) from V1"
            }

        case "health_result":
            isCheckingHealth = false
            if let arr = msg["items"] as? [[String: Any]] {
                healthItems = arr.map { d in
                    HealthItem(
                        name: d["name"] as? String ?? "",
                        category: d["category"] as? String ?? "",
                        status: d["status"] as? String ?? "warn",
                        version: d["version"] as? String ?? "",
                        detail: d["detail"] as? String ?? ""
                    )
                }
            }

        case "update_result", "update_upgraded":
            if let st = msg["status"] as? [String: Any] {
                updateInfo = UpdateInfo(
                    state: st["state"] as? String ?? "up_to_date",
                    summary: st["summary"] as? String ?? "Ready",
                    details: st["details"] as? String ?? "",
                    ytdlpCurrent: st["ytdlp_current"] as? String ?? "",
                    ytdlpLatest: st["ytdlp_latest"] as? String ?? "",
                    ejsCurrent: st["ejs_current"] as? String ?? "",
                    ejsLatest: st["ejs_latest"] as? String ?? ""
                )
            }

        case "app_update_status":
            if let st = msg["status"] as? [String: Any] {
                applyAppUpdateStatus(st)
            }

        case "app_update_ready_to_restart":
            if let st = msg["status"] as? [String: Any] {
                applyAppUpdateStatus(st)
            }
            appUpdateInfo.state = "restarting"
            appUpdateInfo.progress = 100
            showAppUpdatePrompt = true
            Task { @MainActor in
                try? await Task.sleep(nanoseconds: 350_000_000)
                self.shutdown()
                NSApp.terminate(nil)
            }

        case "error_advice":
            activeJobToken = nil
            jobBusy = false
            jobPercent = 0
            let context = msg["context"] as? String ?? "Error"
            let raw = msg["raw"] as? String ?? ""
            if context == "Live Monitor" {
                macCapture.stop()
            }
            if let adv = msg["advice"] as? [String: Any] {
                let issueKey = adv["issue_key"] as? String
                let settingsURL = issueKey == "system_audio_perm"
                    ? "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
                    : nil
                activeErrorAdvice = ErrorAdviceDTO(
                    context: context,
                    title: adv["title"] as? String ?? context,
                    summary: adv["summary"] as? String ?? raw,
                    steps: adv["steps"] as? [String] ?? [],
                    raw: raw,
                    settingsURL: settingsURL
                )
            }

        default:
            break
        }
    }

    private func applyDevicePayload(_ msg: [String: Any]) {
        if let arr = msg["inputs"] as? [[String: Any]] {
            inputDevices = arr.map { d in
                AudioDevice(
                    rawId: d["id"].map { "\($0)" },
                    key: d["key"] as? String ?? "__system__",
                    name: d["name"] as? String ?? "Unknown Input",
                    isSystemAudio: d["is_system_audio"] as? Bool ?? false,
                    isBluetooth: d["is_bluetooth"] as? Bool ?? false
                )
            }
            if !inputDevices.contains(where: { $0.key == selectedInputKey }),
               let first = inputDevices.first {
                selectedInputKey = first.key
            }
        }
        if let arr = msg["outputs"] as? [[String: Any]] {
            outputDevices = arr.map { d in
                AudioDevice(
                    rawId: d["id"].map { "\($0)" },
                    key: d["key"] as? String ?? "default",
                    name: d["name"] as? String ?? "Default Output",
                    isSystemAudio: false,
                    isBluetooth: false
                )
            }
            if !outputDevices.contains(where: { $0.key == selectedOutputKey }),
               let first = outputDevices.first {
                selectedOutputKey = first.key
            }
        }
    }

    private func applyHistoryPayload(_ msg: [String: Any]) {
        if let arr = msg["history"] as? [[String: Any]] {
            history = arr.map { d in
                HistoryItem(
                    entryId: d["entry_id"] as? String ?? "",
                    videoId: d["video_id"] as? String ?? "",
                    url: d["url"] as? String ?? "",
                    title: d["title"] as? String ?? "Untitled",
                    displayLabel: d["display_label"] as? String ?? (d["title"] as? String ?? "Untitled"),
                    clipStart: d["clip_start"] as? Double,
                    clipEnd: d["clip_end"] as? Double,
                    duration: d["duration"] as? Double ?? 0.0,
                    sampleRate: d["sample_rate"] as? Int ?? 44100,
                    hasAcapella: d["has_acapella"] as? Bool ?? false,
                    createdAt: d["created_at"] as? Double ?? 0.0,
                    updatedAt: d["updated_at"] as? Double ?? 0.0
                )
            }
        }
        if let lbl = msg["storage_label"] as? String {
            storageLabel = lbl
        }
    }

    private func applyPrefs(_ prefs: [String: Any]) {
        if let v = prefs["output_volume"] as? Double {
            outputVolume = max(0, min(100, v))
        } else if let v = prefs["output_volume"] as? Int {
            outputVolume = max(0, min(100, Double(v)))
        }
        if let cs = prefs["crepe_sensitivity"] as? Double {
            crepeSensitivity = cs
        } else if let cs = prefs["crepe_sensitivity"] as? Int {
            crepeSensitivity = Double(cs)
        }
        if let sens = prefs["sensitivity"] as? Double {
            sensitivity = max(2.0, min(80.0, sens))
        } else if let sens = prefs["sensitivity"] as? Int {
            sensitivity = max(2.0, min(80.0, Double(sens)))
        }
        if let hp = prefs["bass_reject"] as? Int {
            highpassHz = Double(hp)
        }
        if let aca = prefs["acapella_mode"] as? Bool {
            acapellaMode = aca
            useAcapella = aca
        }
        if let sv = prefs["spectrum_visible"] as? Bool {
            spectrumVisible = sv
        }
        if let lz = prefs["lock_zoom"] as? Bool {
            liveLockZoom = lz
            studioLockZoom = lz
        }
        if let devKey = prefs["device_id"] as? String,
           inputDevices.contains(where: { $0.key == devKey }) {
            selectedInputKey = devKey
        } else if let devName = prefs["device_name"] as? String, !devName.isEmpty,
                  let match = inputDevices.first(where: { $0.name == devName }) {
            selectedInputKey = match.key
        }
        if let outName = prefs["output_device_name"] as? String, !outName.isEmpty,
           let match = outputDevices.first(where: { $0.name == outName }) {
            selectedOutputKey = match.key
        }
        cookiesBrowser = prefs["cookies_browser"] as? String ?? ""
        cookiesFile = prefs["cookies_file"] as? String ?? ""
        ytdlpToken = prefs["ytdlp_token"] as? String ?? ""
        autoUpdateEnabled = prefs["auto_update_enabled"] as? Bool ?? true
        autoCheckAppUpdates = prefs["auto_check_app_updates"] as? Bool ?? true
    }

    private func applyAppUpdateStatus(_ st: [String: Any]) {
        let info = AppUpdateInfo(
            state: st["state"] as? String ?? "idle",
            currentVersion: st["current_version"] as? String ?? appUpdateInfo.currentVersion,
            latestVersion: st["latest_version"] as? String ?? "",
            releaseTag: st["release_tag"] as? String ?? "",
            releaseName: st["release_name"] as? String ?? "",
            releaseNotes: st["release_notes"] as? String ?? "",
            releaseUrl: st["release_url"] as? String ?? appUpdateInfo.releaseUrl,
            assetName: st["asset_name"] as? String ?? "",
            assetSize: st["asset_size"] as? Int ?? 0,
            installMode: st["install_mode"] as? String ?? "macos_app",
            canAutoInstall: st["can_auto_install"] as? Bool ?? false,
            shouldPrompt: st["should_prompt"] as? Bool ?? false,
            progress: st["progress"] as? Double ?? 0,
            downloadedBytes: st["downloaded_bytes"] as? Int ?? 0,
            totalBytes: st["total_bytes"] as? Int ?? 0,
            summary: st["summary"] as? String ?? "",
            details: st["details"] as? String ?? "",
            error: st["error"] as? String ?? ""
        )
        appUpdateInfo = info
        if info.shouldPrompt, !info.latestVersion.isEmpty, info.latestVersion != dismissedPromptVersion {
            showAppUpdatePrompt = true
        }
    }

    private func parsePoints(tRaw: Any?, midiRaw: Any?) -> [PitchSample] {
        guard let ts = tRaw as? [Double], let ms = midiRaw as? [Any] else { return [] }
        let n = min(ts.count, ms.count)
        var out: [PitchSample] = []
        out.reserveCapacity(n)
        for i in 0..<n {
            let m: Double? = (ms[i] as? NSNumber)?.doubleValue
            out.append(PitchSample(t: ts[i], midi: m))
        }
        return out
    }

    private func parseOfflineSession(_ d: [String: Any]) -> OfflineSessionData? {
        let title = d["title"] as? String ?? "Untitled"
        let points = parsePoints(tRaw: d["t"], midiRaw: d["midi"])
        return OfflineSessionData(
            title: title,
            sourceUrl: d["source_url"] as? String ?? "",
            fullMixPath: d["full_mix_path"] as? String ?? "",
            acapellaPath: d["acapella_path"] as? String,
            hasAcapella: d["has_acapella"] as? Bool ?? false,
            hasFullMix: d["has_full_mix"] as? Bool ?? true,
            useAcapella: d["use_acapella"] as? Bool ?? false,
            duration: d["duration"] as? Double ?? 1.0,
            sampleRate: d["sample_rate"] as? Int ?? 44100,
            points: points,
            voicedCount: d["voiced_count"] as? Int ?? 0,
            fromHistory: d["from_history"] as? Bool ?? false,
            crepeSensitivity: d["crepe_sensitivity"] as? Double ?? 0.55,
            canReTrack: d["can_retrack"] as? Bool ?? true
        )
    }

    private func fitYRange(to points: [PitchSample], xRange: ClosedRange<Double>, into yRange: inout ClosedRange<Double>) {
        let voiced = points.compactMap { pt -> Double? in
            guard pt.t >= xRange.lowerBound, pt.t <= xRange.upperBound, let m = pt.midi, m.isFinite else {
                return nil
            }
            return m
        }
        guard let lo = voiced.min(), let hi = voiced.max() else {
            yRange = 45.0...81.0
            return
        }
        let pad = max(4.0, (hi - lo) * 0.16)
        let y0 = max(Double(MusicMath.midiMin), lo - pad)
        let y1 = min(Double(MusicMath.chartMidiMax), hi + pad)
        yRange = y0...max(y0 + 10.0, y1)
    }

    private func readoutAt(t: Double, in points: [PitchSample]) -> NoteReadout {
        guard !points.isEmpty else { return .empty }
        // Binary search closest sample within 0.25s
        var lo = 0
        var hi = points.count - 1
        while lo < hi {
            let mid = (lo + hi) / 2
            if points[mid].t < t {
                lo = mid + 1
            } else {
                hi = mid
            }
        }
        var bestIdx = lo
        if lo > 0 && abs(points[lo - 1].t - t) < abs(points[lo].t - t) {
            bestIdx = lo - 1
        }
        guard abs(points[bestIdx].t - t) <= 0.25, let midi = points[bestIdx].midi else {
            return .empty
        }
        let hz = MusicMath.midiToFrequency(midi)
        return MusicMath.frequencyToNote(hz)
    }

    public func loadDemoShowcaseData() {
        disableBridgeForShowcase = true
        bridgeConnected = true
        crepeReadyText = "CREPE MPS Ready"
        backendSummary = "CoreAudio + CREPE full (MPS)"

        inputDevices = [
            AudioDevice(rawId: "__system__", key: "__system__", name: "System Audio (what your Mac is playing)", isSystemAudio: true, isBluetooth: false),
            AudioDevice(rawId: "0", key: "0", name: "MacBook Pro Microphone", isSystemAudio: false, isBluetooth: false)
        ]
        selectedInputKey = "__system__"

        outputDevices = [
            AudioDevice(rawId: nil, key: "default", name: "Default — External Headphones", isSystemAudio: false, isBluetooth: false),
            AudioDevice(rawId: "1", key: "1", name: "MacBook Pro Speakers", isSystemAudio: false, isBluetooth: false)
        ]
        selectedOutputKey = "default"
        outputVolume = 80

        var livePts: [PitchSample] = []
        for i in 0..<900 {
            let t = Double(i) * 0.02
            let voiced = (i % 150) < 120
            let midi: Double? = voiced ? (61.03 + 4.5 * sin(t * 0.65) + 0.28 * sin(t * 32.0)) : nil
            livePts.append(PitchSample(t: t, midi: midi))
        }
        livePoints = livePts
        livePlayhead = 12.4
        liveAudioMax = 18.0
        liveFollow = true
        liveXRange = MusicMath.centeredFollowRange(playhead: 12.4, span: 16.0)
        liveYRange = 48.0...76.0
        liveNote = NoteReadout(note: "C#4", octave: 4, cents: 3.0, freqHz: 277.2, midiF: 61.03)
        rmsLevel = 0.065
        isRecording = true
        spectrumVisible = true

        var fs: [Double] = []
        var ms: [Double] = []
        for i in 0..<96 {
            let f = 25.0 * pow(8000.0 / 25.0, Double(i) / 95.0)
            let peak = exp(-pow((log10(f) - log10(277.2)) / 0.18, 2.0)) * 52.0
            let h2 = exp(-pow((log10(f) - log10(554.4)) / 0.14, 2.0)) * 38.0
            let h3 = exp(-pow((log10(f) - log10(831.6)) / 0.12, 2.0)) * 28.0
            fs.append(f)
            ms.append(-78.0 + peak + h2 + h3)
        }
        spectrumFreqs = fs
        spectrumMags = ms

        var studioPts: [PitchSample] = []
        for i in 0..<2500 {
            let t = 45.0 + Double(i) * 0.02
            let voiced = (i % 140) < 116
            let midi: Double? = voiced ? (66.0 + 6.0 * sin(t * 0.45) + 0.32 * sin(t * 30.0)) : nil
            studioPts.append(PitchSample(t: t, midi: midi))
        }
        offlineSession = OfflineSessionData(
            title: "[SKETCH A ROSE - USA] LK CỨ TRAO ĐI, CHƯA BAO GIỜ",
            sourceUrl: "https://www.youtube.com/watch?v=6RWCiktXFfI",
            fullMixPath: "/tmp/demo_mix.wav",
            acapellaPath: "/tmp/demo_aca.wav",
            hasAcapella: true,
            hasFullMix: true,
            useAcapella: true,
            duration: 242.0,
            sampleRate: 44100,
            points: studioPts,
            voicedCount: 2070,
            fromHistory: false,
            crepeSensitivity: 0.55,
            canReTrack: true
        )
        offlinePlayhead = 64.5
        studioFollow = true
        studioXRange = MusicMath.centeredFollowRange(playhead: 64.5, span: 28.0)
        studioYRange = 50.0...78.0
        studioReadout = NoteReadout(note: "F#4", octave: 4, cents: -4.0, freqHz: 369.1, midiF: 65.96)
        urlInput = "https://www.youtube.com/watch?v=6RWCiktXFfI"
        clipStart = "0:45"
        clipEnd = "2:00"
        jobMessage = "Ready — [SKETCH A ROSE - USA] · 242.0s · acapella · 2070 pitch pts"

        history = [
            HistoryItem(entryId: "1", videoId: "6RWCiktXFfI", url: "https://www.youtube.com/watch?v=6RWCiktXFfI", title: "[SKETCH A ROSE - USA] LK CỨ TRAO ĐI, CHƯA BAO GIỜ", displayLabel: "", clipStart: 45, clipEnd: 120, duration: 242.0, sampleRate: 44100, hasAcapella: true, createdAt: 0, updatedAt: 0),
            HistoryItem(entryId: "2", videoId: "abc", url: "https://www.youtube.com/watch?v=abc", title: "Dưới Ánh Đèn Sân Khấu — Live Acoustic", displayLabel: "", clipStart: nil, clipEnd: nil, duration: 215.0, sampleRate: 44100, hasAcapella: true, createdAt: 0, updatedAt: 0),
            HistoryItem(entryId: "3", videoId: "def", url: "https://www.youtube.com/watch?v=def", title: "Vocal Warmup Scale C3–C5 (Acapella)", displayLabel: "", clipStart: 10, clipEnd: 75, duration: 65.0, sampleRate: 44100, hasAcapella: true, createdAt: 0, updatedAt: 0),
            HistoryItem(entryId: "4", videoId: "ghi", url: "https://www.youtube.com/watch?v=ghi", title: "Piano Ballad Backing Track", displayLabel: "", clipStart: nil, clipEnd: nil, duration: 198.0, sampleRate: 44100, hasAcapella: false, createdAt: 0, updatedAt: 0)
        ]
        storageLabel = "148.4 MB"

        healthItems = [
            HealthCheckItemCompat.ok("Python Runtime", "3.14.0", "Apple Silicon arm64"),
            HealthCheckItemCompat.ok("CREPE Pitch Tracker", "0.0.22", "Apple Silicon MPS active"),
            HealthCheckItemCompat.ok("Demucs v4 Separation", "4.0.1", "htdemucs cached & ready"),
            HealthCheckItemCompat.ok("yt-dlp & EJS", "2026.02", "Remote solver up to date")
        ]
        updateInfo = UpdateInfo(
            state: "up_to_date",
            summary: "yt-dlp & EJS are up to date",
            details: "yt-dlp 2026.02 · yt-dlp-ejs 0.3.2",
            ytdlpCurrent: "2026.02",
            ytdlpLatest: "2026.02",
            ejsCurrent: "0.3.2",
            ejsLatest: "0.3.2"
        )
    }
}

private enum HealthCheckItemCompat {
    static func ok(_ name: String, _ version: String, _ detail: String) -> HealthItem {
        HealthItem(name: name, category: "core", status: "ok", version: version, detail: detail)
    }
}
