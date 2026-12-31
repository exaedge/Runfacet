import SwiftUI

enum FullActivityMetric: String, CaseIterable, Codable {
    case tokens
    case reasoning

    var label: String { self == .tokens ? "Tokens" : "Reasoning tokens" }
}

enum FullActivityResolution: String, CaseIterable, Codable {
    case hour = "1h"
    case halfHour = "30m"
    case quarterHour = "15m"

    var minutes: Int {
        switch self {
        case .hour: return 60
        case .halfHour: return 30
        case .quarterHour: return 15
        }
    }
}

struct FullActivityScope: Codable, Equatable, Sendable {
    let project: [String]
    let model: [String]
    let reasoning: [String]

    init(_ query: FullQuery) {
        project = query.project
        model = query.model
        reasoning = query.reasoning
    }

    var count: Int { project.count + model.count + reasoning.count }
}

struct ClaudeLimits: Decodable {
    struct Reading: Decodable {
        struct Point: Decodable {
            let time: String
            let remaining: Double
            let segment: Int
        }
        let minutes: Int
        let remaining: Double
        let reset_at: String?
        let points: [Point]
    }
    let updated_at: String?
    let stale: Bool
    let windows: [Reading]
}

struct ClaudeTelemetry: Decodable {
    let requests: Int
    let priced: Int
    let estimated_usd: Double?
    let effort: [String: Int]
    let compactions: Int
}

struct FullActivitySnapshot: Decodable {
    var claude_accounts: ClaudeAccounts?
    var claude_limits: ClaudeLimits?
    var claude_otel: ClaudeTelemetry?
    let generated_at: String
    let collection_checked_at: String?
    let scope: FullActivityScope
    let grids: [String: FullActivityGrid]

    var isComplete: Bool {
        let resolutions = FullActivityResolution.allCases
        guard let hourly = grids[FullActivityResolution.hour.rawValue],
              let first = hourly.cells.first, let last = hourly.cells.last else { return false }
        return grids.count == resolutions.count && resolutions.allSatisfy { resolution in
            guard let grid = grids[resolution.rawValue] else { return false }
            return grid.minutes == resolution.minutes && grid.cells.count == 72 * 60 / resolution.minutes
                && grid.cells.first?.start == first.start && grid.cells.last?.end == last.end
                && grid.thresholds.count == 3 && Set(grid.cells.map(\.id)).count == grid.cells.count
                && (grid.reasoning_thresholds?.count ?? 3) == 3
                && grid.cells.contains { $0.id == grid.current_bucket }
        }
    }
}

struct FullActivityGrid: Decodable {
    let minutes: Int
    let current_bucket: String
    let thresholds: [Int64]
    let reasoning_thresholds: [Int64]?
    let cells: [FullActivityCell]

    func peak(for metric: FullActivityMetric) -> FullActivityCell? {
        let highest = cells.max { ($0.value(for: metric) ?? 0, $0.id) < ($1.value(for: metric) ?? 0, $1.id) }
        return (highest?.value(for: metric) ?? 0) > 0 ? highest : nil
    }

    func thresholds(for metric: FullActivityMetric) -> [Int64]? {
        metric == .tokens ? thresholds : reasoning_thresholds
    }

    func level(for tokens: Int64?, metric: FullActivityMetric) -> Int {
        guard let tokens else { return -1 }
        guard let steps = thresholds(for: metric) else { return -1 }
        return tokens == 0 ? 0 : 1 + steps.filter { tokens > $0 }.count
    }

    var rows: [[FullActivityCell]] {
        let columns = 24 * 60 / minutes
        return stride(from: 0, to: cells.count, by: columns).map { start in
            Array(cells[start..<min(start + columns, cells.count)])
        }
    }

    func adjacentCell(from id: String, moving direction: MoveCommandDirection) -> FullActivityCell? {
        guard let index = cells.firstIndex(where: { $0.id == id }),
              let currentIndex = cells.firstIndex(where: { $0.id == current_bucket }) else { return nil }
        let columns = 24 * 60 / minutes
        let next: Int
        switch direction {
        case .left where index % columns > 0: next = index - 1
        case .right where index % columns < columns - 1: next = index + 1
        case .up: next = index - columns
        case .down: next = index + columns
        default: return nil
        }
        guard cells.indices.contains(next), next <= currentIndex else { return nil }
        return cells[next]
    }

    func columnTimeLabels(clock: FullClock,
                          timeZone: TimeZone, region: Locale) -> [[Int: String]] {
        rows.map { row in
            var labels: [Int: String] = [:]
            for column in stride(from: 0, to: row.count, by: 3 * 60 / minutes) {
                guard let start = fullParseDate(row[column].start) else { continue }
                labels[column] = clock.format(start, in: timeZone, region: region, includeDate: false)
            }
            if let last = row.last, let end = fullParseDate(last.end) {
                labels[row.count - 1] = clock.format(end, in: timeZone, region: region, includeDate: false)
            }
            return labels
        }
    }

    func rowLabel(first: FullActivityCell, last: FullActivityCell, timeZone: TimeZone, region: Locale) -> String? {
        guard let start = fullParseDate(first.start), let end = fullParseDate(last.end) else { return nil }
        var calendar = Calendar.autoupdatingCurrent
        calendar.timeZone = timeZone
        let day = Date.FormatStyle(locale: region, calendar: calendar, timeZone: timeZone).day()
        let monthAndDay = day.month(.abbreviated)
        let from = start.formatted(monthAndDay)
        if calendar.isDate(start, inSameDayAs: end) { return from }
        let sameMonth = calendar.isDate(start, equalTo: end, toGranularity: .month)
        return "\(from) → \(end.formatted(sameMonth ? day : monthAndDay))"
    }

    func detailLabel(for cell: FullActivityCell, clock: FullClock, timeZone: TimeZone, region: Locale) -> String? {
        guard let start = fullParseDate(cell.start),
              let times = timeRange(for: cell, clock: clock, timeZone: timeZone, region: region) else { return nil }
        var calendar = Calendar.autoupdatingCurrent
        calendar.timeZone = timeZone
        let day = start.formatted(Date.FormatStyle(locale: region, calendar: calendar, timeZone: timeZone)
            .month(.abbreviated).day())
        return "\(day) · \(times)"
    }

    func timeRange(for cell: FullActivityCell, clock: FullClock, timeZone: TimeZone, region: Locale) -> String? {
        guard let start = fullParseDate(cell.start), let end = fullParseDate(cell.end) else { return nil }
        var calendar = Calendar.autoupdatingCurrent
        calendar.timeZone = timeZone
        let from = clock.format(start, in: timeZone, region: region, includeDate: false)
        let to = clock.format(end, in: timeZone, region: region, includeDate: false)
        return "\(from)–\(to)\(calendar.isDate(start, inSameDayAs: end) ? "" : " ⁺¹")"
    }

    func selectedCell(for savedID: String?) -> FullActivityCell? {
        if let savedID {
            if let exact = cells.first(where: { $0.id == savedID }) { return exact }
            if let first = cells.first, let start = fullParseDate(first.start), let savedStart = fullParseDate(savedID) {
                // Follow the selected cell's midpoint when Live shifts the rolling window.
                let length = TimeInterval(minutes * 60)
                let index = Int(floor((savedStart.timeIntervalSince(start) + length / 2) / length))
                if cells.indices.contains(index) { return cells[index] }
            }
        }
        return cells.last { $0.tokens != nil } ?? cells.first { $0.id == current_bucket }
    }
}

struct FullActivityCell: Decodable, Identifiable {
    let bucket: String
    let start: String
    let end: String
    let tokens: Int64?
    let reasoning_tokens: Int64?
    let partial: Bool
    var id: String { bucket }

    func value(for metric: FullActivityMetric) -> Int64? {
        metric == .tokens ? tokens : reasoning_tokens
    }
}

private struct ClaudeHistory: View {
    let window: ClaudeLimits.Reading
    let minutes: Int

    var body: some View {
        Canvas { context, size in
            let parser = ISO8601DateFormatter()
            parser.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
            let fallback = ISO8601DateFormatter()
            let end = Date()
            let duration = Double(minutes * 60)
            var last: (CGPoint, Int)?
            for sample in window.points {
                guard let stamp = parser.date(from: sample.time) ?? fallback.date(from: sample.time) else { continue }
                let point = CGPoint(x: size.width * (1 + stamp.timeIntervalSince(end) / duration),
                                    y: 2 + (size.height - 4) * (1 - sample.remaining / 100))
                if let (prior, segment) = last, segment == sample.segment {
                    var line = Path()
                    line.move(to: prior)
                    line.addLine(to: point)
                    context.stroke(line, with: .color(.accentColor), lineWidth: 1.5)
                }
                context.fill(Path(ellipseIn: CGRect(x: point.x - 1.5, y: point.y - 1.5, width: 3, height: 3)),
                             with: .color(.accentColor))
                last = (point, sample.segment)
            }
        }.frame(height: 88).clipped()
        .accessibilityLabel("Remaining over time, \(window.points.count) observations")
    }
}

struct NativeFullActivityView: View {
    @Environment(\.runfacetPalette) private var palette
    @StateObject private var heatmapKeyboard = HeatmapKeyboard()
    @ObservedObject var model: NativeFullModel
    @Binding var resolution: FullActivityResolution
    @Binding var selection: [FullActivityResolution: String]
    let usageLimits: NativeCodexUsageLimitsModel
    let clock: FullClock
    let timeZone: TimeZone
    let region: Locale
    let language: FullLanguage

    @ViewBuilder private var claudeSignals: some View {
        let limits = model.displayedActivity?.claude_limits
        Text("Usage limits · Status line").font(.headline)
        if limits?.windows.isEmpty == true {
            Text("Claude Code reports these limits on Pro, Max and Ultra after an API response. Team and Enterprise may omit them.").foregroundStyle(palette.muted)
        }
        if let stamp = limits?.updated_at {
            Text("Last reading " + date(stamp) + (limits?.stale == true ? " · Reading delayed" : "")).foregroundStyle(palette.muted)
        }
        HStack(alignment: .top, spacing: 20) {
            ForEach([300, 10080], id: \.self) { minutes in
                VStack(alignment: .leading, spacing: 8) {
                    Text(minutes == 300 ? "5h limit" : "Weekly limit").font(.headline)
                    if let item = limits?.windows.first(where: { $0.minutes == minutes }) {
                        HStack(spacing: 16) {
                            ZStack {
                                Circle().stroke(palette.soft, lineWidth: 10)
                                Circle().trim(from: 0, to: CGFloat(item.remaining / 100))
                                    .stroke(palette.link, lineWidth: 10).rotationEffect(.degrees(-90))
                                Text("\(Int(item.remaining.rounded()))%").font(.headline)
                            }.frame(width: 80, height: 80)
                            VStack(alignment: .leading) {
                                Text("\(100 - Int(item.remaining.rounded()))% used")
                                Text("\(Int(item.remaining.rounded()))% remaining")
                                if let reset = item.reset_at { Text("Resets " + date(reset)) }
                            }
                        }.padding(8)
                        Text("Remaining over time").font(.caption)
                        ClaudeHistory(window: item, minutes: minutes)
                    } else {
                        Text("No current reading").foregroundStyle(palette.muted)
                    }
                }.frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        if let info = model.displayedActivity?.claude_otel {
            Text("OpenTelemetry · Last 72h · All projects").font(.headline)
            Text("Observed events only. Reported separately from Session logs.").foregroundStyle(palette.muted)
            let usd = info.estimated_usd.map { String(format: "$%.4f", $0) } ?? "Unavailable"
            Text("Estimated cost: \(usd) · \(info.priced) of \(info.requests) requests priced")
            let effort = info.effort.keys.sorted().map { $0 + " × " + String(info.effort[$0] ?? 0) }
            Text("Effort: " + (effort.isEmpty ? "Unavailable" : effort.joined(separator: " · ")))
            Text("Successful compactions: \(info.compactions) observed")
        }
    }

    private var metric: FullActivityMetric { model.activityMetric }

    private var colors: [Color] {
        let strengths = palette.dark ? [0.34, 0.52, 0.74, 1.0] : [0.24, 0.44, 0.68, 1.0]
        return [palette.soft] + strengths.map { palette.link.opacity($0) }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                HStack {
                    NativeStartupViewButton(language: language, compact: true, save: model.saveStartupView)
                    HStack(spacing: 6) {
                        ForEach(FullActivityResolution.allCases, id: \.self) { option in
                            Button(option.rawValue) {
                                heatmapKeyboard.blur()
                                resolution = option
                            }
                                .buttonStyle(NativeActionButtonStyle(primary: option == resolution, compact: true))
                                .accessibilityValue(option == resolution ? language.text("Selected") : "")
                                .accessibilityIdentifier("activity-resolution-" + option.rawValue)
                        }
                    }.accessibilityLabel(language.text("Bucket"))
                    Text("3d").font(.caption).foregroundStyle(palette.muted)
                    if model.activityScope.count > 0 {
                        language.localized("\(model.activityScope.count) filters from Overview")
                            .font(.caption).foregroundStyle(palette.muted)
                    }
                    Spacer()
                    HStack(spacing: 6) {
                        ForEach(FullActivityMetric.allCases, id: \.self) { option in
                            Button(language.text(option.label)) {
                                heatmapKeyboard.blur()
                                model.activityMetric = option
                            }
                                .buttonStyle(NativeActionButtonStyle(primary: option == metric, compact: true))
                                .accessibilityValue(option == metric ? language.text("Selected") : "")
                                .accessibilityIdentifier("activity-metric-" + option.rawValue)
                        }
                    }.accessibilityLabel(language.text("Metric"))
                }
                if model.activityUnavailable {
                    Text(language.text(model.displayedActivity == nil ? "Activity unavailable" : "Activity refresh failed"))
                        .foregroundStyle(.orange)
                }
                if let data = model.displayedActivity, let value = data.grids[resolution.rawValue] {
                    let savedID = selection[resolution]
                    let selected = value.selectedCell(for: savedID)
                    let highlightedID = savedID == nil ? nil : selected?.id
                    chart(value, selectedID: heatmapKeyboard.isFocused ? selected?.id : highlightedID)
                    if let selected {
                        selectionSummary(selected, grid: value)
                    }
                    if let peak = value.peak(for: metric), let tokens = peak.value(for: metric),
                       let span = value.detailLabel(for: peak, clock: clock, timeZone: timeZone, region: region) {
                        let peakSelected = highlightedID == peak.id
                        Button {
                            heatmapKeyboard.blur()
                            selection[resolution] = peakSelected ? nil : peak.id
                        } label: {
                            Label {
                                language.localized("Peak \(span) · \(legendNumber(tokens))")
                            } icon: {
                                Image(systemName: "arrow.up.right")
                            }
                        }.buttonStyle(NativeActionButtonStyle(primary: peakSelected, compact: true))
                            .help(summary(peak, current: peak.id == value.current_bucket))
                            .accessibilityValue(peakSelected ? language.text("Selected") : "")
                            .accessibilityIdentifier("activity-peak")
                    }
                } else if model.activityPending {
                    ProgressView(language.text("Reading usage data…"))
                }
                if model.isClaude {
                    claudeSignals
                } else {
                    NativeCodexUsageLimits(model: usageLimits, clock: clock, region: region)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.trailing, 8)
        }
    }

    private func selectionSummary(_ cell: FullActivityCell, grid: FullActivityGrid) -> some View {
        let current = cell.id == grid.current_bucket
        let detail = grid.detailLabel(for: cell, clock: clock, timeZone: timeZone, region: region)
        let exact = summary(cell, current: current)
        let tokens = cell.value(for: metric)
        return VStack(alignment: .leading, spacing: 4) {
            Group {
                if let tokens { Text(tokensText(legendNumber(tokens))) }
                else { language.localized("No data") }
            }.font(.title2.weight(.semibold)).monospacedDigit()
                .help(tokens.map { tokensText(number($0)) } ?? language.text("No data"))
            if let detail {
                HStack(spacing: 8) {
                    Text(detail).monospacedDigit()
                    if current {
                        language.localized("In progress").foregroundStyle(palette.link)
                    }
                }.font(.callout).foregroundStyle(palette.muted)
            }
        }.textSelection(.enabled)
            .accessibilityElement(children: .ignore).accessibilityLabel(exact)
            .accessibilityIdentifier("activity-selection-summary")
    }

    private func chart(_ value: FullActivityGrid, selectedID: String?) -> some View {
        let rows = value.rows
        let columnCount = 24 * 60 / value.minutes
        let cardWidth: CGFloat = 1_200
        let cardPadding: CGFloat = 14
        let labelWidth: CGFloat = 128
        let labelSpacing: CGFloat = 12
        let gridWidth = cardWidth - 2 * cardPadding - labelWidth - labelSpacing
        // Keep the total grid spacing and row height consistent across resolutions.
        let totalSpacing: CGFloat = 23 * 4
        let tileWidth = (gridWidth - totalSpacing) / CGFloat(columnCount)
        let columnSpacing = totalSpacing / CGFloat(columnCount - 1)
        let columns = Array(repeating: GridItem(.flexible(minimum: 0, maximum: tileWidth), spacing: columnSpacing), count: columnCount)
        let cellAspect = CGFloat(24) / CGFloat(columnCount)
        let cellFrame = Color.clear.aspectRatio(cellAspect, contentMode: .fit)
            .frame(minWidth: 0, maxWidth: .infinity, maxHeight: 30)
        let labelsByRow = value.columnTimeLabels(clock: clock, timeZone: timeZone, region: region)
        // Each row uses its own times when local clock changes shift a daily row.
        let sharedAxis = labelsByRow.dropFirst().allSatisfy { $0 == labelsByRow.first }
        let currentID = value.current_bucket
        let futureIDs = Set(value.cells.drop(while: { $0.id != currentID }).dropFirst().map(\.id))
        return VStack(alignment: .leading, spacing: 8) {
            language.localized(metric == .tokens
                               ? "Tokens per \(fullBucketLabel(value.minutes))"
                               : "Reasoning tokens per \(fullBucketLabel(value.minutes))")
                .font(.headline).textSelection(.enabled)
            VStack(alignment: .leading, spacing: 6) {
                ForEach(rows.indices, id: \.self) { index in
                    let row = rows[index]
                    if let first = row.first, let last = row.last {
                        VStack(alignment: .leading, spacing: 8) {
                            if labelsByRow.indices.contains(index), index == 0 || !sharedAxis {
                                timeAxis(labelsByRow[index], columns: columns)
                                    .frame(maxWidth: gridWidth, alignment: .leading)
                                    .padding(.leading, labelWidth + labelSpacing)
                            }
                            HStack(spacing: labelSpacing) {
                                let range = "\(date(first.start)) – \(date(last.end))"
                                let rowLabel = value.rowLabel(first: first, last: last, timeZone: timeZone, region: region)
                                Text(rowLabel ?? range)
                                    .font(.system(size: 17, weight: .semibold)).monospacedDigit()
                                    .lineLimit(1).minimumScaleFactor(0.75)
                                    .frame(width: labelWidth, alignment: .leading)
                                    .help(range).accessibilityLabel(range)
                                LazyVGrid(columns: columns, alignment: .leading, spacing: 4) {
                                    ForEach(row) { cell in
                                        if futureIDs.contains(cell.id) {
                                            cellFrame
                                                .accessibilityHidden(true).allowsHitTesting(false)
                                        } else {
                                            let current = currentID == cell.id
                                            let label = summary(cell, current: current)
                                            Button {
                                                selection[resolution] = cell.id
                                                heatmapKeyboard.focus()
                                            } label: {
                                                cellFrame.overlay {
                                                    tile(value.level(for: cell.value(for: metric), metric: metric),
                                                         cornerRadius: 4 * cellAspect)
                                                }
                                                    .overlay {
                                                        if selectedID == cell.id {
                                                            RoundedRectangle(cornerRadius: 4 * cellAspect)
                                                                .strokeBorder(palette.text, lineWidth: cellAspect == 1 ? 2 : 1)
                                                        }
                                                    }.overlay(alignment: .topTrailing) {
                                                        if current {
                                                            GeometryReader { cellGeometry in
                                                                let side = min(cellGeometry.size.width, cellGeometry.size.height)
                                                                let inset = min(3, side * 0.12)
                                                                let width = min(9, side - 2 * inset)
                                                                let height = min(max(6, width), cellGeometry.size.height - 2 * inset)
                                                                currentCellMarker(width: width, height: height)
                                                                    .padding([.top, .trailing], inset)
                                                                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topTrailing)
                                                            }.clipped().allowsHitTesting(false)
                                                        }
                                                    }.contentShape(Rectangle())
                                            }
                                            .buttonStyle(.plain).focusable(false).help(label)
                                            .accessibilityLabel(label)
                                            .accessibilityValue(selectedID == cell.id ? language.text("Selected") : "")
                                            .accessibilityIdentifier("activity-cell-" + cell.id)
                                        }
                                    }
                                }.frame(maxWidth: gridWidth, alignment: .leading)
                            }
                        }
                    }
                }
            }
            .background {
                HeatmapKeyReceiver(keyboard: heatmapKeyboard) { direction in
                    guard let selected = value.selectedCell(for: selection[resolution]),
                          let next = value.adjacentCell(from: selected.id, moving: direction) else { return }
                    selection[resolution] = next.id
                }
            }
            HStack(spacing: 12) {
                legendItem(-1, language.text("No data"))
                if let steps = value.thresholds(for: metric) {
                    legendItem(0, "0")
                    legendItem(1, "1–\(legendNumber(steps[0]))")
                        .help("1–\(number(steps[0]))")
                    legendItem(2, "\(legendNumber(steps[0] + 1))–\(legendNumber(steps[1]))")
                        .help("\(number(steps[0] + 1))–\(number(steps[1]))")
                    legendItem(3, "\(legendNumber(steps[1] + 1))–\(legendNumber(steps[2]))")
                        .help("\(number(steps[1] + 1))–\(number(steps[2]))")
                    legendItem(4, ">\(legendNumber(steps[2]))")
                        .help(">\(number(steps[2]))")
                }
            }.font(.caption).foregroundStyle(palette.muted)
        }.padding(cardPadding)
            .frame(maxWidth: cardWidth, alignment: .leading)
            .background(palette.window, in: RoundedRectangle(cornerRadius: 8))
    }

    private func currentCellMarker(width: CGFloat, height: CGFloat) -> some View {
        let fill = palette.dark ? Color.white : palette.text
        let outline = palette.dark ? palette.window : Color.white
        return Capsule().fill(fill).frame(width: width, height: height)
            .overlay(Capsule().strokeBorder(outline, lineWidth: min(1.5, width * 0.18)))
            .shadow(color: palette.link.opacity(0.55), radius: 4)
            .accessibilityHidden(true)
            .allowsHitTesting(false)
    }

    private func timeAxis(_ labels: [Int: String], columns: [GridItem]) -> some View {
        LazyVGrid(columns: columns, alignment: .leading, spacing: 0) {
            ForEach(columns.indices, id: \.self) { column in
                let rightEdge = column == columns.count - 1
                Color.clear.frame(height: 20).overlay(alignment: rightEdge ? .bottomTrailing : .bottomLeading) {
                    if let label = labels[column] {
                        VStack(alignment: rightEdge ? .trailing : .leading, spacing: 2) {
                            Text(label).font(.caption2).monospacedDigit()
                            Rectangle().frame(width: 1, height: 4).accessibilityHidden(true)
                        }
                        .foregroundStyle(palette.muted)
                        .fixedSize()
                    }
                }
            }
        }.accessibilityHidden(true)
    }

    private func tile(_ level: Int, cornerRadius: CGFloat = 4) -> some View {
        RoundedRectangle(cornerRadius: cornerRadius).fill(level < 0 ? .clear : colors[level])
            .overlay {
                if level < 0 {
                    RoundedRectangle(cornerRadius: cornerRadius)
                        .strokeBorder(palette.muted.opacity(0.25), lineWidth: 1)
                }
            }
    }

    private func legendItem(_ level: Int, _ label: String) -> some View {
        HStack(spacing: 4) {
            tile(level).frame(width: 11, height: 11).accessibilityHidden(true)
            Text(label).monospacedDigit()
        }
    }

    private func date(_ stamp: String) -> String {
        fullLocalDateTime(stamp, clock: clock, timeZone: timeZone, region: region)
    }

    private func summary(_ cell: FullActivityCell, current: Bool) -> String {
        let total = cell.value(for: metric).map { tokensText(number($0)) }
            ?? language.text("No data")
        let status = current ? " · " + language.text("In progress") : ""
        return "\(date(cell.start)) – \(date(cell.end)) · \(total)\(status)"
    }

    private func tokensText(_ amount: String) -> String {
        String(format: language.text(metric == .tokens ? "%@ tokens" : "%@ reasoning tokens"),
               locale: language.locale, amount)
    }

    private func number(_ tokens: Int64) -> String { tokens.formatted(.number.locale(region)) }

    private func legendNumber(_ tokens: Int64) -> String {
        let (scaled, suffix) = fullTokenScale(Double(tokens))
        return scaled.formatted(.number.precision(.fractionLength(0...1)).locale(region)) + suffix
    }
}

@MainActor
private final class HeatmapKeyboard: ObservableObject {
    @Published var isFocused = false
    weak var view: NSView?

    func focus() { view?.window?.makeFirstResponder(view) }

    func blur() {
        guard let view, let window = view.window, window.firstResponder === view else { return }
        window.makeFirstResponder(nil)
    }
}

private struct HeatmapKeyReceiver: NSViewRepresentable {
    let keyboard: HeatmapKeyboard
    var move: (MoveCommandDirection) -> Void

    func makeNSView(context: Context) -> Receiver {
        let view = Receiver()
        view.keyboard = keyboard
        keyboard.view = view
        return view
    }

    func updateNSView(_ view: Receiver, context: Context) { view.move = move }

    final class Receiver: NSView {
        weak var keyboard: HeatmapKeyboard?
        var move: ((MoveCommandDirection) -> Void)?

        override var acceptsFirstResponder: Bool { true }
        override func hitTest(_ point: NSPoint) -> NSView? { nil }

        override func becomeFirstResponder() -> Bool {
            reportFocus(true)
            return true
        }

        override func resignFirstResponder() -> Bool {
            reportFocus(false)
            return true
        }

        private func reportFocus(_ focused: Bool) {
            DispatchQueue.main.async { [weak keyboard] in keyboard?.isFocused = focused }
        }

        override func keyDown(with event: NSEvent) { interpretKeyEvents([event]) }
        override func moveLeft(_ sender: Any?) { move?(.left) }
        override func moveRight(_ sender: Any?) { move?(.right) }
        override func moveUp(_ sender: Any?) { move?(.up) }
        override func moveDown(_ sender: Any?) { move?(.down) }
        override func insertTab(_ sender: Any?) { leaveFocus(forward: true) }
        override func insertBacktab(_ sender: Any?) { leaveFocus(forward: false) }

        private func leaveFocus(forward: Bool) {
            guard let window else { return }
            if forward { window.selectNextKeyView(self) }
            else { window.selectPreviousKeyView(self) }
            if window.firstResponder === self { window.makeFirstResponder(nil) }
        }
    }
}
