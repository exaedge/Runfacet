import Foundation
import XCTest
@testable import AgentUsageInsightsMenuBar

final class CostPresentationTests: XCTestCase {
    private func snapshot(cost: Double?, statsCoverage: Double?, fallbackCoverage: Double, partial: Bool = false) -> UsageSnapshot {
        UsageSnapshot(
            snapshot_id: "synthetic-cost", generated_at: "2026-10-25T00:00:00Z",
            source_status: "synthetic", currency: "USD", priced_coverage: fallbackCoverage,
            breakdown: [], series_breakdown: nil, series_groups: nil,
            filter_options: UsageFilterOptions(projects: [], models: [], model_last_used_at: nil),
            stats: UsageStats(total_tokens: 1_000, estimated_cost: cost, pricing_coverage: statsCoverage,
                              cost_partial: partial, incomplete_sessions: 0)
        )
    }

    func testZeroStatsCoverageMakesAggregatedZeroUnavailableEvenWhenFallbackIsComplete() {
        let value = snapshot(cost: 0, statsCoverage: 0, fallbackCoverage: 1)
        XCTAssertEqual(costText(value), "Unavailable")
        XCTAssertEqual(costCoverage(value), "Cost unavailable · no priced tokens")
    }

    func testZeroFallbackCoverageMakesCostUnavailableWhenStatsCoverageIsMissing() {
        let value = snapshot(cost: 0, statsCoverage: nil, fallbackCoverage: 0)
        XCTAssertEqual(costText(value), "Unavailable")
        XCTAssertEqual(costCoverage(value), "Cost unavailable · no priced tokens")
    }

    func testZeroCoverageDoesNotExposeAnyCostAsPriced() {
        XCTAssertEqual(costText(snapshot(cost: 2, statsCoverage: 0, fallbackCoverage: 0)), "Unavailable")
    }

    func testNullCostRemainsUnavailableWithCompletePricing() {
        XCTAssertEqual(costText(snapshot(cost: nil, statsCoverage: 1, fallbackCoverage: 1)), "Unavailable")
    }

    func testPositiveStatsCoverageTakesPrecedenceOverZeroFallbackAndKeepsGenuineZero() {
        let value = snapshot(cost: 0, statsCoverage: 1, fallbackCoverage: 0)
        XCTAssertEqual(costText(value), 0.0.formatted(.currency(code: "USD")))
        XCTAssertEqual(costCoverage(value), "Complete pricing coverage")
    }

    func testCompleteFallbackCoverageKeepsGenuineZeroWhenStatsCoverageIsMissing() {
        let value = snapshot(cost: 0, statsCoverage: nil, fallbackCoverage: 1)
        XCTAssertEqual(costText(value), 0.0.formatted(.currency(code: "USD")))
        XCTAssertEqual(costCoverage(value), "Complete pricing coverage")
    }

    func testPartialPricingKeepsKnownCostAndPartialCaveat() {
        let value = snapshot(cost: 1.25, statsCoverage: 0.5, fallbackCoverage: 1, partial: true)
        XCTAssertEqual(costText(value), 1.25.formatted(.currency(code: "USD")))
        XCTAssertEqual(costCoverage(value), "Partial coverage · 50% priced")
    }

    func testPartialFallbackKeepsKnownCostAndPartialCaveat() {
        let value = snapshot(cost: 1.25, statsCoverage: nil, fallbackCoverage: 0.25)
        XCTAssertEqual(costText(value), 1.25.formatted(.currency(code: "USD")))
        XCTAssertEqual(costCoverage(value), "Partial coverage · 25% priced")
    }

    func testExplicitPartialFlagStillHasCaveatWithFullNumericCoverage() {
        let value = snapshot(cost: 1.25, statsCoverage: 1, fallbackCoverage: 1, partial: true)
        XCTAssertEqual(costText(value), 1.25.formatted(.currency(code: "USD")))
        XCTAssertEqual(costCoverage(value), "Partial coverage · 100% priced")
    }
}

final class CompactBarPresentationTests: XCTestCase {
    private func row(_ key: String, _ tokens: Double) -> UsageBreakdown {
        UsageBreakdown(key: key, label: key, tokens: tokens)
    }

    func testNameOrderedAPIWithLargestValueLaterUsesLargestBarAsOne() {
        let rows = [row("alpha", 10), row("zeta", 100)]
        XCTAssertEqual(compactBarFraction(100, rows: rows), 1)
        XCTAssertEqual(compactBarFraction(10, rows: rows), 0.1, accuracy: 0.000_001)
    }

    func testLargestValueFirstRetainsRelativeWidths() {
        let rows = [row("zeta", 100), row("alpha", 10)]
        XCTAssertEqual(compactBarFraction(100, rows: rows), 1)
        XCTAssertEqual(compactBarFraction(10, rows: rows), 0.1, accuracy: 0.000_001)
    }

    func testAllZeroRowsHaveFiniteZeroWidths() {
        let rows = [row("alpha", 0), row("zeta", 0)]
        let fraction = compactBarFraction(0, rows: rows)
        XCTAssertEqual(fraction, 0)
        XCTAssertTrue(fraction.isFinite)
    }

    func testEmptyRowsHaveFiniteZeroWidth() {
        let fraction = compactBarFraction(0, rows: [])
        XCTAssertEqual(fraction, 0)
        XCTAssertTrue(fraction.isFinite)
    }
}
