import Charts
import ServiceManagement
import SwiftUI

@MainActor
final class NativeCodexUsageLimitsModel: ObservableObject {
    @Published private(set) var snapshot: CodexUsageLimits?
    @Published private(set) var updated: Date?
    @Published private(set) var error: CodexUsageLimitsError?
    @Published private(set) var loading = false
    @Published private(set) var history: UsageLimitHistory?
    @Published private(set) var backgroundStatus: SMAppService.Status?
    @Published private(set) var backgroundError = false

    private let fetch: @Sendable () async throws -> CodexUsageLimitsReading
    private let store: UsageLimitHistoryStore?
    private let background: SMAppService?
    private var accountScope: UsageLimitAccount?
    private var request: Task<Void, Never>?

    convenience init() {
        let store = UsageLimitHistoryStore.local()
        let synthetic = Bundle.main.object(forInfoDictionaryKey: "AUIUsageLimitsFixture") as? Bool == true
        let label = synthetic
            ? (Bundle.main.bundleIdentifier ?? "") + UsageLimitHistoryStore.serviceSuffix
            : UsageLimitHistoryStore.serviceLabel
        let plist = label + ".plist"
        let bundled = Bundle.main.bundleURL.appendingPathComponent("Contents/Library/LaunchAgents/\(plist)")
        let service = store != nil && FileManager.default.fileExists(atPath: bundled.path)
            ? SMAppService.agent(plistName: plist) : nil
        self.init(store: store, background: service) {
            try await CodexUsageLimitsClient.local().fetchReading(includeAccount: store != nil)
        }
    }

    convenience init(fetch: @escaping @Sendable () async throws -> CodexUsageLimits) {
        self.init(store: nil) { CodexUsageLimitsReading(snapshot: try await fetch()) }
    }

    init(store: UsageLimitHistoryStore?, background: SMAppService? = nil,
         fetch: @escaping @Sendable () async throws -> CodexUsageLimitsReading) {
        self.fetch = fetch
        self.store = store
        self.background = background
        backgroundStatus = background?.status
    }

    deinit { request?.cancel() }

    var latestObservation: UsageLimitHistory.Sample? {
        guard let updated, let sample = history?.samples.last(where: \.observed), sample.time > updated
        else { return nil }
        return sample
    }

    var showsHistory: Bool { store != nil }
    var historyAccountUnavailable: Bool { showsHistory && snapshot != nil && accountScope == nil }

    func readHistory() {
        let status = background?.status
        if status != backgroundStatus { backgroundStatus = status }
        let saved = store?.read()
        let scoped = saved?.matches(accountScope) == true ? saved : nil
        let accountChanged = history != nil && saved != nil && scoped == nil
        if scoped != history { history = scoped }
        if accountChanged { refresh() }
    }

    func setBackgroundEnabled(_ enabled: Bool) {
        guard let background else { return }
        do {
            if enabled { try background.register() } else { try background.unregister() }
            backgroundError = false
        } catch {
            backgroundError = true
        }
        readHistory()
        if enabled { loadIfNeeded() }
    }

    func loadIfNeeded() {
        if updated == nil && error == nil { refresh() }
    }

    func refresh() {
        guard !loading else { return }
        loading = true
        request = Task { [weak self, fetch] in
            do {
                let response = try await fetch()
                guard let self, !Task.isCancelled else { return }
                snapshot = response.snapshot
                accountScope = response.accountScope
                updated = Date()
                error = nil
                loading = false
                readHistory()
            } catch {
                guard let self, !Task.isCancelled else { return }
                self.error = (error as? CodexUsageLimitsError) ?? .unavailable
                loading = false
                if self.error == .signInRequired {
                    accountScope = nil
                    snapshot = nil
                    updated = nil
                }
                readHistory()
            }
        }
    }
}

struct NativeCodexUsageLimits: View {
    @Environment(\.runfacetPalette) private var palette
    @ObservedObject var model: NativeCodexUsageLimitsModel
    let clock: FullClock
    let region: Locale

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Divider()
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 12) {
                    heading.fixedSize()
                    Spacer(minLength: 0)
                    refreshControls.fixedSize()
                }
                VStack(alignment: .leading, spacing: 8) {
                    heading
                    refreshControls
                }
            }
            if let error = model.error {
                Label(errorMessage(error), systemImage: "exclamationmark.circle")
                    .font(.caption).foregroundStyle(.orange)
            }
            if let status = model.backgroundStatus { backgroundControls(status) }
            if model.historyAccountUnavailable {
                Text("History is unavailable until Codex identifies the signed-in account.")
                    .font(.caption).foregroundStyle(palette.muted)
            }
            if let snapshot = model.snapshot {
                TimelineView(.periodic(from: .now, by: 30)) { context in
                    contents(snapshot, now: context.date)
                }
            } else if model.loading {
                ProgressView("Reading Codex usage limits…").controlSize(.small)
            }
        }
        .accessibilityIdentifier("codex-usage-limits")
        .task {
            model.loadIfNeeded()
            while !Task.isCancelled {
                model.readHistory()
                try? await Task.sleep(for: .seconds(30))
            }
        }
    }

    private var heading: some View {
        Text("Codex Usage Limits").font(.headline).accessibilityAddTraits(.isHeader)
    }

    private var refreshControls: some View {
        HStack(spacing: 8) {
            if let updated = model.latestObservation?.time ?? model.updated {
                Text("Updated \(format(updated))").font(.caption).foregroundStyle(palette.muted)
            }
            if model.error != nil, model.updated != nil {
                Text("Stale").font(.caption.weight(.semibold)).foregroundStyle(.orange)
            }
            Button { model.refresh() } label: {
                Label(model.loading ? "Refreshing…" : "Refresh", systemImage: "arrow.clockwise")
            }
            .buttonStyle(NativeActionButtonStyle(compact: true))
            .disabled(model.loading)
            .accessibilityLabel("Refresh Codex usage limits")
            .accessibilityIdentifier("codex-usage-limits-refresh")
        }
    }

    @ViewBuilder
    private func backgroundControls(_ status: SMAppService.Status) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            switch status {
            case .enabled:
                HStack {
                    Text("Recording every 15 minutes").font(.caption).foregroundStyle(palette.muted)
                    Spacer(minLength: 0)
                    Button("Stop recording") { model.setBackgroundEnabled(false) }
                        .buttonStyle(NativeActionButtonStyle(compact: true))
                }
            case .requiresApproval:
                Text("Allow Runfacet in Login Items to record while the app is closed.")
                    .font(.caption).foregroundStyle(palette.muted)
                HStack {
                    Button("Open Login Items") { SMAppService.openSystemSettingsLoginItems() }
                    Button("Stop recording") { model.setBackgroundEnabled(false) }
                }.buttonStyle(NativeActionButtonStyle(compact: true))
            default:
                Button("Enable 15-minute history") { model.setBackgroundEnabled(true) }
                    .buttonStyle(NativeActionButtonStyle(compact: true))
            }
            if model.backgroundError {
                Text("Runfacet could not change background recording. Check Login Items in System Settings.")
                    .font(.caption).foregroundStyle(.orange)
            }
        }
    }

    private func currentBuckets(_ snapshot: CodexUsageLimits) -> [(id: String, bucket: CodexUsageLimits.Bucket)] {
        guard let observation = model.latestObservation else {
            return snapshot.buckets.filter { !$0.bucket.windows.isEmpty }
        }
        let grouped = Dictionary(grouping: observation.windows, by: { $0.key.bucket })
        let names = Dictionary(uniqueKeysWithValues: snapshot.buckets.map { ($0.id, $0.bucket) })
        return grouped.keys.sorted().compactMap { id in
            guard let values = grouped[id] else { return nil }
            func window(_ slot: String) -> CodexUsageLimits.Window? {
                values.first(where: { $0.key.slot == slot }).map {
                    .init(usedPercent: 100 - $0.remaining, windowDurationMins: $0.key.minutes,
                          resetsAt: $0.reset?.timeIntervalSince1970)
                }
            }
            return (id, .init(limitId: id, limitName: names[id]?.limitName,
                              primary: window("primary"), secondary: window("secondary"), credits: nil))
        }
    }

    private func contents(_ snapshot: CodexUsageLimits, now: Date) -> some View {
        let buckets = currentBuckets(snapshot)
        return VStack(alignment: .leading, spacing: 12) {
            if buckets.isEmpty {
                Text("No usage windows returned.").font(.callout).foregroundStyle(palette.muted)
            }
            ForEach(buckets, id: \.id) { item in
                if buckets.count > 1 || item.id != "codex" {
                    Text(item.bucket.limitName ?? item.id).font(.subheadline.weight(.semibold))
                }
                windowGroup(item.bucket, id: item.id, now: now)
            }
            if snapshot.rateLimitResetCredits != nil || snapshot.credits?.display != nil {
                if !buckets.isEmpty { Divider() }
                ViewThatFits(in: .horizontal) {
                    HStack(alignment: .top, spacing: 18) {
                        creditSummaries(snapshot, now: now)
                    }.fixedSize(horizontal: true, vertical: false)
                    VStack(alignment: .leading, spacing: 8) {
                        creditSummaries(snapshot, now: now)
                    }
                }
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(palette.soft.opacity(0.45), in: RoundedRectangle(cornerRadius: palette.radius))
        .overlay(RoundedRectangle(cornerRadius: palette.radius).strokeBorder(palette.border))
    }

    private func windowGroup(_ bucket: CodexUsageLimits.Bucket, id: String, now: Date) -> some View {
        let singleWeeklyWindow = bucket.windows.filter { $0.windowDurationMins == CodexUsageLimits.Window.weeklyMinutes }
            .count == 1
        return VStack(alignment: .leading, spacing: 20) {
            if let primary = bucket.primary {
                window(primary, bucket: id, slot: "primary", followingWeeklySlot: singleWeeklyWindow, now: now)
            }
            if bucket.primary != nil, bucket.secondary != nil {
                Divider()
            }
            if let secondary = bucket.secondary {
                window(secondary, bucket: id, slot: "secondary", followingWeeklySlot: singleWeeklyWindow, now: now)
            }
        }
    }

    @ViewBuilder
    private func window(_ value: CodexUsageLimits.Window, bucket: String, slot: String, followingWeeklySlot: Bool,
                        now: Date) -> some View {
        let key = UsageLimitWindowKey(bucket: bucket, slot: slot, minutes: value.windowDurationMins)
        if model.showsHistory {
            ViewThatFits(in: .horizontal) {
                UsageLimitColumns {
                    windowSummary(value, now: now)
                    historyChart(key, followingWeeklySlot: followingWeeklySlot, now: now)
                }
                VStack(alignment: .leading, spacing: UsageLimitColumns.spacing) {
                    windowSummary(value, now: now)
                    historyChart(key, followingWeeklySlot: followingWeeklySlot, now: now)
                }
            }
        } else {
            windowSummary(value, now: now)
        }
    }

    private func windowSummary(_ value: CodexUsageLimits.Window, now: Date) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(value.title).font(.subheadline.weight(.semibold)).accessibilityAddTraits(.isHeader)
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 22) {
                    remainingDonut(value, diameter: 166)
                    resetSummary(value, now: now, horizontalLegend: true)
                }.fixedSize(horizontal: true, vertical: false)
                HStack(spacing: 12) {
                    remainingDonut(value, diameter: 132)
                    resetSummary(value, now: now, horizontalLegend: false)
                }.fixedSize(horizontal: true, vertical: false)
                VStack(alignment: .leading, spacing: 12) {
                    remainingDonut(value, diameter: 132)
                    resetSummary(value, now: now, horizontalLegend: false)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func remainingDonut(_ value: CodexUsageLimits.Window, diameter: CGFloat) -> some View {
        let lineWidth: CGFloat = diameter >= 166 ? 19 : 16
        let usedRatio = min(1, value.used / 100)
        return ZStack {
            Circle().stroke(palette.link.opacity(0.20), lineWidth: lineWidth)
            if usedRatio < 1 {
                Circle().trim(from: usedRatio, to: 1)
                    .stroke(palette.link, lineWidth: lineWidth)
                    .rotationEffect(.degrees(-90))
            }
            VStack(spacing: 1) {
                Text(percentage(value.left))
                    .font(.system(size: diameter >= 166 ? 31 : 25, weight: .semibold))
                    .monospacedDigit()
                    .lineLimit(1)
                    .minimumScaleFactor(0.7)
                Text("remaining").font(.caption).foregroundStyle(palette.muted)
            }
            .padding(lineWidth)
        }
        .padding(lineWidth / 2)
        .frame(width: diameter, height: diameter)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(percentage(value.left)) remaining")
    }

    private func resetSummary(_ value: CodexUsageLimits.Window, now: Date, horizontalLegend: Bool) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Resets in").font(.caption).foregroundStyle(palette.muted)
            if let reset = value.reset {
                Text(Self.countdown(to: reset, at: now))
                    .font(.system(size: 28, weight: .semibold)).monospacedDigit()
                Text(format(reset)).font(.caption).foregroundStyle(palette.muted)
            } else {
                Text("Unavailable").font(.callout).foregroundStyle(palette.muted)
            }
            let layout = horizontalLegend
                ? AnyLayout(HStackLayout(spacing: 12))
                : AnyLayout(VStackLayout(alignment: .leading, spacing: 5))
            layout {
                allowanceLegend("\(percentage(value.used)) used", tint: palette.link.opacity(0.20))
                allowanceLegend("\(percentage(value.left)) remaining", tint: palette.link)
            }
            .font(.caption).monospacedDigit().padding(.top, 10)
            .accessibilityElement(children: .combine)
        }
    }

    private func allowanceLegend(_ label: String, tint: Color) -> some View {
        HStack(spacing: 5) {
            RoundedRectangle(cornerRadius: 2).fill(tint).frame(width: 10, height: 10)
                .accessibilityHidden(true)
            Text(label)
        }
    }

    private func historyChart(_ key: UsageLimitWindowKey, followingWeeklySlot: Bool, now: Date) -> some View {
        let range = key.historyRange(endingAt: now)
        let points = model.history?.points(for: key, during: range, followingWeeklySlot: followingWeeklySlot) ?? []
        let segmentSizes = Dictionary(grouping: points, by: \.segment).mapValues(\.count)
        let visibleRange = key.visibleHistoryRange(range, firstObservation: points.first?.time)
        let planChanges = model.history?.planChanges(during: visibleRange) ?? []
        return VStack(alignment: .leading, spacing: 6) {
            Text("Remaining over time").font(.caption.weight(.semibold))
            if key.isWeekly || !points.isEmpty {
                Chart {
                    if points.isEmpty, planChanges.isEmpty {
                        RuleMark(y: .value("Remaining %", 0)).foregroundStyle(.clear)
                    }
                    ForEach(planChanges, id: \.self) { change in
                        RuleMark(x: .value("Plan change observed", change))
                            .lineStyle(StrokeStyle(lineWidth: 1.5, dash: [2, 2]))
                            .foregroundStyle(palette.text.opacity(0.7))
                            .accessibilityHidden(true)
                    }
                    ForEach(points.indices, id: \.self) { index in
                        let point = points[index]
                        if index > points.startIndex, points[index - 1].segment != point.segment {
                            let series = "Gap \(point.segment)"
                            historyGapMark(points[index - 1], series: series)
                            historyGapMark(point, series: series)
                        }
                        if segmentSizes[point.segment] == 1 {
                            PointMark(x: .value("Observed", point.time), y: .value("Remaining %", point.remaining))
                                .symbolSize(12)
                                .foregroundStyle(palette.link)
                        } else {
                            LineMark(x: .value("Observed", point.time), y: .value("Remaining %", point.remaining),
                                     series: .value("History segment", "Observed \(point.segment)"))
                                .interpolationMethod(.stepEnd).foregroundStyle(palette.link)
                        }
                    }
                }
                .chartXScale(domain: visibleRange)
                .chartYScale(domain: 0...100)
                .chartXAxis {
                    AxisMarks(values: .automatic(desiredCount: 4)) { tick in
                        AxisGridLine()
                        if let date = tick.as(Date.self) {
                            AxisValueLabel {
                                Text(now.timeIntervalSince(visibleRange.lowerBound) < 86400
                                     ? clock.format(date, in: .autoupdatingCurrent, region: region, includeDate: false)
                                     : date.formatted(Date.FormatStyle().month(.abbreviated).day().locale(region)))
                            }
                        }
                    }
                }
                .chartYAxis {
                    AxisMarks(values: [0, 50, 100]) { tick in
                        AxisGridLine()
                        if let value = tick.as(Double.self) {
                            AxisValueLabel { Text(percentage(value)) }
                        }
                    }
                }
                .accessibilityLabel("Codex allowance remaining over time")
                .accessibilityValue(points.last.map { "Last recorded \(percentage($0.remaining)) on \(format($0.time))" }
                                    ?? "No history yet for this window.")
                .accessibilityIdentifier("codex-usage-limits-burndown-\(key.bucket)-\(key.slot)")
                .frame(height: 176)
                ForEach(planChanges, id: \.self) { change in
                    Text("Plan change observed · \(format(change))")
                        .font(.caption2)
                        .foregroundStyle(palette.text)
                }
            }
            if let last = points.last {
                Text("Last recorded \(format(last.time))").font(.caption2).foregroundStyle(palette.muted)
            } else {
                Text("No history yet for this window.").font(.caption).foregroundStyle(palette.muted)
            }
        }
    }

    private func historyGapMark(_ point: UsageLimitHistory.Point, series: String) -> some ChartContent {
        LineMark(x: .value("Observed", point.time), y: .value("Remaining %", point.remaining),
                 series: .value("History segment", series))
            .interpolationMethod(.linear)
            .lineStyle(StrokeStyle(lineWidth: 1.5, dash: [4, 3]))
            .foregroundStyle(palette.link.opacity(0.48))
            .accessibilityHidden(true)
    }

    @ViewBuilder
    private func creditSummaries(_ snapshot: CodexUsageLimits, now: Date) -> some View {
        if let reset = snapshot.rateLimitResetCredits {
            let detail = "\(reset.availableCount) available"
            let expiry = reset.nextExpiry(at: now).map { " · Next expiry \(format($0))" } ?? ""
            credit("Reset credits", detail: detail + expiry)
        }
        if let balance = snapshot.credits?.display {
            credit("Credit balance", detail: balance)
        }
    }

    private func credit(_ title: String, detail: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 7) {
            Text(title).fontWeight(.semibold)
            Text(detail).foregroundStyle(palette.muted).textSelection(.enabled)
        }.font(.caption).accessibilityElement(children: .combine)
    }

    private func percentage(_ value: Double) -> String {
        (value / 100).formatted(.percent.precision(.fractionLength(0...1)).locale(region))
    }

    private func format(_ date: Date) -> String {
        let timeZone = TimeZone.autoupdatingCurrent
        return "\(clock.format(date, in: timeZone, region: region, includeDate: true)) \(timeZone.abbreviation(for: date) ?? timeZone.identifier)"
    }

    private func errorMessage(_ error: CodexUsageLimitsError) -> String {
        switch error {
        case .missingCLI: "Codex CLI unavailable. Install Codex CLI to read usage limits."
        case .unsupported: "This Codex CLI version does not support reading usage limits."
        case .signInRequired: "Sign in to Codex with ChatGPT to read usage limits."
        case .timedOut: "Codex usage limits timed out. Try Refresh."
        case .unavailable: "Codex usage limits could not be read. Try Refresh."
        }
    }

    static func countdown(to reset: Date, at now: Date) -> String {
        let minutes = Int(ceil(max(0, reset.timeIntervalSince(now)) / 60))
        let days = minutes / 1440
        let hours = (minutes % 1440) / 60
        let remainder = minutes % 60
        if days > 0 { return "\(days)d \(hours)h \(remainder)m" }
        if hours > 0 { return "\(hours)h \(remainder)m" }
        return "\(remainder)m"
    }
}

private struct UsageLimitColumns: Layout {
    static let spacing: CGFloat = 32
    private let minimumContentWidth: CGFloat = 640

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let minimumWidth = minimumContentWidth + Self.spacing
        let proposedWidth = proposal.width ?? minimumWidth
        let width = proposedWidth.isFinite ? max(minimumWidth, proposedWidth) : minimumWidth
        let column = columnProposal(for: width)
        let summary = subviews[0].sizeThatFits(column)
        let chart = subviews[1].sizeThatFits(column)
        return CGSize(width: width, height: max(summary.height, chart.height))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let column = columnProposal(for: bounds.width)
        let chartOrigin = CGPoint(x: bounds.midX + Self.spacing / 2, y: bounds.minY)
        subviews[0].place(at: bounds.origin, anchor: .topLeading, proposal: column)
        subviews[1].place(at: chartOrigin, anchor: .topLeading, proposal: column)
    }

    private func columnProposal(for width: CGFloat) -> ProposedViewSize {
        ProposedViewSize(width: (width - Self.spacing) / 2, height: nil)
    }
}
