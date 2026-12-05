import AppKit
import AVFoundation
import AudioToolbox
import CoreAudio
import Darwin
import Foundation

public enum CaptureWarningKind: String, Sendable {
    case microphone
    case systemAudio
}

public struct CaptureSessionConfig: Sendable {
    public let socketPath: String
    public let sampleRate: Int
    public let channels: Int
}

public enum MacCaptureError: LocalizedError, Sendable {
    case microphoneDenied
    case deviceNotFound(String)
    case coreAudioFailed(String, OSStatus)
    case socketFailed(String)

    public var errorDescription: String? {
        switch self {
        case .microphoneDenied:
            return "Microphone permission is turned off for Audio Note Monitor."
        case .deviceNotFound(let name):
            return "Could not find audio input device '\(name)'."
        case .coreAudioFailed(let op, let status):
            return "\(op) failed (OSStatus \(status))."
        case .socketFailed(let detail):
            return "Audio stream socket setup failed: \(detail)"
        }
    }
}

public final class MacLiveAudioCapture: @unchecked Sendable {
    private let lock = NSLock()
    private let ioQueue = DispatchQueue(label: "com.audionotemonitor.live.coreaudio", qos: .userInteractive)
    private let drainQueue = DispatchQueue(label: "com.audionotemonitor.live.socket", qos: .userInitiated)
    private let watchdogQueue = DispatchQueue(label: "com.audionotemonitor.live.watchdog", qos: .utility)
    private let dataSemaphore = DispatchSemaphore(value: 0)

    private var seq: UInt64 = 0
    private var activeSessionID: UInt64 = 0
    private var isRunning = false
    private var serverFD: Int32 = -1
    private var clientFD: Int32 = -1
    private var socketPath: String = ""
    private var pendingChunks: [Data] = []
    private var tapID: AudioObjectID = AudioObjectID(kAudioObjectUnknown)
    private var aggregateID: AudioObjectID = AudioObjectID(kAudioObjectUnknown)
    private var captureDeviceID: AudioObjectID = AudioObjectID(kAudioObjectUnknown)
    private var ioProcID: AudioDeviceIOProcID?
    private var targetChannels: Int = 1

    private var callbackCount: UInt64 = 0
    private var maxAbsSample: Float = 0
    private var startedAt: Date = .distantPast
    private var isSystemAudio = false
    private var lastWarningMessage: String?
    private var warningHandler: (@Sendable (String?, CaptureWarningKind?) -> Void)?
    private var watchdogTimer: DispatchSourceTimer?

    public init() {}

    deinit {
        stop()
    }

    public static func ensureMicrophoneAccess() async -> Bool {
        let status = AVCaptureDevice.authorizationStatus(for: .audio)
        switch status {
        case .authorized:
            return true
        case .notDetermined:
            return await AVCaptureDevice.requestAccess(for: .audio)
        case .denied, .restricted:
            return false
        @unknown default:
            return false
        }
    }

    @MainActor
    public static func openSystemSettings(for kind: CaptureWarningKind) {
        let raw = kind == .microphone
            ? "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"
            : "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
        if let url = URL(string: raw) {
            NSWorkspace.shared.open(url)
        }
    }

    public func start(
        deviceKey: String,
        deviceName: String,
        onWarning: (@Sendable (String?, CaptureWarningKind?) -> Void)? = nil
    ) throws -> CaptureSessionConfig {
        stop()

        let wantSystem = (deviceKey == "__system__" || deviceKey == "system_audio")
        let (sockPath, boundServerFD, sessionID) = try createUnixSocketServer()

        var createdTap = AudioObjectID(kAudioObjectUnknown)
        var createdAgg = AudioObjectID(kAudioObjectUnknown)
        var deviceToRun = AudioObjectID(kAudioObjectUnknown)
        var outRate = 48000
        var outChannels = 1

        do {
            if wantSystem {
                let (tap, agg, sr, ch) = try setupSystemAudioTap()
                createdTap = tap
                createdAgg = agg
                deviceToRun = agg
                outRate = sr
                outChannels = ch
            } else {
                guard let micDev = Self.resolveInputDevice(named: deviceName) else {
                    throw MacCaptureError.deviceNotFound(deviceName.isEmpty ? "Default Input" : deviceName)
                }
                let inCh = max(1, Self.inputChannelCount(micDev))
                let sr = Self.nominalSampleRate(micDev)
                deviceToRun = micDev
                outRate = sr > 0 ? Int(sr.rounded()) : 48000
                outChannels = min(2, inCh)
            }

            lock.lock()
            self.activeSessionID = sessionID
            self.isRunning = true
            self.tapID = createdTap
            self.aggregateID = createdAgg
            self.captureDeviceID = deviceToRun
            self.targetChannels = outChannels
            self.callbackCount = 0
            self.maxAbsSample = 0
            self.startedAt = Date()
            self.isSystemAudio = wantSystem
            self.lastWarningMessage = nil
            self.warningHandler = onWarning
            lock.unlock()

            var procID: AudioDeviceIOProcID?
            let chForCallback = outChannels
            let createStatus = AudioDeviceCreateIOProcIDWithBlock(&procID, deviceToRun, ioQueue) {
                [weak self] _, inInputData, _, _, _ in
                self?.handleAudioInput(inInputData, targetChannels: chForCallback, sessionID: sessionID)
            }
            guard createStatus == noErr, let procID else {
                throw MacCaptureError.coreAudioFailed("AudioDeviceCreateIOProcIDWithBlock", createStatus)
            }

            lock.lock()
            self.ioProcID = procID
            lock.unlock()

            let startStatus = AudioDeviceStart(deviceToRun, procID)
            guard startStatus == noErr else {
                throw MacCaptureError.coreAudioFailed("AudioDeviceStart", startStatus)
            }

            startSocketDrainLoop(sessionID: sessionID, serverFD: boundServerFD)
            startWatchdogTimer(sessionID: sessionID)

            return CaptureSessionConfig(
                socketPath: sockPath,
                sampleRate: max(8000, outRate),
                channels: outChannels
            )
        } catch {
            stop()
            throw error
        }
    }

    public func stop() {
        let timerToCancel: DispatchSourceTimer?
        let procToStop: AudioDeviceIOProcID?
        let devToStop: AudioObjectID
        let aggToDestroy: AudioObjectID
        let tapToDestroy: AudioObjectID
        let cFD: Int32
        let sFD: Int32
        let pathToUnlink: String

        lock.lock()
        isRunning = false
        activeSessionID = 0
        timerToCancel = watchdogTimer
        watchdogTimer = nil
        procToStop = ioProcID
        ioProcID = nil
        devToStop = captureDeviceID
        captureDeviceID = AudioObjectID(kAudioObjectUnknown)
        aggToDestroy = aggregateID
        aggregateID = AudioObjectID(kAudioObjectUnknown)
        tapToDestroy = tapID
        tapID = AudioObjectID(kAudioObjectUnknown)
        cFD = clientFD
        clientFD = -1
        sFD = serverFD
        serverFD = -1
        pathToUnlink = socketPath
        socketPath = ""
        pendingChunks.removeAll(keepingCapacity: false)
        warningHandler = nil
        lastWarningMessage = nil
        lock.unlock()

        dataSemaphore.signal()
        timerToCancel?.cancel()

        if let proc = procToStop, devToStop != kAudioObjectUnknown {
            AudioDeviceStop(devToStop, proc)
            AudioDeviceDestroyIOProcID(devToStop, proc)
        }
        if aggToDestroy != kAudioObjectUnknown {
            AudioHardwareDestroyAggregateDevice(aggToDestroy)
        }
        if tapToDestroy != kAudioObjectUnknown {
            AudioHardwareDestroyProcessTap(tapToDestroy)
        }
        if cFD >= 0 {
            Darwin.close(cFD)
        }
        if sFD >= 0 {
            Darwin.close(sFD)
        }
        if !pathToUnlink.isEmpty {
            Darwin.unlink(pathToUnlink)
        }
    }

    // MARK: - Unix Domain Socket Transport

    private func createUnixSocketServer() throws -> (path: String, fd: Int32, sessionID: UInt64) {
        let fd = Darwin.socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else {
            throw MacCaptureError.socketFailed("socket() errno=\(errno)")
        }

        lock.lock()
        seq &+= 1
        let curSeq = seq
        lock.unlock()

        let path = "/tmp/anm2_pcm_\(ProcessInfo.processInfo.processIdentifier)_\(curSeq).sock"
        Darwin.unlink(path)

        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let utf8 = Array(path.utf8)
        guard utf8.count < MemoryLayout.size(ofValue: addr.sun_path) else {
            Darwin.close(fd)
            throw MacCaptureError.socketFailed("Socket path too long")
        }
        withUnsafeMutableBytes(of: &addr.sun_path) { buf in
            buf.initializeMemory(as: UInt8.self, repeating: 0)
            for (idx, byte) in utf8.enumerated() {
                buf[idx] = byte
            }
        }

        let bindRes = withUnsafePointer(to: &addr) { ptr in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { saPtr in
                Darwin.bind(fd, saPtr, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard bindRes == 0 else {
            let err = errno
            Darwin.close(fd)
            throw MacCaptureError.socketFailed("bind() errno=\(err)")
        }

        _ = Darwin.chmod(path, 0o600)

        guard Darwin.listen(fd, 1) == 0 else {
            let err = errno
            Darwin.close(fd)
            Darwin.unlink(path)
            throw MacCaptureError.socketFailed("listen() errno=\(err)")
        }

        lock.lock()
        self.serverFD = fd
        self.socketPath = path
        lock.unlock()
        return (path, fd, curSeq)
    }

    private func startSocketDrainLoop(sessionID: UInt64, serverFD initialServerFD: Int32) {
        guard initialServerFD >= 0 else { return }
        drainQueue.async { [weak self] in
            guard let self else { return }
            var acceptedFD: Int32 = -1
            while self.isActiveSession(sessionID) {
                var pfd = pollfd(fd: initialServerFD, events: Int16(POLLIN), revents: 0)
                let rc = Darwin.poll(&pfd, 1, 100)
                if rc < 0 {
                    if errno == EINTR { continue }
                    return
                }
                if rc == 0 { continue }
                if (pfd.revents & Int16(POLLNVAL | POLLERR)) != 0 { return }
                if (pfd.revents & Int16(POLLIN)) != 0 {
                    let c = Darwin.accept(initialServerFD, nil, nil)
                    if c >= 0 {
                        acceptedFD = c
                        break
                    }
                    if errno == EINTR || errno == EAGAIN { continue }
                    return
                }
            }

            guard acceptedFD >= 0 else { return }
            var noSigPipe: Int32 = 1
            _ = Darwin.setsockopt(
                acceptedFD,
                SOL_SOCKET,
                SO_NOSIGPIPE,
                &noSigPipe,
                socklen_t(MemoryLayout<Int32>.size)
            )

            self.lock.lock()
            let stillActive = self.isRunning && self.activeSessionID == sessionID
            if stillActive {
                self.clientFD = acceptedFD
            }
            self.lock.unlock()

            guard stillActive else {
                Darwin.close(acceptedFD)
                return
            }

            while self.isActiveSession(sessionID) {
                _ = self.dataSemaphore.wait(timeout: .now() + 0.1)
                if !self.isActiveSession(sessionID) { break }

                self.lock.lock()
                guard self.isRunning && self.activeSessionID == sessionID else {
                    self.lock.unlock()
                    break
                }
                let batch = self.pendingChunks
                self.pendingChunks.removeAll(keepingCapacity: true)
                self.lock.unlock()

                for chunk in batch {
                    if !self.isActiveSession(sessionID) { return }
                    if !Self.writeAll(fd: acceptedFD, data: chunk) {
                        return
                    }
                }
            }
        }
    }

    private func isActiveSession(_ sessionID: UInt64) -> Bool {
        lock.lock()
        let v = isRunning && activeSessionID == sessionID
        lock.unlock()
        return v
    }

    private static func writeAll(fd: Int32, data: Data) -> Bool {
        data.withUnsafeBytes { raw in
            guard let base = raw.baseAddress else { return true }
            var written = 0
            let total = raw.count
            while written < total {
                let n = Darwin.write(fd, base.advanced(by: written), total - written)
                if n < 0 {
                    if errno == EINTR { continue }
                    return false
                }
                if n == 0 { return false }
                written += n
            }
            return true
        }
    }

    // MARK: - CoreAudio Buffer Processing & Watchdog

    private func handleAudioInput(_ inInputData: UnsafePointer<AudioBufferList>, targetChannels: Int, sessionID: UInt64) {
        var encoded: [Data] = []
        var peak: Float = 0

        let abl = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: inInputData))

        if targetChannels == 2,
           abl.count >= 2,
           let d0 = abl[0].mData, abl[0].mDataByteSize > 0, abl[0].mNumberChannels == 1,
           let d1 = abl[1].mData, abl[1].mDataByteSize > 0 {
            let frames = min(
                Int(abl[0].mDataByteSize) / MemoryLayout<Float>.size,
                Int(abl[1].mDataByteSize) / MemoryLayout<Float>.size
            )
            if frames > 0 {
                let s0 = d0.assumingMemoryBound(to: Float.self)
                let s1 = d1.assumingMemoryBound(to: Float.self)
                var stereo = [Float](repeating: 0, count: frames * 2)
                for i in 0..<frames {
                    let a = s0[i]
                    let b = s1[i]
                    stereo[i * 2] = a
                    stereo[i * 2 + 1] = b
                    let m = max(abs(a), abs(b))
                    if m > peak { peak = m }
                }
                stereo.withUnsafeBytes { raw in
                    encoded.append(Data(bytes: raw.baseAddress!, count: raw.count))
                }
            }
        } else {
            for buffer in abl {
                guard let mData = buffer.mData, buffer.mDataByteSize > 0 else { continue }
                let ch = max(1, Int(buffer.mNumberChannels))
                let floatCount = Int(buffer.mDataByteSize) / MemoryLayout<Float>.size
                guard floatCount > 0 else { continue }
                let src = mData.assumingMemoryBound(to: Float.self)

                for i in 0..<floatCount {
                    let a = abs(src[i])
                    if a > peak { peak = a }
                }

                if ch == targetChannels {
                    encoded.append(Data(bytes: mData, count: Int(buffer.mDataByteSize)))
                } else if targetChannels == 1 {
                    let frames = floatCount / ch
                    guard frames > 0 else { continue }
                    var mono = [Float](repeating: 0, count: frames)
                    let invCh = 1.0 / Float(ch)
                    for i in 0..<frames {
                        var sum: Float = 0
                        let base = i * ch
                        for c in 0..<ch {
                            sum += src[base + c]
                        }
                        mono[i] = sum * invCh
                    }
                    mono.withUnsafeBytes { raw in
                        encoded.append(Data(bytes: raw.baseAddress!, count: raw.count))
                    }
                } else {
                    let frames = ch == 1 ? floatCount : (floatCount / ch)
                    guard frames > 0 else { continue }
                    var stereo = [Float](repeating: 0, count: frames * 2)
                    if ch == 1 {
                        for i in 0..<frames {
                            let s = src[i]
                            stereo[i * 2] = s
                            stereo[i * 2 + 1] = s
                        }
                    } else {
                        for i in 0..<frames {
                            let base = i * ch
                            stereo[i * 2] = src[base]
                            stereo[i * 2 + 1] = src[base + 1]
                        }
                    }
                    stereo.withUnsafeBytes { raw in
                        encoded.append(Data(bytes: raw.baseAddress!, count: raw.count))
                    }
                }
            }
        }

        lock.lock()
        let active = isRunning && activeSessionID == sessionID
        if active {
            callbackCount &+= 1
            if peak > maxAbsSample { maxAbsSample = peak }
            for item in encoded where !item.isEmpty {
                if pendingChunks.count >= 32 {
                    pendingChunks.removeFirst(pendingChunks.count - 31)
                }
                pendingChunks.append(item)
            }
        }
        lock.unlock()

        if active && !encoded.isEmpty {
            dataSemaphore.signal()
        }
    }

    private func startWatchdogTimer(sessionID: UInt64) {
        let timer = DispatchSource.makeTimerSource(queue: watchdogQueue)
        timer.schedule(deadline: .now() + 1.0, repeating: 1.0)
        timer.setEventHandler { [weak self] in
            self?.evaluateSignalHealth(sessionID: sessionID)
        }
        lock.lock()
        self.watchdogTimer = timer
        lock.unlock()
        timer.resume()
    }

    private func evaluateSignalHealth(sessionID: UInt64) {
        var handler: (@Sendable (String?, CaptureWarningKind?) -> Void)?
        var msgToSend: String?
        var kindToSend: CaptureWarningKind?
        var shouldEmit = false

        lock.lock()
        if !isRunning || activeSessionID != sessionID {
            lock.unlock()
            return
        }
        let elapsed = Date().timeIntervalSince(startedAt)
        let threshold: Float = isSystemAudio ? 1e-6 : 1e-7
        let gotSignal = callbackCount > 0 && maxAbsSample >= threshold
        let kind: CaptureWarningKind = isSystemAudio ? .systemAudio : .microphone

        var desiredWarning: String?
        if gotSignal {
            desiredWarning = nil
        } else if isSystemAudio {
            if callbackCount == 0 && elapsed >= 2.0 {
                desiredWarning = "System Audio permission needed — allow Audio Note Monitor in System Settings → Privacy & Security → Screen & System Audio Recording (System Audio Recording Only)."
            } else if elapsed >= 3.0 {
                desiredWarning = "No system audio signal detected yet — play audio on your Mac or allow Audio Note Monitor under System Settings → Privacy & Security → Screen & System Audio Recording."
            }
        } else if elapsed >= 2.0 {
            desiredWarning = "Microphone is sending silence — check hardware mute or allow Audio Note Monitor in System Settings → Privacy & Security → Microphone."
        }

        if (desiredWarning != nil || lastWarningMessage != nil), desiredWarning != lastWarningMessage {
            lastWarningMessage = desiredWarning
            handler = warningHandler
            msgToSend = desiredWarning
            kindToSend = desiredWarning == nil ? nil : kind
            shouldEmit = true
        }
        lock.unlock()

        if shouldEmit, let handler {
            handler(msgToSend, kindToSend)
        }
    }

    // MARK: - CoreAudio Helpers

    private func setupSystemAudioTap() throws -> (tap: AudioObjectID, aggregate: AudioObjectID, sampleRate: Int, channels: Int) {
        let uuid = UUID()
        let desc = CATapDescription(stereoGlobalTapButExcludeProcesses: [])
        desc.uuid = uuid
        desc.name = "AudioNoteMonitorTap"
        desc.isPrivate = true
        desc.muteBehavior = .unmuted

        var tapID = AudioObjectID(kAudioObjectUnknown)
        var status = AudioHardwareCreateProcessTap(desc, &tapID)
        guard status == noErr else {
            throw MacCaptureError.coreAudioFailed("AudioHardwareCreateProcessTap", status)
        }

        var asbd = AudioStreamBasicDescription()
        var asbdSize = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        var fmtAddr = AudioObjectPropertyAddress(
            mSelector: kAudioTapPropertyFormat,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        status = AudioObjectGetPropertyData(tapID, &fmtAddr, 0, nil, &asbdSize, &asbd)
        guard status == noErr else {
            AudioHardwareDestroyProcessTap(tapID)
            throw MacCaptureError.coreAudioFailed("Get tap format", status)
        }

        let rate = asbd.mSampleRate > 0 ? Int(asbd.mSampleRate.rounded()) : 48000
        let channels = asbd.mChannelsPerFrame >= 2 ? 2 : 1

        var aggDesc: [String: Any] = [
            kAudioAggregateDeviceNameKey: "AudioNoteMonitorAggregate",
            kAudioAggregateDeviceUIDKey: "com.audionotemonitor.agg.\(uuid.uuidString)",
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceTapAutoStartKey: true,
            kAudioAggregateDeviceTapListKey: [
                [
                    kAudioSubTapUIDKey: uuid.uuidString,
                    kAudioSubTapDriftCompensationKey: true,
                ] as [String: Any],
            ],
        ]

        if let outDev = Self.defaultOutputDeviceID(),
           let outUID = Self.deviceUID(outDev) {
            aggDesc[kAudioAggregateDeviceMainSubDeviceKey] = outUID
            aggDesc[kAudioAggregateDeviceSubDeviceListKey] = [
                [kAudioSubDeviceUIDKey: outUID] as [String: Any],
            ]
            aggDesc[kAudioAggregateDeviceIsStackedKey] = false
        }

        var aggID = AudioObjectID(kAudioObjectUnknown)
        status = AudioHardwareCreateAggregateDevice(aggDesc as CFDictionary, &aggID)
        if status != noErr {
            aggDesc.removeValue(forKey: kAudioAggregateDeviceMainSubDeviceKey)
            aggDesc.removeValue(forKey: kAudioAggregateDeviceSubDeviceListKey)
            aggDesc.removeValue(forKey: kAudioAggregateDeviceIsStackedKey)
            status = AudioHardwareCreateAggregateDevice(aggDesc as CFDictionary, &aggID)
        }
        guard status == noErr else {
            AudioHardwareDestroyProcessTap(tapID)
            throw MacCaptureError.coreAudioFailed("AudioHardwareCreateAggregateDevice", status)
        }
        return (tapID, aggID, rate, channels)
    }

    private static func defaultOutputDeviceID() -> AudioDeviceID? {
        var devID = AudioDeviceID(kAudioObjectUnknown)
        var size = UInt32(MemoryLayout<AudioDeviceID>.size)
        var addr = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDefaultOutputDevice,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        let st = AudioObjectGetPropertyData(
            AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &devID
        )
        return (st == noErr && devID != kAudioObjectUnknown) ? devID : nil
    }

    private static func defaultInputDeviceID() -> AudioDeviceID? {
        var devID = AudioDeviceID(kAudioObjectUnknown)
        var size = UInt32(MemoryLayout<AudioDeviceID>.size)
        var addr = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDefaultInputDevice,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        let st = AudioObjectGetPropertyData(
            AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &devID
        )
        return (st == noErr && devID != kAudioObjectUnknown) ? devID : nil
    }

    private static func deviceUID(_ deviceID: AudioDeviceID) -> String? {
        var addr = AudioObjectPropertyAddress(
            mSelector: kAudioDevicePropertyDeviceUID,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var cfUID: Unmanaged<CFString>?
        var size = UInt32(MemoryLayout<CFString?>.size)
        let st = AudioObjectGetPropertyData(deviceID, &addr, 0, nil, &size, &cfUID)
        guard st == noErr, let cf = cfUID?.takeRetainedValue() else { return nil }
        return cf as String
    }

    private static func deviceName(_ deviceID: AudioDeviceID) -> String? {
        var addr = AudioObjectPropertyAddress(
            mSelector: kAudioObjectPropertyName,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var cfName: Unmanaged<CFString>?
        var size = UInt32(MemoryLayout<CFString?>.size)
        let st = AudioObjectGetPropertyData(deviceID, &addr, 0, nil, &size, &cfName)
        guard st == noErr, let cf = cfName?.takeRetainedValue() else { return nil }
        return cf as String
    }

    private static func inputChannelCount(_ deviceID: AudioDeviceID) -> Int {
        var cfgSize: UInt32 = 0
        var addr = AudioObjectPropertyAddress(
            mSelector: kAudioDevicePropertyStreamConfiguration,
            mScope: kAudioObjectPropertyScopeInput,
            mElement: kAudioObjectPropertyElementMain
        )
        guard AudioObjectGetPropertyDataSize(deviceID, &addr, 0, nil, &cfgSize) == noErr,
              cfgSize > 0 else {
            return 0
        }
        let raw = UnsafeMutableRawPointer.allocate(
            byteCount: Int(cfgSize),
            alignment: MemoryLayout<AudioBufferList>.alignment
        )
        defer { raw.deallocate() }
        guard AudioObjectGetPropertyData(deviceID, &addr, 0, nil, &cfgSize, raw) == noErr else {
            return 0
        }
        let abl = UnsafeMutableAudioBufferListPointer(raw.assumingMemoryBound(to: AudioBufferList.self))
        return abl.reduce(0) { $0 + Int($1.mNumberChannels) }
    }

    private static func nominalSampleRate(_ deviceID: AudioDeviceID) -> Double {
        var sr: Float64 = 48000
        var size = UInt32(MemoryLayout<Float64>.size)
        var addr = AudioObjectPropertyAddress(
            mSelector: kAudioDevicePropertyNominalSampleRate,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        guard AudioObjectGetPropertyData(deviceID, &addr, 0, nil, &size, &sr) == noErr else {
            return 48000
        }
        return sr
    }

    private static func resolveInputDevice(named wantName: String) -> AudioDeviceID? {
        var size: UInt32 = 0
        var addr = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDevices,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        guard AudioObjectGetPropertyDataSize(
            AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size
        ) == noErr, size > 0 else {
            return defaultInputDeviceID()
        }

        let count = Int(size) / MemoryLayout<AudioDeviceID>.size
        var devs = [AudioDeviceID](repeating: 0, count: count)
        guard AudioObjectGetPropertyData(
            AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &devs
        ) == noErr else {
            return defaultInputDeviceID()
        }

        let cleanWant = wantName
            .replacingOccurrences(of: "  [Core Audio]", with: "")
            .components(separatedBy: "  [")
            .first?
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased() ?? ""

        let candidates: [(AudioDeviceID, String)] = devs.compactMap { devID in
            guard inputChannelCount(devID) > 0, let nm = deviceName(devID) else {
                return nil
            }
            return (devID, nm)
        }

        if !cleanWant.isEmpty {
            if let exact = candidates.first(where: { $0.1.lowercased() == cleanWant }) {
                return exact.0
            }
            if let fuzzy = candidates.first(where: {
                let low = $0.1.lowercased()
                return low.contains(cleanWant) || cleanWant.contains(low)
            }) {
                return fuzzy.0
            }
        }
        return defaultInputDeviceID() ?? candidates.first?.0
    }
}
