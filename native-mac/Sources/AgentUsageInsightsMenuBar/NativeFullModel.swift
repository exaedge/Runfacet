import Foundation

@MainActor
final class NativeFullModel: ObservableObject {
    @Published var query = FullQuery() { didSet { if query.selected_id != oldValue.selected_id { copiedThreadID = nil; copyFailed = false }; if !updating && query != oldValue { request() } } }
    @Published private(set) var snapshot: FullSnapshot?
    @Published private(set) var status = "Loading"
    @Published private(set) var pending = false
    @Published var destination = "Overview" {
        didSet {
            guard oldValue != destination, opened else { return }
            if destination == "Activity" { requestActivity() }
            else if snapshot == nil, !running, destination == "Settings" || oldValue == "Activity" { request() }
        }
    }
    @Published var aboutSection: NativeAboutSection = .about
    @Published var activityResolution: FullActivityResolution = .hour
    @Published var activityMetric: FullActivityMetric = .tokens
    @Published private(set) var startupView: FullStartupView?
    @Published var hiddenSeries: Set<String> = []
    @Published var timelineStyle: NativeTimelineStyle = .stackedBars
    @Published private(set) var copiedThreadID: String?
    @Published private(set) var copyFailed = false
    @Published private(set) var viewActionStatus: String?
    @Published private(set) var allUnavailable: String?
    @Published private(set) var activitySnapshot: FullActivitySnapshot?
    @Published private(set) var activityPending = false
    @Published private(set) var activityUnavailable = false
    private var updating = false
    private var running = false
    private var waiting: (FullQuery, Bool)?
    private var revision = 0
    private var activityRevision = 0
    private var opened = false
    private var helper: SyntheticCompactHelper
    private var previousSourceHelper: SyntheticCompactHelper?
    private var expectedSource: FullUsageSource?
    @Published private(set) var sourceSwitchPending = false
    @Published private(set) var sourceSwitchError = false
    var onManualRefresh: (() -> Void)?
    private var projectionNeedsRead = false
    private var stopped = false
    private var collectionPending = false
    private var collectionFailed = false
    private var projectionErrorStatus: String?
    private let loader: ((FullQuery) async throws -> FullSnapshot)?
    private let activityLoader: ((FullActivityScope) async throws -> FullActivitySnapshot)?
    private let startupPreferences: UserDefaults?

    convenience init(helper: SyntheticCompactHelper, startupPreferences: UserDefaults? = nil,
                     loader: ((FullQuery) async throws -> FullSnapshot)? = nil) {
        self.init(helper: helper, activityLoader: nil, startupPreferences: startupPreferences, loader: loader)
    }

    init(helper: SyntheticCompactHelper, activityLoader: ((FullActivityScope) async throws -> FullActivitySnapshot)?,
         startupPreferences: UserDefaults? = nil,
         loader: ((FullQuery) async throws -> FullSnapshot)? = nil) {
        self.helper = helper
        self.loader = loader
        self.activityLoader = activityLoader
        self.startupPreferences = startupPreferences
        if let saved = FullStartupView.read(from: startupPreferences) {
            startupView = saved
            updating = true
            query = saved.query
            destination = saved.destination.rawValue
            activityResolution = saved.activityResolution
            activityMetric = saved.activityMetric
            updating = false
        }
    }
    func open() {
        opened = true
        if destination == "Activity" { requestActivity() }
        else if (snapshot == nil || projectionNeedsRead) && !running { request() }
    }
    func close() { opened = false }
    func showAbout(_ section: NativeAboutSection = .about) {
        aboutSection = section
        destination = section == .faq ? "FAQ" : "About"
    }
    func tick() {
        guard opened else { return }
        if destination == "Activity" { requestActivity(background: true) }
        else if !running { request(background: true) }
    }
    func refresh() {
        if !isClaude, let onManualRefresh { onManualRefresh() }
        else if destination == "Activity" { requestActivity() }
        else { request() }
    }
    @Published private(set) var isClaude = false

    private var claudeAccount: String?
    @Published private(set) var claudeAccounts: ClaudeAccounts?

    private func acceptAccounts(_ accounts: ClaudeAccounts?) {
        guard isClaude, let accounts else { return }
        claudeAccount = accounts.selected
        claudeAccounts = accounts
    }

    func selectClaude(_ enabled: Bool, account: String? = nil) {
        guard !stopped, !sourceSwitchPending, enabled != isClaude || (enabled && account != nil && account != claudeAccount) else { return }
        claudeAccount = account
        if !enabled { claudeAccounts = nil }
        isClaude = enabled
        snapshot = nil
        activitySnapshot = nil
        projectionErrorStatus = nil
        allUnavailable = nil
        sourceSwitchError = false
        viewActionStatus = nil
        hiddenSeries.removeAll()
        pending = false
        status = "Loading"
        var next = FullQuery()
        next.period = query.period
        next.start = query.start
        next.end = query.end
        next.interval_minutes = query.interval_minutes
        updating = true
        query = next
        updating = false
        invalidateProjection()
    }

    private func acceptsSource(_ source: FullUsageSource) -> Bool {
        if isClaude { return source == .claudeCode }
        return source != .claudeCode && (expectedSource == nil || source == expectedSource)
    }

    var dataSource: FullUsageSource? { isClaude ? .claudeCode : snapshot?.dataSource ?? expectedSource }
    private var alternateSourceHelper: SyntheticCompactHelper? {
        if let previousSourceHelper { return previousSourceHelper }
        guard let config = helper.config else { return nil }
        let alternateConfig = config.deletingLastPathComponent()
            .appendingPathComponent("read-only-alternate-config.json")
        guard config != alternateConfig, FileManager.default.fileExists(atPath: alternateConfig.path) else { return nil }
        var alternate = helper
        alternate.config = alternateConfig
        return alternate
    }
    var canSwitchDataSource: Bool { !isClaude && dataSource != nil && alternateSourceHelper != nil && !sourceSwitchPending }

    func switchDataSource(_ source: FullUsageSource) async {
        guard source != .claudeCode, !stopped, canSwitchDataSource, dataSource != source, let alternate = alternateSourceHelper else { return }
        let current = helper
        let requested = query
        sourceSwitchPending = true
        sourceSwitchError = false
        defer { sourceSwitchPending = false }
        do {
            let value = try await alternate.full(requested, probingSource: true)
            guard value.dataSource == source else { throw SyntheticCompactHelper.Failure.invalidReply }
            guard !stopped, helper.config == current.config else { return }
            previousSourceHelper = current
            expectedSource = source
            snapshot = requested == query ? value : nil
            projectionErrorStatus = nil
            activitySnapshot = nil
            activityUnavailable = false
            replaceHelper(alternate)
        } catch {
            if !stopped, helper.config == current.config { sourceSwitchError = true }
        }
    }

    func clearManagedUsage() {
        guard !isClaude else { return }
        snapshot = nil
        activitySnapshot = nil
        activityUnavailable = false
        projectionErrorStatus = nil
        updating = true
        query.selected_id = nil
        query.expanded_ids = []
        updating = false
        status = "No saved usage"
    }

    func replaceHelper(_ helper: SyntheticCompactHelper) {
        self.helper = helper
        collectionFailed = false // Only a successfully published collection replaces the helper.
        if !isClaude { invalidateProjection() }
    }

    private func invalidateProjection() {
        updateStatus()
        revision += 1
        updating = true; query.revision = revision; updating = false
        waiting = nil; projectionNeedsRead = true
        if let provider = helper.provider { let next = revision; Task { await provider.cancelQueued(surface: .full, olderThan: next) } }
        activityRevision += 1
        activityPending = false
        if opened {
            if destination == "Activity" { requestActivity() }
            else { request() }
        }
    }
    func collectionState(collecting: Bool, failed: Bool = false) {
        collectionPending = collecting
        if failed { collectionFailed = true }
        if isClaude { return }
        if collecting { pending = true }
        else if !running { pending = false }
        updateStatus()
    }
    private func updateStatus() {
        // Projection failures (including All) remain actionable above collection
        // progress/failure; successful saved reads clear only projection errors.
        if let projectionErrorStatus { status = projectionErrorStatus }
        else if !isClaude && collectionPending { status = "Collecting local usage…" }
        else if !isClaude && collectionFailed { status = snapshot == nil ? "Collection unavailable" : "Stale · collection unavailable" }
        else if let snapshot { status = snapshot.isFresh ? "Current" : "Stale" }
    }

    func stop() { stopped = true; opened = false; revision += 1; activityRevision += 1; waiting = nil }

    var activityScope: FullActivityScope { .init(query) }
    var displayedActivity: FullActivitySnapshot? {
        activitySnapshot?.scope == activityScope ? activitySnapshot : nil
    }

    private func requestActivity(background: Bool = false) {
        guard !stopped, !activityPending else { return }
        guard isClaude || helper.config != nil || activityLoader != nil else {
            activityUnavailable = true
            return
        }
        activityRevision += 1
        let revision = activityRevision
        let scope = activityScope
        let isClaude = isClaude
        let claudeAccount = claudeAccount
        let helper = helper
        activityPending = true
        Task {
            do {
                let value: FullActivitySnapshot
                if !isClaude, let activityLoader { value = try await activityLoader(scope) }
                else {
                    var reader = helper
                    reader.claudeCode = isClaude
                    reader.claudeAccount = claudeAccount
                    value = try await reader.activity(scope, background: background, revision: revision)
                }
                guard value.scope == scope, value.isComplete else { throw SyntheticCompactHelper.Failure.invalidReply }
                guard activityRevision == revision else { return }
                acceptAccounts(value.claude_accounts)
                activitySnapshot = value
                activityUnavailable = false
            } catch {
                guard activityRevision == revision else { return }
                activityUnavailable = true
            }
            activityPending = false
            if opened, destination == "Activity", scope != activityScope { requestActivity() }
        }
    }
    func request(background: Bool = false) {
        guard !stopped else { return }
        guard isClaude || helper.config != nil || loader != nil || !helper.readOnly else {
            if collectionPending || collectionFailed || projectionErrorStatus != nil { updateStatus() }
            else { status = "Choose Sources to create an app-owned collection." }
            return
        }
        if running && background { return }
        revision += 1
        updating = true; query.revision = revision; updating = false
        let next = query
        if query.rows_mode == .paged { allUnavailable = nil }
        if !background { pending = true }
        if running {
            waiting = (next, background)
            if let provider = helper.provider { Task { await provider.cancelQueued(surface: .full, olderThan: next.revision) } }
            return
        }
        running = true
        Task {
            var current: (FullQuery, Bool)? = (next, background)
            while let (requested, background) = current {
                do {
                    let value: FullSnapshot
                    if let loader { value = try await loader(requested) }
                    else {
                        var reader = helper
                        reader.claudeCode = isClaude
                        reader.claudeAccount = claudeAccount
                        value = try await reader.full(requested, background: background)
                    }
                    if requested.revision == revision {
                        guard value.effective_query == requested,
                              value.comparison.query_revision == requested.revision,
                              acceptsSource(value.dataSource) else { throw SyntheticCompactHelper.Failure.invalidReply }
                        acceptAccounts(value.claude_accounts)
                        snapshot = value
                        projectionNeedsRead = false
                        allUnavailable = nil
                        projectionErrorStatus = nil
                        updateStatus()
                    }
                } catch {
                    if requested.revision == revision {
                        if let failure = error as? SyntheticCompactHelper.Failure, failure == .allRowsLimit || failure == .allBytesLimit {
                            allUnavailable = failure == .allRowsLimit ? "All unavailable: complete result could not be loaded." : "All unavailable: complete result exceeds the 128 MiB transport or 512 KiB frame safety budget."
                            projectionErrorStatus = snapshot == nil ? "All unavailable" : "Stale · All unavailable"
                        } else { projectionErrorStatus = snapshot == nil ? "Helper unavailable" : "Stale · helper unavailable" }
                        updateStatus()
                    }
                }
                current = waiting; waiting = nil
            }
            running = false; pending = !isClaude && collectionPending
            updateStatus()
        }
    }
    func change(_ update: (inout FullQuery) -> Void) {
        updating = true; update(&query); query.page = 0; updating = false; request()
    }
    func selectTimeline(_ dimension: FullSeries) {
        guard query.series_breakdown != dimension else { return }
        if snapshot?.series_variants != nil {
            updating = true
            query.series_breakdown = dimension
            updating = false
        } else {
            query.series_breakdown = dimension
        }
    }
    func selectBreakdown(_ dimension: CompactDimension) {
        guard query.breakdown != dimension else { return }
        updating = snapshot?.breakdown_variants?[dimension.rawValue] != nil
        query.breakdown = dimension
        updating = false
    }
    func toggleExpanded(_ id: String) {
        var ids = query.expanded_ids
        if ids.contains(id) { ids.removeAll { $0 == id } } else if ids.count < 100 { ids.append(id) }
        query.expanded_ids = ids
    }
    func copyViewLink(write: (String) -> Bool) {
        guard let link = fullViewLink(query) else { viewActionStatus = "View cannot be represented by a supported link."; return }
        viewActionStatus = write(link) ? "View link copied." : "Copy failed. Try again."
    }
    func saveStartupView() {
        guard let destination = FullStartupView.Destination(rawValue: destination) else { return }
        guard destination == .activity || query.start == nil else {
            viewActionStatus = "Choose a rolling period before saving a startup view."
            return
        }
        let saved = FullStartupView(destination: destination, query: query, activityResolution: activityResolution,
                                    activityMetric: activityMetric)
        guard let startupPreferences, let data = try? JSONEncoder().encode(saved) else {
            viewActionStatus = "Could not save startup view."
            return
        }
        startupPreferences.set(data, forKey: FullStartupView.preferenceKey)
        startupView = saved
        viewActionStatus = "Startup view saved."
    }

    func resetStartupView() {
        startupPreferences?.removeObject(forKey: FullStartupView.preferenceKey)
        startupView = nil
        viewActionStatus = "Startup view reset."
    }

    func dismissViewActionStatus() { viewActionStatus = nil }
    func viewIncomplete() { destination = "Tasks"; change { $0.task_quality = .partial } }
    var displayedTasks: [FullTask] { snapshot?.tasks ?? [] }
    var selectedThreadLink: String? { selected?.thread_id.flatMap(safeThreadLink) }
    func copySelected(write: (String) -> Bool) {
        guard let link = selectedThreadLink, let id = selected?.thread_id else { return }
        if write(link) { copiedThreadID = id; copyFailed = false } else { copyFailed = true; copiedThreadID = nil }
    }
    var selected: FullTask? {
        guard let id = query.selected_id else { return nil }
        return snapshot?.tasks.first(where: { $0.id == id }) ?? (snapshot?.detail?.id == id ? snapshot?.detail : nil)
    }
}

/// Same safe identifier alphabet as the Web thread-link contract.
func safeThreadID(_ id: String) -> String? {
    let bytes=Array(id.utf8)
    func alphanumeric(_ b: UInt8) -> Bool { (48...57).contains(b) || (65...90).contains(b) || (97...122).contains(b) }
    guard (1...128).contains(bytes.count), let first=bytes.first, alphanumeric(first),
          bytes.allSatisfy({ alphanumeric($0) || $0 == 45 || $0 == 46 || $0 == 95 }) else { return nil }
    return id
}

func safeThreadLink(_ id: String) -> String? { safeThreadID(id).map { "codex://threads/" + $0 } }
func fullVisibleFilterOptions(_ options: [String], search: String) -> [String] {
    let needle=search.trimmingCharacters(in:.whitespacesAndNewlines)
    return needle.isEmpty ? options : options.filter { $0.localizedCaseInsensitiveContains(needle) }
}


private let fullWebPort = 28768

let fullWebPricingURL = URL(string: "http://127.0.0.1:\(fullWebPort)/#display-settings")!

func fullViewLink(_ query: FullQuery) -> String? {
    var url = URLComponents()
    url.scheme = "http"
    url.host = "127.0.0.1"
    url.port = fullWebPort
    url.path = "/"
    var items = [("period",query.period.rawValue),("metric",query.metric.rawValue),("breakdown",query.breakdown.rawValue),
                 ("series_breakdown",query.series_breakdown.rawValue),("sort",query.sort.rawValue),("direction",query.direction),
                 ("limit",String(query.rows_mode == .all ? 100 : query.page_size))].map { URLQueryItem(name:$0.0,value:$0.1) }
    if let start=query.start, let end=query.end { items += [.init(name:"start",value:start),.init(name:"end",value:end)] }
    if let interval = query.interval_minutes { items.append(.init(name: "interval_minutes", value: String(interval))) }
    for (key,values) in [("project",query.project),("model",query.model),("reasoning",query.reasoning)] {
        for value in values {
            guard value.range(of:"^[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,127}$",options:.regularExpression) == value.startIndex..<value.endIndex else { return nil }
            items.append(.init(name:key,value:value))
        }
    }
    url.queryItems = items
    guard let text=url.string, text.utf8.count <= 64 * 1024 else { return nil }
    return text
}
func fullDisclosureLabel(_ row: FullTask, expanded: Bool) -> String {
    "\(expanded ? "Collapse" : "Expand") SUB conversations for \(row.label)"
}
