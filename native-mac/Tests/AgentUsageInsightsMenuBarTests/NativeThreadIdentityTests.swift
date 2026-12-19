import CryptoKit
import Foundation
import XCTest
@testable import AgentUsageInsightsMenuBar

final class NativeThreadIdentityTests: XCTestCase {
    private let first = "11111111-2222-4333-8444-555555555551"
    private let second = "11111111-2222-4333-8444-555555555552"

    private func rowID(_ id: String) -> String {
        "hook:" + SHA256.hash(data: Data(id.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    private func withIndex(_ body: (URL) async throws -> Void) async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: directory) }
        try await body(directory.appendingPathComponent("session_index.jsonl"))
    }

    func testIdentitiesWithTheSameNameStayDistinctAndRenameKeepsIdentity() async throws {
        try await withIndex { index in
            let oversized = String(repeating: "x", count: 80_000)
            let initial = """
                {"id":"\(first)","thread_name":"Same display name"}
                \(oversized)
                {"id":"\(second)","thread_name":"Same display name"}

                """
            try Data(initial.utf8).write(to: index)
            let firstMatch = await NativeThreadIdentity.resolve(rowID(first), index: index)
            let secondMatch = await NativeThreadIdentity.resolve(rowID(second), index: index)
            XCTAssertEqual(firstMatch, first)
            XCTAssertEqual(secondMatch, second)
            try Data("{\"id\":\"\(first)\",\"thread_name\":\"Renamed\"}\n".utf8).write(to: index)
            let renamed = await NativeThreadIdentity.resolve(rowID(first), index: index)
            let absent = await NativeThreadIdentity.resolve(rowID(second), index: index)
            XCTAssertEqual(renamed, first)
            XCTAssertNil(absent)
        }
    }

    func testRejectsMissingPartialUnsafeSymlinkAndNonHookQueries() async throws {
        try await withIndex { index in
            let absent = await NativeThreadIdentity.resolve(rowID(first), index: index)
            XCTAssertNil(absent)
            let unsafe = "a/b"
            let input = "{\"id\":\"\(unsafe)\"}\n{\"id\":\"\(first)\"}"
            try Data(input.utf8).write(to: index)
            for row in [rowID(first), rowID(unsafe), "hook:" + String(rowID(first).dropFirst(5).prefix(12)), first] {
                let result = await NativeThreadIdentity.resolve(row, index: index)
                XCTAssertNil(result)
            }
            let target = index.deletingLastPathComponent().appendingPathComponent("target")
            try FileManager.default.moveItem(at: index, to: target)
            try Data("{\"id\":\"\(first)\"}\n".utf8).write(to: target)
            try FileManager.default.createSymbolicLink(at: index, withDestinationURL: target)
            let symlink = await NativeThreadIdentity.resolve(rowID(first), index: index)
            XCTAssertNil(symlink)
        }
    }

    func testCopyWritesExactIDAndKeepsTheExistingLinkForm() {
        var writes: [String] = []
        XCTAssertTrue(NativeThreadIdentity.copy(first) { writes.append($0); return true })
        XCTAssertFalse(NativeThreadIdentity.copy("unsafe/value") { writes.append($0); return true })
        XCTAssertFalse(NativeThreadIdentity.copy(nil) { writes.append($0); return true })
        XCTAssertEqual(writes, [first])
        XCTAssertEqual(safeThreadLink(first), "codex://threads/" + first)
    }
}
