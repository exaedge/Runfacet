import Foundation

enum FullTaskQuality: String, Codable { case all, partial }

enum FullRowsMode: String, Codable { case paged, all }

enum FullMetric: String, Codable, CaseIterable { case tokens, cost }
enum FullSeries: String, Codable, CaseIterable { case total, project, model, model_reasoning }
enum FullSort: String, Codable, CaseIterable {
    case id, thread_id, title, project, model, reasoning, updated_at, input_tokens, cached_input_tokens, cache_write_tokens, output_tokens, reasoning_tokens, total_tokens, estimated_cost, quality
}
struct FullQuery: Codable, Equatable {
    var period: CompactPeriod = .h3
    var start: String? = nil
    var end: String? = nil
    var interval_minutes: Int? = nil
    var metric: FullMetric = .tokens
    var breakdown: CompactDimension = .project
    var series_breakdown: FullSeries = .project
    var project: [String] = []
    var model: [String] = []
    var reasoning: [String] = []
    var search = ""
    var sort: FullSort = .total_tokens
    var direction = "desc"
    var page = 0
    var page_size = 25
    var selected_id: String? = nil
    var expanded_ids: [String] = []
    var include_subtasks: Bool? = true
    var revision = 0
    var rows_mode: FullRowsMode = .paged
    var task_quality: FullTaskQuality = .all
    enum CodingKeys: String, CodingKey {
        case period,start,end,interval_minutes,metric,breakdown,series_breakdown,project,model,reasoning,search,sort,direction,page,page_size,selected_id,expanded_ids,include_subtasks,revision,rows_mode,task_quality
    }
    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(period, forKey: .period); try c.encode(start, forKey: .start); try c.encode(end, forKey: .end)
        try c.encode(interval_minutes, forKey: .interval_minutes); try c.encode(metric, forKey: .metric)
        try c.encode(breakdown, forKey: .breakdown); try c.encode(series_breakdown, forKey: .series_breakdown)
        try c.encode(project, forKey: .project); try c.encode(model, forKey: .model); try c.encode(reasoning, forKey: .reasoning)
        try c.encode(search, forKey: .search); try c.encode(sort, forKey: .sort); try c.encode(direction, forKey: .direction)
        try c.encode(page, forKey: .page); try c.encode(page_size, forKey: .page_size)
        try c.encodeIfPresent(include_subtasks, forKey: .include_subtasks)
        try c.encode(selected_id, forKey: .selected_id); try c.encode(expanded_ids, forKey: .expanded_ids); try c.encode(revision, forKey: .revision); try c.encode(rows_mode, forKey: .rows_mode); try c.encode(task_quality, forKey: .task_quality)
    }
}

struct FullStartupView: Codable {
    enum Destination: String, Codable { case overview = "Overview", activity = "Activity" }

    static let preferenceKey = "runfacet.full.startup-view.v1"

    let destination: Destination
    // Keep the previous field so older builds can still read startup views.
    private let activityPeriod: CompactPeriod
    private let savedActivityResolution: FullActivityResolution?
    var activityResolution: FullActivityResolution { savedActivityResolution ?? .hour }
    private let savedActivityMetric: FullActivityMetric?
    var activityMetric: FullActivityMetric { savedActivityMetric ?? .tokens }
    let period: CompactPeriod
    private let intervalMinutes: Int?
    let metric: FullMetric
    let breakdown: CompactDimension
    let seriesBreakdown: FullSeries
    let project: [String]
    let model: [String]
    let reasoning: [String]

    init(destination: Destination, query: FullQuery, activityResolution: FullActivityResolution,
         activityMetric: FullActivityMetric) {
        self.destination = destination
        activityPeriod = .d3
        savedActivityResolution = activityResolution
        savedActivityMetric = activityMetric
        period = query.period
        intervalMinutes = query.interval_minutes
        metric = query.metric
        breakdown = query.breakdown
        seriesBreakdown = query.series_breakdown
        project = query.project
        model = query.model
        reasoning = query.reasoning
    }

    static func read(from preferences: UserDefaults?) -> Self? {
        guard let data = preferences?.data(forKey: preferenceKey),
              let view = try? JSONDecoder().decode(Self.self, from: data),
              CompactPeriod.overviewCases.contains(view.period),
              CompactPeriod.supportedCases.contains(view.activityPeriod) else { return nil }
        return view
    }

    var query: FullQuery {
        var query = FullQuery()
        query.period = period
        query.interval_minutes = intervalMinutes.flatMap { period.acceptsOverviewInterval($0) ? $0 : nil }
        query.metric = metric
        query.breakdown = breakdown
        query.series_breakdown = seriesBreakdown
        query.project = project
        query.model = model
        query.reasoning = reasoning
        return query
    }
}

struct FullStats: Decodable {
    let sessions: Int
    let total_tokens: Double
    let today_tokens: Double
    let estimated_cost: Double?
    let priced_tokens: Double?
    let pricing_coverage: Double?
    let cost_partial: Bool?
    let cache_hit_rate: Double?
    let incomplete_sessions: Int
    var incomplete_conversations: Int?
}
struct FullPoint: Decodable, Identifiable {
    let bucket: String
    let tokens: Double
    let cost: Double?
    let pricing_coverage: Double?
    var id: String { bucket }
    func value(for metric: FullMetric) -> Double? {
        if metric == .tokens { return tokens }
        return tokens > 0 && pricing_coverage == 0 ? nil : cost
    }
    var date: Date { ISO8601DateFormatter().date(from: bucket) ?? ISO8601DateFormatter.withFractionalFull.date(from: bucket) ?? DateFormatter.fullDay.date(from: bucket) ?? .distantPast }
}
struct FullLineSample: Identifiable {
    let point: FullPoint
    let segment: Int
    var id: String { point.bucket }
}
func fullLineSamples(_ points: [FullPoint], metric: FullMetric) -> [FullLineSample] {
    var segment = 0
    var output: [FullLineSample] = []
    for point in points {
        if point.value(for: metric) == nil { segment += 1 }
        else { output.append(.init(point: point, segment: segment)) }
    }
    return output
}
struct FullGroup: Decodable, Identifiable {
    let key: String
    let label: String
    let tokens: Double
    let cost: Double?
    let pricing_coverage: Double?
    let cost_partial: Bool?
    let points: [FullPoint]?
    var id: String { key }
}
struct FullColorModel: Decodable { let model: String; let last_used_at: String? }
struct FullOptions: Decodable { let projects: [String]; let models: [String]; let reasoning: [String]; let model_last_used_at: [String: String?]? }
struct FullPaging: Decodable {
    let page: Int
    let page_size: Int
    let matching_groups: Int
    let children_omitted: Int
    let inventories_truncated: Bool
    let breakdown_truncated: Bool
}
struct FullHealthMetric: Decodable {
    let coverage: String?
    let reasons: [String]?
    let count: Int?
    let known_count: Int?
    let latest_at: String?
    let sample_size: Int?
    let median_total_tokens: Double?
    let trend: String?
    let latest_call_at: String?
    let crosses_compaction_boundary: Bool?
}
struct FullHealth: Decodable {
    let version: Int?
    let collected_at: String?
    let history_scope: String?
    let recent_calls: FullHealthMetric?
    let compaction: FullHealthMetric?
    let descendants_compaction: FullHealthMetric?
}
struct FullResponses: Decodable {
    let scope: String?
    let observed_count: Int?
    let known_count: Int?
    let average_input_tokens: Double?
    let coverage: String?
    let reasons: [String]?
    let model_reasoning_attribution: String?
}
struct FullCharacteristics: Decodable {
    let scope: String?
    let aggregate_scope: String?
    let input_tokens: Double?
    let output_tokens: Double?
    let cached_input_tokens: Double?
    let cache_write_tokens: Double?
    let non_cached_input_tokens: Double?
    let ordinary_input_tokens: Double?
    let responses: FullResponses?
}
struct FullQuality: Decodable {
    let reason: String?
    let configured_limit: Double?
    let occurrence_count: Int?
}
struct FullHookTurnTelemetry: Decodable {
    let interrupted_turns: Int?
    let turns_with_status: Int?
    let turns_by_speed: [String: Int]?
}

struct FullTask: Decodable, Identifiable {
    let id: String
    let thread_id: String?
    let title: String?
    let project: String
    let model: String
    let reasoning: String
    let model_provider: String?
    let execution_environment: String?
    let updated_at: String
    let input_tokens: Double?
    let cached_input_tokens: Double?
    let cache_write_tokens: Double?
    let output_tokens: Double?
    let reasoning_tokens: Double?
    let total_tokens: Double
    let estimated_cost: Double?
    let pricing_coverage: Double?
    let cost_partial: Bool?
    let quality: String
    let quality_reasons: [String]
    let quality_diagnostics: [FullQuality]?
    let agent_kind: String?
    let agent_nickname: String?
    let agent_workstream: String?
    let parent_thread_id: String?
    let agent_depth: Int?
    let is_side_chat: Bool?
    let group_aggregate: Bool?
    let group_child_count: Int?
    let group_root_thread_id: String?
    let own_total_tokens: Double?
    let own_estimated_cost: Double?
    let own_pricing_coverage: Double?
    let own_cost_partial: Bool?
    let health: FullHealth?
    let usage_characteristics: FullCharacteristics?
    let hook_turn_telemetry: FullHookTurnTelemetry?
    let hook_effort_coverage: FullHookEffortCoverage?
    var label: String { title?.isEmpty == false ? title! : thread_id ?? id }
    var conversationLabel: String {
        if is_side_chat == true { return "SIDE · " + label }
        if group_root_thread_id != nil { return "SUB · " + label }
        return label
    }
}

struct FullHookEffortCoverage: Decodable {
    let known_count: Int
    let observed_count: Int
}

struct FullTaskSort: SortComparator {
    let field: FullSort
    var order: SortOrder = .forward

    init(_ field: FullSort, order: SortOrder = .forward) {
        self.field = field
        self.order = order
    }

    func compare(_ lhs: FullTask, _ rhs: FullTask) -> ComparisonResult {
        switch field {
        case .id: return compareValues(lhs.id, rhs.id)
        case .thread_id: return compareValues(lhs.thread_id, rhs.thread_id)
        case .title: return compareValues(lhs.title, rhs.title)
        case .project: return compareValues(lhs.project, rhs.project)
        case .model: return compareValues(lhs.model, rhs.model)
        case .reasoning: return compareValues(lhs.reasoning, rhs.reasoning)
        case .updated_at: return compareValues(lhs.updated_at, rhs.updated_at)
        case .input_tokens: return compareValues(lhs.input_tokens, rhs.input_tokens)
        case .cached_input_tokens: return compareValues(lhs.cached_input_tokens, rhs.cached_input_tokens)
        case .cache_write_tokens: return compareValues(lhs.cache_write_tokens, rhs.cache_write_tokens)
        case .output_tokens: return compareValues(lhs.output_tokens, rhs.output_tokens)
        case .reasoning_tokens: return compareValues(lhs.reasoning_tokens, rhs.reasoning_tokens)
        case .total_tokens: return compareValues(lhs.total_tokens, rhs.total_tokens)
        case .estimated_cost: return compareValues(lhs.estimated_cost, rhs.estimated_cost)
        case .quality: return compareValues(lhs.quality, rhs.quality)
        }
    }

    private func compareValues<Value: Comparable>(_ lhs: Value?, _ rhs: Value?) -> ComparisonResult {
        guard let lhs else { return rhs == nil ? .orderedSame : .orderedDescending }
        guard let rhs else { return .orderedAscending }
        if lhs == rhs { return .orderedSame }
        return (order == .forward ? lhs < rhs : lhs > rhs) ? .orderedAscending : .orderedDescending
    }
}
struct FullCompatibility: Decodable {
    let status: String?
    let coverage: Double?
    let unknown_reasons: [String: Int]?
    let known_envelope_count: Int?
    let unknown_envelope_count: Int?
    let scanned_files: Int?
    let last_scan_at: String?
    let affected_files: Int?
    let impact: String?
    let parser_schema_version: String?
}
struct FullReasonSummary: Decodable, Identifiable {
    let reason: String
    let conversations: Int
    let occurrence_count: Int
    let configured_limits: [Double]
    var id: String { reason }
}
struct FullCoverageCounts: Decodable {
    let complete: Int
    let partial: Int
    let unknown: Int
    let with_evidence: Int?
    let confirmed_zero: Int?
}
struct FullDiagnostics: Decodable {
    let usage_scope: String
    let reasons: [FullReasonSummary]
    let health: [String: FullCoverageCounts]
    let unpriced_models: [String]
    let unpriced_models_truncated: Bool
    let format_scope: String
    let live_scan_available: Bool
    let recent_call_median_available: Bool?
}
struct FullModelRate: Decodable, Identifiable {
    let model: String
    let input: Double
    let cached_input: Double
    let cache_write: Double
    let output: Double
    var id: String { model }
}
struct FullPricingProfile: Decodable {
    let source: String
    let provenance: String
    let schema_version: Int
    let profile_version: String
    let currency: String
    let effective_from: String
    let history_status: String
    let model_rates: [FullModelRate]
}
struct FullBreakdown: Decodable {
    var groups: [FullGroup]
    let truncated: Bool
}

enum FullUsageSource: String, CaseIterable, Decodable {
    case sessionLogs = "session-jsonl"
    case codexHook = "codex-hook"
    case claudeCode = "claude-code"

    var label: String {
        switch self {
        case .sessionLogs: return "Session logs"
        case .codexHook: return "Codex Hook"
        case .claudeCode: return "Claude Code"
        }
    }
}

struct ClaudeCoverage: Decodable {
    let responses: Int
    let responses_with_reasoning: Int
}

struct ClaudeAccounts: Decodable {
    struct Choice: Decodable, Identifiable {
        let id: String
        let label: String
        let current: Bool
        let last_seen: String?
    }
    let selected: String
    let choices: [Choice]
}

struct FullSnapshot: Decodable {
    let claude_accounts: ClaudeAccounts?
    let claude_rates: [ClaudeRate]?
    let claude_coverage: ClaudeCoverage?
    let usage_source: FullUsageSource?
    var dataSource: FullUsageSource { usage_source ?? .sessionLogs }

    let snapshot_id: String
    let generated_at: String
    let collection_checked_at: String?
    let source_status: String
    let currency: String
    let priced_coverage: Double
    let stats: FullStats
    let compatibility: FullCompatibility?
    var savedFormatRecognition: FullCompatibility? {
        guard dataSource == .sessionLogs, let compatibility,
              let scanTime = compatibility.last_scan_at, !scanTime.isEmpty,
              compatibility.known_envelope_count != nil,
              compatibility.unknown_envelope_count != nil else { return nil }
        return compatibility
    }
    let diagnostics: FullDiagnostics?
    let pricing_profile: FullPricingProfile?
    let series_interval_minutes: Int
    var series_breakdown: FullSeries
    let series: [FullPoint]
    var series_groups: [FullGroup]
    var series_variants: [String: [FullGroup]]?
    var breakdown: [FullGroup]
    var breakdown_variants: [String: FullBreakdown]?
    let filter_options: FullOptions
    var tasks: [FullTask]
    var color_models: [FullColorModel]?
    let detail: FullTask?
    let total_conversations: Int
    let total_groups: Int
    let paging: FullPaging
    let comparison: HelperComparison
    let effective_query: FullQuery
    var generatedDate: Date { ISO8601DateFormatter().date(from: generated_at) ?? ISO8601DateFormatter.withFractionalFull.date(from: generated_at) ?? .distantPast }
    var isFresh: Bool {
        Date().timeIntervalSince(collection_checked_at.flatMap(fullParseDate) ?? generatedDate) <= 300
    }
    func breakdownDimension(preferred: CompactDimension) -> CompactDimension {
        breakdown_variants?[preferred.rawValue] == nil ? comparison.breakdown : preferred
    }
    func breakdownGroups(for dimension: CompactDimension) -> [FullGroup] {
        breakdown_variants?[dimension.rawValue]?.groups ?? breakdown
    }
    func breakdownTruncated(for dimension: CompactDimension) -> Bool {
        breakdown_variants?[dimension.rawValue]?.truncated ?? paging.breakdown_truncated
    }
    func timelineGroups(for dimension: FullSeries) -> [FullGroup] {
        series_variants?[dimension.rawValue] ?? (series_breakdown == dimension ? series_groups : [])
    }
    func displayingTimeline(_ dimension: FullSeries) -> FullSnapshot {
        guard series_variants != nil, dimension != series_breakdown else { return self }
        var view = self
        view.series_breakdown = dimension
        view.series_groups = timelineGroups(for: dimension)
        return view
    }
}
extension ISO8601DateFormatter {
    static let withFractionalFull: ISO8601DateFormatter = { let f = ISO8601DateFormatter(); f.formatOptions = [.withInternetDateTime,.withFractionalSeconds]; return f }()
}
private extension DateFormatter {
    static let fullDay: DateFormatter = { let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX"); f.timeZone = TimeZone(secondsFromGMT: 0); f.dateFormat = "yyyy-MM-dd"; return f }()
}


/// Strict framing prevents publishing partial rows or combining independent collections.
struct FullIPCFrame: Decodable {
    let version: Int
    let snapshot_id: String
    let revision: Int
    let sequence: Int
    let kind: String
    let snapshot: FullSnapshot?
    let tasks: [FullTask]?
    let models: [FullColorModel]?
    let series_dimension: FullSeries?
    let series_groups: [FullGroup]?
    let breakdown_dimension: CompactDimension?
    let breakdown_groups: [FullGroup]?
    let breakdown_size: Int?
    let breakdown_truncated: Bool?
    let task_count: Int?
    let model_count: Int?
}
func decodeFullStream(_ data: Data, query: FullQuery) throws -> FullSnapshot {
    let invalid = SyntheticCompactHelper.Failure.invalidReply
    guard data.count <= 128 * 1024 * 1024, data.last == 10 else { throw invalid }
    var staged: FullSnapshot?
    var rows: [FullTask] = [], models: [FullColorModel] = []
    var variants: [String: [FullGroup]] = [:]
    var breakdowns: [String: FullBreakdown] = [:]
    var breakdownSizes: [String: Int] = [:]
    var rowIDs = Set<String>(), modelIDs = Set<String>()
    var completed = false, modelsStarted = false
    let lines = data.dropLast().split(separator: 10, omittingEmptySubsequences: false)
    for (index, line) in lines.enumerated() {
        guard !completed, !line.isEmpty, line.count + 1 <= 512 * 1024 else { throw invalid }
        let frame = try JSONDecoder().decode(FullIPCFrame.self, from: Data(line))
        guard frame.version == 1, frame.sequence == index, frame.revision == query.revision else { throw invalid }
        if frame.kind != "breakdown" {
            guard frame.breakdown_dimension == nil, frame.breakdown_groups == nil,
                  frame.breakdown_size == nil, frame.breakdown_truncated == nil else { throw invalid }
        }
        if index == 0 {
            guard frame.kind == "header", let value = frame.snapshot,
                  value.snapshot_id == frame.snapshot_id, value.effective_query == query,
                  value.comparison.query_revision == query.revision,
                  value.tasks.isEmpty, value.color_models?.isEmpty == true,
                  value.series_variants == nil, value.breakdown_variants == nil,
                  frame.series_dimension == nil, frame.series_groups == nil else { throw invalid }
            staged = value
            continue
        }
        guard frame.snapshot_id == staged?.snapshot_id, frame.snapshot == nil else { throw invalid }
        if frame.kind != "series" {
            guard frame.series_dimension == nil, frame.series_groups == nil else { throw invalid }
        }
        switch frame.kind {
        case "series":
            guard breakdowns.isEmpty, rows.isEmpty, !modelsStarted, frame.tasks == nil, frame.models == nil,
                  let dimension = frame.series_dimension, dimension != .total,
                  let groups = frame.series_groups, groups.count <= 10,
                  variants[dimension.rawValue] == nil else { throw invalid }
            variants[dimension.rawValue] = groups
        case "breakdown":
            guard rows.isEmpty, !modelsStarted, frame.tasks == nil, frame.models == nil,
                  let dimension = frame.breakdown_dimension?.rawValue, let batch = frame.breakdown_groups,
                  let size = frame.breakdown_size, (0...256).contains(size),
                  let truncated = frame.breakdown_truncated, batch.count <= 32,
                  !truncated || size == 256,
                  !batch.isEmpty || (size == 0 && breakdowns[dimension] == nil) else { throw invalid }
            var value = breakdowns[dimension] ?? FullBreakdown(groups: [], truncated: truncated)
            guard value.truncated == truncated, (breakdownSizes[dimension] ?? size) == size,
                  value.groups.count + batch.count <= size else { throw invalid }
            value.groups.append(contentsOf: batch)
            breakdowns[dimension] = value
            breakdownSizes[dimension] = size
        case "tasks":
            guard !modelsStarted, let batch = frame.tasks, !batch.isEmpty, batch.count <= 100,
                  frame.models == nil else { throw invalid }
            for row in batch { guard rowIDs.insert(row.id).inserted else { throw invalid }; rows.append(row) }
        case "models":
            guard let batch = frame.models, !batch.isEmpty, batch.count <= 100, frame.tasks == nil else { throw invalid }
            modelsStarted = true
            for model in batch {
                guard !model.model.isEmpty, model.model == model.model.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(),
                      modelIDs.insert(model.model).inserted else { throw invalid }
                models.append(model)
            }
        case "complete":
            guard frame.tasks == nil, frame.models == nil,
                  frame.task_count == rows.count, frame.model_count == models.count else { throw invalid }
            completed = true
        default: throw invalid
        }
    }
    guard completed, var result = staged else { throw invalid }
    if !variants.isEmpty {
        guard variants.count == FullSeries.allCases.count - 1 else { throw invalid }
        result.series_variants = variants
    }
    if !breakdowns.isEmpty {
        guard result.breakdown.isEmpty, breakdowns.count == CompactDimension.allCases.count,
              breakdowns.allSatisfy({ breakdownSizes[$0.key] == $0.value.groups.count }),
              let selected = breakdowns[query.breakdown.rawValue],
              selected.truncated == result.paging.breakdown_truncated else { throw invalid }
        result.breakdown = selected.groups
        result.breakdown_variants = breakdowns
    }
    result.tasks = rows; result.color_models = models
    return result
}

struct ClaudeRate: Decodable {
    let model: String
    let input, cached_input, cache_write, cache_write_1h, output: Double
}
