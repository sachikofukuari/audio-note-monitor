import SwiftUI

struct TopFloatingNoteHUD: View {
    @Bindable var store: AppStore
    var glassNS: Namespace.ID

    private var readout: NoteReadout { store.activeNoteReadout }
    private var centsAbs: Double { abs(readout.cents) }
    private var inTune: Bool { readout.freqHz != nil && centsAbs <= 15.0 }

    var body: some View {
        VStack(spacing: 8) {
            // Row 1 (TOP): Title + Duration capsule ABOVE the Note HUD
            TimelineView(.animation(minimumInterval: 1.0 / 30.0, paused: !store.isAnimatingPlayback)) { timeline in
                let _ = timeline.date
                let curT = store.displayPlayhead()
                GlassEffectContainer(spacing: 10) {
                    if store.mode == .studio {
                        let session = store.offlineSession
                        HStack(spacing: 8) {
                            Image(systemName: "waveform")
                                .foregroundStyle(AppTheme.roseAccent)
                            Text(session?.title ?? "Song Studio — Ready")
                                .lineLimit(1)
                                .truncationMode(.tail)
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(.white)
                                .frame(maxWidth: 420, alignment: .leading)

                            Divider()
                                .frame(height: 12)

                            if let session {
                                Text("\(MusicMath.formatTimestampPrecise(curT)) / \(MusicMath.formatSeconds(session.duration))")
                                    .font(.caption.monospacedDigit())
                                    .foregroundStyle(Color.white.opacity(0.68))
                                Text("· \(session.voicedCount) pts")
                                    .font(.caption.monospacedDigit())
                                    .foregroundStyle(Color.white.opacity(0.45))
                            } else {
                                Text("0.00 s / 0:00")
                                    .font(.caption.monospacedDigit())
                                    .foregroundStyle(Color.white.opacity(0.45))
                            }
                        }
                        .padding(.horizontal, 16)
                        .padding(.vertical, 6)
                        .glassEffect(.regular, in: .capsule)
                        .glassEffectID("titleDurationPill", in: glassNS)
                    } else {
                        let inputName = store.inputDevices.first(where: { $0.key == store.selectedInputKey })?.name ?? "Live Audio"
                        HStack(spacing: 8) {
                            Image(systemName: store.selectedInputKey == "__system__" ? "speaker.wave.2.fill" : "mic.fill")
                                .foregroundStyle(AppTheme.roseAccent)
                            Text(inputName)
                                .lineLimit(1)
                                .truncationMode(.tail)
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(.white)
                                .frame(maxWidth: 360, alignment: .leading)

                            Divider()
                                .frame(height: 12)

                            Text("\(MusicMath.formatTimestampPrecise(curT)) / \(MusicMath.formatSeconds(store.liveAudioMax))")
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(Color.white.opacity(0.68))
                        }
                        .padding(.horizontal, 16)
                        .padding(.vertical, 6)
                        .glassEffect(.regular, in: .capsule)
                        .glassEffectID("titleDurationPill", in: glassNS)
                    }
                }
            }

            // Row 2: Hero Note / Hz / Cents HUD Capsule (below Title & Duration)
            GlassEffectContainer(spacing: 14) {
                HStack(spacing: 18) {
                    // Centered bold Note readout
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(readout.note)
                            .font(.system(size: 32, weight: .bold, design: .rounded))
                            .foregroundStyle(readout.freqHz == nil ? Color.white.opacity(0.45) : .white)
                            .contentTransition(.numericText())
                            .frame(minWidth: 64, alignment: .center)

                        if let hz = readout.freqHz {
                            Text(String(format: "%.1f Hz", hz))
                                .font(.system(size: 14, weight: .semibold, design: .monospaced))
                                .foregroundStyle(Color.white.opacity(0.72))
                        } else {
                            Text("— Hz")
                                .font(.system(size: 14, weight: .medium, design: .monospaced))
                                .foregroundStyle(Color.white.opacity(0.45))
                        }
                    }

                    Divider()
                        .frame(height: 26)

                    // Cents tuning pill bar (pure vibrancy fill inside the glass capsule — no glass-on-glass)
                    VStack(alignment: .center, spacing: 4) {
                        ZStack {
                            Capsule()
                                .fill(Color.white.opacity(0.12))
                                .frame(width: 96, height: 6)
                            Rectangle()
                                .fill(Color.white.opacity(0.35))
                                .frame(width: 1.5, height: 10)
                            if readout.freqHz != nil {
                                let clamped = max(-50.0, min(50.0, readout.cents))
                                Circle()
                                    .fill(inTune ? AppTheme.emeraldGood : AppTheme.roseAccent)
                                    .frame(width: 10, height: 10)
                                    .offset(x: (clamped / 50.0) * 43.0)
                            }
                        }
                        Text(readout.freqHz == nil ? "Cents" : String(format: "%+.0f ¢", readout.cents))
                            .font(.system(size: 10, weight: .medium, design: .monospaced))
                            .foregroundStyle(inTune ? AppTheme.emeraldGood : .secondary)
                    }

                    if store.mode == .live {
                        Divider()
                            .frame(height: 26)

                        VStack(alignment: .leading, spacing: 4) {
                            let norm = max(0.0, min(1.0, store.rmsLevel * 8.5))
                            ZStack(alignment: .leading) {
                                Capsule()
                                    .fill(Color.white.opacity(0.12))
                                    .frame(width: 56, height: 6)
                                Capsule()
                                    .fill(norm > 0.7 ? AppTheme.roseAccent : AppTheme.emeraldGood)
                                    .frame(width: max(4, 56 * norm), height: 6)
                            }
                            Text(store.isRecording ? "LIVE" : "IDLE")
                                .font(.system(size: 10, weight: .semibold, design: .monospaced))
                                .foregroundStyle(store.isRecording ? AppTheme.roseAccent : .secondary)
                        }
                    }
                }
                .padding(.horizontal, 22)
                .padding(.vertical, 10)
                .glassEffect(.regular, in: .capsule)
                .glassEffectID("noteHUD", in: glassNS)
            }

            if store.mode == .live && store.btWarning {
                GlassEffectContainer(spacing: 8) {
                    Label(
                        "Bluetooth HFP mic mode active — switch Output or use Built-in Mic for studio quality",
                        systemImage: "exclamationmark.triangle.fill"
                    )
                    .font(.caption.weight(.medium))
                    .foregroundStyle(AppTheme.amberWarn)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 6)
                    .glassEffect(.regular, in: .capsule)
                    .glassEffectID("btWarning", in: glassNS)
                }
            }

            if store.mode == .live, let warn = store.liveCaptureWarning, !warn.isEmpty {
                GlassEffectContainer(spacing: 8) {
                    HStack(spacing: 10) {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .foregroundStyle(AppTheme.amberWarn)
                        Text(warn)
                            .font(.caption.weight(.medium))
                            .foregroundStyle(AppTheme.amberWarn)
                            .lineLimit(2)
                        Button("Open Settings") {
                            store.openCapturePrivacySettings()
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 6)
                    .glassEffect(.regular, in: .capsule)
                    .glassEffectID("captureWarning", in: glassNS)
                }
            }
        }
        .padding(.top, 10)
    }
}

struct BottomFloatingControlDock: View {
    @Bindable var store: AppStore
    var glassNS: Namespace.ID

    var body: some View {
        GlassEffectContainer(spacing: 12) {
            if store.mode == .live {
                liveDock
            } else {
                studioDock
            }
        }
        .foregroundStyle(.white)
        .padding(.leading, 18)
        .padding(.trailing, 118)
        .padding(.bottom, 14)
    }

    private var liveDock: some View {
        HStack(spacing: 10) {
            // LEFT: Primary capture action + input source + Acapella/Full Mix
            HStack(spacing: 8) {
                Button {
                    store.toggleLiveMonitor()
                } label: {
                    Label(
                        store.isRecording ? "Stop" : "Start",
                        systemImage: store.isRecording ? "stop.fill" : "mic.fill"
                    )
                    .fontWeight(.semibold)
                    .frame(minWidth: 74)
                }
                .buttonStyle(.glassProminent)
                .tint(AppTheme.roseAccent)
                .glassEffectID("primaryAction", in: glassNS)

                Menu {
                    ForEach(store.inputDevices) { dev in
                        Button {
                            store.switchInputDevice(dev.key)
                        } label: {
                            HStack {
                                Text(dev.name)
                                if dev.key == store.selectedInputKey {
                                    Image(systemName: "checkmark")
                                }
                            }
                        }
                    }
                    Divider()
                    Button("Refresh Devices", systemImage: "arrow.clockwise") {
                        store.refreshDevices()
                    }
                } label: {
                    let currentName = store.inputDevices.first(where: { $0.key == store.selectedInputKey })?.name ?? "Select Input"
                    HStack(spacing: 6) {
                        Image(systemName: store.selectedInputKey == "__system__" ? "speaker.wave.2.fill" : "mic")
                            .foregroundStyle(AppTheme.roseAccent)
                        Text(currentName)
                            .lineLimit(1)
                            .truncationMode(.tail)
                            .frame(maxWidth: 210, alignment: .leading)
                        Image(systemName: "chevron.up.chevron.down")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                }
                .buttonStyle(.glass)
                .glassEffectID("sourceMenu", in: glassNS)

                Button {
                    store.setLiveAcapella(!store.acapellaMode)
                } label: {
                    Label(
                        store.acapellaMode ? "Acapella" : "Full Mix",
                        systemImage: store.acapellaMode ? "person.wave.2.fill" : "music.note.list"
                    )
                }
                .buttonStyle(.glass)
                .glassEffectID("vocalMode", in: glassNS)
            }

            Spacer(minLength: 8)

            // MIDDLE: Play + Follow + Fit All + Lock Scroll
            HStack(spacing: 8) {
                Button {
                    store.toggleLivePlayback()
                } label: {
                    Label(
                        store.isLivePlaying ? "Pause" : "Play",
                        systemImage: store.isLivePlaying ? "pause.fill" : "play.fill"
                    )
                }
                .buttonStyle(.glass)
                .disabled(store.liveAudioMax <= 0.05)
                .glassEffectID("playBtn", in: glassNS)

                viewportUtilities
            }

            Spacer(minLength: 8)

            // RIGHT: Spectrum + Tuning + Clear
            HStack(spacing: 8) {
                Button {
                    withAnimation(.smooth(duration: 0.28)) {
                        store.spectrumVisible.toggle()
                    }
                } label: {
                    Image(systemName: "waveform.path.ecg")
                        .help("Toggle FFT Spectrum")
                }
                .buttonStyle(.glass)
                .glassEffectID("specToggle", in: glassNS)

                Button {
                    store.showTuningPopover.toggle()
                } label: {
                    Image(systemName: "slider.horizontal.3")
                        .help("Noise Gate & Low-Cut")
                }
                .buttonStyle(.glass)
                .popover(isPresented: $store.showTuningPopover, arrowEdge: .top) {
                    liveTuningPopover
                }
                .glassEffectID("tuningBtn", in: glassNS)

                Button(role: .destructive) {
                    store.clearLiveSession()
                } label: {
                    Image(systemName: "trash")
                        .help("Clear Live History")
                }
                .buttonStyle(.glass)
                .glassEffectID("clearBtn", in: glassNS)
            }
        }
        .frame(maxWidth: .infinity)
        .glassEffectID("controlDock", in: glassNS)
    }

    private var studioDock: some View {
        VStack(spacing: 10) {
            if let session = store.offlineSession {
                HStack(spacing: 10) {
                    // LEFT: Acapella / Full Mix pinned left
                    Button {
                        store.toggleOfflineSource(!store.useAcapella)
                    } label: {
                        Label(
                            (session.hasAcapella && store.useAcapella) ? "Acapella" : "Full Mix",
                            systemImage: (session.hasAcapella && store.useAcapella) ? "person.wave.2.fill" : "music.note.list"
                        )
                    }
                    .buttonStyle(.glass)
                    .disabled(!(session.hasAcapella && session.hasFullMix))
                    .glassEffectID("vocalMode", in: glassNS)

                    Spacer(minLength: 12)

                    // MIDDLE: Play + Follow + Fit All + Lock Scroll centered
                    HStack(spacing: 8) {
                        Button {
                            store.toggleOfflinePlayback()
                        } label: {
                            Label(
                                store.offlinePlaying ? "Pause" : "Play",
                                systemImage: store.offlinePlaying ? "pause.fill" : "play.fill"
                            )
                        }
                        .buttonStyle(.glass)
                        .glassEffectID("playBtn", in: glassNS)

                        viewportUtilities
                    }

                    Spacer(minLength: 12)

                    // RIGHT: New Session pinned right
                    Button {
                        store.newStudioSession()
                    } label: {
                        Label("New Session", systemImage: "plus")
                    }
                    .buttonStyle(.glass)
                    .glassEffectID("newSessBtn", in: glassNS)
                }
                .frame(maxWidth: .infinity)
            }

            // Primary Song Studio Source & CREPE Tracking Card (uses vibrancy fills on buttons inside glass card — never glass on glass)
            VStack(spacing: 8) {
                HStack(spacing: 8) {
                    TextField("Paste YouTube / audio URL or drop an audio file…", text: $store.urlInput)
                        .textFieldStyle(.plain)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 7)
                        .background(Color.white.opacity(0.08), in: .capsule)
                        .frame(minWidth: 160)
                        .onSubmit {
                            store.runOfflineUrl()
                        }

                    Button {
                        store.openLocalFilePanel()
                    } label: {
                        Label("Open File…", systemImage: "folder")
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .background(Color.white.opacity(0.14), in: .rect(cornerRadius: 8))
                    }
                    .buttonStyle(.plain)
                    .fixedSize()

                    HStack(spacing: 5) {
                        Text("Clip")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .fixedSize()
                        TextField("0:00", text: $store.clipStart)
                            .textFieldStyle(.plain)
                            .multilineTextAlignment(.center)
                            .frame(width: 46)
                            .padding(.vertical, 5)
                            .background(Color.white.opacity(0.08), in: .capsule)
                        Text("–")
                            .foregroundStyle(.secondary)
                        TextField("end", text: $store.clipEnd)
                            .textFieldStyle(.plain)
                            .multilineTextAlignment(.center)
                            .frame(width: 46)
                            .padding(.vertical, 5)
                            .background(Color.white.opacity(0.08), in: .capsule)
                    }
                    .fixedSize()

                    HStack(spacing: 5) {
                        Text("CREPE")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .fixedSize()
                        Slider(
                            value: Binding(
                                get: { store.crepeSensitivity },
                                set: { store.crepeSensitivity = $0.rounded() }
                            ),
                            in: 5...95
                        )
                        .frame(width: 82)
                        .tint(AppTheme.roseAccent)
                        Text("\(Int(store.crepeSensitivity))%")
                            .font(.caption.monospacedDigit())
                            .frame(width: 34, alignment: .trailing)
                            .fixedSize()
                    }
                    .fixedSize()

                    if store.offlineSession?.canReTrack == true {
                        Button {
                            store.retrackCurrentSession()
                        } label: {
                            Label("Re-Track", systemImage: "waveform.badge.magnifyingglass")
                                .font(.subheadline.weight(.medium))
                                .foregroundStyle(.white)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 6)
                                .background(Color.white.opacity(0.14), in: .rect(cornerRadius: 8))
                        }
                        .buttonStyle(.plain)
                        .fixedSize()
                        .disabled(store.jobBusy)
                    }

                    if store.jobBusy {
                        Button("Cancel", systemImage: "xmark") {
                            store.cancelOfflineJob()
                        }
                        .buttonStyle(.bordered)
                        .fixedSize()
                    } else {
                        Button("Download & Track", systemImage: "arrow.down.circle.fill") {
                            store.runOfflineUrl()
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(AppTheme.roseAccent)
                        .fixedSize()
                        .disabled(store.urlInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                }

                if store.jobBusy || store.jobPercent > 0 && store.jobPercent < 100 {
                    HStack(spacing: 10) {
                        ProgressView(value: min(100, max(0, store.jobPercent)), total: 100)
                            .tint(AppTheme.roseAccent)
                        Text("\(Int(store.jobPercent.rounded()))%")
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.secondary)
                            .frame(width: 36, alignment: .trailing)
                            .fixedSize()
                        Text(store.jobMessage)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                    }
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 12)
            .glassEffect(.regular, in: .rect(cornerRadius: 24))
            .glassEffectID("controlDock", in: glassNS)
        }
    }

    @ViewBuilder
    private var viewportUtilities: some View {
        Button {
            if store.activeFollow {
                store.activeFollow = false
            } else {
                store.jumpToFollow()
            }
        } label: {
            Label(
                "Follow",
                systemImage: store.activeFollow ? "scope" : "arrow.forward.to.line"
            )
        }
        .buttonStyle(.glass)
        .opacity(store.activeFollow ? 1.0 : 0.72)

        Button("Fit All") {
            store.fitAll()
        }
        .buttonStyle(.glass)

        Button {
            store.activeLockZoom.toggle()
        } label: {
            Label("Lock Scroll", systemImage: store.activeLockZoom ? "lock.fill" : "lock.open")
                .help("Lock Vertical Pitch Range")
        }
        .buttonStyle(.glass)
        .opacity(store.activeLockZoom ? 1.0 : 0.78)
    }

    private var liveTuningPopover: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Live Signal Conditioning")
                .font(.headline)

            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("Noise Gate")
                    Spacer()
                    Text("\(Int(store.sensitivity))")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                }
                Slider(
                    value: Binding(
                        get: { store.sensitivity },
                        set: { store.setLiveSensitivity($0.rounded()) }
                    ),
                    in: 2...80
                )
                .tint(AppTheme.roseAccent)
            }

            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("Low-Cut Highpass")
                    Spacer()
                    Text("\(Int(store.highpassHz)) Hz")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                }
                Slider(
                    value: Binding(
                        get: { store.highpassHz },
                        set: { store.setLiveHighpass(($0 / 5.0).rounded() * 5.0) }
                    ),
                    in: 0...250
                )
                .tint(AppTheme.roseAccent)
            }

            Text("Engine: \(store.backendSummary) · \(store.crepeReadyText)")
                .font(.caption2)
                .foregroundStyle(.secondary)
        }
        .padding(16)
        .frame(width: 270)
    }
}
