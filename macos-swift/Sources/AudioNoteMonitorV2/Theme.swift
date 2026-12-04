import Foundation
import SwiftUI

public enum AppTheme {
    // Obsidian dark studio canvas + luminous rose-pink accents (strict WWDC25 Dark + primary tint)
    public static let canvasTop = Color(red: 0.035, green: 0.027, blue: 0.051)       // #09070D
    public static let canvasBottom = Color(red: 0.067, green: 0.043, blue: 0.090)    // #110B17
    public static let ambientRoseGlow = Color(red: 0.96, green: 0.45, blue: 0.71).opacity(0.11)

    public static let roseAccent = Color(red: 0.96, green: 0.45, blue: 0.71)      // #F472B6
    public static let roseHighlight = Color(red: 0.985, green: 0.81, blue: 0.91)   // #FBCFE8
    public static let emeraldGood = Color(red: 0.20, green: 0.83, blue: 0.60)      // #34D399
    public static let amberWarn = Color(red: 0.98, green: 0.75, blue: 0.14)        // #FBBF24
    public static let coralError = Color(red: 0.98, green: 0.44, blue: 0.52)       // #FB7185

    public static let gridLine = Color.white.opacity(0.065)
    public static let gridCNoteLine = Color(red: 0.96, green: 0.45, blue: 0.71).opacity(0.24)
    public static let axisLabel = Color.white.opacity(0.55)
    public static let axisCNoteLabel = Color(red: 0.985, green: 0.81, blue: 0.91).opacity(0.92)
}

public enum MusicMath {
    private static let noteNames = [
        "C", "C#", "D", "D#", "E", "F",
        "F#", "G", "G#", "A", "A#", "B"
    ]

    public static let midiMin: Int = 12   // C0 (16.35 Hz)
    public static let midiMax: Int = 103  // G7 (3136 Hz)
    public static let chartMidiMax: Int = 115 // G8 (6272 Hz)

    public static func midiToNoteName(_ midi: Double) -> String {
        guard midi.isFinite else { return "—" }
        let rounded = Int(midi.rounded())
        let idx = ((rounded % 12) + 12) % 12
        let octave = Int(floor(Double(rounded) / 12.0)) - 1
        return "\(noteNames[idx])\(octave)"
    }

    public static func midiToFrequency(_ midi: Double) -> Double {
        440.0 * pow(2.0, (midi - 69.0) / 12.0)
    }

    public static func frequencyToMidi(_ freqHz: Double) -> Double? {
        guard freqHz.isFinite, freqHz > 0 else { return nil }
        return 69.0 + 12.0 * log2(freqHz / 440.0)
    }

    public static func frequencyToNote(_ freqHz: Double?) -> NoteReadout {
        guard let hz = freqHz, let midiF = frequencyToMidi(hz) else {
            return .empty
        }
        let midiI = Int(midiF.rounded())
        let cents = (midiF - Double(midiI)) * 100.0
        let name = midiToNoteName(Double(midiI))
        let octave = Int(floor(Double(midiI) / 12.0)) - 1
        return NoteReadout(
            note: name,
            octave: octave,
            cents: cents,
            freqHz: hz,
            midiF: midiF
        )
    }

    public static func isCNote(_ midi: Int) -> Bool {
        ((midi % 12) + 12) % 12 == 0
    }

    public static func isNatural(_ midi: Int) -> Bool {
        let m = ((midi % 12) + 12) % 12
        return m == 0 || m == 2 || m == 4 || m == 5 || m == 7 || m == 9 || m == 11
    }

    public static func formatSeconds(_ seconds: Double) -> String {
        guard seconds.isFinite, seconds >= 0 else { return "0:00" }
        let whole = Int(seconds)
        let mins = whole / 60
        let secs = whole % 60
        return String(format: "%d:%02d", mins, secs)
    }

    public static func formatTimestampPrecise(_ seconds: Double) -> String {
        guard seconds.isFinite, seconds >= 0 else { return "0.00 s" }
        return String(format: "%.2f s", seconds)
    }

    /// Smooth, gentle scroll zoom multiplier (1 discrete mouse wheel tick ≈ 7% change; trackpad precise deltas scaled smoothly).
    public static func scrollZoomFactor(deltaY: Double, hasPrecise: Bool, vertical: Bool = false) -> Double {
        if hasPrecise {
            let clamped = max(-36.0, min(36.0, deltaY))
            let k = vertical ? 0.0038 : 0.0045
            return exp(-clamped * k)
        } else {
            let clamped = max(-1.5, min(1.5, deltaY))
            let k = vertical ? 0.055 : 0.07
            return exp(-clamped * k)
        }
    }

    /// Always keeps the playhead needle dead-center (50%) of the visible X range.
    public static func centeredFollowRange(playhead: Double, span: Double) -> ClosedRange<Double> {
        let safeSpan = max(1.0, span)
        let half = safeSpan * 0.5
        return (playhead - half)...(playhead + half)
    }

    /// Returns MIDI note numbers to show on the right-hand axis — all chromatic notes when spacing permits.
    public static func visibleAxisNotes(yRange: ClosedRange<Double>, plotHeight: Double) -> [Int] {
        let mLo = max(midiMin, Int(floor(yRange.lowerBound)))
        let mHi = min(chartMidiMax, Int(ceil(yRange.upperBound)))
        guard mLo <= mHi else { return [] }
        let span = max(1.0, yRange.upperBound - yRange.lowerBound)
        let pxPerSemitone = plotHeight / span

        if pxPerSemitone >= 10.5 {
            return Array(mLo...mHi)
        } else if pxPerSemitone >= 6.5 {
            return (mLo...mHi).filter { isNatural($0) }
        } else {
            return (mLo...mHi).filter {
                let pc = (($0 % 12) + 12) % 12
                return pc == 0 || pc == 7
            }
        }
    }
}
