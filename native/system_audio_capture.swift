// system_audio_capture.swift
// Captures macOS system audio via Core Audio process taps (macOS 14.2+)
// stdout: continuous f32le mono PCM
// stderr: "READY sample_rate=<Hz> channels=1 format=f32le" then logs

import Foundation
import CoreAudio
import AudioToolbox
import Darwin

enum CaptureError: Error, CustomStringConvertible {
    case osStatus(String, OSStatus)
    case message(String)
    var description: String {
        switch self {
        case .osStatus(let what, let status): return "\(what) failed (OSStatus \(status))"
        case .message(let msg): return msg
        }
    }
}

func log(_ msg: String) {
    fputs(msg + "\n", stderr)
    fflush(stderr)
}

func defaultOutputDeviceID() throws -> AudioDeviceID {
    var deviceID = AudioDeviceID(kAudioObjectUnknown)
    var size = UInt32(MemoryLayout<AudioDeviceID>.size)
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioHardwarePropertyDefaultOutputDevice,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    let status = AudioObjectGetPropertyData(
        AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size, &deviceID
    )
    guard status == noErr, deviceID != kAudioObjectUnknown else {
        throw CaptureError.osStatus("Get default output device", status)
    }
    return deviceID
}

func deviceUID(_ deviceID: AudioDeviceID) throws -> String {
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioDevicePropertyDeviceUID,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    var cfUID: Unmanaged<CFString>?
    var size = UInt32(MemoryLayout<CFString?>.size)
    let status = withUnsafeMutablePointer(to: &cfUID) { ptr in
        AudioObjectGetPropertyData(deviceID, &address, 0, nil, &size, ptr)
    }
    guard status == noErr, let managed = cfUID?.takeRetainedValue() else {
        throw CaptureError.osStatus("Get device UID", status)
    }
    return managed as String
}

func tapFormat(_ tapID: AudioObjectID) throws -> AudioStreamBasicDescription {
    var asbd = AudioStreamBasicDescription()
    var size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioTapPropertyFormat,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    let status = AudioObjectGetPropertyData(tapID, &address, 0, nil, &size, &asbd)
    guard status == noErr else { throw CaptureError.osStatus("Get tap format", status) }
    return asbd
}

final class SystemAudioCapture {
    private var tapID = AudioObjectID(kAudioObjectUnknown)
    private var aggregateID = AudioObjectID(kAudioObjectUnknown)
    private var ioProcID: AudioDeviceIOProcID?
    private var tapUUID = UUID()
    private let stdoutFD = FileHandle.standardOutput.fileDescriptor
    private var running = false
    private var callbackCount: UInt64 = 0
    private(set) var sampleRate: Double = 48000

    func start() throws {
        setbuf(stdout, nil)

        let description = CATapDescription(stereoGlobalTapButExcludeProcesses: [])
        description.uuid = tapUUID
        description.name = "AudioNoteMonitorTap"
        description.isPrivate = true
        description.muteBehavior = .unmuted

        var newTap = AudioObjectID(kAudioObjectUnknown)
        var status = AudioHardwareCreateProcessTap(description, &newTap)
        guard status == noErr else {
            throw CaptureError.osStatus("AudioHardwareCreateProcessTap", status)
        }
        tapID = newTap

        let asbd = try tapFormat(tapID)
        sampleRate = asbd.mSampleRate > 0 ? asbd.mSampleRate : 48000
        log("Tap format rate=\(sampleRate) ch=\(asbd.mChannelsPerFrame)")

        let aggregateUID = "com.audionotemonitor.agg.\(tapUUID.uuidString)"
        let tapUID = tapUUID.uuidString

        var aggregateDesc: [String: Any] = [
            kAudioAggregateDeviceNameKey: "AudioNoteMonitorAggregate",
            kAudioAggregateDeviceUIDKey: aggregateUID,
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceTapAutoStartKey: true,
            kAudioAggregateDeviceTapListKey: [
                [
                    kAudioSubTapUIDKey: tapUID,
                    kAudioSubTapDriftCompensationKey: true,
                ] as [String: Any],
            ],
        ]

        if let outUID = try? deviceUID(try defaultOutputDeviceID()) {
            aggregateDesc[kAudioAggregateDeviceMainSubDeviceKey] = outUID
            aggregateDesc[kAudioAggregateDeviceSubDeviceListKey] = [
                [kAudioSubDeviceUIDKey: outUID] as [String: Any],
            ]
            aggregateDesc[kAudioAggregateDeviceIsStackedKey] = false
        }

        var newAgg = AudioObjectID(kAudioObjectUnknown)
        status = AudioHardwareCreateAggregateDevice(aggregateDesc as CFDictionary, &newAgg)
        if status != noErr {
            aggregateDesc.removeValue(forKey: kAudioAggregateDeviceMainSubDeviceKey)
            aggregateDesc.removeValue(forKey: kAudioAggregateDeviceSubDeviceListKey)
            aggregateDesc.removeValue(forKey: kAudioAggregateDeviceIsStackedKey)
            status = AudioHardwareCreateAggregateDevice(aggregateDesc as CFDictionary, &newAgg)
        }
        guard status == noErr else {
            throw CaptureError.osStatus("AudioHardwareCreateAggregateDevice", status)
        }
        aggregateID = newAgg

        let queue = DispatchQueue(label: "com.audionotemonitor.system-audio", qos: .userInteractive)
        // Keep self alive via unowned global `capture` — IO block captures self strongly through context
        let context = Unmanaged.passUnretained(self).toOpaque()

        status = AudioDeviceCreateIOProcIDWithBlock(&ioProcID, aggregateID, queue) {
            _, inInputData, _, _, _ in
            let cap = Unmanaged<SystemAudioCapture>.fromOpaque(context).takeUnretainedValue()
            cap.handleInput(inInputData)
        }
        guard status == noErr else {
            throw CaptureError.osStatus("AudioDeviceCreateIOProcIDWithBlock", status)
        }

        status = AudioDeviceStart(aggregateID, ioProcID)
        guard status == noErr else {
            throw CaptureError.osStatus("AudioDeviceStart", status)
        }

        running = true
        // Prefer stereo so full-mix vocal isolation can use real L/R (center vocals).
        let outCh = asbd.mChannelsPerFrame >= 2 ? 2 : 1
        log("READY sample_rate=\(Int(sampleRate.rounded())) channels=\(outCh) format=f32le")
    }

    private func handleInput(_ inInputData: UnsafePointer<AudioBufferList>?) {
        guard running, let inInputData else { return }
        callbackCount += 1
        if callbackCount == 1 { log("IO proc first callback") }

        let abl = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: inInputData))
        if abl.count >= 2,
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
                    stereo[i * 2] = s0[i]
                    stereo[i * 2 + 1] = s1[i]
                }
                stereo.withUnsafeBytes { raw in
                    if let base = raw.baseAddress {
                        writeAll(ptr: base, count: frames * 2 * MemoryLayout<Float>.size)
                    }
                }
            }
            return
        }

        for buffer in abl {
            guard let data = buffer.mData, buffer.mDataByteSize > 0 else { continue }
            let ch = max(1, Int(buffer.mNumberChannels))
            let floatCount = Int(buffer.mDataByteSize) / MemoryLayout<Float>.size
            guard floatCount > 0 else { continue }
            let src = data.assumingMemoryBound(to: Float.self)

            if ch <= 2 {
                // Mono or interleaved stereo passthrough
                writeAll(ptr: data, count: Int(buffer.mDataByteSize))
            } else {
                // Interleaved multi-channel f32le — keep first two channels
                let frames = floatCount / ch
                var stereo = [Float](repeating: 0, count: frames * 2)
                for i in 0..<frames {
                    let base = i * ch
                    stereo[i * 2] = src[base]
                    stereo[i * 2 + 1] = src[base + min(1, ch - 1)]
                }
                stereo.withUnsafeBytes { raw in
                    if let base = raw.baseAddress {
                        writeAll(
                            ptr: UnsafeMutableRawPointer(mutating: base),
                            count: frames * 2 * MemoryLayout<Float>.size
                        )
                    }
                }
            }
        }
    }

    private func writeAll(ptr: UnsafeRawPointer, count: Int) {
        var written = 0
        while written < count {
            let n = Darwin.write(stdoutFD, ptr.advanced(by: written), count - written)
            if n < 0 {
                if errno == EINTR { continue }
                running = false
                return
            }
            if n == 0 { return }
            written += n
        }
    }

    func stop() {
        running = false
        if let proc = ioProcID, aggregateID != kAudioObjectUnknown {
            AudioDeviceStop(aggregateID, proc)
            AudioDeviceDestroyIOProcID(aggregateID, proc)
            ioProcID = nil
        }
        if aggregateID != kAudioObjectUnknown {
            AudioHardwareDestroyAggregateDevice(aggregateID)
            aggregateID = AudioObjectID(kAudioObjectUnknown)
        }
        if tapID != kAudioObjectUnknown {
            AudioHardwareDestroyProcessTap(tapID)
            tapID = AudioObjectID(kAudioObjectUnknown)
        }
    }

    deinit { stop() }
}

if CommandLine.arguments.contains("--help") || CommandLine.arguments.contains("-h") {
    print("Usage: system-audio-capture (streams f32le PCM to stdout)")
    exit(0)
}

let capture = SystemAudioCapture()

signal(SIGINT) { _ in capture.stop(); exit(0) }
signal(SIGTERM) { _ in capture.stop(); exit(0) }

do {
    try capture.start()
    RunLoop.main.run()
} catch {
    log("ERROR \(error)")
    capture.stop()
    exit(1)
}
