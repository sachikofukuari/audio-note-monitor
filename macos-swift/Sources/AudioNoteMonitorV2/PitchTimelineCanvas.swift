import AppKit
import QuartzCore
import SwiftUI

struct PitchTimelineCanvas: View {
    @Bindable var store: AppStore

    @State private var panOriginX: ClosedRange<Double>?
    @State private var panOriginY: ClosedRange<Double>?
    @State private var pinchOriginX: ClosedRange<Double>?
    @State private var pinchOriginY: ClosedRange<Double>?
    @State private var hoverPoint: CGPoint?
    @State private var currentPlotRect: CGRect = .zero
    @State private var scrollMonitor: Any?

    private let rightAxisWidth: CGFloat = 104
    private let bottomAxisHeight: CGFloat = 24

    var body: some View {
        GeometryReader { geo in
            let plotRect = CGRect(
                x: 0,
                y: 0,
                width: max(120, geo.size.width - rightAxisWidth),
                height: max(120, geo.size.height - bottomAxisHeight)
            )
            let yRange = store.activeYRange
            let points = store.activePoints

            ZStack(alignment: .topLeading) {
                // Subtle ambient rose glow over the translucent dark obsidian window surface (zero glass on canvas)
                RadialGradient(
                    colors: [AppTheme.ambientRoseGlow, .clear],
                    center: .center,
                    startRadius: 20,
                    endRadius: max(geo.size.width, geo.size.height) * 0.65
                )

                // Hardware-accelerated 120Hz pitch & dual-axis Canvas
                TimelineView(.animation(minimumInterval: 1.0 / 120.0, paused: !store.isAnimatingPlayback)) { timeline in
                    let _ = timeline.date
                    let now = CACurrentMediaTime()
                    let xRange = store.effectiveXRange(at: now)
                    let playheadT = store.displayPlayhead(at: now)

                    Canvas(opaque: false, rendersAsynchronously: false) { ctx, size in
                        drawGridAndAxes(ctx: &ctx, size: size, plot: plotRect, xRange: xRange, yRange: yRange)
                        drawPitchContour(ctx: &ctx, plot: plotRect, points: points, xRange: xRange, yRange: yRange)
                        drawPlayhead(ctx: &ctx, plot: plotRect, t: playheadT, xRange: xRange, yRange: yRange, readout: store.activeNoteReadout)
                    }
                }
            }
            .onChange(of: geo.size, initial: true) { _, newSize in
                currentPlotRect = CGRect(
                    x: 0,
                    y: 0,
                    width: max(120, newSize.width - rightAxisWidth),
                    height: max(120, newSize.height - bottomAxisHeight)
                )
            }
            .onContinuousHover { phase in
                switch phase {
                case .active(let loc):
                    hoverPoint = loc
                case .ended:
                    hoverPoint = nil
                }
            }
            .onAppear {
                if let old = scrollMonitor {
                    NSEvent.removeMonitor(old)
                    scrollMonitor = nil
                }
                scrollMonitor = NSEvent.addLocalMonitorForEvents(matching: .scrollWheel) { event in
                    guard let loc = hoverPoint, currentPlotRect.contains(loc) else {
                        return event
                    }
                    handleScroll(
                        deltaX: event.scrollingDeltaX,
                        deltaY: event.scrollingDeltaY,
                        hasPrecise: event.hasPreciseScrollingDeltas,
                        modifiers: event.modifierFlags,
                        location: loc,
                        plot: currentPlotRect
                    )
                    return nil
                }
            }
            .onDisappear {
                if let m = scrollMonitor {
                    NSEvent.removeMonitor(m)
                    scrollMonitor = nil
                }
            }
            .contentShape(Rectangle())
            .gesture(
                SpatialTapGesture()
                    .onEnded { value in
                        guard plotRect.contains(value.location) else { return }
                        let curRange = store.effectiveXRange()
                        let fracX = (value.location.x - plotRect.minX) / max(1, plotRect.width)
                        let t = curRange.lowerBound + fracX * (curRange.upperBound - curRange.lowerBound)
                        store.scrubPlayhead(to: t)
                    }
            )
            .simultaneousGesture(
                TapGesture(count: 2)
                    .onEnded {
                        store.fitAll()
                    }
            )
            .gesture(
                DragGesture(minimumDistance: 6)
                    .onChanged { value in
                        if panOriginX == nil { panOriginX = store.activeXRange }
                        if panOriginY == nil { panOriginY = store.activeYRange }
                        guard let ox = panOriginX, let oy = panOriginY else { return }

                        if store.mode == .live { store.liveFollow = false } else { store.studioFollow = false }

                        let dxFrac = value.translation.width / max(1, plotRect.width)
                        let dyFrac = value.translation.height / max(1, plotRect.height)
                        let xSpan = ox.upperBound - ox.lowerBound
                        let ySpan = oy.upperBound - oy.lowerBound

                        let maxT = max(xSpan, store.activeBoundsMaxT)
                        var nx0 = ox.lowerBound - dxFrac * xSpan
                        nx0 = max(0.0, min(maxT - xSpan, nx0))
                        store.activeXRange = nx0...(nx0 + xSpan)

                        if !store.activeLockZoom {
                            var ny0 = oy.lowerBound + dyFrac * ySpan
                            ny0 = max(Double(MusicMath.midiMin), min(Double(MusicMath.chartMidiMax) - ySpan, ny0))
                            store.activeYRange = ny0...(ny0 + ySpan)
                        }
                    }
                    .onEnded { _ in
                        panOriginX = nil
                        panOriginY = nil
                    }
            )
            .gesture(
                MagnifyGesture()
                    .onChanged { value in
                        if pinchOriginX == nil { pinchOriginX = store.activeXRange }
                        if pinchOriginY == nil { pinchOriginY = store.activeYRange }
                        guard let ox = pinchOriginX else { return }
                        let scale = max(0.25, min(4.0, value.magnification))
                        let oldSpan = ox.upperBound - ox.lowerBound
                        let newSpan = max(1.5, min(max(30.0, store.activeBoundsMaxT), oldSpan / scale))
                        let center = 0.5 * (ox.lowerBound + ox.upperBound)
                        let nx0 = max(0.0, center - newSpan * 0.5)
                        store.activeXRange = nx0...(nx0 + newSpan)
                    }
                    .onEnded { _ in
                        pinchOriginX = nil
                        pinchOriginY = nil
                    }
            )
        }
    }

    private func handleScroll(deltaX: CGFloat, deltaY: CGFloat, hasPrecise: Bool, modifiers: NSEvent.ModifierFlags, location: CGPoint, plot: CGRect) {
        if store.mode == .live { store.liveFollow = false } else { store.studioFollow = false }
        let xRange = store.activeXRange
        let yRange = store.activeYRange
        let xSpan = xRange.upperBound - xRange.lowerBound
        let ySpan = yRange.upperBound - yRange.lowerBound

        if modifiers.contains(.option) || modifiers.contains(.command) {
            // Vertical pitch zoom around cursor (gentle, scroll-wheel friendly)
            guard !store.activeLockZoom else { return }
            let zoomFactor = MusicMath.scrollZoomFactor(deltaY: Double(deltaY), hasPrecise: hasPrecise, vertical: true)
            let newYSpan = max(6.0, min(Double(MusicMath.chartMidiMax - MusicMath.midiMin), ySpan * zoomFactor))
            let anchorFrac = 1.0 - max(0.0, min(1.0, (location.y - plot.minY) / max(1, plot.height)))
            let anchorMidi = yRange.lowerBound + anchorFrac * ySpan
            var ny0 = anchorMidi - anchorFrac * newYSpan
            ny0 = max(Double(MusicMath.midiMin), min(Double(MusicMath.chartMidiMax) - newYSpan, ny0))
            store.activeYRange = ny0...(ny0 + newYSpan)
        } else if abs(deltaY) > abs(deltaX) && abs(deltaY) > 0.05 {
            // Time zoom around cursor (gentle ~7% per mouse scroll click)
            let zoomFactor = MusicMath.scrollZoomFactor(deltaY: Double(deltaY), hasPrecise: hasPrecise, vertical: false)
            let maxSpan = max(15.0, store.activeBoundsMaxT)
            let newXSpan = max(1.5, min(maxSpan, xSpan * zoomFactor))
            let anchorFrac = max(0.0, min(1.0, (location.x - plot.minX) / max(1, plot.width)))
            let anchorT = xRange.lowerBound + anchorFrac * xSpan
            var nx0 = anchorT - anchorFrac * newXSpan
            nx0 = max(0.0, min(max(0.0, maxSpan - newXSpan), nx0))
            store.activeXRange = nx0...(nx0 + newXSpan)
        } else if abs(deltaX) > 0.05 {
            // Horizontal trackpad pan
            let maxT = max(xSpan, store.activeBoundsMaxT)
            let panScale = hasPrecise ? 1.0 : 0.35
            var nx0 = xRange.lowerBound - Double(deltaX) * panScale * (xSpan / max(150.0, Double(plot.width)))
            nx0 = max(0.0, min(maxT - xSpan, nx0))
            store.activeXRange = nx0...(nx0 + xSpan)
        }
    }

    private func drawGridAndAxes(
        ctx: inout GraphicsContext,
        size: CGSize,
        plot: CGRect,
        xRange: ClosedRange<Double>,
        yRange: ClosedRange<Double>
    ) {
        let ySpan = max(1.0, yRange.upperBound - yRange.lowerBound)
        let xSpan = max(0.1, xRange.upperBound - xRange.lowerBound)
        let pxPerSemitone = plot.height / ySpan

        // Horizontal MIDI grid + right dual Note & Hz axes (every chromatic note when spacing allows!)
        let visibleNotes = MusicMath.visibleAxisNotes(yRange: yRange, plotHeight: plot.height)
        for m in visibleNotes {
            let isC = MusicMath.isCNote(m)
            let isNat = MusicMath.isNatural(m)

            let fracY = (Double(m) - yRange.lowerBound) / ySpan
            let y = plot.maxY - fracY * plot.height
            guard y >= plot.minY + 6 && y <= plot.maxY - 4 else { continue }

            var path = Path()
            path.move(to: CGPoint(x: plot.minX, y: y))
            path.addLine(to: CGPoint(x: plot.maxX, y: y))
            ctx.stroke(
                path,
                with: .color(isC ? AppTheme.gridCNoteLine : (isNat ? AppTheme.gridLine : AppTheme.gridLine.opacity(0.5))),
                lineWidth: isC ? 1.0 : 0.5
            )

            let noteStr = MusicMath.midiToNoteName(Double(m))
            let hz = MusicMath.midiToFrequency(Double(m))
            let hzStr = hz >= 1000 ? String(format: "%.0f", hz) : (hz >= 100 ? String(format: "%.0f", hz) : String(format: "%.1f", hz))

            let labelColor = isC ? AppTheme.axisCNoteLabel : (isNat ? Color.white.opacity(0.72) : AppTheme.axisLabel.opacity(0.78))
            let fontSize: CGFloat = isC ? 11.0 : (pxPerSemitone >= 14.0 ? 10.0 : 8.5)
            let font = Font.system(size: fontSize, weight: isC ? .semibold : .regular, design: .monospaced)

            ctx.draw(
                Text(noteStr).font(font).foregroundColor(labelColor),
                at: CGPoint(x: plot.maxX + 24, y: y),
                anchor: .center
            )
            ctx.draw(
                Text(hzStr).font(font).foregroundColor(AppTheme.axisLabel),
                at: CGPoint(x: plot.maxX + 74, y: y),
                anchor: .center
            )
        }

        // Right-axis divider
        var divider = Path()
        divider.move(to: CGPoint(x: plot.maxX, y: plot.minY))
        divider.addLine(to: CGPoint(x: plot.maxX, y: plot.maxY))
        ctx.stroke(divider, with: .color(Color.white.opacity(0.10)), lineWidth: 1)

        // Vertical time grid & labels (keep >= 0s when centered-follow pads left of t=0)
        let roughStep = xSpan / 7.0
        let niceSteps = [0.5, 1.0, 2.0, 5.0, 10.0, 15.0, 30.0, 60.0, 120.0]
        let tStep = niceSteps.first(where: { $0 >= roughStep }) ?? 120.0
        let firstT = max(0.0, ceil(xRange.lowerBound / tStep) * tStep)
        var t = firstT
        while t <= xRange.upperBound {
            let x = plot.minX + ((t - xRange.lowerBound) / xSpan) * plot.width
            if x >= plot.minX + 12 && x <= plot.maxX - 12 {
                var vpath = Path()
                vpath.move(to: CGPoint(x: x, y: plot.minY))
                vpath.addLine(to: CGPoint(x: x, y: plot.maxY))
                ctx.stroke(vpath, with: .color(AppTheme.gridLine), lineWidth: 0.6)

                let lbl = t >= 60 ? MusicMath.formatSeconds(t) : (tStep < 1 ? String(format: "%.1fs", t) : String(format: "%.0fs", t))
                ctx.draw(
                    Text(lbl).font(.system(size: 10, weight: .medium, design: .monospaced)).foregroundColor(AppTheme.axisLabel),
                    at: CGPoint(x: x, y: plot.maxY + 12),
                    anchor: .center
                )
            }
            t += tStep
        }
    }

    private func drawPitchContour(
        ctx: inout GraphicsContext,
        plot: CGRect,
        points: [PitchSample],
        xRange: ClosedRange<Double>,
        yRange: ClosedRange<Double>
    ) {
        guard points.count >= 2 else { return }
        let xSpan = max(0.05, xRange.upperBound - xRange.lowerBound)
        let ySpan = max(1.0, yRange.upperBound - yRange.lowerBound)

        var path = Path()
        var penDown = false
        var prevT = 0.0

        // Downsample lightly if > 3000 visible points so 120Hz stays instantaneous
        let startIdx = lowerBoundIndex(points, targetT: xRange.lowerBound - 0.5)
        let endIdx = min(points.count - 1, upperBoundIndex(points, targetT: xRange.upperBound + 0.5))
        guard startIdx <= endIdx else { return }
        let visibleCount = endIdx - startIdx + 1
        let strideStep = max(1, visibleCount / 2600)

        var idx = startIdx
        while idx <= endIdx {
            let pt = points[idx]
            idx += strideStep
            guard let m = pt.midi, m.isFinite else {
                penDown = false
                continue
            }
            if penDown && (pt.t - prevT) > 0.35 {
                penDown = false
            }
            let x = plot.minX + ((pt.t - xRange.lowerBound) / xSpan) * plot.width
            let y = plot.maxY - ((m - yRange.lowerBound) / ySpan) * plot.height
            let clampedY = max(plot.minY - 8, min(plot.maxY + 8, y))
            let cgPt = CGPoint(x: x, y: clampedY)

            if penDown {
                path.addLine(to: cgPt)
            } else {
                path.move(to: cgPt)
                penDown = true
            }
            prevT = pt.t
        }

        // Soft luminous rose glow underneath + crisp blush core contour
        ctx.stroke(
            path,
            with: .color(AppTheme.roseAccent.opacity(0.32)),
            style: StrokeStyle(lineWidth: 6.0, lineCap: .round, lineJoin: .round)
        )
        ctx.stroke(
            path,
            with: .color(AppTheme.roseHighlight),
            style: StrokeStyle(lineWidth: 2.0, lineCap: .round, lineJoin: .round)
        )
    }

    private func drawPlayhead(
        ctx: inout GraphicsContext,
        plot: CGRect,
        t: Double,
        xRange: ClosedRange<Double>,
        yRange: ClosedRange<Double>,
        readout: NoteReadout
    ) {
        let xSpan = max(0.05, xRange.upperBound - xRange.lowerBound)
        guard t >= xRange.lowerBound && t <= xRange.upperBound else { return }
        let x = plot.minX + ((t - xRange.lowerBound) / xSpan) * plot.width

        var line = Path()
        line.move(to: CGPoint(x: x, y: plot.minY))
        line.addLine(to: CGPoint(x: x, y: plot.maxY))
        ctx.stroke(line, with: .color(AppTheme.amberWarn.opacity(0.85)), lineWidth: 1.5)

        if let midiF = readout.midiF, let hz = readout.freqHz {
            let ySpan = max(1.0, yRange.upperBound - yRange.lowerBound)
            let y = plot.maxY - ((midiF - yRange.lowerBound) / ySpan) * plot.height
            if y >= plot.minY + 14 && y <= plot.maxY - 14 {
                let dotRect = CGRect(x: x - 4.5, y: y - 4.5, width: 9, height: 9)
                ctx.fill(Path(ellipseIn: dotRect), with: .color(AppTheme.amberWarn))
                ctx.stroke(Path(ellipseIn: dotRect), with: .color(.white), lineWidth: 1.4)

                let tag = "\(readout.note) · \(String(format: "%.1f Hz", hz))"
                let anchorRight = x < plot.maxX - 130
                ctx.draw(
                    Text(tag)
                        .font(.system(size: 11, weight: .semibold, design: .rounded))
                        .foregroundColor(.white),
                    at: CGPoint(x: anchorRight ? x + 12 : x - 12, y: max(plot.minY + 18, y - 14)),
                    anchor: anchorRight ? .leading : .trailing
                )
            }
        }
    }

    private func lowerBoundIndex(_ pts: [PitchSample], targetT: Double) -> Int {
        var lo = 0
        var hi = pts.count - 1
        while lo < hi {
            let mid = (lo + hi) / 2
            if pts[mid].t < targetT { lo = mid + 1 } else { hi = mid }
        }
        return max(0, lo)
    }

    private func upperBoundIndex(_ pts: [PitchSample], targetT: Double) -> Int {
        var lo = 0
        var hi = pts.count - 1
        while lo < hi {
            let mid = (lo + hi + 1) / 2
            if pts[mid].t <= targetT { lo = mid } else { hi = mid - 1 }
        }
        return min(pts.count - 1, lo)
    }
}

struct SpectrumCanvasView: View {
    let freqs: [Double]
    let mags: [Double]

    var body: some View {
        Canvas(opaque: false, rendersAsynchronously: false) { ctx, size in
            let rect = CGRect(origin: .zero, size: size)
            ctx.fill(Path(rect), with: .color(AppTheme.canvasTop.opacity(0.95)))

            var topLine = Path()
            topLine.move(to: CGPoint(x: 0, y: 0.5))
            topLine.addLine(to: CGPoint(x: size.width, y: 0.5))
            ctx.stroke(topLine, with: .color(Color.white.opacity(0.09)), lineWidth: 1)

            guard freqs.count >= 4, freqs.count == mags.count else {
                ctx.draw(
                    Text("FFT Spectrum · listening…")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundColor(.white.opacity(0.35)),
                    at: CGPoint(x: 16, y: size.height * 0.5),
                    anchor: .leading
                )
                return
            }

            let minLog = log10(25.0)
            let maxLog = log10(8000.0)
            var fillPath = Path()
            var strokePath = Path()

            for i in 0..<freqs.count {
                let f = max(25.0, min(8000.0, freqs[i]))
                let x = ((log10(f) - minLog) / (maxLog - minLog)) * size.width
                let norm = max(0.0, min(1.0, (mags[i] + 95.0) / 85.0))
                let y = size.height - 16 - norm * (size.height - 24)
                let pt = CGPoint(x: x, y: y)
                if i == 0 {
                    fillPath.move(to: CGPoint(x: x, y: size.height))
                    fillPath.addLine(to: pt)
                    strokePath.move(to: pt)
                } else {
                    fillPath.addLine(to: pt)
                    strokePath.addLine(to: pt)
                }
            }
            if let lastF = freqs.last {
                let xEnd = ((log10(max(25.0, min(8000.0, lastF))) - minLog) / (maxLog - minLog)) * size.width
                fillPath.addLine(to: CGPoint(x: xEnd, y: size.height))
                fillPath.closeSubpath()
            }

            ctx.fill(
                fillPath,
                with: .linearGradient(
                    Gradient(colors: [AppTheme.roseAccent.opacity(0.45), AppTheme.roseAccent.opacity(0.04)]),
                    startPoint: .zero,
                    endPoint: CGPoint(x: 0, y: size.height)
                )
            )
            ctx.stroke(strokePath, with: .color(AppTheme.roseHighlight.opacity(0.9)), lineWidth: 1.5)

            for tick in [50.0, 100.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0] {
                let x = ((log10(tick) - minLog) / (maxLog - minLog)) * size.width
                let label = tick >= 1000 ? "\(Int(tick / 1000))k" : "\(Int(tick))"
                ctx.draw(
                    Text(label).font(.system(size: 9, design: .monospaced)).foregroundColor(.white.opacity(0.42)),
                    at: CGPoint(x: x, y: size.height - 7),
                    anchor: .center
                )
            }
        }
        .frame(height: 112)
    }
}
