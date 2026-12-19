import AppKit
import Foundation
import SwiftUI
import XCTest
@testable import AgentUsageInsightsMenuBar

final class CodexUsageLimitsTests: XCTestCase {
    func testOfficialProtocolPrefersMultiBucketAndReadsBothCreditKinds() async throws {
        let client = try fixture("""
        {"id":2,"result":{"rateLimits":{"primary":{"windowDurationMins":15,"usedPercent":99}},"rateLimitsByLimitId":{"codex":{"limitId":"codex","primary":{"usedPercent":24,"windowDurationMins":300,"resetsAt":1796900000},"secondary":{"usedPercent":37,"windowDurationMins":10080,"resetsAt":1797200000},"credits":{"hasCredits":true,"unlimited":false,"balance":"240"}},"other":{"limitId":"other","primary":{"usedPercent":42,"windowDurationMins":90,"resetsAt":null}}},"rateLimitResetCredits":{"availableCount":2,"credits":[{"status":"redeemed","expiresAt":1796900001},{"status":"available","expiresAt":1796900040},{"status":"available","expiresAt":1796900020}]}}}
        """)
        let limits = try await client.fetch()
        XCTAssertEqual(limits.buckets.map(\.id), ["codex", "other"])
        XCTAssertEqual(limits.buckets.flatMap { $0.bucket.windows.map(\.title) },
                       ["5-hour window", "Weekly window", "90-minute window"])
        let short = try XCTUnwrap(limits.buckets.first?.bucket.windows.first)
        XCTAssertEqual(short.used, 24)
        XCTAssertEqual(short.left, 76)
        XCTAssertEqual(short.reset?.timeIntervalSince1970, 1_796_900_000)
        XCTAssertEqual(limits.credits?.display, "240")
        XCTAssertEqual(limits.rateLimitResetCredits?.availableCount, 2)
        XCTAssertEqual(limits.rateLimitResetCredits?.nextExpiry(at: Date(timeIntervalSince1970: 1_796_900_000))?
            .timeIntervalSince1970, 1_796_900_020)
    }

    func testWeeklyOnlyAndEmptySuccessDoNotInventWindowsOrCredits() async throws {
        let weekly = try await fixture("""
        {"id":2,"result":{"rateLimits":{"primary":null,"secondary":{"usedPercent":0,"windowDurationMins":10080,"resetsAt":null}},"rateLimitsByLimitId":null}}
        """).fetch()
        XCTAssertEqual(weekly.buckets.first?.bucket.windows.map(\.title), ["Weekly window"])
        XCTAssertNil(weekly.credits)
        XCTAssertNil(weekly.rateLimitResetCredits)

        let empty = try await fixture("""
        {"id":2,"result":{"rateLimits":{"primary":null,"secondary":null},"rateLimitsByLimitId":{},"rateLimitResetCredits":null}}
        """).fetch()
        XCTAssertFalse(empty.hasWindows)
        XCTAssertNil(empty.credits)
        XCTAssertNil(empty.rateLimitResetCredits)
    }

    func testCreditBalanceDisplaysGroupedWholeCreditsAndPreservesRawBalance() {
        typealias Credits = CodexUsageLimits.Credits
        let credits = Credits(unlimited: false, balance: "12345.9876540000")
        XCTAssertEqual(credits.display, "12,345")
        XCTAssertEqual(credits.balance, "12345.9876540000")
        XCTAssertEqual(Credits(unlimited: false, balance: "9007199254740993.99").display, "9,007,199,254,740,993")
        XCTAssertEqual(Credits(unlimited: false, balance: "1200 unavailable").display, "1200 unavailable")
        XCTAssertEqual(Credits(unlimited: true, balance: nil).display, "Unlimited")
        XCTAssertNil(Credits(unlimited: false, balance: nil).display)
    }

    func testFailsSafelyWithoutCLIAndForRPCOrTransportErrors() async throws {
        let missing = CodexUsageLimitsClient(executable: nil, environment: [:])
        await checkError(.missingCLI, from: missing)

        let cases: [(CodexUsageLimitsError, String)] = [
            (.unsupported, #"{"id":2,"error":{"code":-32601,"message":"Method not found"}}"#),
            (.signInRequired, #"{"id":2,"error":{"code":-32600,"message":"Codex account authentication required to read rate limits"}}"#),
            (.signInRequired, #"{"id":"server-1","method":"account/chatgptAuthTokens/refresh","params":{}}"#),
            (.unavailable, #"{"id":2,"result":{}}"#),
            (.unavailable, #"{"id":2,"error":{"code":-32603,"message":"private fixture error text"}}"#)
        ]
        for (expected, message) in cases {
            await checkError(expected, from: try fixture(message))
        }
        var stalled = try fixture(nil)
        stalled.timeout = 0.4
        await checkError(.timedOut, from: stalled)
    }

    @MainActor
    func testConcurrentRefreshCoalescesAndFailedRefreshKeepsLastSuccess() async throws {
        let client = try fixture("""
        {"id":2,"result":{"rateLimits":{"primary":{"usedPercent":35,"windowDurationMins":10080}}}}
        """)
        let counter = RequestCount()
        let model = NativeCodexUsageLimitsModel {
            let calls = await counter.next()
            if calls == 1 { return try await client.fetch() }
            throw CodexUsageLimitsError.timedOut
        }
        model.loadIfNeeded()
        model.refresh()
        try await waitForRefresh(model)
        let firstCount = await counter.value
        XCTAssertEqual(firstCount, 1)
        let updated = try XCTUnwrap(model.updated)
        XCTAssertEqual(model.snapshot?.buckets.first?.bucket.windows.first?.used, 35)
        model.loadIfNeeded()
        XCTAssertFalse(model.loading)
        model.refresh()
        try await waitForRefresh(model)
        XCTAssertEqual(model.error, .timedOut)
        XCTAssertEqual(model.updated, updated)
        XCTAssertEqual(model.snapshot?.buckets.first?.bucket.windows.first?.left, 65)
    }

    @MainActor
    func testCountdownUsesDaysHoursAndMinutesAndStopsAtZero() {
        let now = Date(timeIntervalSince1970: 0)
        XCTAssertEqual(NativeCodexUsageLimits.countdown(to: now.addingTimeInterval(3 * 86400 + 20 * 3600 + 18 * 60), at: now),
                       "3d 20h 18m")
        XCTAssertEqual(NativeCodexUsageLimits.countdown(to: now.addingTimeInterval(1), at: now), "1m")
        XCTAssertEqual(NativeCodexUsageLimits.countdown(to: now.addingTimeInterval(-80), at: now), "0m")
    }

    func testHistorySeparatesMissingObservationsButKeepsResetsConnected() throws {
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        let key = UsageLimitWindowKey(bucket: "codex", slot: "primary", minutes: 300)
        let first = try historyReading(used: 10, reset: now.addingTimeInterval(3600))
        let second = try historyReading(used: 30, reset: now.addingTimeInterval(3600))
        let next = try historyReading(used: 5, reset: now.addingTimeInterval(4 * 3600))
        let unknownReset = try historyReading(used: 12)
        let otherWindow = CodexUsageLimitsReading(
            snapshot: try JSONDecoder().decode(CodexUsageLimits.self, from: Data("""
            {"rateLimits":{"secondary":{"usedPercent":12,"windowDurationMins":10080}}}
            """.utf8)),
            accountScope: next.accountScope
        )
        var history = UsageLimitHistory()
        for (minutes, reading) in [(0, first), (15, second), (30, nil), (45, second),
                                   (60, next), (75, unknownReset), (80, otherWindow), (90, next),
                                   (115, next), (120, next)] {
            history.record(reading, at: now.addingTimeInterval(Double(minutes) * 60))
        }
        let range = now...now.addingTimeInterval(7200)
        let points = history.points(for: key, during: range)
        XCTAssertEqual(points.map(\.segment), [0, 0, 1, 1, 1, 2, 3, 3])
        XCTAssertEqual(points.map(\.remaining), [90, 70, 70, 95, 88, 95, 95, 95])
        XCTAssertEqual(points.map(\.time), [0, 15, 45, 60, 75, 90, 115, 120].map {
            now.addingTimeInterval(Double($0) * 60)
        })
        let weeklyKey = UsageLimitWindowKey(bucket: "codex", slot: "secondary", minutes: 10080)
        XCTAssertEqual(history.points(for: weeklyKey, during: range).map(\.remaining), [88])
    }

    func testWeeklyHistoryKeepsSevenDaysEvenWithOnlyRecentObservations() {
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        let weekly = UsageLimitWindowKey(bucket: "codex", slot: "secondary", minutes: 10_080)
        let firstObservation = now.addingTimeInterval(-3 * 3600)
        let range = weekly.historyRange(endingAt: now)
        XCTAssertEqual(range.lowerBound, now.addingTimeInterval(-7 * 24 * 3600))
        XCTAssertEqual(range.upperBound, now)
        XCTAssertEqual(weekly.visibleHistoryRange(range, firstObservation: nil), range)
        XCTAssertEqual(weekly.visibleHistoryRange(range, firstObservation: firstObservation), range)

        let fiveHour = UsageLimitWindowKey(bucket: "codex", slot: "primary", minutes: 300)
        XCTAssertEqual(fiveHour.visibleHistoryRange(fiveHour.historyRange(endingAt: now), firstObservation: firstObservation),
                       firstObservation.addingTimeInterval(-450)...now)
    }

    func testHistoryDiscardsPreviousAccountAndExpiredSamples() throws {
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        let previous = try historyReading(used: 10, account: "first-account")
        let next = try historyReading(used: 20, account: "next-account")
        var history = UsageLimitHistory()
        history.record(previous, at: now.addingTimeInterval(-UsageLimitHistory.retention - 1))
        history.record(previous, at: now)
        XCTAssertEqual(history.samples.count, 1)
        XCTAssertTrue(history.matches(previous.accountScope))
        let encoded = try JSONEncoder().encode(history)
        XCTAssertFalse(String(decoding: encoded, as: UTF8.self).contains("first-account"))
        history.record(next, at: now.addingTimeInterval(UsageLimitHistory.interval))
        XCTAssertEqual(history.samples.count, 1)
        XCTAssertFalse(history.matches(previous.accountScope))
        XCTAssertTrue(history.matches(next.accountScope))
    }

    func testPlanChangePreservesWeeklyHistoryAcrossSlotsAndKeepsWorkspaceIsolation() throws {
        let start = Date(timeIntervalSince1970: 1_800_000_000)
        let first = try historyReading(used: 35, plan: "promax", minutes: 10080, slot: "secondary")
        let unknown = try historyReading(used: 38, plan: nil, minutes: 10080, slot: "secondary")
        let next = try historyReading(used: 84, plan: "prolite", minutes: 10080)
        let otherWorkspace = try historyReading(used: 14, plan: "prolite", workspace: "Other")
        let weekly = UsageLimitWindowKey(bucket: "codex", slot: "primary", minutes: 10080)
        let changeDate = start.addingTimeInterval(1800)
        let range = start...start.addingTimeInterval(2700)
        var history = UsageLimitHistory()
        history.record(first, at: start)
        history.record(unknown, at: start.addingTimeInterval(900))
        history.record(next, at: changeDate)
        history.record(next, at: range.upperBound)

        history = try JSONDecoder().decode(UsageLimitHistory.self, from: JSONEncoder().encode(history))
        XCTAssertEqual(history.samples.count, 4)
        XCTAssertTrue(history.matches(first.accountScope))
        XCTAssertTrue(history.matches(next.accountScope))
        XCTAssertFalse(history.matches(otherWorkspace.accountScope))
        XCTAssertEqual(history.points(for: weekly, during: range, followingWeeklySlot: true).map(\.remaining),
                       [65, 62, 16, 16])
        XCTAssertEqual(history.points(for: weekly, during: range).map(\.remaining), [16, 16])
        XCTAssertEqual(history.planChanges(during: range), [changeDate])
        XCTAssertTrue(history.planChanges(during: start...start.addingTimeInterval(900)).isEmpty)

        history.record(otherWorkspace, at: range.upperBound.addingTimeInterval(900))
        XCTAssertEqual(history.samples.count, 1)
        XCTAssertTrue(history.planChanges(during: weekly.historyRange(endingAt: range.upperBound)).isEmpty)
    }

    func testLegacyHistoryMigratesOnlyWhenAccountAndWorkspaceAreVerified() throws {
        let start = Date(timeIntervalSince1970: 1_800_000_000)
        let oldReading = try historyReading(used: 33, plan: "pro")
        let nextReading = try historyReading(used: 100, plan: "prolite")
        var source = UsageLimitHistory()
        source.record(oldReading, at: start)
        let data = try JSONEncoder().encode(source)
        var oldFile = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        oldFile.removeValue(forKey: "accountFingerprint")
        oldFile.removeValue(forKey: "lastPlanFingerprint")
        let oldData = try JSONSerialization.data(withJSONObject: oldFile)
        var history = try JSONDecoder().decode(UsageLimitHistory.self, from: oldData)
        XCTAssertFalse(history.matches(.init(identifier: "different", plan: "pro", workspace: "Synthetic")))
        XCTAssertFalse(history.matches(.init(identifier: "fixture-account", plan: "pro", workspace: "Other")))
        XCTAssertTrue(history.matches(nextReading.accountScope))

        let changeDate = start.addingTimeInterval(900)
        history.record(nextReading, at: changeDate)
        XCTAssertEqual(history.samples.first, source.samples.first)
        XCTAssertEqual(history.samples.count, 2)
        XCTAssertEqual(history.planChanges(during: start...changeDate), [changeDate])
        var unchanged = try JSONDecoder().decode(UsageLimitHistory.self, from: oldData)
        unchanged.record(oldReading, at: changeDate)
        XCTAssertEqual(unchanged.samples.count, 2)
        XCTAssertTrue(unchanged.planChanges(during: start...changeDate).isEmpty)
    }

    func testCollectorPersistsOnlyScopedSamplesAndUsesPrivatePermissions() throws {
        let account = #"{"id":3,"result":{"userId":"synthetic-account-id","account":{"type":"chatgpt","email":"synthetic@example.invalid","planType":"pro","workspaceName":"Synthetic"}}}"#
        let client = try fixture(#"{"id":2,"result":{"rateLimits":{"primary":{"usedPercent":24,"windowDurationMins":300},"credits":{"balance":"200","unlimited":false}}}}"#,
                                 account: account)
        let directory = try XCTUnwrap(client.executable?.deletingLastPathComponent()).appendingPathComponent("history")
        let store = UsageLimitHistoryStore(directory: directory)
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        try store.collect(using: client, at: now)
        let saved = try XCTUnwrap(store.read())
        XCTAssertTrue(saved.matches(.init(identifier: "synthetic-account-id", plan: "pro", workspace: "Synthetic")))
        XCTAssertEqual(saved.samples.first?.windows.first?.remaining, 76)
        let file = directory.appendingPathComponent("history.json")
        let text = try String(contentsOf: file, encoding: .utf8)
        XCTAssertFalse(text.contains("synthetic-account-id"))
        XCTAssertFalse(text.contains("example.invalid"))
        XCTAssertFalse(text.contains("balance"))
        XCTAssertEqual(try FileManager.default.attributesOfItem(atPath: directory.path)[.posixPermissions] as? Int, 0o700)
        XCTAssertEqual(try FileManager.default.attributesOfItem(atPath: file.path)[.posixPermissions] as? Int, 0o600)
        try store.collect(using: CodexUsageLimitsClient(executable: nil, environment: [:]),
                          at: now.addingTimeInterval(900))
        XCTAssertEqual(store.read()?.samples.map(\.observed), [true, false])
    }

    func testHistoryStoreSupportsInstalledRunfacetWithoutEnablingLegacyPreviews() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: directory) }
        func bundle(_ name: String, _ identifier: String, installed: Bool = false) throws -> Bundle {
            let url = directory.appendingPathComponent(name + ".app")
            let contents = url.appendingPathComponent("Contents")
            try FileManager.default.createDirectory(at: contents, withIntermediateDirectories: true)
            let fields: [String: Any] = ["CFBundleIdentifier": identifier, "CFBundlePackageType": "APPL",
                                         "AUIInstalledReadOnlyConfig": installed]
            let plist = try PropertyListSerialization.data(fromPropertyList: fields, format: .xml, options: 0)
            try plist.write(to: contents.appendingPathComponent("Info.plist"))
            return try XCTUnwrap(Bundle(url: url))
        }
        let standard = try bundle("Standard", "ai.exaedge.runfacet")
        let installed = try bundle("Installed", "ai.exaedge.agentusageinsights.read-only-helper", installed: true)
        let preview = try bundle("Preview", "ai.exaedge.agentusageinsights.read-only-helper")
        XCTAssertEqual(UsageLimitHistoryStore.local(bundle: standard)?.directory,
                       UsageLimitHistoryStore.local(bundle: installed)?.directory)
        XCTAssertNotNil(UsageLimitHistoryStore.local(bundle: installed))
        XCTAssertNil(UsageLimitHistoryStore.local(bundle: preview))
    }

    private func historyReading(used: Int, reset: Date? = nil,
                                account: String = "fixture-account", plan: String? = "pro",
                                workspace: String = "Synthetic", minutes: Int = 300,
                                slot: String = "primary") throws -> CodexUsageLimitsReading {
        let resetJSON = reset.map { String(Int($0.timeIntervalSince1970)) } ?? "null"
        let json = """
        {"rateLimits":{"\(slot)":{"usedPercent":\(used),"windowDurationMins":\(minutes),"resetsAt":\(resetJSON)}}}
        """
        return CodexUsageLimitsReading(snapshot: try JSONDecoder().decode(CodexUsageLimits.self, from: Data(json.utf8)),
                                       accountScope: .init(identifier: account, plan: plan, workspace: workspace))
    }

    @MainActor
    func testOffscreenActivityShowsOnlyReturnedWindowsAndPreservesTheHeatmap() async throws {
        let environment = ProcessInfo.processInfo.environment
        guard let outputPath = environment["AUI_USAGE_LIMITS_LAYOUT_OUTPUT"],
              let bundlePath = environment["AUI_USAGE_LIMITS_LAYOUT_BUNDLE"] else {
            throw XCTSkip("synthetic AppKit capture opt-in")
        }
        let output = URL(fileURLWithPath: outputPath)
        let bundle = try XCTUnwrap(Bundle(path: bundlePath))
        XCTAssertEqual(bundle.bundleIdentifier, "ai.exaedge.runfacet.usage-limits-preview.signed")
        guard bundle.object(forInfoDictionaryKey: "AUIUsageLimitsFixture") as? Bool == true else {
            return XCTFail("Preview must use the synthetic App Server")
        }
        _ = NSApplication.shared
        let directory = bundle.bundleURL.deletingLastPathComponent()
        let packagedClient = CodexUsageLimitsClient.local(bundle: bundle, environment: [:], home: directory)
        XCTAssertEqual(packagedClient.executable, directory.appendingPathComponent("codex-usage-limits-fixture"))
        let packagedLimits = try await packagedClient.fetch()
        XCTAssertEqual(packagedLimits.buckets.first?.bucket.windows.map(\.title), ["5-hour window", "Weekly window"])
        let helper = SyntheticCompactHelper(root: bundle.bundleURL.appendingPathComponent("Contents/Resources/SyntheticHelper"),
                                            readOnly: true, config: directory.appendingPathComponent("read-only-config.json"))
        let model = NativeFullModel(helper: helper)
        model.destination = "Activity"
        model.change { query in
            query.project = ["Atlas"]
            query.model = ["gpt-5.6-sol"]
            query.reasoning = ["high"]
        }
        model.open()
        for _ in 0..<100 {
            if model.displayedActivity != nil && !model.pending { break }
            try await Task.sleep(for: .milliseconds(20))
        }
        let originalQuery = model.query
        let grid = try XCTUnwrap(model.displayedActivity?.grids["1h"])
        let selected = try XCTUnwrap(grid.peak(for: .tokens))
        var selection: [FullActivityResolution: String] = [.hour: selected.id]
        let twoWindows = try fixture("""
        {"id":2,"result":{"rateLimits":{"primary":{"windowDurationMins":300,"usedPercent":24,"resetsAt":\(Int(Date().timeIntervalSince1970) + 13_680)},"secondary":{"windowDurationMins":10080,"usedPercent":37,"resetsAt":\(Int(Date().timeIntervalSince1970) + 332_280)},"credits":{"unlimited":false,"balance":"240"}},"rateLimitResetCredits":{"availableCount":2,"credits":[{"status":"available","expiresAt":\(Int(Date().timeIntervalSince1970) + 691_200)}]}}}
        """)
        let weekly = try fixture("""
        {"id":2,"result":{"rateLimits":{"primary":null,"secondary":{"windowDurationMins":10080,"usedPercent":37,"resetsAt":\(Int(Date().timeIntervalSince1970) + 332_280)}}}}
        """)
        let counter = RequestCount()
        let historyRoot = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: historyRoot, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: historyRoot) }
        let historyStore = UsageLimitHistoryStore(directory: historyRoot)
        let pair = try await twoWindows.fetch()
        let weeklyOnly = try await weekly.fetch()
        let savedAccount = UsageLimitAccount(identifier: "layout-fixture", plan: "prolite", workspace: "Synthetic")
        let previousPlan = UsageLimitAccount(identifier: "layout-fixture", plan: "pro", workspace: "Synthetic")
        let now = Date()
        var history = UsageLimitHistory()
        for (index, minutes) in [-120, -105, -90, -60, -45, -30, -15].enumerated() {
            let usage = """
            {"rateLimits":{"primary":{"windowDurationMins":300,"usedPercent":\(index * 4),"resetsAt":\(Int(now.timeIntervalSince1970) + 13_680)},"secondary":{"windowDurationMins":10080,"usedPercent":\(20 + index * 3),"resetsAt":\(Int(now.timeIntervalSince1970) + 332_280)}}}
            """
            let recorded = try JSONDecoder().decode(CodexUsageLimits.self, from: Data(usage.utf8))
            let account = minutes < -30 ? previousPlan : savedAccount
            let reading = minutes == -60 ? nil : CodexUsageLimitsReading(snapshot: recorded, accountScope: account)
            history.record(reading, at: now.addingTimeInterval(Double(minutes) * 60))
        }
        try JSONEncoder().encode(history).write(to: historyRoot.appendingPathComponent("history.json"))
        let limits = NativeCodexUsageLimitsModel(store: historyStore) {
            switch await counter.next() {
            case 1: return CodexUsageLimitsReading(snapshot: pair, accountScope: savedAccount)
            case 2: return CodexUsageLimitsReading(snapshot: weeklyOnly, accountScope: savedAccount)
            default: throw CodexUsageLimitsError.timedOut
            }
        }
        let frame = NSRect(x: 0, y: 0, width: 920, height: 1020)
        let content = NativeFullActivityView(model: model, resolution: Binding(get: { model.activityResolution },
                                                                                set: { model.activityResolution = $0 }),
                                             selection: Binding(get: { selection }, set: { selection = $0 }),
                                             usageLimits: limits, clock: .twentyFourHour, timeZone: .autoupdatingCurrent,
                                             region: Locale(identifier: "en_US"), language: .en)
            .environment(\.runfacetPalette, RunfacetTheme.facet.palette(dark: true))
            .preferredColorScheme(.dark)
        let host = NSHostingView(rootView: content.frame(width: frame.width, height: frame.height))
        let window = NSWindow(contentRect: frame.offsetBy(dx: -10000, dy: -10000), styleMask: .borderless,
                              backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        defer { window.close() }
        window.contentView = host
        host.frame = frame
        func capture(_ filename: String, width: CGFloat = 920, height: CGFloat = 1020) throws {
            host.rootView = content.frame(width: width, height: height)
            window.setContentSize(NSSize(width: width, height: height))
            host.layoutSubtreeIfNeeded()
            window.display()
            let bitmap = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
            host.cacheDisplay(in: host.bounds, to: bitmap)
            try XCTUnwrap(bitmap.representation(using: .png, properties: [:]))
                .write(to: output.appendingPathComponent(filename))
        }

        limits.loadIfNeeded()
        try await waitForRefresh(limits)
        XCTAssertEqual(limits.snapshot?.buckets.first?.bucket.windows.map(\.title),
                       ["5-hour window", "Weekly window"])
        XCTAssertEqual(limits.history?.samples.count, 7)
        try await Task.sleep(for: .milliseconds(180))
        try capture("activity-two-windows.png")
        try capture("activity-two-windows-narrow.png", width: 460, height: 1350)

        limits.refresh()
        try await waitForRefresh(limits)
        XCTAssertEqual(limits.snapshot?.buckets.first?.bucket.windows.map(\.title), ["Weekly window"])
        XCTAssertEqual(model.query, originalQuery)
        XCTAssertEqual(model.displayedActivity?.scope, FullActivityScope(originalQuery))
        XCTAssertEqual(model.activityResolution, .hour)
        XCTAssertEqual(selection[.hour], selected.id)
        try await Task.sleep(for: .milliseconds(180))
        try capture("activity-weekly-only.png")

        limits.refresh()
        try await waitForRefresh(limits)
        XCTAssertEqual(limits.error, .timedOut)
        XCTAssertEqual(limits.snapshot?.buckets.first?.bucket.windows.map(\.title), ["Weekly window"])
        try await Task.sleep(for: .milliseconds(180))
        try capture("activity-weekly-stale.png")
    }

    @MainActor
    private func waitForRefresh(_ model: NativeCodexUsageLimitsModel) async throws {
        for _ in 0..<100 {
            if !model.loading { return }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTFail("Synthetic refresh did not settle")
    }

    private func checkError(_ expected: CodexUsageLimitsError, from client: CodexUsageLimitsClient) async {
        do {
            _ = try await client.fetch()
            XCTFail("Expected a sanitized error")
        } catch {
            XCTAssertEqual(error as? CodexUsageLimitsError, expected)
        }
    }

    private func fixture(_ response: String?, account: String? = nil) throws -> CodexUsageLimitsClient {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
        addTeardownBlock { try FileManager.default.removeItem(at: directory) }
        let script = directory.appendingPathComponent("codex")
        let output = response.map { "printf '%s\\n' '\($0)'" } ?? ":"
        let identity = account.map { "printf '%s\\n' '\($0)'" } ?? ":"
        let server = """
        #!/bin/sh
        [ "$#" = 1 ] && [ "$1" = app-server ] || exit 11
        IFS= read -r line || exit 12
        case "$line" in '{"id":1,"method":"initialize",'* ) ;; *) exit 13 ;; esac
        printf '%s\\n' '{"method":"account/rateLimits/updated","params":{}}'
        printf '%s\\n' '{"id":1,"result":{"userAgent":"fixture"}}'
        IFS= read -r line && [ "$line" = '{"method":"initialized","params":{}}' ] || exit 14
        IFS= read -r line && [ "$line" = '{"id":2,"method":"account/rateLimits/read"}' ] || exit 15
        printf '%s\\n' '{"id":9,"result":{"rateLimits":{}}}'
        \(output)
        if IFS= read -r line; then
            [ "$line" = '{"id":3,"method":"account/read","params":{"refreshToken":false}}' ] || exit 16
            \(identity)
        fi
        """
        try server.write(to: script, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: script.path)
        return CodexUsageLimitsClient(executable: script, environment: ["HOME": directory.path, "PATH": "/bin:/usr/bin"],
                                      timeout: 3)
    }
}

private actor RequestCount {
    private(set) var value = 0
    func next() -> Int {
        value += 1
        return value
    }
}
