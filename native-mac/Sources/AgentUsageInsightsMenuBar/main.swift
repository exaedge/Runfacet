import AppKit
import Combine
import CoreServices
import OSLog
import SwiftUI
import WebKit

private let productOrigin = URL(string: "http://127.0.0.1:8765")!

struct RefreshRequest: Equatable {
    enum Source { case compact, full, background }
    let mode: String
    let source: Source
}

struct RefreshQueue {
    private var running: RefreshRequest?
    private var waiting: [RefreshRequest] = []

    var manualPending: Bool {
        running.map { $0.source != .background } == true || !waiting.isEmpty
    }

    mutating func submit(_ request: RefreshRequest) -> RefreshRequest? {
        if running != nil {
            if request.source != .background { waiting.append(request) }
            return nil
        }
        running = request
        return request
    }

    mutating func finish() -> RefreshRequest? {
        running = waiting.isEmpty ? nil : waiting.removeFirst()
        return running
    }
}

@MainActor
final class UsageCoordinator: ObservableObject {
    @Published private(set) var snapshot: UsageSnapshot?
    @Published private(set) var status = "Loading"
    @Published private(set) var refreshing = false
    @Published private(set) var helperReading = false
    var isInitialReading: Bool { !terminating && snapshot == nil && (refreshing || helperReading || collectionInProgress) }
    @Published var period = "3h" { didSet { if period != oldValue { selectionChanged() } } }
    @Published var dimension = "project" { didSet { if dimension != oldValue { selectionChanged() } } }
    @Published private(set) var refreshInterval = "live"
    private var syntheticHelper: SyntheticCompactHelper?
    let isCollectionMode: Bool
    let managedHook: ManagedHookLocation?
    @Published private(set) var managedState = "loading"
    @Published private(set) var managedBusy = false
    @Published private(set) var managedIssue: String?
    @Published private(set) var managedNotice: String?
    @Published private(set) var managedFirst: ManagedHookReply.FirstRecord?
    private var managedWaitTimer: Timer?
    private var managedRefreshRunning = false
    private var managedActionQueued: String?
    private var managedReady = false
    private var managedPaused = false
    @Published private(set) var collectionOwner: NativeCollectionOwner?
    private var collectionObservation: AnyCancellable?
    private var collectionPublished = false
    private var collectionInProgress = false
    private var collectionFailed = false
    private var collectionFailureReason: String?
    private var projectionErrorStatus: String?
    private var manualCollectionPending = false
    private var projectionGeneration = 0
    private var terminating = false
    private let helperProvider: ReadOnlyHelperProvider?
    var isSyntheticHelper: Bool { syntheticHelper != nil && !isCollectionMode }
    var isReadOnlyHelper: Bool { syntheticHelper?.readOnly == true }
    lazy var web = RetainedFullWebView()
    private let fullLoader: ((FullQuery) async throws -> FullSnapshot)?
    lazy var nativeFull: NativeFullModel? = {
        guard let helper = syntheticHelper, helper.readOnly else { return nil }
        let model = NativeFullModel(helper: helper, startupPreferences: preferences, loader: fullLoader)
        if isCollectionMode || managedHook != nil { model.onManualRefresh = { [weak self] in self?.refresh(source: .full) } }
        return model
    }()
    lazy var pricingUpdater: NativePricingUpdater? = {
        guard let helper = syntheticHelper else { return nil }
        let installed = Bundle.main.object(forInfoDictionaryKey: "AUIInstalledReadOnlyConfig") as? Bool == true
        guard let location = managedHook ?? (installed ? ManagedHookLocation.local() : nil) else { return nil }
        return NativePricingUpdater(helper: helper, location: location, preferences: preferences) { [weak self] in
            guard let self else { return }
            self.nativeFull?.tick()
            guard self.managedReady else { return }
            self.requestReadOnly(background: false)
        }
    }()
    private var fullModelPaletteKey: String?
    private var fullModelPalette: [String: String] = [:]
    private var fullProjectPaletteKey: String?
    private var fullProjectPalette: [String: String] = [:]
    private var compactModelPalette: [String: String] = [:]
    private var compactProjectPalette: [String: String] = [:]
    private var liveTimer: Timer?
    private var liveTicks = 0
    private var refreshQueue = RefreshQueue()
    private var queryRevision = 0
    private var initialized = false
    private var helperQueue = CompactHelperQueryQueue()
    private let preferences: UserDefaults
    private let helperLoader: ((SyntheticCompactHelper.Command, CompactHelperQuery?) async throws -> UsageSnapshot)?
    var displayedDimension: String { isReadOnlyHelper ? snapshot?.comparison?.breakdown.rawValue ?? dimension : dimension }
    var displayedPeriod: String { isReadOnlyHelper ? snapshot?.comparison?.period.rawValue ?? period : period }

    init(syntheticHelper: SyntheticCompactHelper? = nil, preferences: UserDefaults = .standard,
         helperLoader: ((SyntheticCompactHelper.Command, CompactHelperQuery?) async throws -> UsageSnapshot)? = nil,
         fullLoader: ((FullQuery) async throws -> FullSnapshot)? = nil,
         collectionMode: Bool = false, managedHook: ManagedHookLocation? = nil,
         collectionFactory: ((ReadOnlyHelperProvider, @escaping (URL) -> Void) throws -> NativeCollectionOwner)? = nil) {
        var ownedHelper = syntheticHelper
        if ownedHelper?.readOnly == true && ownedHelper?.provider == nil { ownedHelper?.provider = ReadOnlyHelperProvider() }
        self.syntheticHelper = ownedHelper
        self.helperProvider = ownedHelper?.provider
        self.isCollectionMode = collectionMode
        self.managedHook = managedHook
        self.fullLoader = fullLoader
        self.preferences = preferences
        self.helperLoader = helperLoader
        if syntheticHelper?.readOnly == true {
            period = CompactPeriod.supportedCases.first { $0.rawValue == preferences.string(forKey: "compact-helper-period") }?.rawValue ?? "3h"
        }
        if syntheticHelper == nil || syntheticHelper?.readOnly == true {
            dimension = CompactDimension(rawValue: preferences.string(forKey: "compact-breakdown-dimension") ?? "")?.rawValue ?? "project"
        }
        initialized = true
        if collectionMode {
            do {
                guard let helper = ownedHelper, let provider = helper.provider, helper.readOnly else { throw NativeCollectionFailure.invalidStore }
                let published: (URL) -> Void = { [weak self] config in self?.adoptCollectionProjection(config) }
                let owner: NativeCollectionOwner
                if let collectionFactory { owner = try collectionFactory(provider, published) }
                else {
                    owner = try NativeCollectionOwner(provider: provider, runner: NativeCollectionRunner(bundleRoot: helper.root),
                                                      storage: NativeCollectionStorage.applicationSupport(), onPublished: published)
                }
                collectionOwner = owner
                self.syntheticHelper?.config = owner.projectionConfig
                status = owner.projectionConfig == nil ? "Choose Sources to start collection." : "Loading"
                collectionObservation = owner.$isCollecting.dropFirst().sink { [weak self, weak owner] collecting in
                    guard let self, let owner else { return }
                    self.collectionInProgress = collecting
                    if collecting {
                        self.collectionPublished = false
                        self.updateCollectionStatus()
                        self.nativeFull?.collectionState(collecting: true)
                    } else {
                        let failed = !self.collectionPublished
                        if failed { self.collectionFailed = true; self.collectionFailureReason = owner.status }
                        self.updateCollectionStatus()
                        self.nativeFull?.collectionState(collecting: false, failed: failed)
                        Task { @MainActor [weak self, weak owner] in
                            guard let self, let owner, !owner.isCollecting else { return }
                            self.manualCollectionPending = false
                            self.refreshing = self.helperQueue.manualPending
                        }
                    }
                    self.refreshing = self.manualCollectionPending || self.helperQueue.manualPending
                }
            } catch { status = "Collection setup unavailable. Existing data retained." }
        }
    }

    func adoptCollectionProjection(_ config: URL) {
        guard isCollectionMode, !terminating else { return }
        collectionPublished = true
        collectionFailed = false
        collectionFailureReason = nil
        updateCollectionStatus()
        projectionGeneration += 1
        syntheticHelper?.config = config
        if let helper = syntheticHelper { nativeFull?.replaceHelper(helper) }
        requestReadOnly(manual: manualCollectionPending)
    }

    private func updateCollectionStatus() {
        // Primary projection errors outrank collection progress/failure. A normal
        // saved-projection read cannot dismiss either collection state.
        if let projectionErrorStatus { status = projectionErrorStatus }
        else if collectionInProgress { status = "Collecting local usage…" }
        else if collectionFailed { status = snapshot == nil ? collectionFailureReason ?? "Collection unavailable" : "Stale · collection unavailable" }
        else if let snapshot { status = snapshot.isFresh ? "Current" : "Stale" }
    }

    func terminateCollection() async {
        terminating = true
        pricingUpdater?.stop()
        liveTimer?.invalidate(); liveTimer = nil
        projectionGeneration += 1
        nativeFull?.stop()
        collectionOwner?.cancel()
        if let helperProvider {
            await helperProvider.cancelQueued(surface: .compact, olderThan: Int.max)
            await helperProvider.cancelQueued(surface: .full, olderThan: Int.max)
            await helperProvider.cancelQueued(surface: .activity, olderThan: Int.max)
            await helperProvider.cancelQueued(surface: .collection, olderThan: Int.max)
            await helperProvider.cancelQueued(surface: .pricing, olderThan: Int.max)
        }
        await collectionOwner?.terminate()
        // Drain the shared lane before AppKit replies to quit. Any active
        // projection child has its existing bounded deadline and is reaped.
        if let helperProvider { _ = try? await helperProvider.execute(surface: .collection) { Data() } }
        refreshing = false
    }

    func runManagedHook(_ action: String) {
        guard let location = managedHook, let helper = syntheticHelper else { return }
        guard !managedPaused || action == "connect" else { return }
        if managedRefreshRunning {
            if action != "refresh", managedActionQueued == nil {
                managedActionQueued = action
                managedBusy = true
            }
            return
        }
        managedRefreshRunning = true
        if action != "refresh" {
            managedBusy = true
            managedNotice = nil
        }
        if action == "uninstall" || action == "uninstall-delete" {
            managedPaused = true
            pricingUpdater?.suspend()
        }
        Task {
            defer {
                managedRefreshRunning = false
                managedBusy = false
                if let queued = managedActionQueued {
                    managedActionQueued = nil
                    runManagedHook(queued)
                }
            }
            do {
                let result = try await helper.managedHook(action, location: location)
                if let error = result.error {
                    managedPaused = false
                    pricingUpdater?.resume()
                    managedIssue = error
                    // A deletion can fail after a prior file was removed. Revalidate
                    // the saved snapshot before displaying it again.
                    if action == "delete" || action == "uninstall-delete" { clearManagedProjection() }
                    return
                }
                managedIssue = nil
                if result.cleared == true {
                    clearManagedProjection()
                    managedNotice = "Saved usage was deleted."
                }
                if action == "uninstall-delete" || result.state == "uninstall-ready" {
                    managedState = "uninstall-ready"
                    if action == "uninstall-delete", let identifier = Bundle.main.bundleIdentifier {
                        preferences.removePersistentDomain(forName: identifier)
                    }
                    return
                }
                managedPaused = false
                pricingUpdater?.resume()
                if action == "connect" || action == "disconnect" { managedFirst = nil }
                if action == "disconnect" { managedNotice = "Codex disconnected. Saved usage and settings were kept." }
                managedState = result.state
                if let first = result.first { managedFirst = first }
                if result.config == location.projection.path {
                    var projection = helper
                    projection.config = location.projection
                    if !managedReady {
                        managedReady = true
                        projectionGeneration += 1
                        syntheticHelper = projection
                        nativeFull?.replaceHelper(projection)
                    } else {
                        nativeFull?.tick()
                    }
                    requestReadOnly(background: action == "refresh")
                }
                if managedState == "waiting" && managedWaitTimer == nil {
                    // An existing saved snapshot stays visible while reconnection is pending.
                    startManagedWaitTimer()
                } else if managedState != "waiting" {
                    managedWaitTimer?.invalidate()
                    managedWaitTimer = nil
                }
            } catch {
                managedPaused = false
                pricingUpdater?.resume()
                managedIssue = "Could not run the local helper. Check the installation and try again."
            }
        }
    }

    private func startManagedWaitTimer() {
        guard managedWaitTimer == nil else { return }
        managedWaitTimer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.runManagedHook("refresh") }
        }
        Task { @MainActor in runManagedHook("refresh") }
    }

    private func clearManagedProjection() {
        managedReady = false
        managedFirst = nil
        projectionGeneration += 1
        snapshot = nil
        status = "No saved usage"
        syntheticHelper?.config = nil
        nativeFull?.clearManagedUsage()
        if let helper = syntheticHelper { nativeFull?.replaceHelper(helper) }
    }

    private func selectionChanged() {
        guard initialized else { return }
        if isReadOnlyHelper {
            guard CompactPeriod(rawValue: period) != nil, CompactDimension(rawValue: dimension) != nil else { return }
            preferences.set(period, forKey: "compact-helper-period")
            preferences.set(dimension, forKey: "compact-breakdown-dimension")
            requestReadOnly()
        } else {
            if !isSyntheticHelper { preferences.set(dimension, forKey: "compact-breakdown-dimension") }
            Task { await loadSnapshot() }
        }
    }


    func start(scheduleTimer: Bool = true) {
        guard !terminating else { return }
        if scheduleTimer { pricingUpdater?.start() }
        if isReadOnlyHelper {
            if managedHook != nil { startManagedWaitTimer() }
            else if status == "Loading", !isCollectionMode || syntheticHelper?.config != nil { requestReadOnly(background: true) }
            if scheduleTimer { setRefreshInterval(preferences.string(forKey: "compact-helper-refresh-interval") ?? "1m") }
            return
        }
        if isSyntheticHelper {
            if status == "Loading" { Task { await loadSyntheticSnapshot(.snapshot) } }
            return
        }
        Task { await loadSnapshot() }
        setRefreshInterval(UserDefaults.standard.string(forKey: "full-refresh-interval") ?? "live")
    }

    func loadSnapshot() async {
        if isReadOnlyHelper { requestReadOnly(); return }
        queryRevision += 1
        let requestRevision = queryRevision
        var components = URLComponents(url: productOrigin.appending(path: "/api/v1/snapshot"), resolvingAgainstBaseURL: false)!
        components.queryItems = [URLQueryItem(name: "period", value: period), URLQueryItem(name: "metric", value: "tokens"), URLQueryItem(name: "breakdown", value: dimension), URLQueryItem(name: "series_breakdown", value: "project")]
        do {
            let (data, response) = try await URLSession.shared.data(from: components.url!)
            guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw UsageError.unavailable }
            let decoded = try JSONDecoder().decode(UsageSnapshot.self, from: data)
            guard requestRevision == queryRevision else { return }
            acceptCompactSnapshot(decoded)
            status = decoded.isFresh ? "Current" : "Stale"
            publishPalette()
        } catch {
            guard requestRevision == queryRevision else { return }
            status = snapshot == nil ? "Unavailable" : "Stale · refresh unavailable"
        }
    }

    func refresh(mode: String = "full", source: RefreshRequest.Source = .compact) {
        guard !terminating else { return }
        if managedHook != nil { runManagedHook("refresh"); return }
        if isCollectionMode {
            guard let owner = collectionOwner, owner.canCollect else { status = "Choose Sources to start collection."; return }
            manualCollectionPending = manualCollectionPending || source != .background
            refreshing = manualCollectionPending || helperQueue.manualPending
            owner.startCollection()
            return
        }
        if isReadOnlyHelper {
            requestReadOnly(manual: source != .background, background: source == .background)
            if source == .background { nativeFull?.tick() }
            return
        }
        if isSyntheticHelper {
            Task { await loadSyntheticSnapshot(.snapshot) }
            return
        }
        let first = refreshQueue.submit(RefreshRequest(mode: mode, source: source))
        publishManualRefreshState()
        guard let first else { return }
        Task {
            var current: RefreshRequest? = first
            while let request = current {
                await collect(request)
                current = refreshQueue.finish()
                publishManualRefreshState()
            }
        }
    }

    @discardableResult
    fileprivate func loadSyntheticSnapshot(_ command: SyntheticCompactHelper.Command) async -> Bool {
        guard let syntheticHelper, !refreshing else { return false }
        refreshing = true
        defer { refreshing = false }
        do {
            let decoded = try await syntheticHelper.snapshot(command)
            acceptCompactSnapshot(decoded)
            status = decoded.isFresh ? "Current" : "Stale"
            return true
        } catch {
            NSLog("Compact helper request failed")
            status = snapshot == nil ? "Helper unavailable" : "Stale · helper unavailable"
            return false
        }
    }

    func requestReadOnly(manual: Bool = false, background: Bool = false, crash: Bool = false) {
        guard !terminating, (managedHook == nil || managedReady), (!isCollectionMode || syntheticHelper?.config != nil), isReadOnlyHelper, let selectedPeriod = CompactPeriod(rawValue: period),
              let selectedDimension = CompactDimension(rawValue: dimension) else { return }
        let first = helperQueue.submit(period: selectedPeriod, dimension: selectedDimension,
                                       manual: manual, background: background, crash: crash)
        refreshing = manualCollectionPending || helperQueue.manualPending
        helperReading = helperQueue.running != nil
        guard let first else {
            if let provider = syntheticHelper?.provider {
                let latestRevision = helperQueue.revision
                Task { await provider.cancelQueued(surface: .compact, olderThan: latestRevision) }
            }
            return
        }
        Task {
            var current: CompactHelperRequest? = first
            while let request = current {
                guard !terminating else { break }
                let generation = projectionGeneration
                do {
                    let command: SyntheticCompactHelper.Command = request.crash ? .crash : .snapshot
                    var query = request.query
                    let palette = ["#7657e8", "#0f8a78", "#b45309", "#be3c6d", "#2563b8", "#6d5f31", "#7c3aed"]
                    let assignments = preferences.dictionary(forKey: "aui.model-colors.v1") as? [String: String] ?? [:]
                    var groups: [String: Int] = [:]
                    for (model, color) in assignments {
                        if let index = palette.firstIndex(of: color) { groups[model.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()] = index }
                    }
                    query.color_assignments = groups
                    let decoded: UsageSnapshot
                    if let helperLoader { decoded = try await helperLoader(command, query) }
                    else { decoded = try await syntheticHelper!.snapshot(command, query: query) }
                    if !terminating && generation == projectionGeneration && helperQueue.accepts(request) {
                        guard decoded.comparison?.matches(request.query) == true else { throw SyntheticCompactHelper.Failure.invalidReply }
                        acceptCompactSnapshot(decoded)
                        if isCollectionMode { projectionErrorStatus = nil; updateCollectionStatus() }
                        else { status = decoded.isFresh ? "Current" : "Stale" }
                    }
                } catch {
                    if !terminating && generation == projectionGeneration && helperQueue.accepts(request) {
                        let failure = snapshot == nil ? "Helper unavailable" : "Stale · helper unavailable"
                        if isCollectionMode { projectionErrorStatus = failure; updateCollectionStatus() }
                        else { status = failure }
                    }
                }
                current = helperQueue.finish()
                helperReading = helperQueue.running != nil
                refreshing = manualCollectionPending || helperQueue.manualPending
            }
        }
    }

    func setHelperRefreshInterval(_ interval: String) {
        guard isReadOnlyHelper else { return }
        setRefreshInterval(interval)
    }

    private func publishManualRefreshState() {
        let pending = refreshQueue.manualPending
        if refreshing != pending { refreshing = pending }
    }

    private func collect(_ refresh: RefreshRequest) async {
        let background = refresh.source == .background
        do {
            var request = URLRequest(url: productOrigin.appending(path: "/api/v1/refresh").appending(queryItems: [URLQueryItem(name: "mode", value: refresh.mode)]))
            request.httpMethod = "POST"
            let (_, response) = try await URLSession.shared.data(for: request)
            guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw UsageError.unavailable }
            await loadSnapshot()
            if refresh.source != .compact { web.dispatchSnapshotUpdated(background: background) }
        } catch {
            status = snapshot == nil ? "Unavailable" : "Stale · refresh failed"
            if refresh.source != .compact {
                web.dispatchRefreshFailed("Refresh failed; previous snapshot remains visible", background: background)
            }
        }
    }

    func prepareFull() async -> Bool {
        let ready = await web.prepare()
        if ready { NSApp.activate(ignoringOtherApps: true) }
        return ready
    }

    func fullColor(for group: FullGroup, snapshot: FullSnapshot, dimension: FullSeries? = nil) -> Color {
        let groupDimension = dimension ?? snapshot.series_breakdown
        let paletteKey = snapshot.snapshot_id + ":" + String(snapshot.comparison.query_revision)
        let model = groupDimension == .model_reasoning ? String(group.label.split(separator: " · ", maxSplits: 1).first ?? "unknown") : group.label
        let normalizedModel = model.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if groupDimension != .project, fullModelPaletteKey == paletteKey {
            return Color(hex: fullModelPalette[normalizedModel] ?? "#64748b")
        }
        if groupDimension == .project, fullProjectPaletteKey == paletteKey {
            return Color(hex: fullProjectPalette[group.key] ?? "#64748b")
        }
        let projectBreakdown = snapshot.breakdownGroups(for: .project)
        let adapter = UsageSnapshot(snapshot_id: snapshot.snapshot_id, generated_at: snapshot.generated_at,
            source_status: snapshot.source_status, currency: snapshot.currency, priced_coverage: snapshot.priced_coverage,
            breakdown: projectBreakdown.map { .init(key: $0.key, label: $0.label, tokens: $0.tokens) },
            series_breakdown: groupDimension.rawValue,
            series_groups: snapshot.timelineGroups(for: groupDimension).map { .init(key: $0.key, label: $0.label, tokens: $0.tokens) },
            filter_options: .init(projects: snapshot.filter_options.projects, models: snapshot.color_models?.map(\.model) ?? snapshot.filter_options.models,
                                  model_last_used_at: snapshot.color_models.map { Dictionary(uniqueKeysWithValues: $0.map { ($0.model, $0.last_used_at) }) } ?? snapshot.filter_options.model_last_used_at),
            stats: .init(total_tokens: snapshot.stats.total_tokens, estimated_cost: snapshot.stats.estimated_cost,
                         pricing_coverage: snapshot.stats.pricing_coverage, cost_partial: snapshot.stats.cost_partial,
                         incomplete_sessions: snapshot.stats.incomplete_sessions))
        if groupDimension == .project {
            fullProjectPalette = projectColors(for: adapter); fullProjectPaletteKey = paletteKey
            return Color(hex: fullProjectPalette[group.key] ?? "#64748b")
        }
        if fullModelPaletteKey != paletteKey {
            fullModelPalette = modelColors(for: adapter); fullModelPaletteKey = paletteKey
        }
        return Color(hex: fullModelPalette[normalizedModel] ?? "#64748b")
    }

    private func acceptCompactSnapshot(_ snapshot: UsageSnapshot) {
        compactModelPalette = modelColors(for: snapshot)
        compactProjectPalette = projectColors(for: snapshot)
        self.snapshot = snapshot
    }

    func color(for item: UsageBreakdown) -> Color {
        if displayedDimension == "project" { return Color(hex: compactProjectPalette[item.key] ?? "#64748b") }
        let model = displayedDimension == "model_reasoning" ? String(item.label.split(separator: " · ", maxSplits: 1).first ?? "unknown") : item.label
        return Color(hex: compactModelPalette[model.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()] ?? "#64748b")
    }

    fileprivate func publishPalette() {
        guard snapshot != nil else { return }
        web.dispatchPalette(["model": compactModelPalette, "project": compactProjectPalette])
    }

    func acceptBridgeMessage(_ body: Any, frame: WKFrameInfo) {
        guard frame.isMainFrame, frame.securityOrigin.protocol == "http", frame.securityOrigin.host == "127.0.0.1", frame.securityOrigin.port == 8765,
              let message = body as? [String: Any], let type = message["type"] as? String else { return }
        if type == "refresh", let mode = message["mode"] as? String, ["full", "active"].contains(mode) {
            refresh(mode: mode, source: .full)
        } else if type == "schedule", let interval = message["interval"] as? String, ["manual", "live", "30s", "1m", "5m"].contains(interval) {
            setRefreshInterval(interval)
        }
    }

    private func setRefreshInterval(_ interval: String) {
        guard ["manual", "live", "30s", "1m", "5m"].contains(interval) else { return }
        if refreshInterval != interval { refreshInterval = interval }
        let key = isReadOnlyHelper ? "compact-helper-refresh-interval" : "full-refresh-interval"
        if preferences.string(forKey: key) != interval { preferences.set(interval, forKey: key) }
        liveTimer?.invalidate()
        guard interval != "manual" else { liveTimer = nil; return }
        let seconds: TimeInterval = interval == "live" ? 5 : interval == "30s" ? 30 : interval == "1m" ? 60 : 300
        let timer = Timer(timeInterval: seconds, repeats: true) { [weak self] timer in
            guard self != nil else { timer.invalidate(); return }
            Task { @MainActor in
                guard let self else { return }
                self.liveTicks += 1
                let mode = self.refreshInterval == "live" && !self.liveTicks.isMultiple(of: 6) ? "active" : "full"
                self.refresh(mode: mode, source: .background)
            }
        }
        liveTimer = timer
        RunLoop.main.add(timer, forMode: .common)
    }
}

private enum UsageError: Error { case unavailable }

struct UsageSnapshot: Decodable {
    let snapshot_id: String
    let generated_at: String
    var collection_checked_at: String? = nil
    var usage_source: String? = nil
    let source_status: String
    let currency: String
    let priced_coverage: Double
    let breakdown: [UsageBreakdown]
    let series_breakdown: String?
    let series_groups: [UsageBreakdown]?
    let filter_options: UsageFilterOptions
    let stats: UsageStats
    var comparison: HelperComparison? = nil
    var generatedDate: Date { ISO8601DateFormatter().date(from: generated_at) ?? ISO8601DateFormatter.withFractional.date(from: generated_at) ?? .distantPast }
    var isFresh: Bool {
        Date().timeIntervalSince(collection_checked_at.flatMap(fullParseDate) ?? generatedDate) <= 300
    }
}

struct UsageFilterOptions: Decodable {
    let projects: [String]
    let models: [String]
    let model_last_used_at: [String: String?]?
}

struct UsageBreakdown: Decodable, Identifiable {
    let key: String
    let label: String
    let tokens: Double
    var id: String { key }
}

struct UsageStats: Decodable {
    let total_tokens: Double
    let estimated_cost: Double?
    let pricing_coverage: Double?
    let cost_partial: Bool?
    let incomplete_sessions: Int
}

@MainActor
final class RetainedFullWebView: NSObject, ObservableObject, WKScriptMessageHandler {
    let view: WKWebView
    private var opened = false
    weak var coordinator: UsageCoordinator?

    override init() {
        let controller = WKUserContentController()
        let configuration = WKWebViewConfiguration()
        configuration.userContentController = controller
        view = WKWebView(frame: .zero, configuration: configuration)
        super.init()
        controller.add(self, name: "usageInsights")
        view.navigationDelegate = self
    }

    func prepare() async -> Bool {
        let readiness = productOrigin.appending(path: "/api/v1/readiness")
        do {
            let (_, response) = try await URLSession.shared.data(from: readiness)
            guard (response as? HTTPURLResponse)?.statusCode == 200 else { return false }
            if !opened {
                var components = URLComponents(url: productOrigin, resolvingAgainstBaseURL: false)!
                components.queryItems = [URLQueryItem(name: "nativeBridge", value: "1")]
                view.load(URLRequest(url: components.url!))
                opened = true
            }
            return true
        } catch { return false }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let frame = message.frameInfo as WKFrameInfo? else { return }
        coordinator?.acceptBridgeMessage(message.body, frame: frame)
    }

    func dispatchSnapshotUpdated(background: Bool) {
        view.evaluateJavaScript("window.dispatchEvent(new CustomEvent('usage-insights-snapshot-updated',{detail:{background:\(background)}}))")
    }
    func dispatchPalette(_ palette: [String: [String: String]]) {
        guard let data = try? JSONSerialization.data(withJSONObject: palette), let json = String(data: data, encoding: .utf8) else { return }
        view.evaluateJavaScript("window.dispatchEvent(new CustomEvent('usage-insights-palette',{detail:\(json)}))")
    }
    func dispatchRefreshFailed(_ message: String, background: Bool) {
        let data = try? JSONSerialization.data(withJSONObject: ["message": message, "background": background])
        let json = data.flatMap { String(data: $0, encoding: .utf8) } ?? "{}"
        view.evaluateJavaScript("window.dispatchEvent(new CustomEvent('usage-insights-refresh-failed',{detail:\(json)}))")
    }
}

extension RetainedFullWebView: WKNavigationDelegate {
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) { coordinator?.publishPalette() }
    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url, url.scheme == "http", url.host == "127.0.0.1", url.port == 8765 else { decisionHandler(.cancel); return }
        decisionHandler(.allow)
    }
}

private struct FullWindowContent: View {
    let webView: WKWebView
    var body: some View { WebViewHost(webView: webView).ignoresSafeArea() }
}
private struct WebViewHost: NSViewRepresentable {
    let webView: WKWebView
    func makeNSView(context: Context) -> WKWebView { webView }
    func updateNSView(_ nsView: WKWebView, context: Context) {}
}

/// Keep the hosting controller and its scroll views alive while Compact is shown.
@MainActor
final class NativeFullWindowPresenter: NSObject {
    private var window: NSWindow?
    private let activate: @MainActor () -> Void
    private let present: @MainActor (NSWindow) -> Void
    private let hide: @MainActor (NSWindow) -> Void
    private let setActivationPolicy: @MainActor (NSApplication.ActivationPolicy) -> Void

    init(activate: @escaping @MainActor () -> Void = { NSApp.activate(ignoringOtherApps: true) },
         present: @escaping @MainActor (NSWindow) -> Void = { window in
             if window.isMiniaturized { window.deminiaturize(nil) }
             window.makeKeyAndOrderFront(nil)
         },
         hide: @escaping @MainActor (NSWindow) -> Void = { $0.orderOut(nil) },
         setActivationPolicy: @escaping @MainActor (NSApplication.ActivationPolicy) -> Void = { policy in
             if NSApp.activationPolicy() != policy { NSApp.setActivationPolicy(policy) }
             if policy == .regular { applyRunfacetApplicationIcon() }
         }) {
        self.activate = activate
        self.present = present
        self.hide = hide
        self.setActivationPolicy = setActivationPolicy
    }

    func open(makeWindow: () -> NSWindow) {
        let fullWindow = window ?? makeWindow()
        if window == nil {
            window = fullWindow
            NotificationCenter.default.addObserver(self, selector: #selector(windowWillClose),
                                                    name: NSWindow.willCloseNotification, object: fullWindow)
        }
        setActivationPolicy(.regular)
        activate()
        present(fullWindow)
    }

    func switchToCompact(showCompact: () -> Void) {
        guard let window else { return }
        hide(window)
        setActivationPolicy(.accessory)
        showCompact()
    }

    @objc private func windowWillClose(_ notification: Notification) {
        NotificationCenter.default.removeObserver(self, name: NSWindow.willCloseNotification, object: window)
        window = nil
        setActivationPolicy(.accessory)
    }
}

struct NativeWindowAttachment: NSViewRepresentable {
    var hidesWindowControls: Bool? = nil
    let attach: (NSWindow) -> Void
    func makeNSView(context: Context) -> Attachment { Attachment(attach: configure) }
    func updateNSView(_ view: Attachment, context: Context) {
        view.attach = configure
        if let window = view.window { configure(window) }
    }
    private func configure(_ window: NSWindow) {
        attach(window)
        if let hidesWindowControls {
            (window as? NativeFullWindow)?.setWindowControlsHidden(hidesWindowControls)
        }
    }
    final class Attachment: NSView {
        var attach: (NSWindow) -> Void
        init(attach: @escaping (NSWindow) -> Void) { self.attach = attach; super.init(frame: .zero) }
        required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }
        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            if let window { attach(window) }
        }
    }
}

@MainActor
func makeNativeFullWindow(size: NSSize) -> NSWindow {
    let window = NativeFullWindow(contentRect: NSRect(origin: .zero, size: size),
                                  styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
                                  backing: .buffered, defer: false)
    window.title = RunfacetBrand.name
    window.titleVisibility = .hidden
    window.titlebarAppearsTransparent = true
    window.isReleasedWhenClosed = false
    return window
}

final class NativeFullWindow: NSWindow {
    fileprivate static let windowControls: [NSWindow.ButtonType] = [.closeButton, .miniaturizeButton, .zoomButton]
    private var frameBeforeMaximizing: NSRect?

    func setWindowControlsHidden(_ hidden: Bool) {
        for type in Self.windowControls {
            if let button = standardWindowButton(type), button.isHidden != hidden {
                button.isHidden = hidden
            }
        }
    }

    func toggleMaximized() {
        guard !styleMask.contains(.fullScreen) else { return }
        let animated = !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        if let previousFrame = frameBeforeMaximizing {
            frameBeforeMaximizing = nil
            setFrame(previousFrame, display: true, animate: animated)
        } else if let visibleFrame = screen?.visibleFrame, frame != visibleFrame {
            frameBeforeMaximizing = frame
            setFrame(visibleFrame, display: true, animate: animated)
        }
    }
}

struct NativeTitlebarDragRegion: NSViewRepresentable {
    func makeNSView(context: Context) -> DragView { DragView() }
    func updateNSView(_ nsView: DragView, context: Context) {}

    final class DragView: NSView {
        override func hitTest(_ point: NSPoint) -> NSView? {
            guard let window, !window.styleMask.contains(.fullScreen), let superview,
                  let hit = super.hitTest(point) else { return nil }
            let windowPoint = superview.convert(point, to: nil)
            let onWindowControl = NativeFullWindow.windowControls.compactMap { window.standardWindowButton($0) }.contains { button in
                !button.isHiddenOrHasHiddenAncestor && button.bounds.contains(button.convert(windowPoint, from: nil))
            }
            return onWindowControl ? nil : hit
        }

        override func mouseDown(with event: NSEvent) {
            guard let window = window as? NativeFullWindow, !window.styleMask.contains(.fullScreen) else { return }
            if event.clickCount == 2 {
                window.toggleMaximized()
            } else if event.clickCount == 1 {
                window.performDrag(with: event)
            }
        }
    }
}

@main
enum RunfacetEntryPoint {
    @MainActor
    static func main() {
        if CommandLine.arguments.dropFirst().first == "--collect-codex-usage-limits" {
            guard let store = UsageLimitHistoryStore.local() else { exit(1) }
            do {
                try store.collect(using: .local())
            } catch {
                // launchd can report a storage failure without logging account data.
                exit(1)
            }
        } else {
            AgentUsageInsightsMenuBar.main()
        }
    }
}

struct AgentUsageInsightsMenuBar: App {
    @StateObject private var coordinator = UsageCoordinator()
    @NSApplicationDelegateAdaptor(AccessoryAppDelegate.self) private var appDelegate
    init() {
        let collection = (Bundle.main.object(forInfoDictionaryKey: "AUICollectionHelper") as? Bool) == true
        let readOnly = !collection && (Bundle.main.object(forInfoDictionaryKey: "AUIReadOnlyHelper") as? Bool) == true
        let configIndex = CommandLine.arguments.firstIndex(of: "--read-only-config")
        let config = configIndex.flatMap { index in
            index + 1 < CommandLine.arguments.count ? URL(fileURLWithPath: CommandLine.arguments[index + 1]) : nil
        }
        let installedConfigDirectory = readOnly && (Bundle.main.object(forInfoDictionaryKey: "AUIInstalledReadOnlyConfig") as? Bool) == true
            ? FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first?
                .appending(path: "Agent Usage Insights/Native Read Only", directoryHint: .isDirectory)
            : nil
        let defaultConfig = (installedConfigDirectory ?? Bundle.main.bundleURL.deletingLastPathComponent())
            .appendingPathComponent("read-only-config.json")
        let existingConfig = config ?? (FileManager.default.fileExists(atPath: defaultConfig.path) ? defaultConfig : nil)
        let managed = ManagedHookLocation.bundled(externalConfig: existingConfig)
        let syntheticHelper = collection || (Bundle.main.object(forInfoDictionaryKey: "AUISyntheticHelper") as? Bool) == true || readOnly
            ? SyntheticCompactHelper(root: Bundle.main.bundleURL.appendingPathComponent("Contents/Resources/SyntheticHelper"), readOnly: readOnly || collection, config: collection || managed != nil ? nil : config ?? (readOnly ? defaultConfig : nil))
            : nil
        let instance = UsageCoordinator(syntheticHelper: syntheticHelper, collectionMode: collection, managedHook: managed)
        if syntheticHelper == nil { instance.web.coordinator = instance }
        appDelegate.coordinator = instance
        _coordinator = StateObject(wrappedValue: instance)
        if instance.isSyntheticHelper && CommandLine.arguments.contains("--verify-synthetic-helper") {
            Task { await verifySyntheticHelper(instance) }
        }
    }
    var body: some Scene {
        MenuBarExtra(isInserted: .constant(!coordinator.isReadOnlyHelper)) { CompactView(coordinator: coordinator) } label: {
            let label = coordinator.snapshot.map { "\(shortNumber($0.stats.total_tokens)) · \(coordinator.displayedPeriod)" } ?? "Usage"
            Label {
                Text(coordinator.isCollectionMode ? "Usage \(label)" : coordinator.isReadOnlyHelper ? "Read Only \(label)" : coordinator.isSyntheticHelper ? "Synthetic \(label)" : label)
            } icon: {
                Image(nsImage: RunfacetBrand.menuBarIcon)
            }
        }.menuBarExtraStyle(.window)
        Window("\(RunfacetBrand.name) · Full View", id: "full") {
            if !coordinator.isSyntheticHelper && !coordinator.isCollectionMode {
                FullWindowContent(webView: coordinator.web.view).frame(minWidth: 900, minHeight: 600)
            }
        }.defaultSize(width: 1280, height: 820)
            .commands { NativeRunfacetCommands(delegate: appDelegate, isNative: coordinator.isReadOnlyHelper) }
    }
}

private struct NativeRunfacetCommands: Commands {
    let delegate: AccessoryAppDelegate
    let isNative: Bool

    var body: some Commands {
        CommandGroup(replacing: .appInfo) {
            if isNative {
                Button("About Runfacet", action: delegate.openAbout)
                Button("Release Notes", action: delegate.openReleaseNotes)
            } else {
                Button("About Runfacet") { NSApp.orderFrontStandardAboutPanel(nil) }
            }
        }
        CommandGroup(after: .appSettings) {
            if isNative {
                Button("Settings…", action: delegate.openSettings).keyboardShortcut(",", modifiers: .command)
            }
        }
        CommandGroup(after: .toolbar) {
            if isNative {
                Button("Refresh Usage", action: delegate.refreshUsage).keyboardShortcut("r", modifiers: .command)
            }
        }
        CommandGroup(replacing: .help) {
            if isNative {
                Button("Runfacet Help", action: delegate.openFAQ)
            } else {
                Button("Runfacet Help") { NSApp.showHelp(nil) }
            }
        }
    }
}

@MainActor
private func applyRunfacetApplicationIcon() {
    // Keep the system-selected appearance when the bundle includes an Icon Composer icon.
    guard Bundle.main.object(forInfoDictionaryKey: "CFBundleIconName") == nil else { return }
    let bundledIcon = Bundle.main.url(forResource: "Runfacet", withExtension: "icns")
        .flatMap { NSImage(contentsOf: $0) }
    NSApp.applicationIconImage = bundledIcon ?? RunfacetBrand.logo
}

func compactPopoverFrame(_ frame: NSRect, within display: NSRect) -> NSRect {
    // Leave room for the popover shadow when a neighboring display shares this edge.
    let padding = min(12, max(0, (display.width - frame.width) / 2))
    let minX = display.minX + padding
    let maxX = max(minX, display.maxX - padding - frame.width)
    var result = frame
    result.origin.x = min(max(frame.minX, minX), maxX)
    return result
}

@MainActor
private final class AccessoryAppDelegate: NSObject, NSApplicationDelegate, NSPopoverDelegate {
    weak var coordinator: UsageCoordinator?
    private let fullWindow = NativeFullWindowPresenter()
    private let presentationLog = Logger(subsystem: "ai.exaedge.runfacet", category: "window-presentation")
    private var statusItem: NSStatusItem?
    private var compactPopover: NSPopover?
    private var sourcesWindow: NSWindow?
    private var terminationStarted = false
    private var launchedInBackground = false

    func applicationWillFinishLaunching(_ notification: Notification) {
        launchedInBackground = Self.isBackgroundLaunchEvent
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        applyRunfacetApplicationIcon()
        guard let coordinator, coordinator.isReadOnlyHelper else { return }
        installCompact(for: coordinator)
        coordinator.start()
        guard !launchedInBackground, !Self.isBackgroundLaunchEvent,
              !CommandLine.arguments.contains("--compact") else { return }
        DispatchQueue.main.async { [weak self] in self?.openFull() }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        guard coordinator?.isReadOnlyHelper == true else { return true }
        openFull()
        return false
    }

    private static var isBackgroundLaunchEvent: Bool {
        guard let event = NSAppleEventManager.shared().currentAppleEvent,
              event.eventID == AEEventID(kAEOpenApplication) else { return false }
        return event.paramDescriptor(forKeyword: AEKeyword(keyAELaunchedAsLogInItem)) != nil
            || event.paramDescriptor(forKeyword: AEKeyword(keyAELaunchedAsServiceItem)) != nil
    }

    private func installCompact(for coordinator: UsageCoordinator) {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        item.button?.image = RunfacetBrand.menuBarIcon
        item.button?.toolTip = RunfacetBrand.name
        item.button?.setAccessibilityLabel(RunfacetBrand.name)
        item.button?.target = self
        item.button?.action = #selector(toggleCompact)
        statusItem = item

        let popover = NSPopover()
        popover.behavior = .transient
        popover.delegate = self
        let controller = NSHostingController(rootView: CompactView(
            coordinator: coordinator,
            openNativeFull: { [weak self] in
                self?.presentationLog.info("Open Full View selected in Compact")
                self?.openFull()
            },
            openNativeSources: { [weak self] in self?.openSources() },
            openNativeHelp: { [weak self] in self?.openFAQ() },
            openNativeSettings: { [weak self] in self?.openSettings() }
        ))
        controller.sizingOptions.insert(.preferredContentSize)
        popover.contentViewController = controller
        compactPopover = popover
    }

    @objc private func toggleCompact() {
        if compactPopover?.isShown == true { compactPopover?.close() }
        else { showCompact() }
    }

    private func showCompact() {
        guard let button = statusItem?.button, let compactPopover, !compactPopover.isShown,
              let controller = compactPopover.contentViewController else { return }
        compactPopover.contentSize = controller.view.fittingSize
        compactPopover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
        fitCompactToStatusDisplay()
    }

    func popoverDidShow(_ notification: Notification) {
        DispatchQueue.main.async { [weak self] in
            guard let self, self.compactPopover?.isShown == true else { return }
            if self.fitCompactToStatusDisplay() {
                self.presentationLog.info("Compact shown within display width")
            } else {
                self.presentationLog.info("Compact shown; display width unverified")
            }
        }
    }

    @discardableResult
    private func fitCompactToStatusDisplay() -> Bool {
        let statusWindow = statusItem?.button?.window
        // AppKit can display the status item on a different screen from its backing window.
        guard let window = compactPopover?.contentViewController?.view.window, window !== statusWindow,
              let display = (window.screen ?? statusWindow?.screen)?.visibleFrame else { return false }
        let fitted = compactPopoverFrame(window.frame, within: display)
        if fitted != window.frame { window.setFrame(fitted, display: true) }
        return window.frame.minX >= display.minX && window.frame.maxX <= display.maxX
    }

    fileprivate func openAbout() { openAboutSection(.about) }
    fileprivate func openSettings() { openFull(); coordinator?.nativeFull?.destination = "Settings" }
    fileprivate func openFAQ() { openAboutSection(.faq) }
    fileprivate func openReleaseNotes() { openAboutSection(.releaseNotes) }
    fileprivate func refreshUsage() { coordinator?.nativeFull?.refresh() }

    private func openAboutSection(_ section: NativeAboutSection) {
        // AppKit restores the menu's original key window after its action.
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            self.coordinator?.nativeFull?.showAbout(section)
            self.openFull()
        }
    }

    private func openFull() {
        guard let coordinator, let model = coordinator.nativeFull else { return }
        compactPopover?.close()
        fullWindow.open {
            let size = NSSize(width: 1280, height: 820)
            let window = makeNativeFullWindow(size: size)
            let titlebarInset = window.frame.height - window.contentLayoutRect.height
            let view = NativeFullView(model: model, coordinator: coordinator, switchToCompact: { [weak self] in
                guard let self else { return }
                model.close()
                self.fullWindow.switchToCompact { self.showCompact() }
            }, toggleFullScreen: { [weak window] in
                window?.toggleFullScreen(nil)
            }, titlebarInset: titlebarInset)
            .frame(minWidth: 1000, minHeight: 650)
            .ignoresSafeArea(.container, edges: .top)
            window.contentViewController = NSHostingController(rootView: view)
            window.contentMinSize = NSSize(width: 1000, height: 650)
            window.setContentSize(size)
            window.center()
            return window
        }
        model.open()
    }

    private func openSources() {
        compactPopover?.close()
        if sourcesWindow == nil {
            let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 520, height: 360),
                                  styleMask: [.titled, .closable, .resizable], backing: .buffered, defer: false)
            window.title = "\(RunfacetBrand.name) · Sources"
            window.isReleasedWhenClosed = false
            if let owner = coordinator?.collectionOwner {
                window.contentViewController = NSHostingController(rootView: NativeSourceSetupView(owner: owner))
            } else {
                window.contentViewController = NSHostingController(rootView: Text("Collection setup unavailable.").padding())
            }
            window.setContentSize(NSSize(width: 520, height: 360))
            window.center()
            sourcesWindow = window
        }
        NSApp.activate(ignoringOtherApps: true)
        sourcesWindow?.makeKeyAndOrderFront(nil)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let coordinator, coordinator.isCollectionMode else { return .terminateNow }
        if !terminationStarted {
            terminationStarted = true
            Task { await coordinator.terminateCollection(); sender.reply(toApplicationShouldTerminate: true) }
        }
        return .terminateLater
    }
}

@MainActor
private func verifySyntheticHelper(_ coordinator: UsageCoordinator) async {
    for _ in 0..<100 where NSApp?.isRunning != true {
        try? await Task.sleep(for: .milliseconds(20))
    }
    let loaded = await coordinator.loadSyntheticSnapshot(.snapshot)
    let before = coordinator.snapshot
    let crashed = !(await coordinator.loadSyntheticSnapshot(.crash))
    let retained = before != nil && before?.snapshot_id == coordinator.snapshot?.snapshot_id
    let failureStatus = coordinator.status
    let survived = NSApp?.isRunning == true && !coordinator.refreshing
    let recovered = await coordinator.loadSyntheticSnapshot(.snapshot)
    guard loaded, crashed, retained, failureStatus == "Stale · helper unavailable", survived,
          recovered, coordinator.status == "Current", let before else {
        NSLog("Synthetic verification failed: loaded=%@ crashed=%@ retained=%@ status=%@ survived=%@ recovered=%@ finalStatus=%@",
              String(loaded), String(crashed), String(retained), failureStatus, String(survived), String(recovered), coordinator.status)
        exit(1)
    }
    print("Compact running; retained \(before.stats.total_tokens) tokens after helper crash; showed '\(failureStatus)'; recovered on refresh")
    exit(0)
}

private final class CompactWindowReference: ObservableObject {
    weak var window: NSWindow?
}

struct CompactView: View {
    @ObservedObject var coordinator: UsageCoordinator
    @Environment(\.openWindow) private var openWindow
    var openNativeFull: (() -> Void)? = nil
    var openNativeSources: (() -> Void)? = nil
    var openNativeHelp: (() -> Void)? = nil
    var openNativeSettings: (() -> Void)? = nil
    @StateObject private var compactWindow = CompactWindowReference()
    @AppStorage("runfacet.full.language") private var language = FullLanguage.system
    private var display = RunfacetDisplay()
    private var palette: RunfacetPalette { display.palette }

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(alignment: .center, spacing: 8) {
                Image(nsImage: RunfacetBrand.logo)
                    .resizable().scaledToFit().frame(width: 30, height: 30)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 3) {
                    Text(RunfacetBrand.name).font(.system(size: 18, weight: .semibold))
                        .accessibilityAddTraits(.isHeader)
                    Text(verbatim: language.text(RunfacetBrand.tagline))
                        .font(.caption).foregroundStyle(palette.muted)
                }
                Spacer()
                if let openNativeSources, coordinator.isCollectionMode {
                    Button(action: openNativeSources) {
                        Image(systemName: "gearshape")
                    }.buttonStyle(NativeActionButtonStyle(compact: true))
                        .accessibilityLabel("Sources").help("Manage sources")
                }
                moreMenu
            }
            if !coordinator.isSyntheticHelper || coordinator.isReadOnlyHelper {
                HStack(alignment: .top, spacing: 12) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Period").font(.caption).foregroundStyle(.secondary)
                        NativeChoiceMenu(title: "Period", selection: $coordinator.period,
                            options: ["3h", "12h", "24h", "3d"].map { ($0, $0) }, compact: true)
                    }.frame(width: 72)
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Breakdown").font(.caption).foregroundStyle(.secondary)
                        HStack(spacing: 6) {
                            ForEach(CompactDimension.allCases, id: \.rawValue) { dimension in
                                let active = coordinator.dimension == dimension.rawValue
                                Button(dimensionName(dimension.rawValue)) { coordinator.dimension = dimension.rawValue }
                                    .buttonStyle(NativeActionButtonStyle(primary: active, compact: true))
                                    .accessibilityAddTraits(active ? .isSelected : [])
                            }
                        }.accessibilityElement(children: .contain).accessibilityLabel("Breakdown")
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            HStack {
                Circle().fill(coordinator.status == "Current" ? .green : .orange).frame(width: 8, height: 8)
                Text(coordinator.status).font(.caption).lineLimit(1)
            }.frame(height: 16)
            if coordinator.isInitialReading { ProgressView("Reading usage data…").controlSize(.small) }
            if let snapshot = coordinator.snapshot {
                HStack(alignment: .top, spacing: 20) {
                    VStack(alignment: .leading) {
                        Text(shortNumber(snapshot.stats.total_tokens)).font(.system(size: 30, weight: .semibold)).monospacedDigit()
                        Text("Tokens").foregroundStyle(palette.muted)
                    }
                    Rectangle().fill(palette.border).frame(width: 1, height: 58).accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 5) {
                        Text(costText(snapshot)).font(.system(size: 30, weight: .semibold)).monospacedDigit().lineLimit(1).minimumScaleFactor(0.8)
                        Text("Estimated cost").foregroundStyle(palette.muted)
                        Text(costCoverage(snapshot)).font(.caption).foregroundStyle(palette.muted)
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(14)
                .background(palette.window, in: RoundedRectangle(cornerRadius: palette.radius))
                .overlay {
                    RoundedRectangle(cornerRadius: palette.radius).strokeBorder(palette.border).allowsHitTesting(false)
                }
                Divider()
                VStack(alignment: .leading, spacing: 4) {
                    Text("Top 3 by \(dimensionName(coordinator.displayedDimension))").font(.headline)
                }
                let rows = topBreakdownRows(snapshot.breakdown)
                ForEach(rows) { item in
                    HStack { Circle().fill(coordinator.color(for: item)).frame(width: 10, height: 10); Text(item.label).lineLimit(1); Spacer(minLength: 12); Text(shortNumber(item.tokens)).monospacedDigit().frame(width: 62, alignment: .trailing) }
                }
                if rows.isEmpty { Text("No usage recorded for this period.").font(.caption).foregroundStyle(.secondary) }
                Divider()
                Text("Last saved \(fullLocalDateTime(snapshot.generated_at, region: .autoupdatingCurrent, includeZone: true))")
                    .font(.caption).foregroundStyle(.secondary).monospacedDigit().lineLimit(1)
                    .frame(maxWidth: .infinity, alignment: .leading).frame(height: 16)
                compactActions
                if snapshot.stats.incomplete_sessions > 0 { Text("Partial coverage · \(snapshot.stats.incomplete_sessions) incomplete sessions").font(.caption).foregroundStyle(.orange) }
            } else if coordinator.isReadOnlyHelper {
                compactActions
            } else if coordinator.isSyntheticHelper {
                Button("Refresh") { coordinator.refresh() }.disabled(coordinator.refreshing)
            } else { Text("Snapshot unavailable. The menu-bar utility remains available; check the local service.").font(.callout).fixedSize(horizontal: false, vertical: true) }
            Divider()
            HStack {
                Spacer()
                Button("Quit") { NSApp.terminate(nil) }
                    .buttonStyle(NativeActionButtonStyle(compact: true))
                    .accessibilityLabel("Quit \(RunfacetBrand.name)")
                    .help("Quit \(RunfacetBrand.name)")
            }
        }.padding(20).frame(width: 420)
            .foregroundStyle(palette.text).tint(palette.link).background(palette.content)
            .environment(\.runfacetPalette, palette)
            .background(NativeWindowAttachment {
                compactWindow.window = $0
                display.applyAppearance(to: $0)
            })
            .task {
                // The accessory delegate starts the native reader for the life of the app.
                if !coordinator.isReadOnlyHelper { coordinator.start() }
            }
    }

    @ViewBuilder private var moreMenu: some View {
        if let openNativeHelp, let openNativeSettings {
            Menu {
                Button("Runfacet Help", action: openNativeHelp)
                Button("Settings…", action: openNativeSettings)
            } label: {
                Image(systemName: "ellipsis")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(palette.text)
                    .frame(width: 34, height: NativeTheme.compactControlHeight)
                    .background(palette.soft, in: RoundedRectangle(cornerRadius: palette.radius / 2))
                    .overlay(RoundedRectangle(cornerRadius: palette.radius / 2).strokeBorder(palette.border))
                    .contentShape(.interaction, Rectangle())
            }
            .menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden)
            .fixedSize()
            .accessibilityLabel("More").help("More")
        }
    }
    private var compactActions: some View {
                HStack(spacing: 12) {
                    Button {
                        coordinator.refresh()
                    } label: {
                        Label(coordinator.refreshing ? "Refreshing…" : "Refresh", systemImage: "arrow.clockwise")
                            .lineLimit(1).frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                    .buttonStyle(NativeActionButtonStyle()).frame(width: 184, height: 36).disabled(coordinator.refreshing)
                    .contextMenu {
                        if coordinator.isReadOnlyHelper {
                            if !coordinator.isCollectionMode { Button("Simulate Helper Crash") { coordinator.requestReadOnly(manual: true, crash: true) } }
                            Divider()
                            Text("Refresh interval")
                            ForEach(["live", "manual", "30s", "1m", "5m"], id: \.self) { interval in
                                Button {
                                    coordinator.setHelperRefreshInterval(interval)
                                } label: {
                                    Label(interval == "live" ? "Live" : interval == "manual" ? "Manual" : interval,
                                          systemImage: coordinator.refreshInterval == interval ? "checkmark" : "clock")
                                }
                            }
                        }
                    }
                    if coordinator.isSyntheticHelper && !coordinator.isReadOnlyHelper {
                        Button {
                            Task { await coordinator.loadSyntheticSnapshot(.crash) }
                        } label: {
                            Text("Simulate Helper Crash").lineLimit(1).frame(maxWidth: .infinity, maxHeight: .infinity)
                        }
                        .buttonStyle(NativeActionButtonStyle()).frame(width: 184, height: 36).disabled(coordinator.refreshing)
                    } else {
                        Button {
                            if let openNativeFull {
                                openNativeFull()
                            } else {
                                Task {
                                    if await coordinator.prepareFull() {
                                        compactWindow.window?.orderOut(nil)
                                        openWindow(id: "full")
                                    }
                                }
                            }
                        } label: {
                            Label("Open Full View", systemImage: "arrow.up.forward.square").lineLimit(1).frame(maxWidth: .infinity, maxHeight: .infinity)
                        }
                        .buttonStyle(NativeActionButtonStyle(primary: true)).frame(width: 184, height: 36)
                    }
                }
    }

}

private func topBreakdownRows(_ rows: [UsageBreakdown]) -> [UsageBreakdown] {
    Array(rows.sorted { lhs, rhs in
        if lhs.tokens == rhs.tokens { return lhs.label < rhs.label }
        return lhs.tokens > rhs.tokens
    }.prefix(3))
}

func compactBarFraction(_ tokens: Double, rows: [UsageBreakdown]) -> Double {
    let maximum = rows.map(\.tokens).max() ?? 0
    guard maximum > 0 else { return 0 }
    return min(max(tokens / maximum, 0), 1)
}

func shortNumber(_ value: Double) -> String {
    if value >= 1_000_000_000 { return String(format: "%.1fB", value / 1_000_000_000) }
    if value >= 1_000_000 { return String(format: "%.1fM", value / 1_000_000) }
    if value >= 1_000 { return String(format: "%.1fK", value / 1_000) }
    return Int(value).formatted()
}
func costText(_ snapshot: UsageSnapshot) -> String { guard let value = snapshot.stats.estimated_cost, (snapshot.stats.pricing_coverage ?? snapshot.priced_coverage) > 0 else { return "Unavailable" }; return value.formatted(.currency(code: snapshot.currency)) }
func costCoverage(_ snapshot: UsageSnapshot) -> String { let coverage = snapshot.stats.pricing_coverage ?? snapshot.priced_coverage; if coverage <= 0 { return "Cost unavailable · no priced tokens" }; return coverage < 1 || snapshot.stats.cost_partial == true ? "Partial coverage · \(Int(coverage * 100))% priced" : "Complete pricing coverage" }
private extension ISO8601DateFormatter {
    static let withFractional: ISO8601DateFormatter = { let f = ISO8601DateFormatter(); f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]; return f }()
}
private func dimensionName(_ key: String) -> String { key == "model_reasoning" ? "Model × Effort" : key == "model" ? "Model" : "Project" }
private extension UsageCoordinator {
    func modelColors(for snapshot: UsageSnapshot) -> [String: String] {
        let palette = ["#7657e8", "#0f8a78", "#b45309", "#be3c6d", "#2563b8", "#6d5f31", "#7c3aed"]
        let key = "aui.model-colors.v1"
        let stored = preferences.dictionary(forKey: key) as? [String: String] ?? [:]
        var assignments = Dictionary(stored.filter { palette.contains($0.value) }.sorted { $0.key < $1.key }.map {
            ($0.key.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(), $0.value)
        }, uniquingKeysWith: { first, _ in first })
        let dates = snapshot.filter_options.model_last_used_at ?? [:]
        func recency(_ model: String) -> (TimeInterval, String) {
            let raw = dates[model] ?? dates[model.lowercased()] ?? nil
            let time = raw.flatMap { (ISO8601DateFormatter().date(from: $0) ?? ISO8601DateFormatter.withFractional.date(from: $0))?.timeIntervalSince1970 } ?? -.greatestFiniteMagnitude
            return (time, model)
        }
        func earlier(_ lhs: (TimeInterval, String), _ rhs: (TimeInterval, String)) -> Bool { lhs.0 == rhs.0 ? lhs.1 < rhs.1 : lhs.0 < rhs.0 }
        let candidates = Array(Set(snapshot.filter_options.models.map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }.filter { !$0.isEmpty && $0 != "unknown" && assignments[$0] == nil })).map { ($0, recency($0)) }.sorted { earlier($1.1, $0.1) }
        guard !candidates.isEmpty else {
            if assignments != stored { preferences.set(assignments, forKey: key) }
            return assignments
        }
        var latest = Dictionary(uniqueKeysWithValues: palette.map { ($0, (-Double.greatestFiniteMagnitude, "")) })
        for (member, color) in assignments {
            guard let previous = latest[color] else { continue }
            let current = recency(member)
            if earlier(previous, current) { latest[color] = current }
        }
        var used = Set(assignments.values)
        for (model, rank) in candidates {
            let selected = palette.first(where: { !used.contains($0) }) ?? palette.reduce(palette[0]) { earlier(latest[$1]!, latest[$0]!) ? $1 : $0 }
            assignments[model] = selected; used.insert(selected)
            if earlier(latest[selected]!, rank) { latest[selected] = rank }
        }
        if assignments != stored { preferences.set(assignments, forKey: key) }
        return assignments
    }

    func projectColors(for snapshot: UsageSnapshot) -> [String: String] {
        let palette = ["#0f8a78", "#2563b8", "#b45309", "#be3c6d", "#7657e8", "#3f7c2f", "#b2385c", "#087e8b", "#8a5b16", "#5b5bd6"]
        var order = snapshot.series_breakdown == "project" ? (snapshot.series_groups ?? []).map(\.key) : []
        order += snapshot.breakdown.map(\.key)
        order += snapshot.filter_options.projects
        var result: [String: String] = [:]
        var used = Set<Int>()
        for project in order where result[project] == nil {
            guard used.count < palette.count else { result[project] = "#64748b"; continue }
            var hash: UInt32 = 0
            for scalar in project.unicodeScalars { hash = hash &* 31 &+ scalar.value }
            var index = Int(hash % UInt32(palette.count))
            while used.contains(index) { index = (index + 1) % palette.count }
            used.insert(index)
            result[project] = palette[index]
        }
        return result
    }
}

private extension Color {
    init(hex: String) {
        let value = UInt64(hex.dropFirst(), radix: 16) ?? 0x64748b
        self.init(.sRGB, red: Double((value >> 16) & 0xff) / 255, green: Double((value >> 8) & 0xff) / 255, blue: Double(value & 0xff) / 255, opacity: 1)
    }
}
