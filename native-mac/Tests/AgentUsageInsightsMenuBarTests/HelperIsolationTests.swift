import Foundation
import XCTest
@testable import AgentUsageInsightsMenuBar

final class HelperIsolationTests: XCTestCase {
    private func helper(_ body: String) throws -> (SyntheticCompactHelper, URL) {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let bin = root.appendingPathComponent("python/bin")
        try FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
        let executable = bin.appendingPathComponent("python3.13")
        try ("#!/bin/sh\n" + body + "\n").write(to: executable, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: executable.path)
        return (SyntheticCompactHelper(root: root), root)
    }

    func testOversizedChildOutputIsRejected() async throws {
        let (value, root) = try helper("exec /usr/bin/head -c 17000 /dev/zero")
        defer { try? FileManager.default.removeItem(at: root) }
        do { _ = try await value.snapshot(.snapshot); XCTFail("accepted oversized output") }
        catch { XCTAssertEqual(error as? SyntheticCompactHelper.Failure, .oversizedOutput) }
    }

    func testOnlyOwnedBlockedChildIsKilledAtDeadline() async throws {
        let (value, root) = try helper("exec /bin/sleep 30")
        defer { try? FileManager.default.removeItem(at: root) }
        let started = Date()
        do { _ = try await value.snapshot(.snapshot); XCTFail("accepted blocked child") }
        catch { XCTAssertEqual(error as? SyntheticCompactHelper.Failure, .signal(9)) }
        XCTAssertGreaterThanOrEqual(Date().timeIntervalSince(started), 7)
        XCTAssertLessThan(Date().timeIntervalSince(started), 12)
    }

    func testLargePaletteUsesFixedStdinFlagAndClosesInputBeforeReply() async throws {
        let reply = #"{"snapshot_id":"synthetic","generated_at":"2026-01-01T00:00:00Z","source_status":"supported","currency":"USD","priced_coverage":0,"breakdown":[],"filter_options":{"projects":[],"models":[]},"stats":{"total_tokens":0,"estimated_cost":null,"incomplete_sessions":0},"comparison":{"profile_digest":"synthetic","profile_version":"v1","period":"3h","breakdown":"model","query_revision":1,"start":"2026-01-01T00:00:00Z","end":"2026-01-02T00:00:00Z"}}"#
        var (value, root) = try helper("[ \"$7\" = \"--palette-stdin\" ] || exit 5\n/bin/cat >/dev/null\n/usr/bin/printf '%s' '" + reply + "'")
        defer { try? FileManager.default.removeItem(at: root) }
        value.readOnly=true;value.config=root.appendingPathComponent("synthetic-config")
        var query=CompactHelperQuery(period:.h3,dimension:.model,revision:1)
        query.color_assignments=Dictionary(uniqueKeysWithValues:(0..<701).map { ("synthetic-"+String($0)+String(repeating:"x",count:100),$0%7) })
        let result=try await value.snapshot(.snapshot,query:query)
        XCTAssertEqual(result.snapshot_id,"synthetic")
    }

    func testLargePaletteEarlyChildExitJoinsWriterWithoutDeadlock() async throws {
        var (value, root) = try helper("exit 2")
        defer { try? FileManager.default.removeItem(at: root) }
        value.readOnly=true;value.config=root.appendingPathComponent("synthetic-config")
        var query=CompactHelperQuery(period:.h3,dimension:.model,revision:1)
        query.color_assignments=Dictionary(uniqueKeysWithValues:(0..<10000).map { ("synthetic-"+String($0)+String(repeating:"x",count:100),$0%7) })
        let start=Date()
        do { _ = try await value.snapshot(.snapshot,query:query);XCTFail("accepted early exit") }
        catch { XCTAssertEqual(error as? SyntheticCompactHelper.Failure,.exit(2)) }
        XCTAssertLessThan(Date().timeIntervalSince(start),3)
    }

    func testBlockedLargePaletteWriterIsReleasedByOwnedChildDeadline() async throws {
        var (value, root) = try helper("exec /bin/sleep 30")
        defer { try? FileManager.default.removeItem(at: root) }
        value.readOnly=true;value.config=root.appendingPathComponent("synthetic-config")
        var query=CompactHelperQuery(period:.h3,dimension:.model,revision:1)
        query.color_assignments=Dictionary(uniqueKeysWithValues:(0..<10000).map { ("synthetic-"+String($0)+String(repeating:"x",count:100),$0%7) })
        let start=Date()
        do { _ = try await value.snapshot(.snapshot,query:query);XCTFail("accepted blocked stdin") }
        catch { XCTAssertEqual(error as? SyntheticCompactHelper.Failure,.signal(9)) }
        XCTAssertGreaterThanOrEqual(Date().timeIntervalSince(start),7)
        XCTAssertLessThan(Date().timeIntervalSince(start),12)
    }

    func testMissingReadOnlyConfigFailsBeforeChildLaunch() async throws {
        let value = SyntheticCompactHelper(root: URL(fileURLWithPath: "/nonexistent"), readOnly: true)
        do { _ = try await value.snapshot(.snapshot); XCTFail("accepted missing config") }
        catch { XCTAssertEqual(error as? SyntheticCompactHelper.Failure, .missingConfig) }
    }
}
