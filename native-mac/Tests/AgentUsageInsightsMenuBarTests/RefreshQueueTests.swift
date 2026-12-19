import XCTest
@testable import AgentUsageInsightsMenuBar

final class RefreshQueueTests: XCTestCase {
    private let live = RefreshRequest(mode: "active", source: .background)
    private let compact = RefreshRequest(mode: "full", source: .compact)
    private let full = RefreshRequest(mode: "full", source: .full)

    func testBackgroundTickDoesNotSetManualPending() {
        var queue = RefreshQueue()
        XCTAssertEqual(queue.submit(live), live)
        XCTAssertFalse(queue.manualPending)
        XCTAssertNil(queue.submit(live))
        XCTAssertNil(queue.finish())
        XCTAssertFalse(queue.manualPending)
    }

    func testExplicitRequestsArrivingDuringLiveRunInOrder() {
        var queue = RefreshQueue()
        XCTAssertEqual(queue.submit(live), live)
        XCTAssertNil(queue.submit(compact))
        XCTAssertTrue(queue.manualPending)
        XCTAssertNil(queue.submit(full))
        XCTAssertNil(queue.submit(live))
        XCTAssertEqual(queue.finish(), compact)
        XCTAssertTrue(queue.manualPending)
        XCTAssertEqual(queue.finish(), full)
        XCTAssertTrue(queue.manualPending)
        XCTAssertNil(queue.finish())
        XCTAssertFalse(queue.manualPending)
        XCTAssertEqual(queue.submit(live), live)
        XCTAssertFalse(queue.manualPending)
    }
}
