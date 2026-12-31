import Foundation
import SwiftUI
import AppKit
import XCTest
@testable import AgentUsageInsightsMenuBar

private actor HelperProbe {
    private(set) var calls: [String] = []
    private(set) var active = 0
    private(set) var maximum = 0
    private var releases: [String: CheckedContinuation<Void, Never>] = [:]
    func work(_ name: String) async -> Data {
        active += 1; maximum = max(maximum, active); calls.append(name)
        await withCheckedContinuation { releases[name] = $0 }
        active -= 1
        return Data(name.utf8)
    }
    func release(_ name: String) { releases.removeValue(forKey: name)?.resume() }
}

@MainActor private final class IntegrationPicker: NativeSourcePicking {
    var calls = 0
    func choose(_ kind: NativeSourceKind) -> [URL] { calls += 1; return [] }
}
@MainActor private final class IntegrationBookmarks: NativeSourceBookmarking {
    var active = 0
    func create(_ url: URL) throws -> Data { Data(url.path.utf8) }
    func resolve(_ data: Data) throws -> URL { URL(fileURLWithPath: "/synthetic/selected-sessions") }
    func begin(_ url: URL) -> Bool { active += 1; return true }
    func end(_ url: URL) { active -= 1 }
}
@MainActor private final class IntegrationStorage: NativeCollectionStoring {
    var saved: URL?
    var selection: NativeSourceSelection = { var value=NativeSourceSelection();value.sessions=Data("synthetic-grant".utf8);return value }()
    init(saved: URL?) { self.saved=saved }
    func loadSelection() throws -> NativeSourceSelection? { selection }
    func saveSelection(_ selection: NativeSourceSelection) throws { self.selection=selection }
    func lastProjection() throws -> URL? { saved }
    func storeRoot(_ selection: NativeSourceSelection) throws -> URL { URL(fileURLWithPath:"/synthetic/app-owned") }
    func requestConfig(_ selection: NativeSourceSelection, sessions: URL, metadata: [URL], pricing: URL?) throws -> URL { URL(fileURLWithPath:"/synthetic/request.json") }
    func publish(database: URL, pricing: URL) throws -> URL { saved=URL(fileURLWithPath:"/synthetic/new-projection.json");return saved! }
}
private final class IntegrationRunner: NativeCollectionRunning, @unchecked Sendable {
    private let lock=NSLock()
    private var continuation: CheckedContinuation<Data, Error>?
    private var calls=0
    private var cancellations=0
    var count: Int { lock.lock();defer { lock.unlock() };return calls }
    var cancelled: Int { lock.lock();defer { lock.unlock() };return cancellations }
    func prepare() {}
    func run(config: URL) async throws -> Data {
        try await withCheckedThrowingContinuation { value in lock.lock();calls += 1;continuation=value;lock.unlock() }
    }
    func finish() throws {
        let data=try JSONSerialization.data(withJSONObject:["status":"partial","reason":"supplemental_metadata_not_granted","retryable":false,
            "snapshot_id":String(repeating:"a",count:32),"generated_at":"2026-11-09T00:00:00.000000Z","scanned_files":1,"changed_files":1,
            "database":"/synthetic/app-owned/recent-72h.sqlite3","pricing_profile":"/synthetic/app-owned/pricing-profile.json","pricing_source":"bundled"])
        lock.lock();let pending=continuation;continuation=nil;lock.unlock();pending?.resume(returning:data)
    }
    func fail() { lock.lock();let pending=continuation;continuation=nil;lock.unlock();pending?.resume(throwing:CancellationError()) }
    func cancel() { lock.lock();cancellations += 1;let pending=continuation;continuation=nil;lock.unlock();pending?.resume(throwing:CancellationError()) }
}

@MainActor
final class NativeFullTests: XCTestCase {
    func testMaximizeRestoresThePreviousWindowFrame() throws {
        _ = NSApplication.shared
        guard let screen = NSScreen.main else { throw XCTSkip("Requires a display") }
        let window = try XCTUnwrap(makeNativeFullWindow(size: NSSize(width: 500, height: 350)) as? NativeFullWindow)
        defer { window.close() }
        let original = screen.visibleFrame.insetBy(dx: 80, dy: 60)
        window.setFrame(original, display: false)
        window.orderFront(nil)

        window.toggleMaximized()
        XCTAssertEqual(window.frame, screen.visibleFrame)
        XCTAssertFalse(window.styleMask.contains(.fullScreen))

        window.toggleMaximized()
        XCTAssertEqual(window.frame, original)
    }

    func testWindowControlsFollowSidebarVisibility() async throws {
        _ = NSApplication.shared
        guard NSScreen.main != nil else { throw XCTSkip("Requires a display") }
        let name = "aui-window-controls-test-" + UUID().uuidString
        let prefs = try XCTUnwrap(UserDefaults(suiteName: name))
        defer { prefs.removePersistentDomain(forName: name) }
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        let coordinator = UsageCoordinator(syntheticHelper: helper, preferences: prefs)
        let model = NativeFullModel(helper: helper)
        let window = makeNativeFullWindow(size: NSSize(width: 1000, height: 650))
        defer { window.close() }
        let controls = try [NSWindow.ButtonType.closeButton, .miniaturizeButton, .zoomButton].map {
            try XCTUnwrap(window.standardWindowButton($0))
        }
        let hiddenPreference = "runfacet.full.sidebar-hidden"
        prefs.set(true, forKey: hiddenPreference)
        window.contentViewController = NSHostingController(rootView: NativeFullView(
            model: model, coordinator: coordinator, titlebarInset: window.frame.height - window.contentLayoutRect.height)
            .defaultAppStorage(prefs))
        window.orderFront(nil)
        await settle { controls.allSatisfy(\.isHidden) }

        prefs.set(false, forKey: hiddenPreference)
        await settle { controls.allSatisfy { !$0.isHidden } }

        prefs.set(true, forKey: hiddenPreference)
        await settle { controls.allSatisfy(\.isHidden) }
    }

    func testCustomPeriodUsesInclusiveUTCBucketsForManualIntervals() {
        let start = Date(timeIntervalSince1970: 1_800_000_000)
        func draft(_ seconds: TimeInterval, offset: TimeInterval = 0) -> NativeCustomPeriod {
            .init(start: start.addingTimeInterval(offset), end: start.addingTimeInterval(seconds + offset))
        }
        XCTAssertFalse(draft(59 * 60).exceedsBucketLimit(minutes: 1))
        XCTAssertTrue(draft(60 * 60).exceedsBucketLimit(minutes: 1))
        XCTAssertTrue(draft(59 * 60 + 1, offset: 59).exceedsBucketLimit(minutes: 1))
        XCTAssertFalse(draft(59 * 300).exceedsBucketLimit(minutes: 5))
        XCTAssertTrue(draft(60 * 300).exceedsBucketLimit(minutes: 5))
        XCTAssertFalse(draft(72 * 3600).exceedsBucketLimit(minutes: 0))
    }

    func testCustomPeriodChecksOrderedRetainedEndpointsAtQueryPrecision() {
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        let earliest = now.addingTimeInterval(-72 * 3600)
        XCTAssertNil(NativeCustomPeriod(start: earliest, end: now).rangeError(now: now))
        XCTAssertEqual(NativeCustomPeriod(start: earliest.addingTimeInterval(-1), end: now).rangeError(now: now),
                       "Choose a start time within the last 72 hours.")
        XCTAssertEqual(NativeCustomPeriod(start: earliest, end: now.addingTimeInterval(1)).rangeError(now: now),
                       "Choose an end time at or before now.")
        XCTAssertEqual(NativeCustomPeriod(start: now.addingTimeInterval(1), end: now).rangeError(now: now),
                       "Choose a start time at or before now.")
        for end in [earliest.addingTimeInterval(-1), earliest, earliest.addingTimeInterval(0.75)] {
            XCTAssertEqual(NativeCustomPeriod(start: earliest, end: end).rangeError(now: now),
                           "Choose an end time after the start time.")
        }
    }
    func testTokenAxisUsesCompactLabelsWithoutRoundingAdjacentTicksTogether() {
        XCTAssertEqual([0, 250, 2_250, 15_000_000, 1_500_000_000].map(fullTokenAxisLabel),
                       ["0", "250", "2.25K", "15M", "1.5B"])
        let adjacent = [15_000_000, 15_010_000, 15_020_000].map(fullTokenAxisLabel)
        XCTAssertEqual(adjacent, ["15M", "15.01M", "15.02M"])
    }

    func testTimelineGridTargetScalesWithChartHeight() {
        XCTAssertEqual([240, 320, 640, 960, 1100].map(fullTimelineGridLineTarget(forHeight:)),
                       [4, 5, 10, 15, 16])
        XCTAssertEqual(fullTimelineGridLineTarget(forHeight: 328), 5)
    }

    func testTimelineHoverMatchesTheNearestPlottedPointAndUsesExactValues() throws {
        let bucket = "2026-11-28T01:00:00Z"
        let atlas = FullPoint(bucket: bucket, tokens: 12_345_678, cost: 0.00004567, pricing_coverage: 1)
        let cedar = FullPoint(bucket: bucket, tokens: 9_876_543, cost: nil, pricing_coverage: 0)
        func index(_ metric: FullMetric) -> NativeTimelineHoverIndex {
            NativeTimelineHoverIndex([
                NativeTimelineSeries(key: "atlas", label: "Atlas", color: .blue, values: [atlas], metric: metric),
                NativeTimelineSeries(key: "cedar", label: "Cedar", color: .green, values: [cedar], metric: metric),
            ])
        }
        let tokens = index(.tokens)
        let date = atlas.date
        let hit = try XCTUnwrap(tokens.nearest(to: CGPoint(x: 32, y: 48), within: date...date, radius: 14,
                                               positionX: { _ in 30 }, positionY: { $0 == atlas.tokens ? 87 : 50 }))
        XCTAssertEqual(hit.label, "Cedar")
        XCTAssertEqual(hit.point.amount, cedar.tokens)
        XCTAssertNil(tokens.nearest(to: CGPoint(x: 50, y: 50), within: nil, radius: 14,
                                    positionX: { _ in 30 }, positionY: { _ in 50 }))
        let cost = try XCTUnwrap(index(.cost).nearest(to: CGPoint(x: 30, y: 50), within: nil, radius: 14,
                                                       positionX: { _ in 30 }, positionY: { _ in 50 }))
        XCTAssertEqual(cost.label, "Atlas")
        let us = Locale(identifier: "en_US")
        XCTAssertEqual(fullTimelineTooltipValue(atlas.tokens, metric: .tokens, currency: "USD", region: us, tokenLabel: "tokens"),
                       "12,345,678 tokens")
        XCTAssertEqual(fullTimelineTooltipValue(cost.point.amount, metric: .cost, currency: "USD", region: us, tokenLabel: "tokens"),
                       "$0.00004567")
    }

    func testTimelineBarsStackVisibleValuesIndependentlyPerBucket() {
        let first = "2026-11-28T01:00:00Z"
        let second = "2026-11-28T02:00:00Z"
        let atlas = [
            FullPoint(bucket: first, tokens: 75, cost: 2, pricing_coverage: 0.5),
            FullPoint(bucket: second, tokens: 40, cost: 0, pricing_coverage: 0),
        ]
        let cedar = [
            FullPoint(bucket: first, tokens: 30, cost: 1, pricing_coverage: 1),
            FullPoint(bucket: second, tokens: 60, cost: 3, pricing_coverage: 1),
        ]
        func bars(_ metric: FullMetric) -> [NativeTimelineBar] {
            NativeTimelineBar.stacked([
                NativeTimelineSeries(key: "atlas", label: "Atlas", color: .blue, values: atlas, metric: metric),
                NativeTimelineSeries(key: "cedar", label: "Cedar", color: .green, values: cedar, metric: metric),
            ])
        }
        XCTAssertEqual(bars(.tokens).map(\.bottom), [0, 0, 75, 40])
        XCTAssertEqual(bars(.tokens).map(\.top), [75, 40, 105, 100])
        XCTAssertEqual(bars(.cost).map(\.bottom), [0, 2, 0])
        XCTAssertEqual(bars(.cost).map(\.top), [2, 3, 3])
        XCTAssertEqual(bars(.cost).map(\.point.amount), [2, 1, 3])
        XCTAssertEqual(NativeTimelineBar.stacked([bars(.tokens)[2].series]).map(\.bottom), [0, 0])
        XCTAssertTrue(NativeTimelineBar.stacked([]).isEmpty)
    }

    func testSidebarWidthReservesRoomForContent() {
        XCTAssertEqual(fullSidebarWidth(180, windowWidth: 1000), 180)
        XCTAssertEqual(fullSidebarWidth(40, windowWidth: 1000), 156)
        XCTAssertEqual(fullSidebarWidth(240, windowWidth: 1000), 185)
        XCTAssertEqual(fullSidebarWidth(240, windowWidth: 1280), 240)
        XCTAssertEqual(fullSidebarWidth(500, windowWidth: 1280), 320)
    }

    func testFullClockDisplaysLocalZoneAndEnglishHourCycles() throws {
        let tokyo = try XCTUnwrap(TimeZone(identifier: "Asia/Tokyo"))
        let date = "2026-11-28T14:43:59.123Z"
        XCTAssertEqual(fullLocalDateTime(date, timeZone: tokyo, includeZone: true), "Nov 28, 2026 at 23:43 JST")
        XCTAssertTrue(fullLocalDateTime(date, clock: .twelveHour, timeZone: tokyo, includeZone: true).hasSuffix("PM JST"))
        XCTAssertEqual(fullLocalDateTime(date, timeZone: FullTimeZone.utc.timeZone, includeZone: true), "Nov 28, 2026 at 14:43 UTC")
        let vietnam = fullLocalDateTime(date, timeZone: FullTimeZone.hoChiMinh.timeZone, region: FullRegionalFormat.vietnam.locale, includeZone: true)
        XCTAssertTrue(vietnam.contains("21:43") && vietnam.hasSuffix("ICT"))
        XCTAssertEqual(FullLanguage.preferred(in: ["de-DE", "ja-JP", "en-US"]), .ja)
        XCTAssertEqual(FullLanguage.preferred(in: ["vi-VN", "ja-JP"]), .vi)
        XCTAssertEqual(FullLanguage.preferred(in: ["fr-FR"]), .en)
        XCTAssertEqual([5, 60, 90, 2880].map(fullBucketLabel), ["5m", "1h", "1h 30m", "48h"])
    }

    private func settle(_ condition: @escaping @MainActor () async -> Bool) async {
        for _ in 0..<300 {
            if await condition() { return }
            try? await Task.sleep(for: .milliseconds(2))
        }
        XCTFail("bounded synthetic work did not settle")
    }

    func testSwitchesConfiguredReadOnlySourceAndKeepsPeriod() async throws {
        guard let directory = ProcessInfo.processInfo.environment["AUI_NATIVE_SOURCE_FIXTURE"] else {
            throw XCTSkip("isolated paired-source helper fixture opt-in")
        }
        let root = URL(fileURLWithPath: directory)
        let config = root.appendingPathComponent("read-only-config.json")
        let alternate = root.appendingPathComponent("read-only-alternate-config.json")
        let helper = SyntheticCompactHelper(root: root, readOnly: true, config: config, provider: ReadOnlyHelperProvider())
        let model = NativeFullModel(helper: helper)
        model.open()
        defer { model.stop() }
        await settle { model.snapshot?.dataSource == .sessionLogs && !model.pending }
        XCTAssertTrue(model.canSwitchDataSource)
        XCTAssertEqual(model.query.period, .h3)
        XCTAssertEqual(model.snapshot?.stats.total_tokens, 0)
        model.query.model = ["gpt-5.6-sol"]
        await settle { !model.pending }

        await model.switchDataSource(.codexHook)
        await settle { model.snapshot?.dataSource == .codexHook && !model.pending }
        XCTAssertEqual(model.query.period, .h3)
        XCTAssertEqual(model.query.model, ["gpt-5.6-sol"])
        XCTAssertEqual(model.snapshot?.stats.total_tokens, 120)

        await model.switchDataSource(.sessionLogs)
        await settle { model.snapshot?.dataSource == .sessionLogs && !model.pending }
        XCTAssertEqual(model.query.model, ["gpt-5.6-sol"])
        XCTAssertEqual(model.snapshot?.stats.total_tokens, 0)

        // Point the alternate at an invalid input. A failed probe must keep
        // the current projection and allow the same source to be retried.
        let backup = try Data(contentsOf: alternate)
        defer { try? backup.write(to: alternate) }
        try Data("{}".utf8).write(to: alternate)
        await model.switchDataSource(.codexHook)
        XCTAssertTrue(model.sourceSwitchError)
        XCTAssertTrue(model.canSwitchDataSource)
        XCTAssertEqual(model.snapshot?.dataSource, .sessionLogs)
        XCTAssertEqual(model.snapshot?.stats.total_tokens, 0)
    }

    func testFullOverviewDefaultsAndTimelineLabelsMatchWebDensity() throws {
        let query = FullQuery()
        XCTAssertEqual(query.period, .h3)
        XCTAssertEqual(query.series_breakdown, .project)
        XCTAssertEqual(query.breakdown, .project)
        let start = try XCTUnwrap(ISO8601DateFormatter().date(from: "2026-11-28T01:00:00Z"))
        let points = (0..<37).map { index in
            FullPoint(bucket: start.addingTimeInterval(Double(index * 300)).ISO8601Format(), tokens: 1, cost: nil, pricing_coverage: nil)
        }
        let labelDates = fullTimelineAxisLabels(points).keys.sorted()
        XCTAssertEqual(labelDates.count, 13)
        XCTAssertEqual(labelDates.first, start)
        XCTAssertEqual(labelDates.last, start.addingTimeInterval(3 * 3600))
        XCTAssertEqual(fullUTCTime("2026-11-28T10:00:45.456+09:00"), "2026-11-28 01:00:45")
    }
    func testClaudeSelectionRetainsTabAndPeriodAndDiscardsSourceState() async throws {
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        var calls = 0
        let model = NativeFullModel(helper: helper) { query in
            calls += 1
            let data = try self.fixtureData(query)
            var record = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
            if calls == 2 {
                record["usage_source"] = "claude-code"
                record["claude_coverage"] = ["responses": 4, "responses_with_reasoning": 1]
            }
            return try JSONDecoder().decode(FullSnapshot.self, from: JSONSerialization.data(withJSONObject: record))
        }
        defer { model.stop() }
        XCTAssertFalse(model.isClaude)
        model.destination = "Tasks"
        model.query = FullQuery(start: "2026-12-01", end: "2026-12-02", metric: .cost,
                                project: ["Synthetic"], search: "old", selected_id: "old", expanded_ids: ["old"])
        model.open()
        await settle { model.snapshot != nil && !model.pending }
        model.hiddenSeries = ["old"]
        model.selectClaude(true)
        XCTAssertNil(model.snapshot)
        XCTAssertEqual(model.destination, "Tasks")
        XCTAssertEqual(model.query.start, "2026-12-01")
        XCTAssertEqual(model.query.end, "2026-12-02")
        XCTAssertEqual(model.query.metric, .tokens)
        XCTAssertTrue(model.query.project.isEmpty && model.query.search.isEmpty && model.hiddenSeries.isEmpty)
        XCTAssertNil(model.query.selected_id)
        XCTAssertTrue(model.query.expanded_ids.isEmpty)
        await settle { model.dataSource == .claudeCode && !model.pending }
        XCTAssertEqual(model.snapshot?.claude_coverage?.responses_with_reasoning, 1)
        model.selectClaude(false)
        await settle { model.snapshot?.dataSource == .sessionLogs && !model.pending }
        XCTAssertEqual(calls, 3)
    }

    func testUnassignedAccountLabel() {
        let unknown = ClaudeAccounts.Choice(id: "unassigned", label: "Unassigned", current: false, last_seen: nil)
        let known = ClaudeAccounts.Choice(id: "a-1", label: "Unassigned", current: true, last_seen: nil)
        XCTAssertEqual(FullLanguage.ja.accountLabel(known), known.label)
        XCTAssertEqual(FullLanguage.en.accountLabel(unknown), "Unassigned")
        // SwiftPM tests run without the installed app's language bundles.
        if Bundle.main.url(forResource: "ja", withExtension: "lproj") != nil {
            XCTAssertEqual(FullLanguage.ja.accountLabel(unknown), "所属不明")
            XCTAssertEqual(FullLanguage.vi.accountLabel(unknown), "Chưa xác định")
        }
    }

    func testClaudeAccountHeaderAtTwoWidths() async throws {
        guard let output = ProcessInfo.processInfo.environment["RUNFACET_ACCOUNT_CAPTURE"] else {
            throw XCTSkip("synthetic selector rendering requires an output directory")
        }
        _ = NSApplication.shared
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        let suite = "runfacet-pair-" + UUID().uuidString
        let prefs = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { prefs.removePersistentDomain(forName: suite) }
        let coordinator = UsageCoordinator(syntheticHelper: helper, preferences: prefs)
        let model = NativeFullModel(helper: helper, loader: { q in
            var record = try XCTUnwrap(JSONSerialization.jsonObject(with: self.fixtureData(q)) as? [String: Any])
            record["usage_source"] = "claude-code"
            record["claude_accounts"] = [
                "selected": "1a2b3c000000000000000000-123456000000000000000000",
                "choices": [
                    ["id": "1a2b3c000000000000000000-123456000000000000000000", "label": "developer@example.com · Studio · 123456", "current": true],
                    ["id": "1a2b3c000000000000000000-789def000000000000000000", "label": "Account 1a2b3c · Workspace 789def", "current": false],
                    ["id": "unassigned", "label": "Unassigned", "current": false]
                ]
            ]
            return try JSONDecoder().decode(FullSnapshot.self, from: JSONSerialization.data(withJSONObject: record))
        })
        defer { model.stop() }
        model.selectClaude(true)
        model.open()
        await settle { model.snapshot?.claude_accounts?.selected == "1a2b3c000000000000000000-123456000000000000000000" && !model.pending }
        for (width, page) in [(1000, "Overview"), (1440, "Overview"), (1000, "Tasks")] {
            model.destination = page
            let size = NSRect(x: 0, y: 0, width: width, height: 800)
            let window = NSWindow(contentRect: size, styleMask: .titled, backing: .buffered, defer: false)
            window.isReleasedWhenClosed = false
            defer { window.close() }
            let host = NSHostingView(rootView: NativeFullView(model: model, coordinator: coordinator)
                .frame(width: size.width, height: size.height).defaultAppStorage(prefs))
            window.contentView = host
            host.layoutSubtreeIfNeeded()
            try await Task.sleep(for: .milliseconds(240))
            host.layoutSubtreeIfNeeded()
            let bitmap = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
            host.cacheDisplay(in: host.bounds, to: bitmap)
            let image = try XCTUnwrap(bitmap.representation(using: .png, properties: [:]))
            try image.write(to: URL(fileURLWithPath: output).appendingPathComponent("workspace-\(page)-\(width).png"))
        }
    }

    func testClaudeWorkspaceSwitchClearsSelectionAndIgnoresLateResults() async throws {
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        var calls = 0
        var pending: CheckedContinuation<Void, Never>?
        let model = NativeFullModel(helper: helper) { query in
            calls += 1
            let number = calls
            if number == 1 || number == 5 { return try self.fixture(query) }
            if number == 3 { await withCheckedContinuation { pending = $0 } }
            let selected = number == 2 ? "a-1" : number == 3 ? "a-2" : "unassigned"
            let data = try self.fixtureData(query, tokens: number * 100)
            var record = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
            record["usage_source"] = "claude-code"
            record["claude_accounts"] = [
                "selected": selected,
                "choices": ["a-1", "a-2", "unassigned"].map {
                    ["id": $0, "label": $0, "current": $0 == "a-1"] as [String: Any]
                }
            ]
            return try JSONDecoder().decode(FullSnapshot.self, from: JSONSerialization.data(withJSONObject: record))
        }
        defer { model.stop() }
        model.open()
        await settle { model.snapshot != nil && !model.pending }
        model.selectClaude(true)
        await settle { model.claudeAccounts?.selected == "a-1" && !model.pending }
        model.selectClaude(true, account: "a-2")
        XCTAssertNil(model.snapshot)
        await settle { pending != nil }
        model.selectClaude(true, account: "unassigned")
        pending?.resume()
        await settle { model.snapshot?.claude_accounts?.selected == "unassigned" && !model.pending }
        XCTAssertEqual(model.claudeAccounts?.selected, "unassigned")
        XCTAssertEqual(calls, 4)
        model.selectClaude(false)
        XCTAssertNil(model.claudeAccounts)
        await settle { model.snapshot?.dataSource == .sessionLogs && !model.pending }
    }

    func testClaudeSelectionRejectsLateCodexResultAndIsolatesActivity() async throws {
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        var pending: CheckedContinuation<FullSnapshot, Error>?
        var calls = [FullQuery]()
        let model = NativeFullModel(helper: helper, activityLoader: { _ in
            XCTFail("Claude Code should never load Codex Activity")
            throw SyntheticCompactHelper.Failure.invalidReply
        }) { query in
            calls.append(query)
            if calls.count == 1 {
                return try await withCheckedThrowingContinuation { pending = $0 }
            }
            return try self.fixture(query)
        }
        defer { model.stop() }
        model.open()
        await settle { pending != nil }
        model.selectClaude(true)
        pending?.resume(returning: try fixture(calls[0]))
        await settle { calls.count == 2 && !model.pending }
        XCTAssertNil(model.snapshot)
        model.destination = "Activity"
        model.refresh()
        model.tick()
        await settle { !model.activityPending }
        XCTAssertFalse(model.activityPending)
        XCTAssertEqual(calls.count, 2)
    }

    func testFormatRecognitionRequiresSavedSessionScan() throws {
        let stamp = "2026-12-12T00:00:00Z"
        func snapshot(_ source: FullUsageSource, _ format: [String: Any]) throws -> FullSnapshot {
            let data = try fixtureData(FullQuery())
            var record = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
            record["usage_source"] = source.rawValue
            record["compatibility"] = format
            return try JSONDecoder().decode(FullSnapshot.self, from: JSONSerialization.data(withJSONObject: record))
        }

        let scan: [String: Any] = ["status": "supported", "last_scan_at": stamp,
                                   "known_envelope_count": 0, "unknown_envelope_count": 0]
        XCTAssertNil(try snapshot(.codexHook, ["status": "supported"]).savedFormatRecognition)
        XCTAssertNil(try snapshot(.codexHook, scan).savedFormatRecognition)
        XCTAssertNil(try snapshot(.sessionLogs, ["status": "unchecked"]).savedFormatRecognition)
        XCTAssertNil(try snapshot(.sessionLogs, ["last_scan_at": stamp]).savedFormatRecognition)
        XCTAssertEqual(try snapshot(.sessionLogs, scan).savedFormatRecognition?.unknown_envelope_count, 0)
        var unrecognized = scan
        unrecognized["status"] = "review_needed"
        unrecognized["unknown_envelope_count"] = 2
        XCTAssertEqual(try snapshot(.sessionLogs, unrecognized).savedFormatRecognition?.unknown_envelope_count, 2)
    }

    private func fixture(_ q: FullQuery, tokens: Int = 100) throws -> FullSnapshot {
        try JSONDecoder().decode(FullSnapshot.self, from: fixtureData(q, tokens: tokens))
    }
    private func fixtureData(_ q: FullQuery, tokens: Int = 100) throws -> Data {
        let stamp = ISO8601DateFormatter().string(from: Date())
        let encoded = try JSONSerialization.jsonObject(with: JSONEncoder().encode(q))
        let task: [String: Any] = ["id":"synthetic-task","thread_id":"synthetic-thread","title":"Synthetic task","project":"Atlas","model":"synthetic-model","reasoning":"high","updated_at":stamp,"total_tokens":tokens,"estimated_cost":0.1,"pricing_coverage":0.5,"cost_partial":true,"quality":"partial","quality_reasons":["legacy_partial"],"health":NSNull(),"usage_characteristics":NSNull()]
        let record: [String: Any] = ["snapshot_id":"synthetic-collection","generated_at":stamp,"source_status":"supported","currency":"USD","priced_coverage":0.5,
            "stats":["sessions":1,"total_tokens":tokens,"today_tokens":tokens,"estimated_cost":0.1,"priced_tokens":50,"pricing_coverage":0.5,"cost_partial":true,"cache_hit_rate":0.25,"incomplete_sessions":1],
            "series_interval_minutes":5,"series_breakdown":q.series_breakdown.rawValue,
            "series":[["bucket":stamp,"tokens":tokens,"cost":0.1,"pricing_coverage":0.5]],"series_groups":[],"breakdown":[],
            "filter_options":["projects":["Atlas"],"models":["synthetic-model"],"reasoning":["high"],"model_last_used_at":["synthetic-model":stamp]],
            "tasks":[task],"detail":q.selected_id == nil ? NSNull() : task,
            "total_conversations":1,"total_groups":1,
            "paging":["page":q.page,"page_size":q.page_size,"matching_groups":1,"children_omitted":0,"inventories_truncated":false,"breakdown_truncated":false],
            "comparison":["profile_digest":"synthetic-profile","profile_version":"v1","period":q.period.rawValue,"breakdown":q.breakdown.rawValue,"query_revision":q.revision,"start":stamp,"end":stamp],"effective_query":encoded]
        return try JSONSerialization.data(withJSONObject: record)
    }

    private func compactFixture(_ q: CompactHelperQuery, tokens: Int = 100) throws -> UsageSnapshot {
        let value: [String:Any] = ["snapshot_id":"synthetic", "generated_at":ISO8601DateFormatter().string(from:Date()),"source_status":"supported","currency":"USD","priced_coverage":0,
            "breakdown":[],"filter_options":["projects":[],"models":[]],"stats":["total_tokens":tokens,"estimated_cost":NSNull(),"incomplete_sessions":0],
            "comparison":["profile_digest":"synthetic","profile_version":"v1","period":q.period.rawValue,"breakdown":q.dimension.rawValue,"query_revision":q.revision,"start":"2026-01-01T00:00:00Z","end":"2026-01-02T00:00:00Z"]]
        return try JSONDecoder().decode(UsageSnapshot.self,from:JSONSerialization.data(withJSONObject:value))
    }
    func testCollectionStartsInSetupAndReadsOnlyAfterPublicationWithoutPickerOrTimer() async throws {
        let storage=IntegrationStorage(saved:nil),picker=IntegrationPicker(),bookmarks=IntegrationBookmarks(),runner=IntegrationRunner()
        var reads=0
        let coordinator=UsageCoordinator(syntheticHelper:SyntheticCompactHelper(root:URL(fileURLWithPath:"/synthetic"),readOnly:true),
            preferences:UserDefaults(suiteName:"synthetic-integration-"+UUID().uuidString)!, helperLoader:{ _,q in reads += 1;return try self.compactFixture(q!) },
            collectionMode:true,collectionFactory:{ provider,published in
                try NativeCollectionOwner(provider:provider,runner:runner,storage:storage,picker:picker,bookmarks:bookmarks,onPublished:published)
            })
        coordinator.start(scheduleTimer:false)
        await Task.yield()
        XCTAssertTrue(coordinator.isCollectionMode);XCTAssertFalse(coordinator.isSyntheticHelper)
        XCTAssertNil(coordinator.snapshot);XCTAssertEqual(reads,0);XCTAssertEqual(picker.calls,0);XCTAssertEqual(runner.count,0)
        coordinator.refresh()
        await settle { runner.count==1 }
        XCTAssertEqual(reads,0);XCTAssertTrue(coordinator.refreshing);XCTAssertEqual(bookmarks.active,1)
        try runner.finish()
        await settle { coordinator.snapshot != nil && !coordinator.refreshing }
        XCTAssertEqual(reads,1);XCTAssertEqual(bookmarks.active,0);XCTAssertEqual(picker.calls,0)
        coordinator.refresh(source:.background)
        await settle { runner.count==2 }
        await coordinator.terminateCollection()
        XCTAssertGreaterThan(runner.cancelled,0);XCTAssertEqual(bookmarks.active,0)
        coordinator.refresh();await Task.yield();XCTAssertEqual(runner.count,2)
    }

    func testCollectionProjectionSwitchRejectsOldSurfaceRepliesAndRetainsQueries() async throws {
        let storage=IntegrationStorage(saved:URL(fileURLWithPath:"/synthetic/old.json")),picker=IntegrationPicker(),bookmarks=IntegrationBookmarks(),runner=IntegrationRunner()
        var compactCalls:[CompactHelperQuery]=[],fullCalls:[FullQuery]=[]
        var compactPending:CheckedContinuation<UsageSnapshot,Error>?,fullPending:CheckedContinuation<FullSnapshot,Error>?
        let coordinator=UsageCoordinator(syntheticHelper:SyntheticCompactHelper(root:URL(fileURLWithPath:"/synthetic"),readOnly:true),
            preferences:UserDefaults(suiteName:"synthetic-switch-"+UUID().uuidString)!,helperLoader:{ _,q in
                compactCalls.append(q!);if compactCalls.count==1 { return try self.compactFixture(q!) }
                return try await withCheckedThrowingContinuation { compactPending=$0 }
            },fullLoader:{ q in
                fullCalls.append(q);if fullCalls.count==1 { return try self.fixture(q) }
                return try await withCheckedThrowingContinuation { fullPending=$0 }
            },collectionMode:true,collectionFactory:{ provider,published in
                try NativeCollectionOwner(provider:provider,runner:runner,storage:storage,picker:picker,bookmarks:bookmarks,onPublished:published)
            })
        coordinator.start(scheduleTimer:false)
        let full=coordinator.nativeFull!;full.open()
        await settle { coordinator.snapshot != nil && full.snapshot != nil && !full.pending }
        full.destination="Tasks";full.hiddenSeries=["retained"]
        full.change { $0.project=["Atlas"]; $0.selected_id="synthetic-task"; $0.expanded_ids=["synthetic-task"] }
        coordinator.requestReadOnly(manual:true)
        await settle { compactCalls.count==2 && fullCalls.count==2 }
        coordinator.adoptCollectionProjection(URL(fileURLWithPath:"/synthetic/new.json"))
        XCTAssertEqual(full.snapshot?.stats.total_tokens,100);XCTAssertEqual(coordinator.snapshot?.stats.total_tokens,100)
        compactPending?.resume(returning:try compactFixture(compactCalls[1],tokens:999));compactPending=nil
        fullPending?.resume(returning:try fixture(fullCalls[1],tokens:999));fullPending=nil
        await settle { compactCalls.count==3 && fullCalls.count==3 }
        XCTAssertEqual(full.snapshot?.stats.total_tokens,100);XCTAssertEqual(coordinator.snapshot?.stats.total_tokens,100)
        compactPending?.resume(returning:try compactFixture(compactCalls[2],tokens:200));compactPending=nil
        fullPending?.resume(returning:try fixture(fullCalls[2],tokens:200));fullPending=nil
        await settle { !full.pending && !coordinator.refreshing }
        XCTAssertEqual(full.snapshot?.stats.total_tokens,200);XCTAssertEqual(coordinator.snapshot?.stats.total_tokens,200)
        XCTAssertEqual(full.destination,"Tasks");XCTAssertEqual(full.hiddenSeries,["retained"])
        XCTAssertEqual(full.query.project,["Atlas"]);XCTAssertEqual(full.query.selected_id,"synthetic-task");XCTAssertEqual(full.query.expanded_ids,["synthetic-task"])
        XCTAssertGreaterThan(fullCalls[2].revision,fullCalls[1].revision);XCTAssertGreaterThan(compactCalls[2].revision,compactCalls[1].revision)
        full.refresh();await settle { runner.count==1 }
        XCTAssertEqual(fullCalls.count,3) // Full manual Refresh collects before rereading.
        coordinator.requestReadOnly(background:true)
        await settle { compactCalls.count==4 }
        XCTAssertTrue(coordinator.refreshing) // A query reread cannot clear manual collection pending.
        compactPending?.resume(returning:try compactFixture(compactCalls[3],tokens:300));compactPending=nil
        await settle { coordinator.snapshot?.stats.total_tokens==300 }
        XCTAssertTrue(coordinator.refreshing)
        await coordinator.terminateCollection();XCTAssertEqual(bookmarks.active,0)
    }

    func testFullProjectionReadDuringCollectionRetainsCollectionPendingState() async throws {
        let helper=SyntheticCompactHelper(root:URL(fileURLWithPath:"/synthetic"),readOnly:true,config:URL(fileURLWithPath:"/synthetic/saved.json"))
        let model=NativeFullModel(helper:helper) { q in try self.fixture(q) }
        model.collectionState(collecting:true)
        model.change { $0.project=["Atlas"] }
        await settle { model.snapshot != nil }
        XCTAssertTrue(model.pending);XCTAssertEqual(model.status,"Collecting local usage…")
        XCTAssertEqual(model.query.project,["Atlas"])
        model.collectionState(collecting:false,failed:true)
        XCTAssertFalse(model.pending);XCTAssertEqual(model.status,"Stale · collection unavailable")
        XCTAssertNotNil(model.snapshot)
    }

    func testFullWithoutProjectionRetainsCollectionStateOnRequest() {
        let model=NativeFullModel(helper:SyntheticCompactHelper(root:URL(fileURLWithPath:"/synthetic"),readOnly:true))
        model.request()
        XCTAssertEqual(model.status,"Choose Sources to create an app-owned collection.")
        model.collectionState(collecting:true)
        model.change { $0.project=["Atlas"]; $0.selected_id="synthetic-task" }
        XCTAssertEqual(model.status,"Collecting local usage…");XCTAssertTrue(model.pending)
        model.collectionState(collecting:false,failed:true)
        model.request()
        XCTAssertEqual(model.status,"Collection unavailable");XCTAssertFalse(model.pending)
        XCTAssertNil(model.snapshot);XCTAssertEqual(model.query.project,["Atlas"])
        XCTAssertEqual(model.query.selected_id,"synthetic-task")
    }

    func testFullCollectionFailureSurvivesDelayedProjectionAndClearsOnlyOnPublication() async throws {
        let helper=SyntheticCompactHelper(root:URL(fileURLWithPath:"/synthetic"),readOnly:true,config:URL(fileURLWithPath:"/synthetic/saved.json"))
        var calls:[FullQuery]=[]
        var pending:CheckedContinuation<FullSnapshot,Error>?
        let model=NativeFullModel(helper:helper) { q in
            calls.append(q)
            if calls.count==1 { return try self.fixture(q) }
            return try await withCheckedThrowingContinuation { pending=$0 }
        }
        model.open();await settle { model.snapshot != nil && !model.pending }
        model.collectionState(collecting:true)
        model.change { $0.project=["Atlas"]; $0.selected_id="synthetic-task" }
        await settle { calls.count==2 }
        model.collectionState(collecting:false,failed:true)
        XCTAssertEqual(model.status,"Stale · collection unavailable")
        pending?.resume(returning:try fixture(calls[1],tokens:200));pending=nil
        await settle { !model.pending }
        XCTAssertEqual(model.status,"Stale · collection unavailable")
        XCTAssertEqual(model.snapshot?.stats.total_tokens,200);XCTAssertEqual(model.query.selected_id,"synthetic-task")
        model.change { $0.rows_mode = .all }
        await settle { calls.count==3 }
        pending?.resume(throwing:SyntheticCompactHelper.Failure.allBytesLimit);pending=nil
        await settle { !model.pending }
        XCTAssertEqual(model.status,"Stale · All unavailable");XCTAssertNotNil(model.allUnavailable)
        model.collectionState(collecting:true)
        XCTAssertEqual(model.status,"Stale · All unavailable")
        model.request();await settle { calls.count==4 }
        pending?.resume(returning:try fixture(calls[3],tokens:300));pending=nil
        await settle { model.snapshot?.stats.total_tokens==300 }
        XCTAssertEqual(model.status,"Collecting local usage…");XCTAssertNil(model.allUnavailable)
        model.replaceHelper(helper);model.collectionState(collecting:false)
        await settle { calls.count==5 }
        pending?.resume(returning:try fixture(calls[4],tokens:400));pending=nil
        await settle { !model.pending }
        XCTAssertEqual(model.status,"Current")
    }

    func testCompactCollectionFailureSurvivesDelayedProjectionAndClearsOnlyOnPublication() async throws {
        let storage=IntegrationStorage(saved:URL(fileURLWithPath:"/synthetic/old.json")),picker=IntegrationPicker(),bookmarks=IntegrationBookmarks(),runner=IntegrationRunner()
        var calls:[CompactHelperQuery]=[]
        var pending:CheckedContinuation<UsageSnapshot,Error>?
        let coordinator=UsageCoordinator(syntheticHelper:SyntheticCompactHelper(root:URL(fileURLWithPath:"/synthetic"),readOnly:true),
            preferences:UserDefaults(suiteName:"synthetic-status-"+UUID().uuidString)!,helperLoader:{ _,q in
                calls.append(q!);if calls.count==1 { return try self.compactFixture(q!) }
                return try await withCheckedThrowingContinuation { pending=$0 }
            },collectionMode:true,collectionFactory:{ provider,published in
                try NativeCollectionOwner(provider:provider,runner:runner,storage:storage,picker:picker,bookmarks:bookmarks,onPublished:published)
            })
        coordinator.start(scheduleTimer:false);await settle { coordinator.snapshot != nil }
        coordinator.refresh();await settle { runner.count==1 }
        coordinator.dimension="model";await settle { calls.count==2 }
        runner.fail();await settle { coordinator.collectionOwner?.isCollecting==false }
        XCTAssertEqual(coordinator.status,"Stale · collection unavailable")
        pending?.resume(returning:try compactFixture(calls[1],tokens:200));pending=nil
        await settle { coordinator.snapshot?.stats.total_tokens==200 }
        XCTAssertEqual(coordinator.status,"Stale · collection unavailable");XCTAssertEqual(coordinator.dimension,"model")
        coordinator.requestReadOnly(background:true);await settle { calls.count==3 }
        pending?.resume(throwing:SyntheticCompactHelper.Failure.invalidReply);pending=nil
        await settle { coordinator.status=="Stale · helper unavailable" }
        coordinator.refresh();await settle { runner.count==2 }
        XCTAssertEqual(coordinator.status,"Stale · helper unavailable")
        coordinator.requestReadOnly(background:true);await settle { calls.count==4 }
        pending?.resume(returning:try compactFixture(calls[3],tokens:300));pending=nil
        await settle { coordinator.snapshot?.stats.total_tokens==300 }
        XCTAssertEqual(coordinator.status,"Collecting local usage…")
        try runner.finish();await settle { calls.count==5 }
        pending?.resume(returning:try compactFixture(calls[4],tokens:400));pending=nil
        await settle { coordinator.snapshot?.stats.total_tokens==400 && !coordinator.refreshing }
        XCTAssertEqual(coordinator.status,"Current")
        await coordinator.terminateCollection()
    }

    private func stream(_ q: FullQuery, count: Int = 701, timelineTokens: Int? = nil, breakdownTokens: Int? = nil) throws -> [[String: Any]] {
        var header = try JSONSerialization.jsonObject(with: fixtureData(q, tokens: timelineTokens ?? 100)) as! [String: Any]
        let template = (header["tasks"] as! [[String: Any]])[0]
        header["tasks"] = []; header["color_models"] = []
        if breakdownTokens != nil { header["breakdown"] = [] }
        let identity: [String: Any] = ["version":1,"snapshot_id":"synthetic-collection","revision":q.revision]
        var frames: [[String: Any]] = []
        func append(_ kind: String, _ fields: [String: Any]) {
            frames.append(identity.merging(["kind":kind,"sequence":frames.count]) { _, new in new }.merging(fields) { _, new in new })
        }
        append("header",["snapshot":header])
        if let timelineTokens {
            let points = header["series"] as! [[String: Any]]
            for (dimension,label) in [("model","synthetic-model"),("model_reasoning","synthetic-model · high"),("project","Atlas")] {
                let group: [String: Any] = ["key":label,"label":label,"tokens":timelineTokens,"cost":0.1,"points":points]
                append("series",["series_dimension":dimension,"series_groups":[group]])
            }
        }
        if let breakdownTokens {
            for (dimension, labels) in [("model", ["synthetic-model"]), ("model_reasoning", ["synthetic-model · high"]), ("project", ["Atlas", "Cedar"])] {
                for label in labels {
                    let group: [String: Any] = ["key": label, "label": label, "tokens": breakdownTokens, "cost": 0.1]
                    append("breakdown", ["breakdown_dimension": dimension, "breakdown_groups": [group],
                                         "breakdown_size": labels.count, "breakdown_truncated": false])
                }
            }
        }
        for offset in stride(from:0,to:count,by:100) {
            append("tasks",["tasks":(offset..<min(offset+100,count)).map { index in
                template.merging(["id":"synthetic-\(index)","title":String(repeating:"x",count:500)]) { _, new in new }
            }])
        }
        for offset in stride(from:0,to:count,by:100) {
            append("models",["models":(offset..<min(offset+100,count)).map { ["model":"synthetic-model-\($0)","last_used_at":"2026-01-01T00:00:00Z"] }])
        }
        append("complete",["task_count":count,"model_count":count])
        return frames
    }
    private func encodedStream(_ frames: [[String: Any]]) throws -> Data {
        var data=Data()
        for frame in frames { data.append(try JSONSerialization.data(withJSONObject:frame));data.append(10) }
        return data
    }

    func testLargeAllFramingValidatesTerminalBeforePublishingCompleteRowsAndModels() throws {
        var q=FullQuery();q.rows_mode = .all
        let frames=try stream(q),data=try encodedStream(frames)
        XCTAssertGreaterThan(data.count,512*1024)
        let result=try decodeFullStream(data,query:q)
        XCTAssertEqual(result.tasks.count,701);XCTAssertEqual(Set(result.tasks.map(\.id)).count,701)
        XCTAssertEqual(result.color_models?.count,701)
        XCTAssertEqual(result.color_models?.last?.last_used_at,"2026-01-01T00:00:00Z")
        XCTAssertEqual(result.effective_query,q)
    }

    func testFramingRejectsMixedIncompleteDuplicateOutOfOrderAndOversizedResults() throws {
        let q=FullQuery(),frames=try stream(FullQuery(),count:201)
        var variants: [[[String:Any]]] = [Array(frames.dropLast()),frames+[frames.last!]]
        var mixed=frames;mixed[1]["snapshot_id"]="other";variants.append(mixed)
        var wrong=frames;wrong[1]["revision"]=999;variants.append(wrong)
        var order=frames;order.swapAt(1,2);variants.append(order)
        var duplicate=frames;duplicate[2]["tasks"]=duplicate[1]["tasks"];variants.append(duplicate)
        var count=frames;count[count.count-1]["task_count"]=0;variants.append(count)
        var version=frames;version[0]["version"]=2;variants.append(version)
        var huge=frames;huge[1]["padding"]=String(repeating:"x",count:512*1024);variants.append(huge)
        for frames in variants { XCTAssertThrowsError(try decodeFullStream(encodedStream(frames),query:q)) }
        XCTAssertThrowsError(try decodeFullStream(Data(try encodedStream(frames).dropLast()),query:q))
    }

    func testInvalidFramedRefreshRetainsPreviousCompleteAllResult() async throws {
        var calls=0;let helper=SyntheticCompactHelper(root:URL(fileURLWithPath:"/synthetic"),readOnly:true)
        let model=NativeFullModel(helper:helper) { q in
            calls += 1
            let frames=try self.stream(q,count:301)
            return try decodeFullStream(self.encodedStream(calls==1 ? frames : Array(frames.dropLast())),query:q)
        }
        model.change { $0.rows_mode = .all }
        await settle { model.snapshot != nil && !model.pending }
        model.query.selected_id="synthetic-300"
        await settle { !model.pending }
        XCTAssertEqual(model.snapshot?.tasks.count,301);XCTAssertEqual(model.status,"Stale · helper unavailable")
        XCTAssertEqual(model.query.selected_id,"synthetic-300")
    }

    func testFullColorAllocatesCompleteInventoryBeyond256AndPreservesAssignments() throws {
        var q=FullQuery();q.series_breakdown = .model
        var value=try fixture(q)
        value.color_models=(0..<701).map { FullColorModel(model:"synthetic-model-\($0)",last_used_at:"2026-01-01T00:00:00Z") }
        let name="synthetic-palette-"+UUID().uuidString,prefs=UserDefaults(suiteName:name)!
        defer { prefs.removePersistentDomain(forName:name) }
        prefs.set(["existing":"#7657e8"],forKey:"aui.model-colors.v1")
        let coordinator=UsageCoordinator(preferences:prefs)
        let group=try JSONDecoder().decode(FullGroup.self,from:Data("{\"key\":\"synthetic-model-700\",\"label\":\"synthetic-model-700\",\"tokens\":1}".utf8))
        _ = coordinator.fullColor(for:group,snapshot:value)
        let map=prefs.dictionary(forKey:"aui.model-colors.v1") as! [String:String]
        XCTAssertEqual(map.count,702);XCTAssertNotNil(map["synthetic-model-700"])
        XCTAssertEqual(map["existing"],"#7657e8")
    }

    func testProjectBreakdownColorDoesNotFollowTimelineDimension() throws {
        let prefs=UserDefaults(suiteName:"aui-colors-"+UUID().uuidString)!
        let coordinator=UsageCoordinator(preferences:prefs)
        let group=try JSONDecoder().decode(FullGroup.self,from:Data("{\"key\":\"Atlas\",\"label\":\"Atlas\",\"tokens\":100}".utf8))
        var query=FullQuery();query.breakdown = .project
        query.series_breakdown = .total
        let total=try fixture(query)
        let projectColor=coordinator.fullColor(for:group,snapshot:total,dimension:.project)
        XCTAssertNotEqual(projectColor,coordinator.fullColor(for:group,snapshot:total))
        query.series_breakdown = .model
        let model=try fixture(query)
        XCTAssertEqual(projectColor,coordinator.fullColor(for:group,snapshot:model,dimension:.project))
        XCTAssertNil((prefs.dictionary(forKey:"aui.model-colors.v1") as? [String:String])?["atlas"])
    }

    func testCopiedViewLinkKeepsTheWebQueryContract() throws {
        var query = FullQuery()
        query.period = .d3
        query.start = "2026-11-28T00:00:00Z"
        query.end = "2026-11-28T01:00:00Z"
        query.interval_minutes = 5
        query.model = ["gpt-6-astra", "gpt-6.1-sol"]
        query.sort = .input_tokens
        query.rows_mode = .all
        query.selected_id = "temporary"

        let copiedURL = try XCTUnwrap(fullViewLink(query))
        let components = try XCTUnwrap(URLComponents(string: copiedURL))
        XCTAssertEqual(components.scheme, "http")
        XCTAssertEqual(components.host, "127.0.0.1")
        XCTAssertEqual(components.port, 28768)
        let values = Dictionary(grouping: components.queryItems ?? [], by: \.name)
        XCTAssertEqual(values["period"]?.first?.value, "3d")
        XCTAssertEqual(values["model"]?.compactMap(\.value), query.model)
        XCTAssertEqual(values["sort"]?.first?.value, "input_tokens")
        XCTAssertEqual(values["limit"]?.first?.value, "100")
        XCTAssertEqual(values["start"]?.first?.value, query.start)
        XCTAssertEqual(values["end"]?.first?.value, query.end)
        XCTAssertEqual(values["interval_minutes"]?.first?.value, "5")
        XCTAssertNil(values["selected_id"])
        query.project = ["<unsupported>"]
        XCTAssertNil(fullViewLink(query))
    }

    func testCopyViewLinkRetainsQueryAndAccessibleDisclosureNamesContext() async throws {
        let helper=SyntheticCompactHelper(root:URL(fileURLWithPath:"/synthetic"),readOnly:true)
        let model=NativeFullModel(helper:helper) { q in try self.fixture(q) }
        model.open();await settle { model.snapshot != nil && !model.pending }
        let old=model.query
        let row=model.snapshot!.tasks[0]
        XCTAssertEqual(fullDisclosureLabel(row,expanded:false),"Expand SUB conversations for Synthetic task")
        XCTAssertEqual(fullDisclosureLabel(row,expanded:true),"Collapse SUB conversations for Synthetic task")
        var copied:String?
        model.copyViewLink { copied=$0;return true };XCTAssertNotNil(copied)
        XCTAssertEqual(model.query, old)
        XCTAssertEqual(model.viewActionStatus, "View link copied.")
    }

    func testSwitchingToCompactRetainsTheFullWindowAndScrollPosition() {
        var events: [String] = []
        var presented: [NSWindow] = []
        let presenter = NativeFullWindowPresenter(activate: { events.append("activate") },
            present: { presented.append($0) }, hide: { _ in events.append("hide") },
            setActivationPolicy: { events.append($0 == .regular ? "regular" : "accessory") })
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 300, height: 200),
                              styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        let scroll = NSScrollView(frame: NSRect(x: 0, y: 0, width: 300, height: 200))
        scroll.documentView = NSView(frame: NSRect(x: 0, y: 0, width: 300, height: 1000))
        window.contentView = scroll
        presenter.open { window }
        scroll.contentView.scroll(to: NSPoint(x: 0, y: 160))
        let offset = scroll.contentView.bounds.origin
        XCTAssertEqual(offset.y, 160)

        presenter.switchToCompact { events.append("compact") }
        presenter.open {
            XCTFail("Full View should reuse its retained window")
            return window
        }

        XCTAssertEqual(events, ["regular", "activate", "hide", "accessory", "compact", "regular", "activate"])
        XCTAssertEqual(presented.count, 2)
        XCTAssertTrue(presented.allSatisfy { $0 === window && $0.contentView === scroll })
        XCTAssertEqual(scroll.contentView.bounds.origin, offset)
    }

    func testOnlyClosingTheFullWindowRemovesItFromTheSwitcher() {
        var policies: [NSApplication.ActivationPolicy] = []
        var presented: [NSWindow] = []
        let presenter = NativeFullWindowPresenter(activate: {}, present: { presented.append($0) },
            setActivationPolicy: { policies.append($0) })
        let full = NSWindow(contentRect: .zero, styleMask: [], backing: .buffered, defer: true)
        let other = NSWindow(contentRect: .zero, styleMask: [], backing: .buffered, defer: true)
        full.isReleasedWhenClosed = false
        other.isReleasedWhenClosed = false
        presenter.open { full }
        let center = NotificationCenter.default
        center.post(name: NSWindow.didResignKeyNotification, object: full)
        center.post(name: NSWindow.didMiniaturizeNotification, object: full)
        other.close()
        XCTAssertEqual(policies, [.regular])

        full.close()
        let replacement = NSWindow(contentRect: .zero, styleMask: [], backing: .buffered, defer: true)
        replacement.isReleasedWhenClosed = false
        presenter.open { replacement }
        XCTAssertEqual(policies, [.regular, .accessory, .regular])
        XCTAssertTrue(presented.last === replacement)
    }

    func testSharedProviderSerializesCompactAndFullAndReplacesQueuedObsoleteWork() async throws {
        let provider = ReadOnlyHelperProvider()
        let probe = HelperProbe()
        let first = Task { try await provider.execute(surface: .compact) { await probe.work("compact") } }
        await settle { await probe.calls == ["compact"] }
        let obsolete = Task { try await provider.execute(surface: .full, background: true) { await probe.work("obsolete") } }
        await settle { await provider.queuedRequests == 1 }
        let latest = Task { try await provider.execute(surface: .full) { await probe.work("latest") } }
        do { _ = try await obsolete.value; XCTFail("queued obsolete operation accepted") }
        catch { XCTAssertTrue(error is ReadOnlyHelperProvider.Failure) }
        let initialMaximum = await probe.maximum
        XCTAssertEqual(initialMaximum, 1)
        await probe.release("compact")
        _ = try await first.value
        await settle { await probe.calls == ["compact","latest"] }
        await probe.release("latest")
        let latestValue = try await latest.value
        XCTAssertEqual(latestValue, Data("latest".utf8))
        let maximum = await probe.maximum
        XCTAssertEqual(maximum, 1)
    }

    func testFullKeepsIndependentQuerySelectionExpansionAndLoadedContentAcrossReopenFailureRecovery() async throws {
        var calls: [FullQuery] = []
        var pending: CheckedContinuation<FullSnapshot,Error>?
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath:"/synthetic"),readOnly:true)
        let model = NativeFullModel(helper:helper) { q in
            calls.append(q)
            if calls.count == 1 { return try self.fixture(q,tokens:100) }
            return try await withCheckedThrowingContinuation { pending = $0 }
        }
        model.open()
        await settle { model.snapshot != nil }
        model.destination = "Tasks"
        model.hiddenSeries = ["synthetic-hidden"]
        model.change { $0.period = .h12; $0.project = ["Atlas"]; $0.selected_id = "synthetic-task"; $0.expanded_ids = ["synthetic-task"] }
        await settle { calls.count == 2 }
        model.tick(); model.open()
        XCTAssertEqual(calls.count,2)
        XCTAssertEqual(model.snapshot?.effective_query.period,.h3)
        XCTAssertEqual(model.snapshot?.stats.total_tokens,100)
        pending?.resume(throwing:SyntheticCompactHelper.Failure.signal(9)); pending=nil
        await settle { !model.pending }
        XCTAssertEqual(model.status,"Stale · helper unavailable")
        model.open()
        XCTAssertEqual(calls.count,2)
        XCTAssertEqual(model.destination,"Tasks")
        XCTAssertEqual(model.query.selected_id,"synthetic-task")
        XCTAssertEqual(model.query.expanded_ids,["synthetic-task"])
        XCTAssertEqual(model.hiddenSeries,["synthetic-hidden"])
        model.request()
        await settle { calls.count == 3 }
        pending?.resume(returning:try fixture(calls[2],tokens:200)); pending=nil
        await settle { !model.pending }
        XCTAssertEqual(model.snapshot?.stats.total_tokens,200)
        XCTAssertEqual(model.selected?.id,"synthetic-task")
        XCTAssertEqual(model.status,"Current")
        // Pagination is a direct update; filter changes explicitly return to page0.
        model.query.page = 2
        await settle { calls.count == 4 }
        XCTAssertEqual(calls[3].page,2)
        pending?.resume(returning:try fixture(calls[3])); pending=nil
        await settle { !model.pending }
    }

    func testTimelineSwitchesDuringPendingRefreshWithoutAnotherHelperRead() async throws {
        var calls: [FullQuery] = []
        var pending: CheckedContinuation<FullSnapshot, Error>?
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath:"/synthetic"), readOnly: true)
        let model = NativeFullModel(helper: helper) { query in
            calls.append(query)
            if calls.count == 1 {
                return try decodeFullStream(self.encodedStream(self.stream(query, count: 0, timelineTokens: 100)), query: query)
            }
            return try await withCheckedThrowingContinuation { pending = $0 }
        }
        model.change {
            $0.period = .h3
            $0.breakdown = .model_reasoning
            $0.project = ["Atlas"]
            $0.model = ["synthetic-model"]
            $0.reasoning = ["high"]
        }
        model.open()
        await settle { model.snapshot != nil && !model.pending }
        model.tick()
        await settle { pending != nil }
        defer { pending?.resume(throwing: CancellationError()) }
        let before = model.query

        XCTAssertEqual(model.timelineStyle, .stackedBars)
        let visibleSnapshot = model.snapshot?.snapshot_id
        model.timelineStyle = .line
        XCTAssertEqual(model.snapshot?.snapshot_id, visibleSnapshot)
        XCTAssertEqual(model.query, before)
        model.timelineStyle = .stackedBars
        model.timelineStyle = .line
        model.selectTimeline(.model)
        XCTAssertEqual(model.snapshot?.timelineGroups(for: model.query.series_breakdown).first?.label, "synthetic-model")
        model.selectTimeline(.project)
        XCTAssertEqual(model.snapshot?.timelineGroups(for: model.query.series_breakdown).first?.label, "Atlas")
        XCTAssertEqual(model.snapshot?.stats.total_tokens, 100)
        var expected = before
        expected.series_breakdown = .project
        XCTAssertEqual(model.query, expected)
        XCTAssertEqual(model.snapshot?.effective_query.breakdown, before.breakdown)
        XCTAssertEqual(calls.count, 2)

        let captured = calls[1]
        pending?.resume(returning: try decodeFullStream(encodedStream(stream(captured, count: 0, timelineTokens: 200)), query: captured))
        pending = nil
        await settle { model.snapshot?.stats.total_tokens == 200 && !model.pending }
        XCTAssertEqual(model.query, expected)
        XCTAssertEqual(model.snapshot?.timelineGroups(for: .project).first?.tokens, 200)
        XCTAssertEqual(model.timelineStyle, .line)
        XCTAssertEqual(calls.count, 2)
    }

    func testBreakdownSwitchesDuringPendingRefreshWithoutAnotherHelperRead() async throws {
        for period: CompactPeriod in [.h3, .d3] {
            var calls: [FullQuery] = []
            var pending: CheckedContinuation<FullSnapshot, Error>?
            let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
            let model = NativeFullModel(helper: helper) { query in
                calls.append(query)
                if calls.count == 1 {
                    return try decodeFullStream(self.encodedStream(self.stream(query, count: 0, timelineTokens: 100, breakdownTokens: 100)), query: query)
                }
                return try await withCheckedThrowingContinuation { pending = $0 }
            }
            model.change {
                $0.period = period
                $0.project = ["Atlas", "Cedar"]
                $0.model = ["synthetic-model"]
                $0.reasoning = ["high"]
                $0.series_breakdown = .model
                $0.breakdown = .model
            }
            model.open()
            await settle { model.snapshot != nil && !model.pending }
            model.hiddenSeries = ["synthetic-model"]
            model.tick()
            await settle { pending != nil }
            defer { pending?.resume(throwing: CancellationError()) }
            var expected = model.query

            model.selectBreakdown(.model_reasoning)
            XCTAssertEqual(model.snapshot?.breakdownGroups(for: model.query.breakdown).map(\.label), ["synthetic-model · high"])
            model.selectBreakdown(.project)
            XCTAssertEqual(model.snapshot?.breakdownGroups(for: model.query.breakdown).map(\.label), ["Atlas", "Cedar"])
            XCTAssertEqual(model.snapshot?.stats.total_tokens, 100)
            expected.breakdown = .project
            XCTAssertEqual(model.query, expected)
            XCTAssertEqual(model.hiddenSeries, ["synthetic-model"])
            XCTAssertNotNil(pending)
            XCTAssertEqual(calls.count, 2)
            guard calls.count == 2 else { continue }

            let captured = calls[1]
            pending?.resume(returning: try decodeFullStream(encodedStream(stream(captured, count: 0, timelineTokens: 200, breakdownTokens: 200)), query: captured))
            pending = nil
            await settle { model.snapshot?.stats.total_tokens == 200 && !model.pending }
            XCTAssertEqual(model.query, expected)
            XCTAssertEqual(model.snapshot?.breakdownDimension(preferred: model.query.breakdown), .project)
            XCTAssertEqual(model.snapshot?.breakdownGroups(for: model.query.breakdown).first?.tokens, 200)
            XCTAssertEqual(model.snapshot?.timelineGroups(for: .model).first?.label, "synthetic-model")
            XCTAssertEqual(calls.count, 2)
        }
    }

    func testBreakdownStreamRejectsAnIncompleteDimension() throws {
        let query = FullQuery()
        var frames = try stream(query, count: 0, breakdownTokens: 100)
        let lastGroup = try XCTUnwrap(frames.lastIndex { $0["kind"] as? String == "breakdown" })
        frames.remove(at: lastGroup)
        for index in frames.indices { frames[index]["sequence"] = index }
        XCTAssertThrowsError(try decodeFullStream(encodedStream(frames), query: query))
    }

    func testCompactTokenFormattingUsesBillions() {
        XCTAssertEqual(shortNumber(1_302_100_000), "1.3B")
        XCTAssertEqual(shortNumber(820_000_000), "820.0M")
    }

    func testLatestFullQueryRejectsOldFailureAndReexecutesLatestIntent() async throws {
        var calls: [FullQuery] = []
        var pending: CheckedContinuation<FullSnapshot,Error>?
        let helper = SyntheticCompactHelper(root:URL(fileURLWithPath:"/synthetic"),readOnly:true)
        let model=NativeFullModel(helper:helper) { q in calls.append(q);return try await withCheckedThrowingContinuation { pending=$0 } }
        model.open();await settle { calls.count==1 }
        model.change { $0.period = .h12 }
        model.change { $0.period = .d30; $0.model = ["synthetic-model"] }
        pending?.resume(throwing:SyntheticCompactHelper.Failure.signal(9));pending=nil
        await settle { calls.count==2 }
        XCTAssertEqual(model.status,"Loading")
        XCTAssertEqual(calls[1].period,.d30)
        XCTAssertEqual(calls[1].model,["synthetic-model"])
        pending?.resume(returning:try fixture(calls[1],tokens:300));pending=nil
        await settle { !model.pending }
        XCTAssertEqual(model.snapshot?.stats.total_tokens,300)
        XCTAssertEqual(model.snapshot?.effective_query,calls[1])
    }

    func testBackgroundDoesNotFlickerAndQueuedManualKeepsVisiblePendingUntilRecovery() async throws {
        var calls: [FullQuery] = []
        var pending: CheckedContinuation<FullSnapshot,Error>?
        let helper=SyntheticCompactHelper(root:URL(fileURLWithPath:"/synthetic"),readOnly:true)
        let model=NativeFullModel(helper:helper) { q in
            calls.append(q)
            if calls.count == 1 { return try self.fixture(q) }
            return try await withCheckedThrowingContinuation { pending=$0 }
        }
        model.open();await settle { model.snapshot != nil && !model.pending }
        model.tick();await settle { calls.count==2 }
        XCTAssertFalse(model.pending)
        XCTAssertEqual(model.status,"Current")
        model.tick();XCTAssertEqual(calls.count,2)
        model.request();XCTAssertTrue(model.pending)
        model.tick();XCTAssertTrue(model.pending)
        pending?.resume(throwing:SyntheticCompactHelper.Failure.signal(9));pending=nil
        await settle { calls.count==3 }
        XCTAssertTrue(model.pending)
        XCTAssertEqual(model.status,"Current")
        pending?.resume(returning:try fixture(calls[2],tokens:250));pending=nil
        await settle { !model.pending }
        XCTAssertEqual(model.snapshot?.stats.total_tokens,250)
    }

    func testTypedFullQueryNullsAndCostGapsPreserveUnknownAndGenuineZero() throws {
        let q=FullQuery()
        let fields=try JSONSerialization.jsonObject(with:JSONEncoder().encode(q)) as! [String:Any]
        XCTAssertTrue(fields["start"] is NSNull)
        XCTAssertTrue(fields["end"] is NSNull)
        XCTAssertTrue(fields["selected_id"] is NSNull)
        XCTAssertThrowsError(try JSONDecoder().decode(FullQuery.self,from:Data("{\"metric\":\"arbitrary\"}".utf8)))
        let unpriced=try JSONDecoder().decode(FullPoint.self,from:Data("{\"bucket\":\"2026-01-01\",\"tokens\":10,\"cost\":0,\"pricing_coverage\":0}".utf8))
        XCTAssertNil(unpriced.value(for:.cost));XCTAssertEqual(unpriced.value(for:.tokens),10)
        let zero=try JSONDecoder().decode(FullPoint.self,from:Data("{\"bucket\":\"2026-01-01\",\"tokens\":0,\"cost\":0,\"pricing_coverage\":1}".utf8))
        XCTAssertEqual(zero.value(for:.cost),0)
        let samples=fullLineSamples([zero,unpriced,zero],metric:.cost)
        XCTAssertEqual(samples.map(\.segment),[0,1])
    }

    func testClosedFullStopsTicksButReopenRetainsLoadedSurfaceState() async throws {
        var calls=0
        let helper=SyntheticCompactHelper(root:URL(fileURLWithPath:"/synthetic"),readOnly:true)
        let model=NativeFullModel(helper:helper) { q in calls += 1;return try self.fixture(q) }
        model.open();await settle { model.snapshot != nil && !model.pending }
        model.destination="Tasks";model.hiddenSeries=["retained"]
        model.change { $0.selected_id="synthetic-task";$0.expanded_ids=["synthetic-task"] }
        await settle { !model.pending }
        let count=calls
        model.close();model.tick();model.tick()
        await Task.yield()
        XCTAssertEqual(calls,count)
        XCTAssertEqual(model.snapshot?.stats.total_tokens,100)
        model.open();XCTAssertEqual(calls,count)
        XCTAssertEqual(model.destination,"Tasks");XCTAssertEqual(model.hiddenSeries,["retained"])
        XCTAssertEqual(model.query.selected_id,"synthetic-task")
        model.tick();await settle { calls==count+1 && !model.pending }
    }

    func testSafeCopyUsesInjectedWriterAndClearsStateOnSelectionChange() async throws {
        XCTAssertEqual(safeThreadLink("abc-123_X.y"),"codex://threads/abc-123_X.y")
        for invalid in ["", "../unsafe", "abc/def", "abc?query", "abc%20", "abc\n", "日本語", String(repeating:"a",count:129)] { XCTAssertNil(safeThreadLink(invalid)) }
        let helper=SyntheticCompactHelper(root:URL(fileURLWithPath:"/synthetic"),readOnly:true)
        let model=NativeFullModel(helper:helper) { q in try self.fixture(q) }
        model.open();await settle { model.snapshot != nil && !model.pending }
        var writes:[String]=[]
        model.copySelected { writes.append($0);return true };XCTAssertTrue(writes.isEmpty)
        model.change { $0.selected_id="synthetic-task" };await settle { !model.pending }
        model.copySelected { writes.append($0);return true }
        XCTAssertEqual(writes,["codex://threads/synthetic-thread"])
        XCTAssertEqual(model.copiedThreadID,"synthetic-thread")
        model.copySelected { _ in false };XCTAssertTrue(model.copyFailed);XCTAssertNil(model.copiedThreadID)
        model.change { $0.selected_id=nil };XCTAssertFalse(model.copyFailed);XCTAssertNil(model.copiedThreadID)
        await settle { !model.pending }
    }

    func testAllLimitRetainsLoadedContentAndPagedRecoveryAndFilterRemoval() async throws {
        let helper=SyntheticCompactHelper(root:URL(fileURLWithPath:"/synthetic"),readOnly:true)
        let model=NativeFullModel(helper:helper) { q in
            if q.rows_mode == .all { throw SyntheticCompactHelper.Failure.allRowsLimit }
            return try self.fixture(q)
        }
        model.open();await settle { model.snapshot != nil && !model.pending }
        model.change { $0.project=["Atlas","Other"];$0.model=["model"];$0.expanded_ids=["synthetic-task"] }
        await settle { !model.pending }
        model.change { $0.rows_mode = .all };await settle { !model.pending }
        XCTAssertNotNil(model.allUnavailable);XCTAssertEqual(model.status,"Stale · All unavailable")
        XCTAssertEqual(model.snapshot?.stats.total_tokens,100)
        XCTAssertEqual(model.snapshot?.effective_query.rows_mode,.paged)
        model.change { $0.rows_mode = .paged;$0.project.removeAll { $0=="Other" } }
        await settle { !model.pending }
        XCTAssertNil(model.allUnavailable);XCTAssertEqual(model.status,"Current")
        XCTAssertEqual(model.query.project,["Atlas"]);XCTAssertEqual(model.query.model,["model"])
        XCTAssertEqual(model.query.expanded_ids,["synthetic-task"])
        XCTAssertEqual(fullVisibleFilterOptions(["Atlas","Other"],search:"  ATL "),["Atlas"])
        model.viewIncomplete();await settle { !model.pending }
        XCTAssertEqual(model.destination,"Tasks");XCTAssertEqual(model.query.task_quality,.partial)
    }

    func testBulkFilterPopoverControlsInIsolatedHostingView() async throws {
        guard let directory=ProcessInfo.processInfo.environment["AUI_FILTER_UI_OUTPUT"] else { throw XCTSkip("isolated filter UI opt-in") }
        _ = NSApplication.shared
        for (name,key) in [("Project",\FullQuery.project),("Model",\FullQuery.model),("Reasoning",\FullQuery.reasoning)] {
            var requests:[FullQuery]=[]
            let helper=SyntheticCompactHelper(root:URL(fileURLWithPath:"/synthetic"),readOnly:true)
            let model=NativeFullModel(helper:helper) { q in requests.append(q);return try self.fixture(q) }
            model.change { $0.period = .d3; $0.start="2026-11-22T00:00:00Z"; $0.end="2026-11-22T01:00:00Z"; $0.project=["Project-0"]; $0.model=["Model-0"]; $0.reasoning=["Reasoning-0"]; $0[keyPath:key]=[] }
            model.open();await settle { !model.pending && !requests.isEmpty }
            let original=model.query
            let values=(0..<14).map { "\(name)-\($0)" }
            let state=FilterUIProbe(model:model,name:name,values:values,key:key)
            let host=NSHostingView(rootView:state)
            let window=NSWindow(contentRect:NSRect(x:100,y:100,width:340,height:370),styleMask:.titled,backing:.buffered,defer:false)
            window.isReleasedWhenClosed=false;window.contentView=host
            defer { window.close();model.close() }
            func layout() { host.frame=NSRect(x:0,y:0,width:340,height:370);host.layoutSubtreeIfNeeded();window.display() }
            func press(_ point:NSPoint) {
                layout()
                let location=host.convert(point,to:nil)
                for type in [NSEvent.EventType.leftMouseDown,.leftMouseUp] {
                    let event=NSEvent.mouseEvent(with:type,location:location,modifierFlags:[],timestamp:ProcessInfo.processInfo.systemUptime,windowNumber:window.windowNumber,context:nil,eventNumber:1,clickCount:1,pressure:1)!
                    window.sendEvent(event)
                }
            }
            window.orderFront(nil)
            layout()
            try await Task.sleep(for:.milliseconds(200))
            let initial=requests.count
            // Click inside the padded edge of each button in this fixed-size window.
            let selectAll = NSPoint(x: 94, y: 134)
            let clearSelection = NSPoint(x: 214, y: 134)
            press(clearSelection)
            await Task.yield()
            XCTAssertEqual(requests.count,initial)
            press(selectAll)
            await settle { model.query[keyPath:key] == values && !model.pending }
            XCTAssertEqual(requests.count,initial+1)
            press(selectAll)
            await Task.yield()
            XCTAssertEqual(requests.count,initial+1)
            // Coordinates are scoped to this fixed-size owned test window.
            // The retained search exposes only candidate13; bulk selection covers all14.
            press(NSPoint(x:34,y:168))
            await settle { model.query[keyPath:key].count == 13 && !model.pending }
            XCTAssertFalse(model.query[keyPath:key].contains("\(name)-13"))
            press(clearSelection)
            await settle { model.query[keyPath:key].isEmpty && !model.pending }
            XCTAssertEqual(requests.count,initial+3)
            press(clearSelection)
            await Task.yield()
            XCTAssertEqual(requests.count,initial+3)
            var expected=original;expected[keyPath:key]=[];expected.revision=model.query.revision
            XCTAssertEqual(model.query,expected)
            for request in requests.suffix(3) {
                var retained=request;retained[keyPath:key]=[];retained.revision=expected.revision
                XCTAssertEqual(retained,expected)
            }
            func views(_ v:NSView)->[NSView] { [v]+v.subviews.flatMap(views) }
            XCTAssertTrue(views(host).compactMap { $0 as? NSTextField }.contains { $0.stringValue == "-13" })
            if let bitmap=host.bitmapImageRepForCachingDisplay(in:host.bounds) {
                host.cacheDisplay(in:host.bounds,to:bitmap)
                try bitmap.representation(using:.png,properties:[:])!.write(to:URL(fileURLWithPath:directory).appendingPathComponent("native-\(name.lowercased()).png"))
            }
            host.rootView=FilterUIProbe(model:model,name:name,values:[],key:key)
            layout()
            try await Task.sleep(for:.milliseconds(50))
            press(selectAll)
            await Task.yield()
            XCTAssertEqual(requests.count,initial+3)
            print("FILTER_UI_OBSERVED \(name): select14/search1/exclude1/clear0; requests3; Custom+other groups retained; search retained")
        }
    }

    private func activityFixture(_ scope: FullActivityScope, timeShift: TimeInterval = 0) throws -> FullActivitySnapshot {
        let formatter = ISO8601DateFormatter()
        let now = formatter.date(from: "2026-11-28T09:00:00Z")!.addingTimeInterval(timeShift)
        let end = Date(timeIntervalSince1970: (floor(now.timeIntervalSince1970 / 3600) + 1) * 3600)
        var grids: [String: Any] = [:]
        for resolution in FullActivityResolution.allCases {
            let minutes = resolution.minutes
            let count = 72 * 60 / minutes
            let interval = Double(minutes * 60)
            let current = count - Int(ceil(end.timeIntervalSince(now) / interval))
            let cells: [[String: Any]] = (0..<count).map { index in
                let first = end.addingTimeInterval(Double((index - count) * minutes * 60))
                let start = formatter.string(from: first)
                let tokens = index % 7 * 300_000
                let reasoning = min(tokens, (index + 2) % 5 * 40_000)
                let known = index > 0 && index <= current
                return [
                    "bucket": start, "start": start,
                    "end": formatter.string(from: first.addingTimeInterval(Double(minutes * 60))),
                    "tokens": known ? tokens : NSNull() as Any,
                    "reasoning_tokens": known ? reasoning : NSNull() as Any, "partial": index == current,
                ]
            }
            grids[resolution.rawValue] = ["minutes": minutes, "current_bucket": cells[current]["bucket"]!,
                                          "thresholds": [450_000, 900_000, 1_350_000],
                                          "reasoning_thresholds": [40_000, 80_000, 120_000], "cells": cells]
        }
        let encoded = try JSONEncoder().encode(scope)
        let data = try JSONSerialization.data(withJSONObject: [
            "generated_at": formatter.string(from: now),
            "scope": JSONSerialization.jsonObject(with: encoded),
            "grids": grids,
        ])
        return try JSONDecoder().decode(FullActivitySnapshot.self, from: data)
    }

    func testActivityRequestsOnlyWhenVisibleAndPreservesOverviewQuery() async throws {
        var activityRequests: [FullActivityScope] = []
        var overviewRequests: [FullQuery] = []
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        let model = NativeFullModel(helper: helper, activityLoader: { scope in
            activityRequests.append(scope)
            return try self.activityFixture(scope)
        }) { query in
            overviewRequests.append(query)
            return try self.fixture(query)
        }
        model.change { $0.period = .h3; $0.project = ["Atlas"]; $0.reasoning = ["high"] }
        model.open()
        await settle { model.snapshot != nil && !model.pending }
        let overview = model.query
        let overviewCount = overviewRequests.count
        XCTAssertTrue(activityRequests.isEmpty)
        model.destination = "Activity"
        await settle { model.displayedActivity != nil && !model.activityPending }
        let snapshot = try XCTUnwrap(model.displayedActivity)
        XCTAssertEqual(activityRequests, [.init(overview)])
        XCTAssertTrue(snapshot.isComplete)
        for (resolution, columns) in [(FullActivityResolution.hour, 24), (.halfHour, 48), (.quarterHour, 96)] {
            let grid = try XCTUnwrap(snapshot.grids[resolution.rawValue])
            let rows = grid.rows
            XCTAssertEqual(rows.map(\.count), [columns, columns, columns])
            XCTAssertEqual(rows.flatMap { $0.map(\.id) }, grid.cells.map(\.id))
        }
        let scale = try XCTUnwrap(snapshot.grids["1h"])
        XCTAssertEqual([nil, 0, 1, 450_001, 900_001, 1_350_001].map { scale.level(for: $0, metric: .tokens) },
                       [-1, 0, 1, 2, 3, 4])
        XCTAssertEqual([nil, 0, 1, 40_001, 80_001, 120_001].map { scale.level(for: $0, metric: .reasoning) },
                       [-1, 0, 1, 2, 3, 4])
        model.activityMetric = .reasoning
        XCTAssertEqual(model.query, overview)
        XCTAssertEqual(activityRequests.count, 1)
        XCTAssertEqual(model.displayedActivity?.grids["1h"]?.current_bucket, scale.current_bucket)
        model.tick()
        await settle { activityRequests.count == 2 && !model.activityPending }
        XCTAssertEqual(overviewRequests.count, overviewCount)
        model.destination = "Overview"
        XCTAssertEqual(model.query, overview)
        XCTAssertEqual(overviewRequests.count, overviewCount)
        model.close()
    }

    func testActivitySelectionFollowsTimeAsTheRollingWindowMoves() throws {
        let scope = FullActivityScope(FullQuery())
        let before = try XCTUnwrap(activityFixture(scope).grids["15m"])
        let shifted = try XCTUnwrap(activityFixture(scope, timeShift: 60 * 60).grids["15m"])
        let selected = before.cells[6].id
        XCTAssertEqual(before.selectedCell(for: selected)?.id, selected)
        XCTAssertEqual(shifted.selectedCell(for: selected)?.id, shifted.cells[2].id)
        XCTAssertEqual(shifted.selectedCell(for: before.cells[0].id)?.id, shifted.current_bucket)
    }

    func testActivityTimeAxisUsesAlignedCellStartsAndRightEdge() throws {
        let scope = FullActivityScope(FullQuery())
        let region = Locale(identifier: "en_US")
        let japan = try XCTUnwrap(TimeZone(identifier: "Asia/Tokyo"))
        let snapshot = try activityFixture(scope, timeShift: 43 * 60 + 17)
        for resolution in FullActivityResolution.allCases {
            let grid = try XCTUnwrap(snapshot.grids[resolution.rawValue])
            let labels = grid.columnTimeLabels(clock: .twentyFourHour, timeZone: japan, region: region)
            XCTAssertEqual(labels.count, 3)
            let step = 3 * 60 / resolution.minutes
            for day in labels {
                XCTAssertEqual(day, [0: "19:00", step: "22:00", step * 2: "01:00",
                                     step * 3: "04:00", step * 4: "07:00", step * 5: "10:00",
                                     step * 6: "13:00", step * 7: "16:00", step * 8 - 1: "19:00"])
            }
        }
        let grid = try XCTUnwrap(snapshot.grids["1h"])
        let utcLabels = grid.columnTimeLabels(clock: .twelveHour, timeZone: .gmt, region: region)
        XCTAssertEqual(utcLabels.first?[0]?.split(whereSeparator: \.isWhitespace).map(String.init), ["10:00", "AM"])

        let newYork = try XCTUnwrap(TimeZone(identifier: "America/New_York"))
        let clockChange = try XCTUnwrap(activityFixture(scope, timeShift: -26 * 24 * 60 * 60).grids["1h"])
        let fallBack = clockChange.columnTimeLabels(clock: .twentyFourHour, timeZone: newYork, region: region)
        XCTAssertEqual(fallBack[0][0], "06:00")
        XCTAssertEqual(fallBack[2][0], "05:00")
    }

    func testActivityRowLabelsUseDisplayDateAndTimeAcrossBoundaries() throws {
        let scope = FullActivityScope(FullQuery())
        let japan = try XCTUnwrap(TimeZone(identifier: "Asia/Tokyo"))
        let region = Locale(identifier: "en_US")
        let days = try XCTUnwrap(activityFixture(scope, timeShift: 4 * 24 * 60 * 60).grids["1h"])
        let dayLabels = days.rows.compactMap { row in
            days.rowLabel(first: row[0], last: row[23], timeZone: japan, region: region)
        }
        XCTAssertEqual(dayLabels, ["Nov 29 → 30", "Nov 30 → Dec 1", "Dec 1 → 2"])

        let grid = try XCTUnwrap(activityFixture(scope, timeShift: 7 * 60 * 60 + 18 * 60).grids["15m"])
        let overnight = try XCTUnwrap(grid.cells.first { $0.end == "2026-11-28T15:00:00Z" })
        XCTAssertEqual(grid.timeRange(for: overnight, clock: .twentyFourHour, timeZone: japan, region: region), "23:45–00:00 ⁺¹")
        XCTAssertEqual(grid.timeRange(for: overnight, clock: .twentyFourHour, timeZone: .gmt, region: region), "14:45–15:00")
        XCTAssertEqual(grid.detailLabel(for: overnight, clock: .twentyFourHour, timeZone: japan, region: region),
                       "Nov 28 · 23:45–00:00 ⁺¹")
    }

    func testActivityPeakChoosesLatestPositiveMaximumInTheCurrentGrid() throws {
        let grid = try XCTUnwrap(activityFixture(.init(FullQuery())).grids["1h"])
        let peak = try XCTUnwrap(grid.peak(for: .tokens))
        XCTAssertEqual(peak.tokens, 1_800_000)
        XCTAssertEqual(peak.id, grid.cells[69].id)
        XCTAssertEqual(grid.selectedCell(for: peak.id)?.id, peak.id)
        let reasoningPeak = try XCTUnwrap(grid.peak(for: .reasoning))
        XCTAssertEqual(reasoningPeak.value(for: .reasoning), 160_000)
        XCTAssertEqual(reasoningPeak.id, grid.cells[67].id)
        let noUsage = FullActivityGrid(minutes: 60, current_bucket: grid.current_bucket,
                                       thresholds: grid.thresholds, reasoning_thresholds: grid.reasoning_thresholds,
                                       cells: Array(grid.cells.prefix(1)) + [grid.cells[7]])
        XCTAssertNil(noUsage.peak(for: .tokens))
        XCTAssertNil(noUsage.peak(for: .reasoning))
    }

    func testStartupViewRestoresOnlySavedDisplayAndResetUsesDefaults() async throws {
        let suite = "aui-startup-view-test-" + UUID().uuidString
        let preferences = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { preferences.removePersistentDomain(forName: suite) }
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        let original = NativeFullModel(helper: helper, startupPreferences: preferences) { try self.fixture($0) }
        original.change {
            $0.period = .h1
            $0.interval_minutes = 1
            $0.metric = .cost
            $0.breakdown = .model_reasoning
            $0.series_breakdown = .model
            $0.project = ["Atlas"]
            $0.model = ["Synthetic model"]
            $0.reasoning = ["high"]
            $0.selected_id = "transient"
            $0.search = "temporary"
        }
        original.activityResolution = .halfHour
        original.saveStartupView()
        let overview = NativeFullModel(helper: helper, startupPreferences: preferences)
        XCTAssertEqual(overview.destination, "Overview")
        XCTAssertEqual(overview.query.period, .h1)
        XCTAssertEqual(overview.query.interval_minutes, 1)

        original.change { $0.start = "2026-11-27T00:00:00Z" }
        original.saveStartupView()
        XCTAssertNil(FullStartupView.read(from: preferences)?.query.start)
        XCTAssertTrue(original.viewActionStatus?.contains("rolling period") == true)
        original.destination = "Activity"
        original.activityMetric = .reasoning
        original.saveStartupView()
        original.destination = "Overview"
        original.activityResolution = .quarterHour

        var activityRequests: [FullActivityScope] = []
        let opened = NativeFullModel(helper: helper, activityLoader: { scope in
            activityRequests.append(scope)
            return try self.activityFixture(scope)
        }, startupPreferences: try XCTUnwrap(UserDefaults(suiteName: suite)), loader: { _ in
            XCTFail("Restoring Activity should not fetch Overview")
            throw SyntheticCompactHelper.Failure.invalidReply
        })
        XCTAssertEqual(opened.destination, "Activity")
        XCTAssertEqual(opened.activityResolution, .halfHour)
        XCTAssertEqual(opened.activityMetric, .reasoning)
        XCTAssertEqual(opened.query.metric, .cost)
        XCTAssertEqual(opened.query.breakdown, .model_reasoning)
        XCTAssertEqual(opened.query.series_breakdown, .model)
        XCTAssertNil(opened.query.start)
        XCTAssertNil(opened.query.selected_id)
        XCTAssertTrue(opened.query.search.isEmpty)
        XCTAssertTrue(activityRequests.isEmpty)
        opened.open()
        await settle { opened.displayedActivity != nil }
        XCTAssertEqual(activityRequests, [.init(original.query)])
        let savedData = try XCTUnwrap(preferences.data(forKey: FullStartupView.preferenceKey))
        var legacy = try XCTUnwrap(JSONSerialization.jsonObject(with: savedData) as? [String: Any])
        legacy.removeValue(forKey: "savedActivityResolution")
        legacy.removeValue(forKey: "savedActivityMetric")
        legacy["activityPeriod"] = "12h"
        preferences.set(try JSONSerialization.data(withJSONObject: legacy), forKey: FullStartupView.preferenceKey)
        XCTAssertEqual(FullStartupView.read(from: preferences)?.destination, .activity)
        XCTAssertEqual(FullStartupView.read(from: preferences)?.activityResolution, .hour)
        XCTAssertEqual(FullStartupView.read(from: preferences)?.activityMetric, .tokens)
        opened.resetStartupView()
        XCTAssertEqual(opened.destination, "Activity")
        let reset = NativeFullModel(helper: helper, startupPreferences: preferences)
        XCTAssertEqual(reset.destination, "Overview")
        XCTAssertEqual(reset.query, FullQuery())
        XCTAssertEqual(reset.activityResolution, .hour)
        XCTAssertEqual(reset.activityMetric, .tokens)
    }

    func testBundledNoticeFormattingPreservesLicenseText() throws {
        let license = "# Literal heading\r\n[Literal link](https://example.invalid/)\n  e\u{301} `text`  \n"
        let source = "# Notice\n\n[Project](https://example.invalid/project) uses `LICENSE.txt`.\n\n"
            + "```text\r\n" + license + "```\n\n## Next\n"
        let rendered = NativeNoticeDocument.render(source, color: .labelColor, markdown: true)
        let expected = "Notice\n\nProject uses LICENSE.txt.\n\n" + license + "\nNext\n"
        XCTAssertEqual(Array(rendered.string.utf8), Array(expected.utf8))
        let text = rendered.string as NSString
        let project = text.range(of: "Project")
        XCTAssertEqual(rendered.attribute(.link, at: project.location, effectiveRange: nil) as? URL,
                       URL(string: "https://example.invalid/project"))
        let literalLink = text.range(of: "[Literal link]")
        XCTAssertNil(rendered.attribute(.link, at: literalLink.location, effectiveRange: nil))
        let noticeFont = try XCTUnwrap(rendered.attribute(.font, at: 0, effectiveRange: nil) as? NSFont)
        let licenseFont = try XCTUnwrap(rendered.attribute(.font, at: literalLink.location, effectiveRange: nil) as? NSFont)
        XCTAssertGreaterThan(noticeFont.pointSize, licenseFont.pointSize)
        XCTAssertTrue(licenseFont.isFixedPitch)
        let plain = NativeNoticeDocument.render(source, color: .labelColor, markdown: false)
        XCTAssertEqual(Array(plain.string.utf8), Array(source.utf8))
    }

    func testOfflineAboutScrollsOnlyThirdPartyNotices() async throws {
        guard let directory = ProcessInfo.processInfo.environment["AUI_FULL_LAYOUT_OUTPUT"] else {
            throw XCTSkip("synthetic renderer opt-in")
        }
        _ = NSApplication.shared
        let resources = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: resources, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: resources) }
        let helperNotice = "# Synthetic helper notice\n\n[Example project](https://example.invalid/project)"
        let productNotice = (1...2_750).map { "Synthetic product license line \($0). Example terms." }
            .joined(separator: "\n")
        let pythonNotice = "Synthetic Python license"
        let pythonDirectory = resources.appendingPathComponent("SyntheticHelper/python/lib/python3.13")
        try FileManager.default.createDirectory(at: pythonDirectory, withIntermediateDirectories: true)
        try helperNotice.write(to: resources.appendingPathComponent("THIRD_PARTY_NOTICES.md"), atomically: true, encoding: .utf8)
        try ("## Terms\n\n```text\n" + productNotice + "\n```").write(
            to: resources.appendingPathComponent("ProductThirdPartyNotices.md"), atomically: true, encoding: .utf8)
        try pythonNotice.write(to: pythonDirectory.appendingPathComponent("LICENSE.txt"), atomically: true, encoding: .utf8)
        let asset = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("assets/exaedge_logo_white.svg")
        let logo = try XCTUnwrap(NSImage(contentsOf: asset))
        XCTAssertEqual(logo.size.width / logo.size.height, 713.0 / 102, accuracy: 0.02)
        try FileManager.default.copyItem(at: asset, to: resources.appendingPathComponent(asset.lastPathComponent))

        let size = NSRect(x: 100, y: 100, width: 770, height: 602)
        let window = NSWindow(contentRect: size, styleMask: .titled, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        defer { window.close() }
        let palette = RunfacetTheme.facet.palette(dark: true)
        func page(about: Bool) -> some View {
            Group {
                if about {
                    NativeAboutView(noticesDirectory: resources)
                } else {
                    Text("Another page")
                }
            }
            .frame(width: size.width, height: size.height)
            .groupBoxStyle(RunfacetGroupBoxStyle()).environment(\.runfacetPalette, palette)
            .environment(\.locale, Locale(identifier: "en"))
            .foregroundStyle(palette.text).background(palette.content).preferredColorScheme(.dark)
        }
        let host = NSHostingView(rootView: page(about: true))
        window.contentView = host
        window.orderFront(nil)
        host.layoutSubtreeIfNeeded()
        try await Task.sleep(for: .milliseconds(120))

        func scrollViews(in view: NSView) -> [NSScrollView] {
            let current = (view as? NSScrollView).map { [$0] } ?? []
            return current + view.subviews.flatMap { scrollViews(in: $0) }
        }
        let scrollers = scrollViews(in: host)
        XCTAssertEqual(scrollers.count, 1)
        let scroller = try XCTUnwrap(scrollers.first)
        func verifyDocument(_ scroller: NSScrollView) throws {
            let reader = try XCTUnwrap(scroller.documentView as? NSTextView)
            XCTAssertTrue(reader.isSelectable)
            XCTAssertFalse(reader.isEditable)
            XCTAssertEqual(reader.selectedRange().length, 0)
            let expected = "Native helper\nSynthetic helper notice\n\nExample project\n\n"
                + "Product\nTerms\n\n\(productNotice)\n\n\nPython licenses\n\(pythonNotice)"
            XCTAssertEqual(reader.string, expected)
            let link = (reader.string as NSString).range(of: "Example project")
            XCTAssertEqual(reader.textStorage?.attribute(.link, at: link.location, effectiveRange: nil) as? URL,
                           URL(string: "https://example.invalid/project"))
        }
        try verifyDocument(scroller)
        let viewport = scroller.convert(scroller.bounds, to: host)
        let topInset = host.isFlipped ? viewport.minY : host.bounds.maxY - viewport.maxY
        XCTAssertGreaterThan(topInset, 250)
        XCTAssertGreaterThan(viewport.height, 120)

        func capture(_ name: String) throws -> CGImage {
            let bitmap = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
            host.cacheDisplay(in: host.bounds, to: bitmap)
            let png = try XCTUnwrap(bitmap.representation(using: .png, properties: [:]))
            try png.write(to: URL(fileURLWithPath: directory).appendingPathComponent(name))
            return try XCTUnwrap(bitmap.cgImage)
        }
        let before = try capture("synthetic-about-notices-top.png")
        let clip = scroller.contentView
        let initialY = clip.bounds.minY
        clip.scroll(to: NSPoint(x: clip.bounds.minX, y: initialY + 300))
        scroller.reflectScrolledClipView(clip)
        try await Task.sleep(for: .milliseconds(300))
        XCTAssertNotEqual(clip.bounds.minY, initialY, "clip: \(clip.bounds), document: \(clip.documentRect)")
        let after = try capture("synthetic-about-notices-scrolled.png")

        func png(_ image: CGImage, top: Bool) throws -> Data {
            let scale = CGFloat(image.height) / host.bounds.height
            let split = floor(topInset * scale)
            let bounds = top ? CGRect(x: 0, y: 0, width: CGFloat(image.width), height: split)
                : CGRect(x: 0, y: split, width: CGFloat(image.width) - 20 * scale, height: CGFloat(image.height) - split)
            let crop = try XCTUnwrap(image.cropping(to: bounds))
            return try XCTUnwrap(NSBitmapImageRep(cgImage: crop).representation(using: .png, properties: [:]))
        }
        XCTAssertEqual(try png(before, top: true), try png(after, top: true))
        XCTAssertNotEqual(try png(before, top: false), try png(after, top: false))

        host.rootView = page(about: false)
        host.layoutSubtreeIfNeeded()
        try await Task.sleep(for: .milliseconds(120))
        XCTAssertTrue(scrollViews(in: host).isEmpty)
        host.rootView = page(about: true)
        host.layoutSubtreeIfNeeded()
        try await Task.sleep(for: .milliseconds(120))
        let reopened = try XCTUnwrap(scrollViews(in: host).first)
        XCTAssertFalse(reopened === scroller)
        try verifyDocument(reopened)
        let reentry = try capture("synthetic-about-notices-reopened.png")
        XCTAssertEqual(try png(before, top: false), try png(reentry, top: false))
    }

    func testOfflineCollapsedSidebarAndAboutSections() async throws {
        guard let directory = ProcessInfo.processInfo.environment["AUI_FULL_LAYOUT_OUTPUT"] else {
            throw XCTSkip("synthetic renderer opt-in")
        }
        _ = NSApplication.shared
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        let model = NativeFullModel(helper: helper)
        let suite = "aui-sidebar-test-" + UUID().uuidString
        let prefs = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { prefs.removePersistentDomain(forName: suite) }
        prefs.set(196.0, forKey: "runfacet.full.sidebar-width")
        prefs.set(RunfacetAppearance.dark.rawValue, forKey: "runfacet.full.appearance")
        let coordinator = UsageCoordinator(syntheticHelper: helper, preferences: prefs)
        model.destination = "Tasks"
        model.query.project = ["Synthetic"]
        let query = model.query
        let size = NSRect(x: 100, y: 100, width: 1000, height: 650)
        let window = NSWindow(contentRect: size, styleMask: .titled, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        defer { window.close() }
        let host = NSHostingView(rootView: NativeFullView(model: model, coordinator: coordinator)
            .frame(width: size.width, height: size.height).defaultAppStorage(prefs))
        window.contentView = host
        window.orderFront(nil)
        host.layoutSubtreeIfNeeded()

        func click(_ x: CGFloat, _ y: CGFloat) async throws {
            let location = host.convert(NSPoint(x: x, y: host.isFlipped ? y : size.height - y), to: nil)
            for type in [NSEvent.EventType.leftMouseDown, .leftMouseUp] {
                let event = try XCTUnwrap(NSEvent.mouseEvent(with: type, location: location, modifierFlags: [],
                    timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber,
                    context: nil, eventNumber: 1, clickCount: 1, pressure: 1))
                window.sendEvent(event)
            }
            try await Task.sleep(for: .milliseconds(280))
            host.layoutSubtreeIfNeeded()
        }

        func capture(_ name: String) throws {
            let bitmap = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
            host.cacheDisplay(in: host.bounds, to: bitmap)
            let data = try XCTUnwrap(bitmap.representation(using: .png, properties: [:]))
            try data.write(to: URL(fileURLWithPath: directory).appendingPathComponent(name))
        }

        try await Task.sleep(for: .milliseconds(180))
        try capture("synthetic-full-expanded-sidebar.png")
        try await click(172, 16)
        XCTAssertTrue(prefs.bool(forKey: "runfacet.full.sidebar-hidden"))
        XCTAssertEqual(model.destination, "Tasks")
        XCTAssertEqual(model.query, query)
        try capture("synthetic-full-collapsed-sidebar.png")

        try await click(26, 66)
        XCTAssertEqual(model.destination, "Overview")
        try await click(26, 620)
        XCTAssertEqual(model.destination, "About")
        XCTAssertEqual(model.aboutSection, .about)
        try await click(26, 211)
        XCTAssertEqual(model.destination, "FAQ")
        XCTAssertEqual(model.aboutSection, .faq)
        try capture("synthetic-full-faq-focused.png")
        // Enter through the model route used by the Help menu.
        model.destination = "Overview"
        try await Task.sleep(for: .milliseconds(120))
        model.showAbout(.faq)
        try await Task.sleep(for: .milliseconds(120))
        host.layoutSubtreeIfNeeded()
        try capture("synthetic-full-faq.png")
        try await click(26, 620)
        XCTAssertEqual(model.destination, "About")
        try await click(192, 37)
        XCTAssertEqual(model.aboutSection, .releaseNotes)
        try capture("synthetic-full-release-notes.png")

        try await click(26, 16)
        XCTAssertFalse(prefs.bool(forKey: "runfacet.full.sidebar-hidden"))
        XCTAssertEqual(prefs.double(forKey: "runfacet.full.sidebar-width"), 196)
        XCTAssertEqual(model.aboutSection, .releaseNotes)
        XCTAssertEqual(model.query, query)

        prefs.set(RunfacetAppearance.light.rawValue, forKey: "runfacet.full.appearance")
        prefs.set(RunfacetTheme.ledger.rawValue, forKey: "runfacet.full.theme")
        try await click(172, 16)
        try await click(26, 211)
        XCTAssertEqual(model.destination, "FAQ")
        XCTAssertEqual(model.aboutSection, .faq)
        try capture("synthetic-full-faq-ledger-light.png")
    }

    func testOfflineSystemAppearanceResumesInTheSameWindow() async throws {
        guard let directory = ProcessInfo.processInfo.environment["AUI_FULL_LAYOUT_OUTPUT"] else {
            throw XCTSkip("synthetic renderer opt-in")
        }
        let app = NSApplication.shared
        let priorAppearance = app.appearance
        defer { app.appearance = priorAppearance }
        let dark = try XCTUnwrap(NSAppearance(named: .darkAqua))
        let light = try XCTUnwrap(NSAppearance(named: .aqua))
        app.appearance = dark

        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        let suite = "aui-appearance-test-" + UUID().uuidString
        let prefs = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { prefs.removePersistentDomain(forName: suite) }
        prefs.set("manual", forKey: "compact-helper-refresh-interval")
        let coordinator = UsageCoordinator(syntheticHelper: helper, preferences: prefs, helperLoader: { _, query in
            try self.compactFixture(XCTUnwrap(query))
        })
        let model = NativeFullModel(helper: helper)
        model.destination = "Settings"
        model.query.project = ["Synthetic"]
        let query = model.query

        let window = makeNativeFullWindow(size: NSSize(width: 1000, height: 650))
        let titlebarInset = window.frame.height - window.contentLayoutRect.height
        XCTAssertGreaterThan(titlebarInset, 0)
        XCTAssertEqual(window.title, RunfacetBrand.name)
        XCTAssertEqual(window.titleVisibility, .hidden)
        XCTAssertTrue(window.titlebarAppearsTransparent)
        for type in [NSWindow.ButtonType.closeButton, .miniaturizeButton, .zoomButton] {
            XCTAssertEqual(window.standardWindowButton(type)?.isHidden, false)
        }
        defer { window.close() }
        window.contentViewController = NSHostingController(rootView: NativeFullView(
            model: model, coordinator: coordinator, titlebarInset: titlebarInset)
            .ignoresSafeArea(.container, edges: .top)
            .defaultAppStorage(prefs))
        window.orderFront(nil)
        let host = try XCTUnwrap(window.contentView)
        let compactHost = NSHostingView(rootView: CompactView(
            coordinator: coordinator, openNativeFull: {}, openNativeHelp: {}, openNativeSettings: {})
            .defaultAppStorage(prefs))
        let compactWindow = NSWindow(contentRect: NSRect(origin: .zero, size: compactHost.fittingSize),
                                     styleMask: .borderless, backing: .buffered, defer: false)
        compactWindow.isReleasedWhenClosed = false
        defer { compactWindow.close() }
        compactWindow.contentView = compactHost
        compactWindow.orderFront(nil)
        await settle { coordinator.snapshot != nil }
        compactWindow.setContentSize(compactHost.fittingSize)
        XCTAssertNotNil(coordinator.snapshot)

        func verify(_ name: String, dark: Bool, inherited: Bool, theme: RunfacetTheme = .facet) async throws {
            var remaining = [("full", window, host), ("compact", compactWindow, compactHost)]
            for _ in 0..<20 {
                try await Task.sleep(for: .milliseconds(25))
                remaining = try remaining.filter { surface, window, view in
                    guard (window.appearance == nil) == inherited else { return true }
                    view.layoutSubtreeIfNeeded()
                    let bitmap = try XCTUnwrap(view.bitmapImageRepForCachingDisplay(in: view.bounds))
                    view.cacheDisplay(in: view.bounds, to: bitmap)
                    let sample = try XCTUnwrap(bitmap.colorAt(x: bitmap.pixelsWide - 12, y: bitmap.pixelsHigh / 2)?
                        .usingColorSpace(.deviceRGB))
                    guard (sample.redComponent < 0.5) == dark,
                          (sample.greenComponent > sample.blueComponent) == (theme == .ledger) else { return true }
                    let data = try XCTUnwrap(bitmap.representation(using: .png, properties: [:]))
                    try data.write(to: URL(fileURLWithPath: directory).appendingPathComponent("\(surface)-\(name).png"))
                    return false
                }
                if remaining.isEmpty { return }
            }
            XCTFail("Rendered appearance did not reach \(name) for \(remaining.map(\.0))")
        }

        let preference = "runfacet.full.appearance"
        try await verify("system-dark-initial", dark: true, inherited: true)
        prefs.set(RunfacetAppearance.light.rawValue, forKey: preference)
        try await verify("forced-light", dark: false, inherited: false)
        prefs.set(RunfacetAppearance.system.rawValue, forKey: preference)
        try await verify("system-dark-restored", dark: true, inherited: true)

        app.appearance = light
        try await verify("system-light-after-change", dark: false, inherited: true)
        prefs.set(RunfacetAppearance.dark.rawValue, forKey: preference)
        try await verify("forced-dark", dark: true, inherited: false)
        prefs.set(RunfacetAppearance.system.rawValue, forKey: preference)
        try await verify("system-light-restored", dark: false, inherited: true)
        prefs.set(RunfacetTheme.ledger.rawValue, forKey: "runfacet.full.theme")
        try await verify("system-light-ledger", dark: false, inherited: true, theme: .ledger)
        XCTAssertTrue(window.contentView === host)
        XCTAssertTrue(compactHost.window === compactWindow)
        XCTAssertEqual(model.destination, "Settings")
        XCTAssertEqual(model.query, query)
    }

    func testConversationsStripeOnlyPopulatedRows() async throws {
        guard let directory = ProcessInfo.processInfo.environment["AUI_FULL_LAYOUT_OUTPUT"] else {
            throw XCTSkip("synthetic renderer opt-in")
        }
        _ = NSApplication.shared
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        let suite = "aui-conversation-rows-" + UUID().uuidString
        let prefs = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { prefs.removePersistentDomain(forName: suite) }
        let coordinator = UsageCoordinator(syntheticHelper: helper, preferences: prefs)
        let model = NativeFullModel(helper: helper, startupPreferences: prefs) { query in
            var reply = try XCTUnwrap(JSONSerialization.jsonObject(with: self.fixtureData(query)) as? [String: Any])
            let template = try XCTUnwrap((reply["tasks"] as? [[String: Any]])?.first)
            let matchingCount = ["": 120, "few": 3][query.search, default: 0]
            let rows = (0..<min(matchingCount, query.page_size)).map { index in
                template.merging(["id": "row-\(index)", "title": "Synthetic conversation \(index + 1)"]) { _, new in new }
            }
            var paging = try XCTUnwrap(reply["paging"] as? [String: Any])
            paging["matching_groups"] = matchingCount
            reply["paging"] = paging
            reply["tasks"] = rows
            reply["total_conversations"] = matchingCount
            return try JSONDecoder().decode(FullSnapshot.self, from: JSONSerialization.data(withJSONObject: reply))
        }
        model.change { $0.page_size = 25 }
        model.open()
        defer { model.close() }
        await settle { model.displayedTasks.count == 25 && !model.pending }
        model.destination = "Tasks"
        let size = CGSize(width: 1120, height: 1060)
        let host = NSHostingView(rootView: NativeFullView(model: model, coordinator: coordinator)
            .defaultAppStorage(prefs).frame(width: size.width, height: size.height))
        let window = NSWindow(contentRect: NSRect(origin: NSPoint(x: -10000, y: -10000), size: size),
                              styleMask: .borderless, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = host
        defer { window.close() }

        func findTable(in view: NSView) -> NSTableView? {
            if let table = view as? NSTableView { return table }
            return view.subviews.lazy.compactMap { findTable(in: $0) }.first
        }

        let cases = [(25, "", 25, "25-rows"), (50, "", 50, "50-rows"), (100, "", 100, "100-rows"),
                     (25, "", 25, "back-to-25-rows"), (25, "few", 3, "3-rows"), (25, "none", 0, "0-rows")]
        for (pageSize, search, rowCount, file) in cases {
            if model.query.search != search || model.query.page_size != pageSize {
                model.change { $0.search = search; $0.page_size = pageSize }
            }
            await settle { model.displayedTasks.count == rowCount && !model.pending }
            host.layoutSubtreeIfNeeded()
            window.display()
            let table = try XCTUnwrap(findTable(in: host))
            XCTAssertEqual(table.numberOfRows, rowCount)
            XCTAssertFalse(table.usesAlternatingRowBackgroundColors)
            if rowCount > 0 {
                table.scrollRowToVisible(rowCount - 1)
                host.layoutSubtreeIfNeeded()
                window.display()
                for index in [rowCount - 2, rowCount - 1] {
                    let row = try XCTUnwrap(table.rowView(atRow: index, makeIfNecessary: false))
                    XCTAssertEqual(row.backgroundColor, NSColor.alternatingContentBackgroundColors[index % 2])
                }
                let lastRowBottom = table.rect(ofRow: rowCount - 1).maxY
                XCTAssertGreaterThanOrEqual(table.visibleRect.maxY + 1, lastRowBottom)
                if rowCount <= 25 {
                    XCTAssertGreaterThan(table.visibleRect.maxY, lastRowBottom + table.rowHeight)
                } else {
                    XCTAssertGreaterThan(table.visibleRect.minY, 0)
                }
            }
            let bitmap = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
            host.cacheDisplay(in: host.bounds, to: bitmap)
            let image = try XCTUnwrap(bitmap.representation(using: .png, properties: [:]))
            try image.write(to: URL(fileURLWithPath: directory).appendingPathComponent("conversations-\(file).png"))
        }
    }

    func testOfflineSyntheticFullLayoutOnly() async throws {
        guard let directory=ProcessInfo.processInfo.environment["AUI_FULL_LAYOUT_OUTPUT"] else { throw XCTSkip("synthetic renderer opt-in") }
        _ = NSApplication.shared
        let helper=SyntheticCompactHelper(root:URL(fileURLWithPath:"/synthetic"),readOnly:true)
        let suite = "aui-full-test-" + UUID().uuidString
        let prefs = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { prefs.removePersistentDomain(forName: suite) }
        let coordinator=UsageCoordinator(syntheticHelper:helper,preferences:prefs)
        var requests: [FullQuery] = []
        var activityRequests: [FullActivityScope] = []
        let model=NativeFullModel(helper:helper, activityLoader: { scope in
            activityRequests.append(scope)
            return try self.activityFixture(scope, timeShift: 7 * 60 * 60 + 18 * 60)
        }, startupPreferences: prefs) { q in
            requests.append(q)
            var data = try JSONSerialization.jsonObject(with: self.fixtureData(q,tokens:1_302_100_000)) as! [String:Any]
            var stats = data["stats"] as! [String:Any]
            stats["estimated_cost"] = 0.84; stats["sessions"] = 4
            stats["today_tokens"] = 1200000; stats["priced_tokens"] = 600000
            data["stats"] = stats
            let projects = [("Atlas",520000,0.36),("Cedar",310000,0.22),("Harbor",190000,0.13),("Other",180000,0.13)]
            let projectGroups = projects.map { ["key":$0.0,"label":$0.0,"tokens":$0.1,"cost":$0.2,"pricing_coverage":0.5] as [String:Any] }
            let modelGroup: [String: Any] = ["key":"synthetic-model","label":"synthetic-model","tokens":1_302_100_000]
            let pairGroup: [String: Any] = ["key":"synthetic-model-high","label":"synthetic-model · high","tokens":1_302_100_000]
            data["breakdown"] = projectGroups
            data["breakdown_variants"] = [
                "project": ["groups": projectGroups, "truncated": false],
                "model": ["groups": [modelGroup], "truncated": false],
                "model_reasoning": ["groups": [pairGroup], "truncated": false],
            ]
            let stamp = ISO8601DateFormatter().date(from:"2026-11-10T06:00:00Z")!
            data["generated_at"] = "2026-11-10T09:00:00Z"
            var comparison = data["comparison"] as! [String:Any]
            comparison["start"] = "2026-11-10T06:00:00Z"; comparison["end"] = "2026-11-10T09:00:00Z"
            data["comparison"] = comparison
            var series: [[String:Any]] = []
            let weights = (0..<36).map { 20000 + $0 * 1700 + ($0 % 5) * 3200 }
            let denominator = weights.reduce(0,+)
            let seriesTokens = 1_200_000_000
            var remaining = seriesTokens
            for i in 0..<36 {
                let bucket = ISO8601DateFormatter().string(from:stamp.addingTimeInterval(Double(i)*300))
                let tokens = i == 35 ? remaining : weights[i] * seriesTokens / denominator
                remaining -= tokens
                series.append(["bucket":bucket,"tokens":tokens,"cost":Double(tokens) / Double(seriesTokens) * 0.84,"pricing_coverage":0.5])
            }
            data["series"] = series
            func timelineGroup(_ name: String, share: Double) -> [String: Any] {
                let points = series.map { point -> [String: Any] in
                    var divided = point
                    divided["tokens"] = Double(point["tokens"] as! Int) * share
                    divided["cost"] = (point["cost"] as! Double) * share
                    return divided
                }
                return ["key": name, "label": name, "tokens": Double(seriesTokens) * share,
                        "cost": 0.84 * share, "pricing_coverage": 0.5, "points": points]
            }
            let names = (0..<10).map { "synthetic-long-model-family-\($0)-extended-context" }
            data["color_models"] = names.map { ["model": $0, "last_used_at": "2026-11-10T09:00:00Z"] }
            let variants = [
                "model": names.map { timelineGroup($0, share: 0.1) },
                "project": [timelineGroup("Atlas", share: 0.6), timelineGroup("Cedar", share: 0.4)],
            ]
            data["series_variants"] = variants
            data["series_groups"] = variants[q.series_breakdown.rawValue] ?? []
            var base = (data["tasks"] as! [[String:Any]])[0]
            base["usage_characteristics"] = [
                "input_tokens": 1000, "cached_input_tokens": 250,
                "responses": ["observed_count": 5, "coverage": "complete"],
            ] as [String: Any]
            let titles = ["Quarterly plan analysis","Data mapping review","Integration options","System design notes"]
            var tasks = projects.enumerated().map { index, item in
                var row = base; row["id"] = "synthetic-\(index)"; row["title"] = titles[index]; row["project"] = item.0; row["total_tokens"] = item.1; row["estimated_cost"] = item.2; return row
            }
            if !q.search.isEmpty {
                tasks = (0..<50).map { index in
                    base.merging(["id": "synthetic-\(index)", "title": "Synthetic item \(index)"]) { _, value in value }
                }
            } else {
                tasks[0]["thread_id"] = "synthetic-parent"
                tasks[0]["group_child_count"] = 1
                tasks.insert(base.merging([
                    "id": "synthetic-child", "title": "Synthetic follow-up", "thread_id": "synthetic-child-thread",
                    "group_root_thread_id": "synthetic-parent",
                ]) { _, value in value }, at: 1)
            }
            data["tasks"] = tasks
            data["total_conversations"] = tasks.count; data["total_groups"] = tasks.count
            var paging = data["paging"] as! [String:Any]; paging["matching_groups"] = tasks.count; data["paging"] = paging
            data["filter_options"] = ["projects":projects.map { $0.0 },"models":["synthetic-model"],"reasoning":["high"],"model_last_used_at":["synthetic-model":"2026-11-10T09:00:00Z"]]
            return try JSONDecoder().decode(FullSnapshot.self,from:JSONSerialization.data(withJSONObject:data))
        }
        model.change { $0.period = .h3; $0.breakdown = .project }
        model.open();await settle { model.snapshot != nil }
        let layouts: [(width: CGFloat, height: CGFloat, suffix: String)] = [
            (1280, 820, ""), (1000, 820, "-1000"), (1000, 650, "-1000x650"),
        ]
        for (width, height, suffix) in layouts {
            for destination in ["Overview", "Tasks", "Settings"] {
                model.destination = destination
                let content = NativeFullView(model: model, coordinator: coordinator).frame(width: width, height: height)
                let host = NSHostingView(rootView: content)
                let window = NSWindow(contentRect: NSRect(x: -10000, y: -10000, width: width, height: height),
                                      styleMask: .borderless, backing: .buffered, defer: false)
                window.isReleasedWhenClosed = false
                defer { window.close() }
                window.contentView = host
                host.frame = NSRect(x: 0, y: 0, width: width, height: height)
                host.layoutSubtreeIfNeeded()
                window.display()
                let bitmap = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
                host.cacheDisplay(in: host.bounds, to: bitmap)
                let filename = "synthetic-full-" + destination.lowercased() + suffix + ".png"
                try XCTUnwrap(bitmap.representation(using: .png, properties: [:]))
                    .write(to: URL(fileURLWithPath: directory).appendingPathComponent(filename))
                XCTAssertEqual(host.bounds.size, NSSize(width: width, height: height))
            }
        }
        model.destination = "Overview"
        model.change {
            $0.series_breakdown = .model
            $0.project = ["Atlas"]
            $0.model = ["synthetic-model"]
            $0.reasoning = ["high"]
        }
        await settle { model.snapshot?.series_breakdown == .model && !model.pending }
        let snapshot = try XCTUnwrap(model.snapshot)
        let seriesKeys = Set(snapshot.series_groups.map(\.key))
        XCTAssertEqual(seriesKeys.count, 10)
        let windowHeight: CGFloat = 980
        let content = NativeFullView(model:model,coordinator:coordinator).frame(width:1000,height:windowHeight)
            .defaultAppStorage(prefs)
        let host = NSHostingView(rootView:content)
        let window = NSWindow(contentRect:NSRect(x:100,y:100,width:1000,height:windowHeight),styleMask:.titled,backing:.buffered,defer:false)
        window.isReleasedWhenClosed = false; window.contentView = host
        defer { window.close() }
        host.frame = NSRect(x:0,y:0,width:1000,height:windowHeight);host.layoutSubtreeIfNeeded();window.display()
        func captureLegend(_ filename: String) throws {
            let bitmap = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
            host.cacheDisplay(in: host.bounds, to: bitmap)
            try XCTUnwrap(bitmap.representation(using: .png, properties: [:])).write(to: URL(fileURLWithPath: directory).appendingPathComponent(filename))
        }
        func click(atX x: CGFloat, fromTop y: CGFloat) throws {
            let location = host.convert(NSPoint(x: x, y: host.isFlipped ? y : host.bounds.height - y), to: nil)
            for type in [NSEvent.EventType.leftMouseDown, .leftMouseUp] {
                let event = try XCTUnwrap(NSEvent.mouseEvent(with: type, location: location, modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber, context: nil, eventNumber: 1, clickCount: 1, pressure: 1))
                window.sendEvent(event)
            }
        }
        window.orderFront(nil)
        try await Task.sleep(for: .milliseconds(200))
        let originalQuery = model.query
        let requestCount = requests.count
        XCTAssertEqual(originalQuery.period, .h3)
        XCTAssertEqual(coordinator.refreshInterval, "live")
        XCTAssertEqual(model.timelineStyle, .stackedBars)
        let timelineButtons: [(FullSeries, CGFloat)] = [(.total, 935), (.model, 765), (.project, 701), (.model, 765)]
        for (dimension, x) in timelineButtons {
            try click(atX: x, fromTop: 310)
            XCTAssertEqual(model.query.series_breakdown, dimension)
            XCTAssertFalse(model.pending)
            try await Task.sleep(for: .milliseconds(100))
            try captureLegend("synthetic-full-tokens-\(dimension.rawValue)-1000.png")
            if dimension == .project {
                let projectQuery = model.query
                try click(atX: 935, fromTop: 348)
                XCTAssertEqual(model.timelineStyle, .line)
                try await Task.sleep(for: .milliseconds(100))
                try captureLegend("synthetic-full-tokens-project-line-1000.png")
                try click(atX: 865, fromTop: 348)
                XCTAssertEqual(model.timelineStyle, .stackedBars)
                XCTAssertEqual(model.query, projectQuery)
                XCTAssertEqual(requests.count, requestCount)
            }
        }
        XCTAssertEqual(model.query, originalQuery)
        XCTAssertEqual(requests.count, requestCount)
        try captureLegend("synthetic-full-series-1000.png")
        let legendY: CGFloat = 758
        let wrappedLegendY: CGFloat = 791
        let legendToggleX: CGFloat = 941
        try click(atX: 344, fromTop: legendY)
        XCTAssertEqual(model.hiddenSeries, seriesKeys)
        try await Task.sleep(for: .milliseconds(100))
        try captureLegend("synthetic-full-series-cleared-1000.png")
        try click(atX: 243, fromTop: legendY)
        XCTAssertTrue(model.hiddenSeries.isEmpty)
        try await Task.sleep(for: .milliseconds(100))
        try click(atX: legendToggleX, fromTop: legendY)
        try await Task.sleep(for: .milliseconds(150))
        try captureLegend("synthetic-full-series-expanded-1000.png")
        let wrappedSeries = snapshot.series_groups[2].key
        try click(atX: 425, fromTop: wrappedLegendY)
        XCTAssertEqual(model.hiddenSeries, [wrappedSeries])
        try await Task.sleep(for: .milliseconds(100))
        try captureLegend("synthetic-full-series-mixed-1000.png")
        try click(atX: 425, fromTop: wrappedLegendY)
        XCTAssertTrue(model.hiddenSeries.isEmpty)
        try click(atX: 425, fromTop: wrappedLegendY)
        XCTAssertEqual(model.hiddenSeries, [wrappedSeries])
        try click(atX: 243, fromTop: legendY)
        XCTAssertTrue(model.hiddenSeries.isEmpty)
        try click(atX: legendToggleX, fromTop: legendY)
        try await Task.sleep(for: .milliseconds(150))
        try click(atX: 425, fromTop: wrappedLegendY)
        XCTAssertTrue(model.hiddenSeries.isEmpty)
        XCTAssertEqual(requests.count, requestCount)
        XCTAssertEqual(model.query, originalQuery)
        XCTAssertEqual(model.snapshot?.breakdown.map(\.key), snapshot.breakdown.map(\.key))
        XCTAssertFalse(model.pending)
        let breakdownY: CGFloat = 884
        try click(atX: 401, fromTop: breakdownY)
        XCTAssertEqual(model.query.breakdown, .model_reasoning)
        try click(atX: 305, fromTop: breakdownY)
        XCTAssertEqual(model.query.breakdown, .model)
        try click(atX: 233, fromTop: breakdownY)
        XCTAssertEqual(model.query, originalQuery)
        XCTAssertEqual(requests.count, requestCount)

        let resizeX: CGFloat = 582
        let dragEvents: [(NSEvent.EventType, CGFloat)] = [
            (.leftMouseDown, 720), (.leftMouseDragged, 726), (.leftMouseDragged, 750),
            (.leftMouseDragged, 780), (.leftMouseUp, 780),
        ]
        for (type, y) in dragEvents {
            let location = host.convert(NSPoint(x: resizeX, y: host.isFlipped ? y : host.bounds.height - y), to: nil)
            let event = try XCTUnwrap(NSEvent.mouseEvent(with: type, location: location, modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber, context: nil, eventNumber: 1, clickCount: 1, pressure: 1))
            window.sendEvent(event)
            try await Task.sleep(for: .milliseconds(40))
        }
        XCTAssertGreaterThan(prefs.double(forKey: "runfacet.full.timeline-height"), 350)
        XCTAssertEqual(requests.count, requestCount)
        try captureLegend("synthetic-full-overview-resized.png")
        func nearestScroller(in view: NSView) -> NSScrollView? {
            (view as? NSScrollView) ?? view.subviews.lazy.compactMap { nearestScroller(in: $0) }.first
        }
        let overviewScroller = try XCTUnwrap(nearestScroller(in: host))
        let overviewClip = overviewScroller.contentView
        let oldOrigin = overviewClip.bounds.origin
        overviewClip.scroll(to: NSPoint(x: oldOrigin.x, y: oldOrigin.y + 320))
        overviewScroller.reflectScrolledClipView(overviewClip)
        XCTAssertGreaterThan(overviewClip.bounds.minY, oldOrigin.y)
        XCTAssertEqual(model.query, originalQuery)

        // Click the trailing padding of each sidebar row.
        let conversationsRowY: CGFloat = 225
        let aboutRowY = windowHeight - 49
        let sidebarRows: [(destination: String, y: CGFloat)] = [
            ("Tasks", conversationsRowY), ("FAQ", 277), ("Settings", 328), ("Diagnostics", 377),
            ("About", aboutRowY), ("Overview", 126),
        ]
        for row in sidebarRows {
            try click(atX: 156, fromTop: row.y)
            XCTAssertEqual(model.destination, row.destination)
        }
        try click(atX: 156, fromTop: aboutRowY)
        try await Task.sleep(for: .milliseconds(120))
        try captureLegend("synthetic-full-about-1000.png")
        try click(atX: 156, fromTop: 175)
        XCTAssertEqual(model.destination, "Activity")
        await settle { model.displayedActivity != nil && !model.activityPending }
        try await Task.sleep(for: .milliseconds(180))
        try captureLegend("synthetic-full-activity-default.png")
        let activityRequestCount = activityRequests.count
        for (button, x) in [("1h", CGFloat(258)), ("30m", 302), ("15m", 350)] {
            try click(atX: x, fromTop: 124)
            XCTAssertEqual(model.activityResolution.rawValue, button)
            try await Task.sleep(for: .milliseconds(100))
            try captureLegend("synthetic-full-activity-\(button).png")
        }
        XCTAssertEqual(activityRequests.count, activityRequestCount)
        XCTAssertEqual(model.query, originalQuery)
        try click(atX: 302, fromTop: 124)
        try click(atX: 219, fromTop: 124)
        XCTAssertEqual(FullStartupView.read(from: prefs)?.destination, .activity)
        XCTAssertEqual(FullStartupView.read(from: prefs)?.activityResolution, .halfHour)
        try click(atX: 258, fromTop: 124)
        try await Task.sleep(for: .milliseconds(100))
        try click(atX: 394, fromTop: 227)
        try await Task.sleep(for: .milliseconds(100))
        try captureLegend("synthetic-full-activity-cell.png")
        let output = URL(fileURLWithPath: directory)
        func selectedCellCrop(_ filename: String, x: CGFloat = 382, y: CGFloat = 214) throws -> Data {
            let contents = try Data(contentsOf: output.appendingPathComponent(filename))
            let bitmap = try XCTUnwrap(NSBitmapImageRep(data: contents))
            let image = try XCTUnwrap(bitmap.cgImage)
            let scale = CGFloat(bitmap.pixelsWide) / host.bounds.width
            // Compare the clicked tile, away from the independently animated current tile.
            let bounds = CGRect(x: x * scale, y: y * scale, width: 25 * scale, height: 25 * scale)
            let crop = try XCTUnwrap(image.cropping(to: bounds))
            return try XCTUnwrap(NSBitmapImageRep(cgImage: crop).representation(using: .png, properties: [:]))
        }
        XCTAssertNotEqual(try selectedCellCrop("synthetic-full-activity-1h.png"),
                          try selectedCellCrop("synthetic-full-activity-cell.png"))
        let peakButtonY: CGFloat = 422
        try click(atX: 292, fromTop: peakButtonY)
        try await Task.sleep(for: .milliseconds(100))
        try captureLegend("synthetic-full-activity-peak.png")
        XCTAssertEqual(try selectedCellCrop("synthetic-full-activity-1h.png"),
                       try selectedCellCrop("synthetic-full-activity-peak.png"))
        XCTAssertNotEqual(try selectedCellCrop("synthetic-full-activity-1h.png", x: 881, y: 276),
                          try selectedCellCrop("synthetic-full-activity-peak.png", x: 881, y: 276))
        try click(atX: 292, fromTop: peakButtonY)
        try await Task.sleep(for: .milliseconds(100))
        try captureLegend("synthetic-full-activity-peak-cleared.png")
        XCTAssertEqual(try selectedCellCrop("synthetic-full-activity-1h.png", x: 881, y: 276),
                       try selectedCellCrop("synthetic-full-activity-peak-cleared.png", x: 881, y: 276))
        XCTAssertEqual(activityRequests, [.init(originalQuery)])
        XCTAssertEqual(model.query, originalQuery)
        try click(atX: 156, fromTop: conversationsRowY)
        model.change { $0.search = "Synthetic"; $0.sort = .updated_at; $0.direction = "asc"; $0.page_size = 50 }
        await settle { model.displayedTasks.count == 50 && !model.pending }
        try await Task.sleep(for: .milliseconds(150))
        func findTable(in view: NSView) -> NSTableView? {
            (view as? NSTableView) ?? view.subviews.lazy.compactMap { findTable(in: $0) }.first
        }
        func scrollViews(in view: NSView) -> [NSScrollView] {
            let current = (view as? NSScrollView).map { [$0] } ?? []
            return current + view.subviews.flatMap { scrollViews(in: $0) }
        }
        func clickConversationRow(_ row: Int, in table: NSTableView) throws {
            let cell = table.frameOfCell(atColumn: 0, row: row)
            let point = table.convert(NSPoint(x: cell.minX + 40, y: cell.midY), to: host)
            try click(atX: point.x, fromTop: host.isFlipped ? point.y : host.bounds.maxY - point.y)
        }
        let table = try XCTUnwrap(findTable(in: host))
        let scroller = try XCTUnwrap(table.enclosingScrollView)
        // The drawer adds the only new scroll view on this page.
        let initialScrollViews = Set(scrollViews(in: host).map(ObjectIdentifier.init))
        func drawerScroller() -> NSScrollView? {
            scrollViews(in: host).first { !initialScrollViews.contains(ObjectIdentifier($0)) }
        }
        table.scrollRowToVisible(40)
        let offset = scroller.contentView.bounds.origin
        XCTAssertGreaterThan(offset.y, 0)
        let rowIndex = table.rows(in: table.visibleRect).location + 3
        let selectedID = model.displayedTasks[rowIndex].id
        try clickConversationRow(rowIndex, in: table)
        await settle { model.query.selected_id == selectedID && !model.pending && drawerScroller() != nil }
        try await Task.sleep(for: .milliseconds(220))
        try captureLegend("synthetic-full-drawer-1000.png")
        let drawer = try XCTUnwrap(drawerScroller())
        let drawerFrame = drawer.convert(drawer.bounds, to: host)
        let drawerTop = host.isFlipped ? drawerFrame.minY : host.bounds.maxY - drawerFrame.maxY
        // The close button sits in the drawer header, just above its scroll view.
        try click(atX: drawerFrame.maxX - 28, fromTop: drawerTop - 26)
        await settle { drawerScroller() == nil && !model.pending }
        XCTAssertEqual(model.query.selected_id, selectedID)
        XCTAssertTrue(findTable(in: host) === table)
        XCTAssertEqual(table.selectedRow, rowIndex)
        XCTAssertEqual(scroller.contentView.bounds.origin, offset)
        XCTAssertEqual(model.query.search, "Synthetic")
        XCTAssertEqual(model.query.sort, .updated_at)
        XCTAssertEqual(model.query.direction, "asc")
        try captureLegend("synthetic-full-drawer-closed-1000.png")
        try clickConversationRow(rowIndex, in: table)
        await settle { drawerScroller() != nil }
        try clickConversationRow(rowIndex, in: table)
        await settle { drawerScroller() == nil }
        XCTAssertEqual(model.query.selected_id, selectedID)
        XCTAssertEqual(table.selectedRow, rowIndex)
        XCTAssertEqual(scroller.contentView.bounds.origin, offset)
        try clickConversationRow(rowIndex, in: table)
        await settle { drawerScroller() != nil }
        let escape = try XCTUnwrap(NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: [],
            timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber, context: nil,
            characters: "\u{1B}", charactersIgnoringModifiers: "\u{1B}", isARepeat: false, keyCode: 53))
        window.sendEvent(escape)
        await settle { drawerScroller() == nil }
        XCTAssertEqual(model.query.selected_id, selectedID)
        let conversationQuery = model.query
        let sidebarRequestCount = requests.count
        let initialTableWidth = scroller.frame.width
        prefs.set(165.0, forKey: "runfacet.full.sidebar-width")
        await settle { scroller.frame.width > initialTableWidth + 10 }
        let resizedTableWidth = scroller.frame.width
        try click(atX: 139, fromTop: 18)
        await settle { prefs.bool(forKey: "runfacet.full.sidebar-hidden") && scroller.frame.width > resizedTableWidth + 100 }
        XCTAssertTrue(prefs.bool(forKey: "runfacet.full.sidebar-hidden"))
        XCTAssertGreaterThan(scroller.frame.width, resizedTableWidth + 100)
        try captureLegend("synthetic-full-sidebar-hidden-1000.png")
        try click(atX: 22, fromTop: 18)
        await settle { !prefs.bool(forKey: "runfacet.full.sidebar-hidden") && abs(scroller.frame.width - resizedTableWidth) < 1 }
        XCTAssertFalse(prefs.bool(forKey: "runfacet.full.sidebar-hidden"))
        XCTAssertEqual(scroller.frame.width, resizedTableWidth, accuracy: 1)
        XCTAssertEqual(prefs.double(forKey: "runfacet.full.sidebar-width"), 165)
        XCTAssertEqual(model.destination, "Tasks")
        XCTAssertEqual(model.query, conversationQuery)
        XCTAssertEqual(requests.count, sidebarRequestCount)
        XCTAssertTrue(findTable(in: host) === table)
        XCTAssertEqual(table.selectedRow, rowIndex)
        XCTAssertEqual(scroller.contentView.bounds.minY, offset.y)
        try captureLegend("synthetic-full-sidebar-restored-1000.png")
        prefs.set(180.0, forKey: "runfacet.full.sidebar-width")
        await settle { abs(scroller.frame.width - initialTableWidth) < 1 }
        let nextRow = rowIndex + 1
        let nextID = model.displayedTasks[nextRow].id
        table.selectRowIndexes(IndexSet(integer: nextRow), byExtendingSelection: false)
        await settle { model.query.selected_id == nextID && !model.pending }
        XCTAssertFalse(table.tableColumns.contains { $0.title == "Recent median" })
        let headerView = try XCTUnwrap(table.headerView)
        model.query.page = 1
        await settle { !model.pending }
        try await Task.sleep(for: .milliseconds(250))
        let updatedColumn = try XCTUnwrap(table.tableColumns.firstIndex { $0.title == "Updated" })
        let updated = headerView.headerRect(ofColumn: updatedColumn)
        let headerPoint = headerView.convert(NSPoint(x: updated.midX, y: updated.midY), to: nil)
        func clickSortHeader() throws {
            func event(_ type: NSEvent.EventType) throws -> NSEvent {
                try XCTUnwrap(NSEvent.mouseEvent(with: type, location: headerPoint, modifierFlags: [],
                    timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber, context: nil,
                    eventNumber: 1, clickCount: 1, pressure: 1))
            }
            // AppKit tracks the header from mouse-down until a queued mouse-up.
            NSApp.postEvent(try event(.leftMouseUp), atStart: true)
            headerView.mouseDown(with: try event(.leftMouseDown))
        }
        let beforeSort = requests.count
        try clickSortHeader()
        await settle { model.query.direction == "desc" && !model.pending }
        XCTAssertEqual(requests.count, beforeSort + 1)
        XCTAssertEqual(model.query.sort, .updated_at)
        XCTAssertEqual(model.query.direction, "desc")
        XCTAssertEqual(model.query.page, 0)
        XCTAssertEqual(model.query.search, "Synthetic")
        XCTAssertEqual(model.query.selected_id, nextID)
        try clickSortHeader()
        await settle { model.query.direction == "asc" && !model.pending }
        XCTAssertEqual(model.query.direction, "asc")
        XCTAssertEqual(model.query.period, .h3)
        XCTAssertEqual(model.query.project, ["Atlas"])
        try click(atX: 156, fromTop: 126)
        let projects = (1...7).map { "Project \($0) with a long name to exercise the original filter strip" }
        model.change { $0.project = projects }
        await settle { !model.pending }
        try click(atX: 209, fromTop: 148)
        try await Task.sleep(for: .milliseconds(500))
        host.layoutSubtreeIfNeeded()
        window.display()
        try captureLegend("synthetic-full-filters-1000.png")
        XCTAssertEqual(model.query.project, projects)
    }
}

@MainActor private struct FilterUIProbe: View {
    @ObservedObject var model: NativeFullModel
    let name: String
    let values: [String]
    let key: WritableKeyPath<FullQuery,[String]>
    @State private var search = "-13"
    var body: some View {
        NativeFilterOptions(name:name,values:values,selected:model.query[keyPath:key],search:$search) { values in model.change { $0[keyPath:key]=values } }
    }
}
