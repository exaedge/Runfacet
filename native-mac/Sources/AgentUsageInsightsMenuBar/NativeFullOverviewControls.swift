import SwiftUI

struct NativeCustomPeriod {
    static let intervals = [1, 5, 10, 15, 30, 60, 120, 180, 360, 720, 1080, 1440, 2880, 4320]
    static let bucketLimit = 60
    static let relativeHours = [1, 3, 12, 24]
    static let minutePresets = [0, 15, 30, 45]
    let start: Date
    let end: Date

    init(start: Date, end: Date) {
        // The query formatter emits whole seconds.
        self.start = Date(timeIntervalSince1970: floor(start.timeIntervalSince1970))
        self.end = Date(timeIntervalSince1970: floor(end.timeIntervalSince1970))
    }

    static func minuteStart(_ date: Date) -> Date {
        Date(timeIntervalSince1970: floor(date.timeIntervalSince1970 / 60) * 60)
    }

    static func start(hoursBefore hours: Int, end: Date) -> Date {
        end.addingTimeInterval(-TimeInterval(hours * 3600))
    }

    static func settingMinute(_ minute: Int, of date: Date, calendar: Calendar) -> Date {
        let current = calendar.component(.minute, from: date)
        return minuteStart(date).addingTimeInterval(TimeInterval((minute - current) * 60))
    }

    func rangeError(now: Date) -> String? {
        if start > now { return "Choose a start time at or before now." }
        if end > now { return "Choose an end time at or before now." }
        if start < now.addingTimeInterval(-72 * 3600) { return "Choose a start time within the last 72 hours." }
        if end <= start { return "Choose an end time after the start time." }
        return nil
    }

    func exceedsBucketLimit(minutes: Int) -> Bool {
        guard minutes > 0 else { return false }
        // The service counts both UTC-aligned buckets that contain the endpoints.
        let seconds = TimeInterval(minutes * 60)
        let firstBucket = floor(start.timeIntervalSince1970 / seconds)
        let lastBucket = floor(end.timeIntervalSince1970 / seconds)
        return lastBucket - firstBucket + 1 > Double(Self.bucketLimit)
    }
}

import Charts
import AppKit

enum NativeTimelineStyle: String, CaseIterable {
    case stackedBars = "Stacked bars"
    case line = "Line"
}

struct NativeTimelineTimeCaption: NSViewRepresentable {
    @Environment(\.runfacetPalette) private var palette
    let text: String

    func makeNSView(context: Context) -> NSTextField {
        let label = NSTextField(labelWithString: text)
        label.isSelectable = true
        label.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
        label.textColor = NSColor(palette.muted)
        return label
    }

    func updateNSView(_ label: NSTextField, context: Context) {
        if label.stringValue != text { label.stringValue = text }
        label.textColor = NSColor(palette.muted)
    }
}

struct NativeTimelineResizeHandle: NSViewRepresentable {
    var onDrag: (CGFloat) -> Void
    var onEnd: (CGFloat) -> Void

    func makeNSView(context: Context) -> ResizeView { ResizeView() }

    func updateNSView(_ view: ResizeView, context: Context) {
        view.onDrag = onDrag
        view.onEnd = onEnd
    }

    final class ResizeView: NSView {
        var onDrag: (CGFloat) -> Void = { _ in }
        var onEnd: (CGFloat) -> Void = { _ in }
        private var startY: CGFloat?

        override func resetCursorRects() { addCursorRect(bounds, cursor: .resizeUpDown) }
        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

        override func mouseDown(with event: NSEvent) { startY = event.locationInWindow.y }

        override func mouseDragged(with event: NSEvent) {
            if let startY { onDrag(startY - event.locationInWindow.y) }
        }

        override func mouseUp(with event: NSEvent) {
            guard let startY else { return }
            self.startY = nil
            let offset = startY - event.locationInWindow.y
            if offset == 0 { onDrag(0) }
            else { onEnd(offset) }
        }
    }
}

struct NativeTimelineSeries: Identifiable {
    struct Point: Identifiable {
        let id: String
        let date: Date
        let amount: Double
        let segment: Int
    }

    let id: String
    let label: String
    let color: Color
    let points: [Point]

    init(key: String, label: String, color: Color, values: [FullPoint], metric: FullMetric) {
        id = key
        self.label = label
        self.color = color
        points = fullLineSamples(values, metric: metric).compactMap { sample in
            guard let amount = sample.point.value(for: metric) else { return nil }
            return Point(id: sample.id, date: sample.point.date, amount: amount, segment: sample.segment)
        }
    }
}

struct NativeTimelineBar: Identifiable {
    let series: NativeTimelineSeries
    let point: NativeTimelineSeries.Point
    let bottom: Double
    let top: Double
    var id: String { series.id + ":" + point.id }

    static func stacked(_ visibleSeries: [NativeTimelineSeries]) -> [Self] {
        var heights: [Date: Double] = [:]
        return visibleSeries.flatMap { series in
            series.points.map { point in
                let bottom = heights[point.date, default: 0]
                let top = bottom + point.amount
                heights[point.date] = top
                return Self(series: series, point: point, bottom: bottom, top: top)
            }
        }
    }
}

struct NativeTimelineHoverIndex {
    struct Hit {
        let point: NativeTimelineSeries.Point
        let label: String
        let color: Color
        let position: CGPoint
    }

    private let series: [NativeTimelineSeries]
    private let pointsByDate: [Date: [(line: Int, point: NativeTimelineSeries.Point)]]
    private let dates: [Date]

    init(_ series: [NativeTimelineSeries]) {
        self.series = series
        var points: [Date: [(line: Int, point: NativeTimelineSeries.Point)]] = [:]
        for (line, group) in series.enumerated() {
            for point in group.points { points[point.date, default: []].append((line, point)) }
        }
        pointsByDate = points
        dates = points.keys.sorted()
    }

    func nearest(to cursor: CGPoint, within range: ClosedRange<Date>?, radius: CGFloat,
                 positionX: (Date) -> CGFloat?, positionY: (Double) -> CGFloat?) -> Hit? {
        var closest: Hit?
        var bestDistance = radius * radius
        for date in dates {
            if let range, !range.contains(date) { continue }
            guard let x = positionX(date) else { continue }
            let horizontal = (x - cursor.x) * (x - cursor.x)
            guard horizontal < bestDistance else { continue }
            for (line, point) in pointsByDate[date] ?? [] {
                guard let y = positionY(point.amount) else { continue }
                let distance = horizontal + (y - cursor.y) * (y - cursor.y)
                if distance < bestDistance {
                    bestDistance = distance
                    closest = Hit(point: point, label: series[line].label, color: series[line].color,
                                  position: CGPoint(x: x, y: y))
                }
            }
        }
        return closest
    }
}

struct NativeTimelineHoverOverlay: View {
    @Environment(\.runfacetPalette) private var palette
    let proxy: ChartProxy
    let index: NativeTimelineHoverIndex
    let barsByDate: [Date: [NativeTimelineBar]]
    let barHalfWidth: TimeInterval
    let plotSize: CGSize
    let metric: FullMetric
    let currency: String
    let clock: FullClock
    let timeZone: TimeZone
    let region: Locale
    let language: FullLanguage
    @State private var cursor: CGPoint?

    var body: some View {
        ZStack {
            Color.clear.contentShape(Rectangle())
                .onContinuousHover { phase in
                    switch phase {
                    case .active(let location): cursor = location
                    case .ended: cursor = nil
                    }
                }
            if let cursor, let hit = nearest(to: cursor) {
                Circle().fill(hit.color)
                    .overlay { Circle().strokeBorder(.white, lineWidth: 1) }
                    .frame(width: 8, height: 8)
                    .position(hit.position)
                    .allowsHitTesting(false)
                tooltip(hit).allowsHitTesting(false)
            }
        }.accessibilityHidden(true)
    }

    private func nearest(to cursor: CGPoint) -> NativeTimelineHoverIndex.Hit? {
        if barHalfWidth > 0 { return hoveredBar(at: cursor) }
        let radius: CGFloat = 14
        let lower: Date? = proxy.value(atX: max(0, cursor.x - radius))
        let upper: Date? = proxy.value(atX: min(plotSize.width, cursor.x + radius))
        let range = lower.flatMap { start in upper.map { min(start, $0)...max(start, $0) } }
        return index.nearest(to: cursor, within: range, radius: radius,
                             positionX: { proxy.position(forX: $0) }, positionY: { proxy.position(forY: $0) })
    }

    private func hoveredBar(at cursor: CGPoint) -> NativeTimelineHoverIndex.Hit? {
        guard let time: Date = proxy.value(atX: cursor.x),
              let amount: Double = proxy.value(atY: cursor.y),
              let date = barsByDate.keys.first(where: { abs($0.timeIntervalSince(time)) <= barHalfWidth }),
              let bar = barsByDate[date]?.last(where: { $0.bottom < $0.top && ($0.bottom...$0.top).contains(amount) }),
              let x = proxy.position(forX: date) else { return nil }
        return .init(point: bar.point, label: bar.series.label, color: bar.series.color,
                     position: CGPoint(x: x, y: cursor.y))
    }

    private func tooltip(_ hit: NativeTimelineHoverIndex.Hit) -> some View {
        let cardWidth = min(240, plotSize.width)
        let cardHeight: CGFloat = 70
        let x = hit.position.x + 12 + cardWidth <= plotSize.width
            ? hit.position.x + 12 + cardWidth / 2 : hit.position.x - 12 - cardWidth / 2
        let y = hit.position.y >= cardHeight + 8 ? hit.position.y - 8 - cardHeight / 2 : hit.position.y + 8 + cardHeight / 2
        return VStack(alignment: .leading, spacing: 2) {
            Text(clock.format(hit.point.date, in: timeZone, region: region, includeDate: true))
                .foregroundStyle(palette.muted)
            Text(hit.label).lineLimit(2).truncationMode(.middle)
            Text(fullTimelineTooltipValue(hit.point.amount, metric: metric, currency: currency, region: region,
                                          tokenLabel: language.text("tokens")))
                .fontWeight(.semibold).monospacedDigit()
        }
        .font(.caption)
        .padding(.horizontal, 10)
        .frame(width: cardWidth, height: cardHeight, alignment: .leading)
        .background(palette.soft, in: RoundedRectangle(cornerRadius: 8))
        .overlay { RoundedRectangle(cornerRadius: 8).strokeBorder(palette.border) }
        .position(x: min(plotSize.width - cardWidth / 2, max(cardWidth / 2, x)),
                  y: min(plotSize.height - cardHeight / 2, max(cardHeight / 2, y)))
    }
}

func fullTimelineTooltipValue(_ amount: Double, metric: FullMetric, currency: String, region: Locale,
                              tokenLabel: String) -> String {
    switch metric {
    case .tokens: return amount.formatted(.number.precision(.fractionLength(0)).locale(region)) + " " + tokenLabel
    case .cost: return amount.formatted(.currency(code: currency).precision(.fractionLength(2...8)).locale(region))
    }
}
