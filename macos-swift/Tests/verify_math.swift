import CoreGraphics
import Foundation
import QuartzCore

@main
struct VerifyMathRunner {
    static func assertTrue(_ cond: Bool, _ msg: String) {
        if !cond {
            fputs("FAIL: \(msg)\n", stderr)
            exit(1)
        }
    }

    static func runBenchmark120FPS() {
        let w = 1280
        let h = 720
        let cs = CGColorSpaceCreateDeviceRGB()
        guard let ctx = CGContext(
            data: nil,
            width: w,
            height: h,
            bitsPerComponent: 8,
            bytesPerRow: w * 4,
            space: cs,
            bitmapInfo: CGImageAlphaInfo.premultipliedFirst.rawValue
        ) else {
            assertTrue(false, "Failed to create benchmark CGContext")
            return
        }

        // Build 15,000-point vocal vibrato contour (300 seconds @ 50Hz)
        var points: [PitchSample] = []
        points.reserveCapacity(15_000)
        for i in 0..<15_000 {
            let t = Double(i) * 0.02
            let voiced = (i % 140) < 115
            let midi: Double? = voiced ? (60.0 + 7.0 * sin(t * 0.7) + 0.35 * sin(t * 34.0)) : nil
            points.append(PitchSample(t: t, midi: midi))
        }

        let plot = CGRect(x: 0, y: 24, width: CGFloat(w - 104), height: CGFloat(h - 24))
        let yRange = 45.0...81.0
        let ySpan = yRange.upperBound - yRange.lowerBound
        let xSpan = 16.0
        let notes = MusicMath.visibleAxisNotes(yRange: yRange, plotHeight: Double(plot.height))

        var frameTimesMs: [Double] = []
        frameTimesMs.reserveCapacity(240)

        for frame in 0..<240 {
            let t0 = CACurrentMediaTime()
            let playhead = 20.0 + Double(frame) / 120.0
            let xRange = MusicMath.centeredFollowRange(playhead: playhead, span: xSpan)

            ctx.clear(CGRect(x: 0, y: 0, width: w, height: h))
            ctx.setFillColor(red: 0.05, green: 0.035, blue: 0.07, alpha: 1.0)
            ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))

            // Draw all chromatic grid lines
            ctx.setLineWidth(0.75)
            for m in notes {
                let fracY = (Double(m) - yRange.lowerBound) / ySpan
                let y = plot.minY + fracY * plot.height
                ctx.setStrokeColor(red: 1.0, green: 1.0, blue: 1.0, alpha: MusicMath.isCNote(m) ? 0.24 : 0.06)
                ctx.move(to: CGPoint(x: plot.minX, y: y))
                ctx.addLine(to: CGPoint(x: plot.maxX, y: y))
                ctx.strokePath()
            }

            // Visible contour window + downsample <= 2600 pts (same logic as PitchTimelineCanvas)
            let visibleStart = max(0, Int((xRange.lowerBound - 0.5) / 0.02))
            let visibleEnd = min(points.count - 1, Int((xRange.upperBound + 0.5) / 0.02))
            let path = CGMutablePath()
            var penDown = false
            var prevT = 0.0
            for idx in visibleStart...visibleEnd {
                let pt = points[idx]
                guard let m = pt.midi else { penDown = false; continue }
                if penDown && (pt.t - prevT) > 0.35 { penDown = false }
                let x = plot.minX + ((pt.t - xRange.lowerBound) / xSpan) * plot.width
                let y = plot.minY + ((m - yRange.lowerBound) / ySpan) * plot.height
                if penDown { path.addLine(to: CGPoint(x: x, y: y)) } else { path.move(to: CGPoint(x: x, y: y)); penDown = true }
                prevT = pt.t
            }
            ctx.addPath(path)
            ctx.setStrokeColor(red: 0.96, green: 0.45, blue: 0.71, alpha: 0.95)
            ctx.setLineWidth(2.0)
            ctx.strokePath()

            // Centered needle + spring morph progress evaluation
            let needleX = plot.minX + ((playhead - xRange.lowerBound) / xSpan) * plot.width
            ctx.setStrokeColor(red: 0.98, green: 0.75, blue: 0.14, alpha: 0.9)
            ctx.move(to: CGPoint(x: needleX, y: plot.minY))
            ctx.addLine(to: CGPoint(x: needleX, y: plot.maxY))
            ctx.strokePath()

            let u = min(1.0, Double(frame) / 43.0) // 0.36s @ 120Hz smooth morph curve
            let _ = 1.0 - pow(1.0 - u, 3.0)

            let dtMs = (CACurrentMediaTime() - t0) * 1000.0
            frameTimesMs.append(dtMs)
        }

        let sorted = frameTimesMs.sorted()
        let median = sorted[sorted.count / 2]
        let p95 = sorted[Int(Double(sorted.count) * 0.95)]
        let maxMs = sorted.last ?? 0
        print(String(format: "PERF_120FPS: frames=%d median=%.3fms p95=%.3fms max=%.3fms (budget <= 8.333ms)", sorted.count, median, p95, maxMs))
        assertTrue(p95 < 8.333, String(format: "120Hz budget exceeded: p95=%.3fms", p95))
    }

    static func main() {
        // 1. Note mapping
        let a4 = MusicMath.frequencyToNote(440.0)
        assertTrue(a4.note == "A4", "Expected A4, got \(a4.note)")
        assertTrue(a4.octave == 4, "Expected octave 4")
        assertTrue(abs(a4.cents) < 0.01, "Expected ~0 cents")

        let hz = MusicMath.midiToFrequency(61.0)
        let cs4 = MusicMath.frequencyToNote(hz)
        assertTrue(cs4.note == "C#4", "Expected C#4, got \(cs4.note)")
        assertTrue(MusicMath.midiToNoteName(60.0) == "C4", "Expected C4")
        assertTrue(MusicMath.isCNote(60), "Expected C4 to be C note")
        assertTrue(!MusicMath.isNatural(61), "Expected C#4 not natural")

        // 2. Invalid / nil frequencies
        assertTrue(MusicMath.frequencyToNote(nil).note == "—", "nil should be em-dash")
        assertTrue(MusicMath.frequencyToNote(0).note == "—", "0 Hz should be em-dash")
        assertTrue(MusicMath.frequencyToNote(-50).note == "—", "negative Hz should be em-dash")
        assertTrue(MusicMath.frequencyToNote(.nan).note == "—", "NaN Hz should be em-dash")

        // 3. Timestamp formatting
        assertTrue(MusicMath.formatSeconds(125.9) == "2:05", "Expected 2:05")
        assertTrue(MusicMath.formatTimestampPrecise(4.5) == "4.50 s", "Expected 4.50 s")

        // 4. Gentle scroll wheel zoom (1 wheel tick ~7%, huge wheel spike clamped <=15%)
        let oneClickIn = MusicMath.scrollZoomFactor(deltaY: 1.0, hasPrecise: false)
        let oneClickOut = MusicMath.scrollZoomFactor(deltaY: -1.0, hasPrecise: false)
        let spikedClick = MusicMath.scrollZoomFactor(deltaY: -30.0, hasPrecise: false)
        assertTrue(oneClickIn < 0.96 && oneClickIn > 0.88, "1 mouse tick in should gently zoom ~7%, got \(oneClickIn)")
        assertTrue(oneClickOut > 1.04 && oneClickOut < 1.12, "1 mouse tick out should gently zoom ~7%, got \(oneClickOut)")
        assertTrue(spikedClick <= 1.15, "Spiked wheel delta must be clamped gently, got \(spikedClick)")

        // 5. Centered-needle follow invariant
        for p in [0.0, 12.5, 230.4] {
            let r = MusicMath.centeredFollowRange(playhead: p, span: 18.0)
            let mid = 0.5 * (r.lowerBound + r.upperBound)
            assertTrue(abs(mid - p) < 0.0001, "Needle must stay dead center at 50%: mid=\(mid) playhead=\(p)")
        }

        // 6. All 12 chromatic pitch classes appear on default range
        let notes = MusicMath.visibleAxisNotes(yRange: 45.0...81.0, plotHeight: 680.0)
        let pcs = Set(notes.map { (($0 % 12) + 12) % 12 })
        assertTrue(pcs.count == 12, "Expected all 12 chromatic pitch classes on default view, got \(pcs.count)")

        // 7. 120 FPS render budget benchmark
        runBenchmark120FPS()

        print("PASS: All Swift MusicMath + Scroll + Chromatic Axis + Centered Follow + 120 FPS tests passed.")
    }
}
