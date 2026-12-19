import Foundation
import XCTest
@testable import AgentUsageInsightsMenuBar

@MainActor private final class SyntheticSourcePicker: NativeSourcePicking {
    var next: [URL] = []
    var calls = 0
    func choose(_ kind: NativeSourceKind) -> [URL] { calls += 1; defer { next = [] }; return next }
}

@MainActor private final class SyntheticBookmarks: NativeSourceBookmarking {
    var stale = false
    var staleURLs: Set<URL> = []
    var denied: URL?
    var started: [URL] = []
    var ended: [URL] = []
    func create(_ url: URL) throws -> Data { Data(url.path.utf8) }
    func resolve(_ data: Data) throws -> URL {
        if stale { throw NativeCollectionFailure.expiredGrant }
        let url = URL(fileURLWithPath: String(decoding: data, as: UTF8.self))
        if staleURLs.contains(url) { throw NativeCollectionFailure.expiredGrant }
        return url
    }
    func begin(_ url: URL) -> Bool { if url == denied { return false }; started.append(url); return true }
    func end(_ url: URL) { ended.append(url) }
}

private final class SyntheticCollector: NativeCollectionRunning, @unchecked Sendable {
    private let lock = NSLock()
    private var requests: [URL] = []
    private var waiting: CheckedContinuation<Data, Error>?
    private var cancelled = false
    private var retainReplyOnCancel = false
    var requestCount: Int { lock.lock(); defer { lock.unlock() }; return requests.count }
    var configs: [URL] { lock.lock(); defer { lock.unlock() }; return requests }
    func delayCancellationReply() { lock.lock(); retainReplyOnCancel = true; lock.unlock() }
    func prepare() { lock.lock(); cancelled = false; lock.unlock() }
    func run(config: URL) async throws -> Data {
        let request = try JSONSerialization.jsonObject(with: Data(contentsOf: config)) as! [String: Any]
        let root = URL(fileURLWithPath: request["app_store_root"] as! String)
        if !FileManager.default.fileExists(atPath: root.path) {
            try FileManager.default.createDirectory(at: root, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        }
        return try await withCheckedThrowingContinuation { continuation in
            lock.lock()
            if cancelled { lock.unlock(); continuation.resume(throwing: CancellationError()); return }
            requests.append(config); waiting = continuation; lock.unlock()
        }
    }
    func finish(fail: Bool = false, outside: Bool = false) throws {
        lock.lock(); let continuation = waiting; waiting = nil; let config = requests.last; lock.unlock()
        guard let continuation, let config else { throw NativeCollectionFailure.unavailable }
        if fail { continuation.resume(throwing: NativeCollectionFailure.unavailable); return }
        let request = try JSONSerialization.jsonObject(with: Data(contentsOf: config)) as! [String: Any]
        let root = request["app_store_root"] as! String
        let data = try JSONSerialization.data(withJSONObject: ["status": "partial", "snapshot_id": String(repeating: "a", count: 32),
            "reason": "supplemental_metadata_not_granted", "retryable": false,
            "generated_at": "2026-11-09T00:00:00.000000Z", "scanned_files": 1, "changed_files": 1, "pricing_source": "bundled",
            "database": outside ? "/synthetic-original.sqlite3" : root + "/recent-72h.sqlite3", "pricing_profile": root + "/pricing-profile.json"])
        continuation.resume(returning: data)
    }
    func cancel() {
        lock.lock(); cancelled = true
        let continuation = retainReplyOnCancel ? nil : waiting
        if !retainReplyOnCancel { waiting = nil }
        lock.unlock()
        continuation?.resume(throwing: CancellationError())
    }
}

@MainActor final class NativeCollectionTests: XCTestCase {
    private func setup() throws -> (NativeCollectionOwner, NativeCollectionStorage, SyntheticSourcePicker, SyntheticBookmarks, SyntheticCollector, URL) {
        let root = FileManager.default.temporaryDirectory.resolvingSymlinksInPath().appendingPathComponent("aui-collection-" + UUID().uuidString)
        let storage = try NativeCollectionStorage(root: root)
        let picker = SyntheticSourcePicker(), bookmarks = SyntheticBookmarks(), runner = SyntheticCollector()
        let owner = try NativeCollectionOwner(provider: ReadOnlyHelperProvider(), runner: runner, storage: storage, picker: picker, bookmarks: bookmarks)
        return (owner, storage, picker, bookmarks, runner, root)
    }
    private func until(_ predicate: () -> Bool) async throws {
        for _ in 0..<200 {
            if predicate() { return }
            try await Task.sleep(nanoseconds: 5_000_000)
        }
        XCTFail("synthetic condition timed out")
    }
    private func choose(_ owner: NativeCollectionOwner, _ picker: SyntheticSourcePicker) {
        picker.next = [URL(fileURLWithPath: "/synthetic-explicit/sessions")]
        owner.chooseSessions()
    }
    func testGrantLifecycleAndPrivatePublication() async throws {
        let (owner, storage, picker, bookmarks, runner, root) = try setup()
        defer { try? FileManager.default.removeItem(at: root) }
        choose(owner, picker)
        picker.next = [URL(fileURLWithPath: "/synthetic-explicit/metadata.json")]; owner.addMetadata()
        picker.next = [URL(fileURLWithPath: "/synthetic-explicit/pricing.json")]; owner.importPricing()
        XCTAssertTrue(bookmarks.started.isEmpty)
        owner.startCollection()
        try await until { runner.requestCount == 1 }
        XCTAssertEqual(bookmarks.started.count, 3)
        XCTAssertTrue(bookmarks.ended.isEmpty)
        try runner.finish()
        try await until { !owner.isCollecting }
        XCTAssertEqual(bookmarks.ended, bookmarks.started.reversed())
        XCTAssertNotNil(owner.projectionConfig)
        XCTAssertTrue(owner.status.contains("Partial"))
        XCTAssertEqual(try storage.lastProjection(), owner.projectionConfig)
        let attrs = try FileManager.default.attributesOfItem(atPath: root.appendingPathComponent("selection.json").path)
        XCTAssertEqual((attrs[.posixPermissions] as? NSNumber)?.intValue, 0o600)
        let selectionData = try Data(contentsOf: root.appendingPathComponent("selection.json"))
        XCTAssertFalse(String(decoding: selectionData, as: UTF8.self).contains("/synthetic-explicit"))
    }
    func testLatestIntentCoalescesAndFailureRetainsPublishedConfig() async throws {
        let (owner, _, picker, bookmarks, runner, root) = try setup()
        defer { try? FileManager.default.removeItem(at: root) }
        choose(owner, picker); owner.startCollection()
        try await until { runner.requestCount == 1 }
        owner.startCollection(); owner.startCollection(); owner.startCollection()
        try runner.finish()
        try await until { runner.requestCount == 2 }
        let published = owner.projectionConfig
        XCTAssertNotNil(published)
        try runner.finish(fail: true)
        try await until { !owner.isCollecting }
        XCTAssertEqual(runner.requestCount, 2)
        XCTAssertEqual(owner.projectionConfig, published)
        XCTAssertEqual(bookmarks.started.count, bookmarks.ended.count)
    }
    func testExpiredAndPartiallyDeniedGrantsNeverLaunchCollector() async throws {
        let (owner, _, picker, bookmarks, runner, root) = try setup()
        defer { try? FileManager.default.removeItem(at: root) }
        choose(owner, picker); bookmarks.stale = true; owner.startCollection()
        try await until { !owner.isCollecting }
        XCTAssertEqual(runner.requestCount, 0); XCTAssertTrue(bookmarks.started.isEmpty)
        bookmarks.stale = false
        let metadata = URL(fileURLWithPath: "/synthetic-explicit/metadata.json")
        picker.next = [metadata]; owner.addMetadata(); bookmarks.denied = metadata
        owner.startCollection(); try await until { !owner.isCollecting }
        XCTAssertEqual(runner.requestCount, 0)
        XCTAssertEqual(bookmarks.started, bookmarks.ended)
    }
    func testReaddingMetadataRetainsExpiredGrantUntilExplicitRemoval() async throws {
        let (owner, _, picker, bookmarks, runner, root) = try setup()
        defer { try? FileManager.default.removeItem(at: root) }
        choose(owner, picker)
        let old = URL(fileURLWithPath: "/synthetic-explicit/expired.json")
        picker.next = [old]; owner.addMetadata(); bookmarks.staleURLs.insert(old)
        owner.startCollection(); try await until { !owner.isCollecting }
        XCTAssertEqual(runner.requestCount, 0)
        picker.next = [URL(fileURLWithPath: "/synthetic-explicit/replacement.json")]; owner.addMetadata()
        XCTAssertEqual(owner.selection.metadata.count, 2)
        owner.startCollection(); try await until { !owner.isCollecting }
        XCTAssertEqual(runner.requestCount, 0)
        XCTAssertTrue(owner.status.contains("unavailable"))
        XCTAssertEqual(bookmarks.started, bookmarks.ended)
    }
    func testConfirmedMetadataRemovalAllowsReselectionAfterExpiry() async throws {
        let (owner, storage, picker, bookmarks, runner, root) = try setup()
        defer { try? FileManager.default.removeItem(at: root) }
        choose(owner, picker)
        let old = URL(fileURLWithPath: "/synthetic-explicit/expired.json")
        let replacement = URL(fileURLWithPath: "/synthetic-explicit/replacement.json")
        picker.next = [old]; owner.addMetadata(); bookmarks.staleURLs.insert(old)
        picker.next = [replacement]; owner.addMetadata()
        owner.startCollection(); try await until { !owner.isCollecting }
        XCTAssertEqual(runner.requestCount, 0)
        let request = try XCTUnwrap(owner.removalRequest(.metadata))
        XCTAssertEqual(request.count, 2)
        XCTAssertTrue(request.title.contains("2")); XCTAssertTrue(request.message.contains("2 metadata JSON files"))
        XCTAssertTrue(owner.confirmRemoval(request))
        XCTAssertTrue(owner.selection.metadata.isEmpty)
        picker.next = [replacement]; owner.addMetadata()
        XCTAssertEqual(owner.selection.metadata.count, 1)
        owner.startCollection(); try await until { runner.requestCount == 1 }
        try runner.finish(); try await until { !owner.isCollecting }
        XCTAssertNotNil(owner.projectionConfig)
        XCTAssertEqual(bookmarks.started.count, bookmarks.ended.count)
        let restarted = try NativeCollectionOwner(provider: ReadOnlyHelperProvider(), runner: SyntheticCollector(),
            storage: storage, picker: picker, bookmarks: bookmarks)
        XCTAssertEqual(restarted.selection, owner.selection)
    }
    func testRemovalRequiresCurrentConfirmationAndPreservesDataAndRestartSelection() async throws {
        let (owner, storage, picker, bookmarks, runner, root) = try setup()
        defer { try? FileManager.default.removeItem(at: root) }
        choose(owner, picker)
        picker.next = [URL(fileURLWithPath: "/synthetic-explicit/a.json"), URL(fileURLWithPath: "/synthetic-explicit/b.json")]; owner.addMetadata()
        let unchanged = owner.selection
        let stale = try XCTUnwrap(owner.removalRequest(.metadata))
        XCTAssertEqual(owner.selection, unchanged)
        XCTAssertEqual(try storage.loadSelection(), unchanged)  // Opening/cancelling a dialog has no mutation.
        picker.next = [URL(fileURLWithPath: "/synthetic-explicit/pricing.json")]; owner.importPricing()
        let beforeStaleConfirmation = owner.selection
        XCTAssertFalse(owner.confirmRemoval(stale))
        XCTAssertEqual(owner.selection, beforeStaleConfirmation)
        owner.startCollection(); try await until { runner.requestCount == 1 }
        try runner.finish(); try await until { !owner.isCollecting }
        let published = try XCTUnwrap(owner.projectionConfig)
        let publishedBytes = try Data(contentsOf: published)
        let oldRoot = try storage.storeRoot(owner.selection)
        let database = oldRoot.appendingPathComponent("recent-72h.sqlite3"), profile = oldRoot.appendingPathComponent("pricing-profile.json")
        let source = root.appendingPathComponent("synthetic-original-source.json")
        try Data("synthetic saved database".utf8).write(to: database)
        try Data("synthetic saved pricing".utf8).write(to: profile)
        try Data("synthetic source stays read-only".utf8).write(to: source)
        let retained = try [database, profile, source].map { ($0, try Data(contentsOf: $0)) }
        let pickerCalls = picker.calls, starts = bookmarks.started, ends = bookmarks.ended
        let oldSelection = owner.selection
        XCTAssertTrue(owner.confirmRemoval(try XCTUnwrap(owner.removalRequest(.metadata))))
        XCTAssertNotEqual(owner.selection.storeName, oldSelection.storeName)
        XCTAssertTrue(owner.selection.metadata.isEmpty)
        XCTAssertEqual(owner.selection.sessions, oldSelection.sessions); XCTAssertEqual(owner.selection.pricing, oldSelection.pricing)
        let restarted = try NativeCollectionOwner(provider: ReadOnlyHelperProvider(), runner: SyntheticCollector(),
            storage: storage, picker: picker, bookmarks: bookmarks)
        XCTAssertEqual(restarted.selection, owner.selection)
        XCTAssertTrue(restarted.confirmRemoval(try XCTUnwrap(restarted.removalRequest(.pricing))))
        XCTAssertNil(restarted.selection.pricing)
        XCTAssertTrue(restarted.confirmRemoval(try XCTUnwrap(restarted.removalRequest(.sessions))))
        XCTAssertFalse(restarted.canCollect)
        XCTAssertNil(restarted.selection.sessions)
        XCTAssertEqual(try storage.loadSelection(), restarted.selection)
        XCTAssertEqual(restarted.projectionConfig, published)
        XCTAssertEqual(try Data(contentsOf: published), publishedBytes)
        for (file, bytes) in retained { XCTAssertEqual(try Data(contentsOf: file), bytes) }
        XCTAssertEqual(picker.calls, pickerCalls)
        XCTAssertEqual(bookmarks.started, starts); XCTAssertEqual(bookmarks.ended, ends)
    }
    func testSessionsRemovalCancelsActiveScopesRejectsLatePublicationAndStopsPendingRefresh() async throws {
        let (owner, _, picker, bookmarks, runner, root) = try setup()
        defer { try? FileManager.default.removeItem(at: root) }
        choose(owner, picker); owner.startCollection(); try await until { runner.requestCount == 1 }
        try runner.finish(); try await until { !owner.isCollecting }
        let published = owner.projectionConfig
        runner.delayCancellationReply()
        owner.startCollection(); try await until { runner.requestCount == 2 }
        owner.startCollection()
        XCTAssertTrue(owner.confirmRemoval(try XCTUnwrap(owner.removalRequest(.sessions))))
        XCTAssertFalse(owner.canCollect)
        try runner.finish()  // A completion already in flight must not publish after removal.
        try await until { !owner.isCollecting }
        XCTAssertEqual(owner.projectionConfig, published)
        XCTAssertEqual(runner.requestCount, 2)
        XCTAssertEqual(bookmarks.started.count, bookmarks.ended.count)
        owner.startCollection(); XCTAssertFalse(owner.isCollecting)
    }
    func testMetadataAndPricingRemovalCancelThenCoalesceUsingRemainingGrants() async throws {
        for kind in [NativeSourceKind.metadata, .pricing] {
            let (owner, _, picker, bookmarks, runner, root) = try setup()
            defer { try? FileManager.default.removeItem(at: root) }
            choose(owner, picker)
            picker.next = [URL(fileURLWithPath: "/synthetic-explicit/a.json")]; owner.addMetadata()
            picker.next = [URL(fileURLWithPath: "/synthetic-explicit/pricing.json")]; owner.importPricing()
            owner.startCollection(); try await until { runner.requestCount == 1 }
            try runner.finish(); try await until { !owner.isCollecting }
            let published = owner.projectionConfig
            runner.delayCancellationReply()
            owner.startCollection(); try await until { runner.requestCount == 2 }
            owner.startCollection(); owner.startCollection()
            XCTAssertTrue(owner.confirmRemoval(try XCTUnwrap(owner.removalRequest(kind))))
            try runner.finish()
            try await until { runner.requestCount == 3 }
            XCTAssertEqual(owner.projectionConfig, published)
            let latest = try JSONSerialization.jsonObject(with: Data(contentsOf: runner.configs.last!)) as! [String: Any]
            switch kind {
            case .metadata: XCTAssertEqual((latest["metadata_json_sources"] as? [String])?.count, 0)
            case .pricing: XCTAssertTrue(latest["pricing_import"] is NSNull)
            case .sessions: XCTFail("unexpected kind")
            }
            try runner.finish(); try await until { !owner.isCollecting }
            XCTAssertNotEqual(owner.projectionConfig, published)
            XCTAssertEqual(runner.requestCount, 3)
            XCTAssertEqual(bookmarks.started.count, bookmarks.ended.count)
        }
    }
    func testSourceChangeUsesNewStoreAndRetainsOldConfigUntilPublication() async throws {
        let (owner, _, picker, _, runner, root) = try setup()
        defer { try? FileManager.default.removeItem(at: root) }
        choose(owner, picker); owner.startCollection(); try await until { runner.requestCount == 1 }
        try runner.finish(); try await until { !owner.isCollecting }
        let prior = owner.projectionConfig
        let oldStore = owner.selection.storeName
        picker.next = [URL(fileURLWithPath: "/synthetic-other/sessions")]; owner.chooseSessions()
        XCTAssertNotEqual(owner.selection.storeName, oldStore)
        XCTAssertEqual(owner.projectionConfig, prior)
        owner.startCollection(); try await until { runner.requestCount == 2 }
        XCTAssertEqual(owner.projectionConfig, prior)
        try runner.finish(outside: true); try await until { !owner.isCollecting }
        XCTAssertEqual(owner.projectionConfig, prior)
        owner.startCollection(); try await until { runner.requestCount == 3 }
        try runner.finish(); try await until { !owner.isCollecting }
        XCTAssertNotEqual(owner.projectionConfig, prior)
    }
    func testRestartRetryRetainsFailedUnmarkedRootAndChangesOnlyStoreName() async throws {
        let (owner, storage, picker, bookmarks, runner, root) = try setup()
        defer { try? FileManager.default.removeItem(at: root) }
        choose(owner, picker); owner.startCollection(); try await until { runner.requestCount == 1 }
        try runner.finish(); try await until { !owner.isCollecting }
        let published = owner.projectionConfig
        picker.next = [URL(fileURLWithPath: "/synthetic-explicit/metadata.json")]; owner.addMetadata()
        let selected = owner.selection
        owner.startCollection(); try await until { runner.requestCount == 2 }
        let failedRoot = try storage.storeRoot(selected)
        let fragment = failedRoot.appendingPathComponent("interrupted-initialization")
        try Data("{".utf8).write(to: fragment)
        try runner.finish(fail: true); try await until { !owner.isCollecting }
        let restartedRunner = SyntheticCollector()
        let restarted = try NativeCollectionOwner(provider: ReadOnlyHelperProvider(), runner: restartedRunner,
            storage: storage, picker: picker, bookmarks: bookmarks)
        XCTAssertEqual(restarted.projectionConfig, published)
        restarted.startCollection(); try await until { restartedRunner.requestCount == 1 }
        XCTAssertNotEqual(restarted.selection.storeName, selected.storeName)
        XCTAssertEqual(restarted.selection.sessions, selected.sessions)
        XCTAssertEqual(restarted.selection.metadata, selected.metadata)
        XCTAssertEqual(restarted.selection.pricing, selected.pricing)
        XCTAssertEqual(try Data(contentsOf: fragment), Data("{".utf8))
        XCTAssertFalse(FileManager.default.fileExists(atPath: failedRoot.appendingPathComponent("owner.json").path))
        XCTAssertEqual(restarted.projectionConfig, published)
        try restartedRunner.finish(); try await until { !restarted.isCollecting }
        XCTAssertNotEqual(restarted.projectionConfig, published)
        XCTAssertEqual(try storage.loadSelection(), restarted.selection)
    }
    func testPublishedRootIsNotRotatedAfterFailureOrRestart() async throws {
        let (owner, storage, picker, bookmarks, runner, root) = try setup()
        defer { try? FileManager.default.removeItem(at: root) }
        choose(owner, picker); owner.startCollection(); try await until { runner.requestCount == 1 }
        try runner.finish(); try await until { !owner.isCollecting }
        let selected = owner.selection
        owner.startCollection(); try await until { runner.requestCount == 2 }
        XCTAssertEqual(owner.selection, selected)
        try runner.finish(fail: true); try await until { !owner.isCollecting }
        let restartedRunner = SyntheticCollector()
        let restarted = try NativeCollectionOwner(provider: ReadOnlyHelperProvider(), runner: restartedRunner,
            storage: storage, picker: picker, bookmarks: bookmarks)
        restarted.startCollection(); try await until { restartedRunner.requestCount == 1 }
        XCTAssertEqual(restarted.selection, selected)
        XCTAssertEqual(try storage.loadSelection(), selected)
        try restartedRunner.finish(); try await until { !restarted.isCollecting }
    }
    func testCancelAndTerminateReapRunnerAndReleaseScopes() async throws {
        let (owner, _, picker, bookmarks, runner, root) = try setup()
        defer { try? FileManager.default.removeItem(at: root) }
        choose(owner, picker); owner.startCollection(); try await until { runner.requestCount == 1 }
        owner.startCollection()
        await owner.terminate()
        XCTAssertFalse(owner.isCollecting)
        XCTAssertEqual(bookmarks.started, bookmarks.ended)
        XCTAssertEqual(runner.requestCount, 1)
        owner.startCollection()
        XCTAssertFalse(owner.isCollecting)
    }
    func testCollectionWaitsOnSharedReadOnlyLane() async throws {
        let (_, storage, picker, bookmarks, runner, root) = try setup()
        defer { try? FileManager.default.removeItem(at: root) }
        let provider = ReadOnlyHelperProvider()
        let started = expectation(description: "readonly operation started")
        var release: CheckedContinuation<Data, Error>?
        let query = Task { try await provider.execute(surface: .full) {
            try await withCheckedThrowingContinuation { continuation in
                Task { @MainActor in release = continuation; started.fulfill() }
            }
        } }
        await fulfillment(of: [started], timeout: 2)
        let owner = try NativeCollectionOwner(provider: provider, runner: runner, storage: storage, picker: picker, bookmarks: bookmarks)
        choose(owner, picker); owner.startCollection()
        try await Task.sleep(nanoseconds: 20_000_000)
        XCTAssertEqual(runner.requestCount, 0); XCTAssertTrue(bookmarks.started.isEmpty)
        owner.cancel(); release?.resume(returning: Data())
        _ = try await query.value
        try await until { !owner.isCollecting }
        XCTAssertEqual(runner.requestCount, 0); XCTAssertTrue(bookmarks.started.isEmpty)
    }

    private func runner(_ body: String, timeout: TimeInterval) throws -> (NativeCollectionRunner, URL) {
        let root = FileManager.default.temporaryDirectory.resolvingSymlinksInPath().appendingPathComponent("aui-runner-" + UUID().uuidString)
        let bin = root.appendingPathComponent("python/bin")
        try FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
        let executable = bin.appendingPathComponent("python3.13")
        try ("#!/bin/sh\n" + body + "\n").write(to: executable, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: executable.path)
        return (NativeCollectionRunner(bundleRoot: root, timeout: timeout), root)
    }
    func testRunnerRejectsOversizedOutputAndReapsOwnedChildAtDeadline() async throws {
        let (large, largeRoot) = try runner("exec /usr/bin/head -c 17000 /dev/zero", timeout: 2)
        defer { try? FileManager.default.removeItem(at: largeRoot) }
        large.prepare()
        do { _ = try await large.run(config: largeRoot.appendingPathComponent("synthetic-config")); XCTFail("oversized reply accepted") }
        catch { XCTAssertEqual(error as? NativeCollectionFailure, .oversizedOutput) }
        let (blocked, blockedRoot) = try runner("exec /bin/sleep 30", timeout: 0.15)
        defer { try? FileManager.default.removeItem(at: blockedRoot) }
        blocked.prepare()
        let start = Date()
        do { _ = try await blocked.run(config: blockedRoot.appendingPathComponent("synthetic-config")); XCTFail("blocked child accepted") }
        catch { XCTAssertEqual(error as? NativeCollectionFailure, .deadline) }
        XCTAssertLessThan(Date().timeIntervalSince(start), 2)
    }
    func testRunnerCancellationBeforeLaunchAndRetry() async throws {
        let (value, root) = try runner("printf '%s' '{}'", timeout: 2)
        defer { try? FileManager.default.removeItem(at: root) }
        value.prepare(); value.cancel()
        do { _ = try await value.run(config: root.appendingPathComponent("synthetic-config")); XCTFail("cancelled job launched") }
        catch { XCTAssertTrue(error is CancellationError) }
        value.prepare()
        let data = try await value.run(config: root.appendingPathComponent("synthetic-config"))
        XCTAssertEqual(data, Data("{}".utf8))
    }
}
