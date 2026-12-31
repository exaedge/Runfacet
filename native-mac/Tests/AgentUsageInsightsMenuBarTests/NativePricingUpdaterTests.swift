import CryptoKit
import XCTest
@testable import AgentUsageInsightsMenuBar

final class NativePricingUpdaterTests: XCTestCase {
    private func signed(_ payload: Data, key: Curve25519.Signing.PrivateKey) throws -> Data {
        try JSONSerialization.data(withJSONObject: [
            "payload": payload.base64EncodedString(),
            "signature": key.signature(for: payload).base64EncodedString()
        ])
    }

    func testSignedEnvelopeBindsPayloadAndMigrationDestination() throws {
        let key = Curve25519.Signing.PrivateKey()
        let payload = Data(#"{"sequence":3,"next_url":"https://catalog.example.org/catalog.json"}"#.utf8)
        let data = try signed(payload, key: key)
        let valid = try PricingCatalogEnvelope(data: data, key: key.publicKey.rawRepresentation)
        XCTAssertEqual(valid.sequence, 3)
        XCTAssertEqual(valid.nextURL?.host, "catalog.example.org")
        XCTAssertThrowsError(try PricingCatalogEnvelope(data: data, key: Curve25519.Signing.PrivateKey().publicKey.rawRepresentation))
        var changed = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: String])
        changed["payload"] = Data(#"{"sequence":4}"#.utf8).base64EncodedString()
        XCTAssertThrowsError(try PricingCatalogEnvelope(data: JSONSerialization.data(withJSONObject: changed), key: key.publicKey.rawRepresentation))
    }

    func testRejectsInsecureMigrationAndInvalidSequence() throws {
        let key = Curve25519.Signing.PrivateKey()
        for invalid in [#"{"sequence":0}"#, #"{"sequence":1,"next_url":"http://example.org/catalog.json"}"#,
                        #"{"sequence":1,"next_url":"https://user@example.org/catalog.json"}"#,
                        #"{"sequence":1,"next_url":"https://example.org:123/catalog.json"}"#,
                        #"{"sequence":1,"next_url":"https://example.org/catalog.json?key=1"}"#] {
            let data = try signed(Data(invalid.utf8), key: key)
            XCTAssertThrowsError(try PricingCatalogEnvelope(data: data, key: key.publicKey.rawRepresentation))
        }
    }

    @MainActor
    func testAutomaticSchedulingUses24HoursAndStaggerAfterWake() {
        let now = Date(timeIntervalSince1970: 100_000)
        XCTAssertEqual(NativePricingUpdater.nextCheck(lastAttempt: now, now: now, stagger: 90),
                       now.addingTimeInterval(86400))
        XCTAssertEqual(NativePricingUpdater.nextCheck(lastAttempt: now.addingTimeInterval(-86401), now: now, stagger: 90),
                       now.addingTimeInterval(90))
        XCTAssertEqual(NativePricingUpdater.nextCheck(lastAttempt: nil, now: now, stagger: 120),
                       now.addingTimeInterval(120))
    }
    @MainActor
    func testOptInAndSignedMigrationReachTheSharedUpdater() async throws {
        let suite = "runfacet-pricing-fixture-" + UUID().uuidString
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let bin = root.appendingPathComponent("python/bin")
        try FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
        let program = bin.appendingPathComponent("python3.13")
        try """
        #!/bin/sh
        /bin/cat >/dev/null
        /usr/bin/printf '%s' '{"profile_version":"fixture","available":false}'
        """.write(to: program, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: program.path)
        defer {
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: root)
        }
        let key = Curve25519.Signing.PrivateKey()
        let first = URL(string: "https://example.org/catalog.json")!
        let next = URL(string: "https://next.example.org/catalog.json")!
        let envelope = try signed(Data(#"{"sequence":1,"next_url":"https://next.example.org/catalog.json"}"#.utf8), key: key)
        var requests: [URL] = []
        let transport = PricingCatalogTransport(key: key.publicKey.rawRepresentation, endpoint: first) { url in
            requests.append(url)
            return envelope
        }
        let updater = NativePricingUpdater(helper: SyntheticCompactHelper(root: root),
            location: ManagedHookLocation(root: root, codexHome: root, telemetryLog: nil),
            preferences: defaults, transport: transport, onChanged: {})
        defer { updater.stop() }
        XCTAssertFalse(updater.automaticEnabled)
        updater.check(automatic: true)
        XCTAssertFalse(updater.busy)
        XCTAssertTrue(requests.isEmpty)
        updater.check()
        for _ in 0..<100 where updater.busy { try await Task.sleep(nanoseconds: 20_000_000) }
        XCTAssertFalse(updater.busy)
        XCTAssertEqual(requests, [first])
        XCTAssertNotNil(updater.lastChecked)
        updater.setAutomatic(true)
        updater.check(automatic: true)
        for _ in 0..<100 where updater.busy { try await Task.sleep(nanoseconds: 20_000_000) }
        XCTAssertFalse(updater.busy)
        XCTAssertEqual(requests, [first, next])
        updater.setAutomatic(false)
        updater.check(automatic: true)
        XCTAssertFalse(updater.busy)
        XCTAssertEqual(requests, [first, next])
    }

}
