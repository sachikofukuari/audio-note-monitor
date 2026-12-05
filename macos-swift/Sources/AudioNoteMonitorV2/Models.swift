import Foundation

public enum AppMode: String, CaseIterable, Identifiable, Sendable {
    case live = "Live Monitor"
    case studio = "Song Studio"

    public var id: String { rawValue }
}

public struct NoteReadout: Equatable, Sendable {
    public var note: String
    public var octave: Int?
    public var cents: Double
    public var freqHz: Double?
    public var midiF: Double?

    public static let empty = NoteReadout(
        note: "—",
        octave: nil,
        cents: 0,
        freqHz: nil,
        midiF: nil
    )
}

public struct PitchSample: Sendable {
    public var t: Double
    public var midi: Double?

    public init(t: Double, midi: Double?) {
        self.t = t
        self.midi = midi
    }
}

public struct AudioDevice: Identifiable, Hashable, Sendable {
    public var id: String { key }
    public var rawId: String?
    public var key: String
    public var name: String
    public var isSystemAudio: Bool
    public var isBluetooth: Bool
}

public struct HistoryItem: Identifiable, Hashable, Sendable {
    public var id: String { entryId }
    public var entryId: String
    public var videoId: String
    public var url: String
    public var title: String
    public var displayLabel: String
    public var clipStart: Double?
    public var clipEnd: Double?
    public var duration: Double
    public var sampleRate: Int
    public var hasAcapella: Bool
    public var createdAt: Double
    public var updatedAt: Double
}

public struct OfflineSessionData: Sendable {
    public var title: String
    public var sourceUrl: String
    public var fullMixPath: String
    public var acapellaPath: String?
    public var hasAcapella: Bool
    public var hasFullMix: Bool
    public var useAcapella: Bool
    public var duration: Double
    public var sampleRate: Int
    public var points: [PitchSample]
    public var voicedCount: Int
    public var fromHistory: Bool
    public var crepeSensitivity: Double
    public var canReTrack: Bool
}

public struct HealthItem: Identifiable, Hashable, Sendable {
    public var id: String { "\(category)-\(name)" }
    public var name: String
    public var category: String
    public var status: String
    public var version: String
    public var detail: String
}

public struct UpdateInfo: Equatable, Sendable {
    public var state: String
    public var summary: String
    public var details: String
    public var ytdlpCurrent: String
    public var ytdlpLatest: String
    public var ejsCurrent: String
    public var ejsLatest: String

    public static let initial = UpdateInfo(
        state: "checking",
        summary: "Checking tools…",
        details: "",
        ytdlpCurrent: "",
        ytdlpLatest: "",
        ejsCurrent: "",
        ejsLatest: ""
    )
}

public struct AppUpdateInfo: Equatable, Sendable {
    public var state: String
    public var currentVersion: String
    public var latestVersion: String
    public var releaseTag: String
    public var releaseName: String
    public var releaseNotes: String
    public var releaseUrl: String
    public var assetName: String
    public var assetSize: Int
    public var installMode: String
    public var canAutoInstall: Bool
    public var shouldPrompt: Bool
    public var progress: Double
    public var downloadedBytes: Int
    public var totalBytes: Int
    public var summary: String
    public var details: String
    public var error: String

    public static let initial = AppUpdateInfo(
        state: "idle",
        currentVersion: "1.1.2",
        latestVersion: "",
        releaseTag: "",
        releaseName: "",
        releaseNotes: "",
        releaseUrl: "https://github.com/sachikofukuari/audio-note-monitor/releases",
        assetName: "",
        assetSize: 0,
        installMode: "macos_app",
        canAutoInstall: true,
        shouldPrompt: false,
        progress: 0,
        downloadedBytes: 0,
        totalBytes: 0,
        summary: "v1.1.2",
        details: "",
        error: ""
    )
}

public struct ErrorAdviceDTO: Identifiable, Equatable, Sendable {
    public var id = UUID()
    public var context: String
    public var title: String
    public var summary: String
    public var steps: [String]
    public var raw: String
    public var settingsURL: String? = nil
}
