// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "AudioNoteMonitorV2",
    platforms: [
        .macOS(.v26)
    ],
    products: [
        .executable(name: "AudioNoteMonitorV2", targets: ["AudioNoteMonitorV2"])
    ],
    targets: [
        .executableTarget(
            name: "AudioNoteMonitorV2",
            path: "Sources/AudioNoteMonitorV2",
            swiftSettings: [
                .enableUpcomingFeature("StrictConcurrency")
            ]
        )
    ]
)
