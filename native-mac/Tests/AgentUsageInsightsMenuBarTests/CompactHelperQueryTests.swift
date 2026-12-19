import Foundation
import SwiftUI
import AppKit
import XCTest
@testable import AgentUsageInsightsMenuBar

@MainActor
final class CompactHelperQueryTests: XCTestCase {
    func testCompactPopoverFitsTheStatusDisplayAtBothEdges() {
        let display = NSRect(x: -1440, y: 50, width: 1440, height: 850)
        let beyondRight = NSRect(x: -190, y: 380, width: 420, height: 465)
        let beyondLeft = NSRect(x: -1510, y: 380, width: 420, height: 465)
        let centered = NSRect(x: -1000, y: 380, width: 420, height: 465)

        XCTAssertEqual(compactPopoverFrame(beyondRight, within: display), beyondRight.offsetBy(dx: -242, dy: 0))
        XCTAssertEqual(compactPopoverFrame(beyondLeft, within: display), beyondLeft.offsetBy(dx: 82, dy: 0))
        XCTAssertEqual(compactPopoverFrame(centered, within: display), centered)
    }

    private func preferences() -> UserDefaults { UserDefaults(suiteName: "aui-query-test-" + UUID().uuidString)! }
    private func reply(_ query: CompactHelperQuery, tokens: Int = 100, model: String? = nil) throws -> UsageSnapshot {
        let stamp = ISO8601DateFormatter().string(from: Date())
        let value: [String: Any] = ["snapshot_id": "synthetic-collection", "generated_at": stamp,
            "source_status": "supported", "currency": "USD", "priced_coverage": 0.5,
            "breakdown": [["key": "Synthetic", "label": model ?? "Synthetic", "tokens": tokens]],
            "filter_options": ["projects": [], "models": model.map { [$0] } ?? []],
            "stats": ["total_tokens": tokens, "estimated_cost": 0.01, "pricing_coverage": 0.5,
                      "cost_partial": true, "incomplete_sessions": 1],
            "comparison": ["profile_digest": "synthetic-profile", "profile_version": "synthetic-v1",
                           "period": query.period.rawValue, "breakdown": query.dimension.rawValue,
                           "query_revision": query.revision, "start": stamp, "end": stamp]]
        return try JSONDecoder().decode(UsageSnapshot.self, from: JSONSerialization.data(withJSONObject: value))
    }
    private func settle(_ condition: @escaping @MainActor () -> Bool) async {
        for _ in 0..<200 {
            if condition() { return }
            await Task.yield()
        }
        XCTFail("query did not settle")
    }

    func testLatestQueryReplacesObsoleteWaitingWorkAndBackgroundDoesNotInvalidate() {
        var queue = CompactHelperQueryQueue()
        let first = queue.submit(period: .h3, dimension: .project, manual: false)!
        XCTAssertNil(queue.submit(period: .h3, dimension: .project, manual: false, background: true))
        XCTAssertTrue(queue.accepts(first))
        XCTAssertNil(queue.submit(period: .h12, dimension: .model, manual: true))
        XCTAssertNil(queue.submit(period: .d90, dimension: .model_reasoning, manual: false))
        XCTAssertFalse(queue.accepts(first))
        let latest = queue.finish()!
        XCTAssertEqual(latest.query.period, .d90)
        XCTAssertEqual(latest.query.dimension, .model_reasoning)
        XCTAssertTrue(latest.manual)
        XCTAssertTrue(queue.accepts(latest))
        XCTAssertNil(queue.finish())
    }

    func testCoordinatorDiscardsSlowOldResultAndSeriallyRunsLatestQuery() async throws {
        var calls: [CompactHelperQuery] = []
        var waiting: CheckedContinuation<UsageSnapshot, Error>?
        let prefs = preferences()
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        let coordinator = UsageCoordinator(syntheticHelper: helper, preferences: prefs) { _, query in
            calls.append(query!)
            return try await withCheckedThrowingContinuation { waiting = $0 }
        }
        coordinator.start(scheduleTimer: false)
        await settle { calls.count == 1 }
        XCTAssertTrue(coordinator.isInitialReading)
        coordinator.period = "12h"
        coordinator.dimension = "model"
        coordinator.refresh(source: .background)
        XCTAssertEqual(calls.count, 1)
        let old = waiting; waiting = nil
        old?.resume(returning: try reply(calls[0], tokens: 1))
        await settle { calls.count == 2 }
        XCTAssertNil(coordinator.snapshot)
        XCTAssertEqual(calls[1].period, .h12)
        XCTAssertEqual(calls[1].dimension, .model)
        let latest = waiting; waiting = nil
        latest?.resume(returning: try reply(calls[1], tokens: 200))
        await settle { coordinator.snapshot != nil }
        XCTAssertFalse(coordinator.isInitialReading)
        XCTAssertEqual(coordinator.snapshot?.stats.total_tokens, 200)
        XCTAssertEqual(coordinator.displayedPeriod, "12h")
        XCTAssertEqual(coordinator.displayedDimension, "model")
        XCTAssertEqual(prefs.string(forKey: "compact-helper-period"), "12h")
        XCTAssertEqual(prefs.string(forKey: "compact-breakdown-dimension"), "model")
    }

    func testFailureRetainsSnapshotAndBackgroundBusyDoesNotToggleManualIndicator() async throws {
        let prefs = preferences()
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        var calls = 0
        let coordinator = UsageCoordinator(syntheticHelper: helper, preferences: prefs) { _, query in
            calls += 1
            if calls == 2 { throw SyntheticCompactHelper.Failure.signal(9) }
            return try self.reply(query!, tokens: 300)
        }
        coordinator.start(scheduleTimer: false)
        await settle { coordinator.snapshot != nil }
        let identity = coordinator.snapshot?.snapshot_id
        coordinator.period = "12h"
        XCTAssertEqual(coordinator.displayedPeriod, "3h")
        XCTAssertFalse(coordinator.refreshing)
        await settle { calls == 2 && coordinator.status.contains("unavailable") }
        XCTAssertEqual(coordinator.snapshot?.snapshot_id, identity)
        XCTAssertEqual(coordinator.snapshot?.stats.total_tokens, 300)
        XCTAssertEqual(coordinator.period, "12h")
        XCTAssertEqual(coordinator.displayedPeriod, "3h")
        coordinator.refresh()
        XCTAssertTrue(coordinator.refreshing)
        await settle { calls == 3 && !coordinator.refreshing }
        XCTAssertEqual(coordinator.status, "Current")
        XCTAssertEqual(coordinator.displayedPeriod, "12h")
        XCTAssertEqual(coordinator.snapshot?.stats.total_tokens, 300)
    }

    func testPreferencesRestoreSanitizedSelectionsAndKeepFullIntervalSeparate() {
        let prefs = preferences()
        prefs.set("90d", forKey: "compact-helper-period")
        prefs.set("model_reasoning", forKey: "compact-breakdown-dimension")
        prefs.set("manual", forKey: "compact-helper-refresh-interval")
        prefs.set("30s", forKey: "full-refresh-interval")
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        let coordinator = UsageCoordinator(syntheticHelper: helper, preferences: prefs)
        XCTAssertEqual(coordinator.period, "3h")
        XCTAssertEqual(coordinator.dimension, "model_reasoning")
        coordinator.setHelperRefreshInterval("manual")
        XCTAssertEqual(prefs.string(forKey: "full-refresh-interval"), "30s")
        XCTAssertEqual(coordinator.refreshInterval, "manual")
        prefs.set("bad", forKey: "compact-helper-period")
        prefs.set("bad", forKey: "compact-breakdown-dimension")
        let sanitized = UsageCoordinator(syntheticHelper: helper, preferences: prefs)
        XCTAssertEqual(sanitized.period, "3h")
        XCTAssertEqual(sanitized.dimension, "project")
    }

    func testCompactStartsAtOneMinuteAndRestoresAnExplicitLiveSetting() async {
        let prefs = preferences()
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        let coordinator = UsageCoordinator(syntheticHelper: helper, preferences: prefs) { _, query in
            try self.reply(XCTUnwrap(query))
        }
        coordinator.start()
        XCTAssertEqual(coordinator.refreshInterval, "1m")
        coordinator.setHelperRefreshInterval("live")
        await coordinator.terminateCollection()

        let relaunched = UsageCoordinator(syntheticHelper: helper, preferences: prefs) { _, query in
            try self.reply(XCTUnwrap(query))
        }
        relaunched.start()
        XCTAssertEqual(relaunched.refreshInterval, "live")
        await relaunched.terminateCollection()
    }

    func testCompactUpdatesAutomaticallyWithFullClosed() async throws {
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        let prefs = preferences()
        prefs.set("live", forKey: "compact-helper-refresh-interval")
        var calls = 0
        var fullCalls = 0
        let coordinator = UsageCoordinator(syntheticHelper: helper, preferences: prefs,
            helperLoader: { _, query in
                calls += 1
                return try self.reply(XCTUnwrap(query), tokens: 100 * calls, model: "Example model")
            }, fullLoader: { _ in
                fullCalls += 1
                throw SyntheticCompactHelper.Failure.signal(9)
            })
        coordinator.start()
        defer { coordinator.setHelperRefreshInterval("manual") }
        await settle { coordinator.snapshot?.stats.total_tokens == 100 }
        let full = try XCTUnwrap(coordinator.nativeFull)
        full.open()
        await settle { fullCalls == 1 }
        full.close()
        coordinator.dimension = "model"
        await settle { coordinator.displayedDimension == "model" }
        coordinator.dimension = "model_reasoning"
        await settle { coordinator.displayedDimension == "model_reasoning" }
        for _ in 0..<80 where calls < 4 { try await Task.sleep(for: .milliseconds(100)) }
        XCTAssertGreaterThanOrEqual(calls, 4)
        XCTAssertEqual(coordinator.snapshot?.stats.total_tokens, Double(calls * 100))
        XCTAssertEqual(coordinator.displayedDimension, "model_reasoning")
        XCTAssertEqual(fullCalls, 1)
    }

    func testRenderingCompactModelColorsDoesNotWritePreferences() async throws {
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        let prefs = preferences()
        let key = "aui.model-colors.v1"
        prefs.set("model", forKey: "compact-breakdown-dimension")
        let coordinator = UsageCoordinator(syntheticHelper: helper, preferences: prefs) { _, query in
            try self.reply(XCTUnwrap(query), model: "Example model")
        }
        coordinator.start(scheduleTimer: false)
        await settle { coordinator.snapshot != nil }
        let item = try XCTUnwrap(coordinator.snapshot?.breakdown.first)
        let color = coordinator.color(for: item)
        XCTAssertEqual((prefs.dictionary(forKey: key) as? [String: String])?["example model"], "#7657e8")

        prefs.set(["another model": "#0f8a78"], forKey: key)
        XCTAssertEqual(coordinator.color(for: item), color)
        XCTAssertEqual(prefs.dictionary(forKey: key) as? [String: String], ["another model": "#0f8a78"])
    }

    func testInitialBackgroundReadFailureStopsReadingIndicator() async {
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        let coordinator = UsageCoordinator(syntheticHelper: helper, preferences: preferences()) { _, _ in
            throw SyntheticCompactHelper.Failure.signal(9)
        }
        coordinator.start(scheduleTimer: false)
        XCTAssertTrue(coordinator.isInitialReading)
        await settle { coordinator.status.contains("unavailable") }
        XCTAssertFalse(coordinator.isInitialReading)
        XCTAssertNil(coordinator.snapshot)
    }

    func testQueryReplyMustEchoTheExactTypedRevision() throws {
        let q = CompactHelperQuery(period: .h3, dimension: .project, revision: 7)
        let value = try reply(q)
        XCTAssertTrue(value.comparison!.matches(q))
        XCTAssertFalse(value.comparison!.matches(.init(period: .h3, dimension: .project, revision: 8)))
        XCTAssertFalse(value.comparison!.matches(.init(period: .h12, dimension: .model, revision: 7)))
        XCTAssertThrowsError(try JSONDecoder().decode(CompactHelperQuery.self, from: Data("{\"period\":\"1h\",\"dimension\":\"project\",\"revision\":1}".utf8)))
    }

    func testOfflineSyntheticCompactLayoutArtifact() async throws {
        guard let destination = ProcessInfo.processInfo.environment["AUI_LAYOUT_OUTPUT"] else {
            throw XCTSkip("offline renderer requested only by the synthetic verification command")
        }
        let helper = SyntheticCompactHelper(root: URL(fileURLWithPath: "/synthetic"), readOnly: true)
        let prefs = preferences()
        prefs.set("manual", forKey: "compact-helper-refresh-interval")
        let coordinator = UsageCoordinator(syntheticHelper: helper, preferences: prefs) { _, query in
            let q = query!, stamp = ISO8601DateFormatter().string(from:Date().addingTimeInterval(-20))
            let data: [String: Any] = ["snapshot_id": "synthetic-design", "generated_at": stamp, "currency": "USD", "source_status": "supported", "priced_coverage": 0.5, "usage_source": "codex-hook",
                "stats": ["total_tokens": 1200000, "estimated_cost": 0.84, "pricing_coverage": 0.5, "cost_partial": true, "incomplete_sessions": 0],
                "filter_options": ["projects": [], "models": []],
                "breakdown": [("Atlas",520000),("Cedar",310000),("Harbor",190000),("Other",180000)].map { ["key":$0.0,"label":$0.0,"tokens":$0.1] as [String:Any] },
                "comparison": ["profile_digest":"synthetic","profile_version":"v1","period":q.period.rawValue,"breakdown":q.dimension.rawValue,"query_revision":q.revision,"start":stamp,"end":stamp]]
            return try JSONDecoder().decode(UsageSnapshot.self, from: JSONSerialization.data(withJSONObject:data))
        }
        coordinator.start(scheduleTimer: false)
        await settle { coordinator.snapshot != nil }
        let host = NSHostingView(rootView:CompactView(coordinator:coordinator))
        let size = host.fittingSize
        let window = NSWindow(contentRect:NSRect(x:-10000,y:-10000,width:size.width,height:size.height),styleMask:.borderless,backing:.buffered,defer:false)
        window.isReleasedWhenClosed = false
        window.contentView = host
        host.frame = NSRect(origin:.zero,size:size)
        host.layoutSubtreeIfNeeded()
        window.display()
        guard let bitmap = host.bitmapImageRepForCachingDisplay(in:host.bounds) else { XCTFail("offscreen AppKit capture unavailable");return }
        host.cacheDisplay(in:host.bounds,to:bitmap)
        try bitmap.representation(using:.png,properties:[:])!.write(to:URL(fileURLWithPath:destination))
        XCTAssertEqual(host.bounds.width,420)
        XCTAssertGreaterThan(host.bounds.height,250)
        window.close()

    }
}
