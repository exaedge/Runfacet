import Foundation

enum CompactPeriod: String, Codable, CaseIterable, Sendable {
    static var supportedCases: [Self] { [.h3, .h12, .h24, .d3] }
    static var overviewCases: [Self] { [.m30, .h1] + supportedCases }
    case m30 = "30m", h1 = "1h"
    case h3 = "3h", h12 = "12h", h24 = "24h", d3 = "3d", d7 = "7d", d30 = "30d", d90 = "90d"

    var minutes: Int {
        let duration = Int(rawValue.dropLast()) ?? 0
        switch rawValue.last {
        case "d": return duration * 1440
        case "h": return duration * 60
        default: return duration
        }
    }

    func acceptsOverviewInterval(_ minutes: Int) -> Bool {
        NativeCustomPeriod.intervals.contains(minutes) && self.minutes <= minutes * NativeCustomPeriod.bucketLimit
    }
}
enum CompactDimension: String, Codable, CaseIterable, Sendable {
    case project, model, model_reasoning
}
struct CompactHelperQuery: Codable, Equatable, Sendable {
    let period: CompactPeriod
    let dimension: CompactDimension
    let revision: Int
    var color_assignments: [String: Int]? = nil
}

extension CompactHelperQuery {
    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        period = try values.decode(CompactPeriod.self, forKey: .period)
        guard CompactPeriod.supportedCases.contains(period) else {
            throw DecodingError.dataCorruptedError(forKey: .period, in: values,
                                                   debugDescription: "Unsupported Compact period")
        }
        dimension = try values.decode(CompactDimension.self, forKey: .dimension)
        revision = try values.decode(Int.self, forKey: .revision)
        color_assignments = try values.decodeIfPresent([String: Int].self, forKey: .color_assignments)
    }
}

struct HelperComparison: Decodable, Sendable {
    let profile_digest: String
    let profile_version: String
    let period: CompactPeriod
    let breakdown: CompactDimension
    let query_revision: Int
    let start: String
    let end: String

    func matches(_ query: CompactHelperQuery) -> Bool {
        period == query.period && breakdown == query.dimension && query_revision == query.revision
    }
}
struct CompactHelperRequest: Equatable {
    let query: CompactHelperQuery
    let manual: Bool
    let crash: Bool
}

/// One owned child at a time; latest explicit intent replaces obsolete waiting work.
struct CompactHelperQueryQueue {
    private(set) var revision = 0
    private(set) var running: CompactHelperRequest?
    private var waiting: CompactHelperRequest?
    var manualPending: Bool { running?.manual == true || waiting?.manual == true }

    mutating func submit(period: CompactPeriod, dimension: CompactDimension,
                         manual: Bool, background: Bool = false, crash: Bool = false) -> CompactHelperRequest? {
        if running != nil && background { return nil }
        revision += 1
        let request = CompactHelperRequest(query: .init(period: period, dimension: dimension, revision: revision),
                                           manual: manual || waiting?.manual == true, crash: crash)
        if running != nil { waiting = request; return nil }
        running = request
        return request
    }
    func accepts(_ request: CompactHelperRequest) -> Bool { request.query.revision == revision }
    mutating func finish() -> CompactHelperRequest? {
        running = waiting
        waiting = nil
        return running
    }
}
