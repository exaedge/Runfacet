import CryptoKit
import Darwin
import Foundation

struct UsageLimitWindowKey: Codable, Equatable, Sendable {
    let bucket: String
    let slot: String
    let minutes: Int?

    var isWeekly: Bool { minutes == CodexUsageLimits.Window.weeklyMinutes }

    func historyRange(endingAt now: Date) -> ClosedRange<Date> {
        let span = min(UsageLimitHistory.retention, max(3600, Double(minutes ?? 1440) * 60))
        return now.addingTimeInterval(-span)...now
    }

    func visibleHistoryRange(_ range: ClosedRange<Date>, firstObservation: Date?) -> ClosedRange<Date> {
        guard !isWeekly, let firstObservation else { return range }
        let start = min(firstObservation.addingTimeInterval(-450), range.upperBound.addingTimeInterval(-3600))
        return max(range.lowerBound, start)...range.upperBound
    }
}

struct UsageLimitHistory: Codable, Equatable, Sendable {
    static let interval: TimeInterval = 15 * 60
    static let maximumGap = interval * 1.5
    static let retention: TimeInterval = 14 * 24 * 3600

    struct Sample: Codable, Equatable, Sendable {
        struct Window: Codable, Equatable, Sendable {
            let key: UsageLimitWindowKey
            let remaining: Double
            let reset: Date?
        }
        let time: Date
        let observed: Bool
        let windows: [Window]
        let planChanged: Bool?

        func window(for key: UsageLimitWindowKey, followingWeeklySlot: Bool) -> Window? {
            if let exact = windows.first(where: { $0.key == key }) { return exact }
            guard key.isWeekly, followingWeeklySlot else { return nil }
            let weekly = windows.filter { $0.key.bucket == key.bucket && $0.key.isWeekly }
            return weekly.count == 1 ? weekly.first : nil
        }
    }

    struct Point: Identifiable, Equatable {
        let time: Date
        let remaining: Double
        let segment: Int
        var id: Date { time }
    }

    private let salt: UUID
    // Keep the previous reader's fingerprint so a rolled-back app can still read current samples.
    private var scope: Data?
    private var accountFingerprint: Data?
    private var lastPlanFingerprint: Data?
    private(set) var samples: [Sample]

    init() {
        salt = UUID()
        samples = []
    }

    func matches(_ account: UsageLimitAccount?) -> Bool {
        guard let account else { return false }
        if let accountFingerprint {
            return accountFingerprint == fingerprint([account.identifier, account.workspace])
        }
        return legacyPlan(for: account) != nil
    }

    mutating func record(_ reading: CodexUsageLimitsReading?, at date: Date) {
        var windows: [Sample.Window] = []
        var planChanged: Bool?
        if let reading, let account = reading.accountScope {
            let identity = fingerprint([account.identifier, account.workspace])
            let migratedPlan = accountFingerprint == nil ? legacyPlan(for: account) : nil
            if accountFingerprint != identity, migratedPlan == nil {
                samples.removeAll()
                lastPlanFingerprint = nil
            }
            accountFingerprint = identity
            scope = fingerprint([account.identifier, account.plan ?? "", account.workspace])

            if let migratedPlan, let previous = planFingerprint(migratedPlan) {
                lastPlanFingerprint = previous
            }
            if let plan = account.plan, let next = planFingerprint(plan) {
                if let lastPlanFingerprint, lastPlanFingerprint != next { planChanged = true }
                lastPlanFingerprint = next
            }
            windows = reading.snapshot.buckets.prefix(32).flatMap { bucket in
                [("primary", bucket.bucket.primary), ("secondary", bucket.bucket.secondary)].compactMap { slot, window in
                    guard let window, window.usedPercent.isFinite, bucket.id.utf8.count <= 128 else { return nil }
                    return Sample.Window(key: UsageLimitWindowKey(bucket: bucket.id, slot: slot,
                                                                 minutes: window.windowDurationMins),
                                         remaining: min(100, window.left), reset: window.reset)
                }
            }
        }
        samples.removeAll { $0.time < date.addingTimeInterval(-Self.retention) || $0.time >= date }
        samples.append(Sample(time: date, observed: reading?.accountScope != nil, windows: windows,
                              planChanged: planChanged))
        samples = Array(samples.suffix(14 * 24 * 4 + 1))
    }

    func points(for key: UsageLimitWindowKey, during range: ClosedRange<Date>,
                followingWeeklySlot: Bool = false) -> [Point] {
        var previousTime: Date?
        var missingWindow = false
        var segment = 0
        return samples.filter { range.contains($0.time) }.compactMap { sample in
            guard let window = sample.window(for: key, followingWeeklySlot: followingWeeklySlot) else {
                missingWindow = true
                return nil
            }
            if let previousTime,
               missingWindow || sample.time.timeIntervalSince(previousTime) > Self.maximumGap {
                segment += 1
            }
            previousTime = sample.time
            missingWindow = false
            return Point(time: sample.time, remaining: window.remaining, segment: segment)
        }
    }

    func planChanges(during range: ClosedRange<Date>) -> [Date] {
        samples.compactMap { $0.planChanged == true && range.contains($0.time) ? $0.time : nil }
    }

    private func legacyPlan(for account: UsageLimitAccount) -> String? {
        guard let scope else { return nil }
        // Old files hashed the plan with the account and workspace. Match only a verifiable
        // combination, including when the plan changed before the first upgraded collection.
        let legacyPlans = ["", "free", "go", "plus", "pro", "prolite", "promax", "team",
                           "self_serve_business_prolite", "self_serve_business_usage_based", "business",
                           "ent26", "hc_consumption", "law", "finserv", "enterprise_cbp_automation",
                           "enterprise_cbp_usage_based", "enterprise", "edu", "edu_plus", "edu_pro",
                           "sci", "sci_plus", "unknown"]
        return ([account.plan ?? ""] + legacyPlans).first {
            fingerprint([account.identifier, $0, account.workspace]) == scope
        }
    }

    private func planFingerprint(_ plan: String) -> Data? {
        guard !plan.isEmpty, plan != "unknown" else { return nil }
        return fingerprint(["plan", plan])
    }

    private func fingerprint(_ fields: [String]) -> Data {
        // Length framing avoids ambiguity between adjacent UTF-8 fields.
        let value = fields.map { "\($0.utf8.count):\($0)" }.joined()
        let key = SymmetricKey(data: Data(salt.uuidString.utf8))
        return Data(HMAC<SHA256>.authenticationCode(for: Data(value.utf8), using: key))
    }
}

struct UsageLimitHistoryStore: Sendable {
    static let serviceSuffix = ".usage-limit-history.v4"
    static let serviceLabel = "ai.exaedge.runfacet" + serviceSuffix
    let directory: URL

    static func local(bundle: Bundle = .main) -> Self? {
        if bundle.object(forInfoDictionaryKey: "AUIUsageLimitsFixture") as? Bool == true {
            return Self(directory: bundle.bundleURL.deletingLastPathComponent()
                .appendingPathComponent("usage-limit-history-fixture", isDirectory: true))
        }
        let isRunfacet = bundle.bundleIdentifier == "ai.exaedge.runfacet"
        let isInstalledReadOnly = bundle.bundleIdentifier == "ai.exaedge.agentusageinsights.read-only-helper"
            && bundle.object(forInfoDictionaryKey: "AUIInstalledReadOnlyConfig") as? Bool == true
        guard isRunfacet || isInstalledReadOnly,
              let root = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
        else { return nil }
        return Self(directory: root.appendingPathComponent("Runfacet/Codex Usage Limits", isDirectory: true))
    }

    private var file: URL { directory.appendingPathComponent("history.json") }

    func read() -> UsageLimitHistory? {
        guard let data = try? Data(contentsOf: file) else { return nil }
        return try? JSONDecoder().decode(UsageLimitHistory.self, from: data)
    }

    func collect(using client: CodexUsageLimitsClient, at now: Date? = nil) throws {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        var info = stat()
        guard lstat(directory.path, &info) == 0, info.st_mode & S_IFMT == S_IFDIR,
              info.st_uid == getuid(), info.st_mode & 0o077 == 0 else {
            throw CocoaError(.fileWriteNoPermission)
        }

        // launchd serializes its jobs. Hold the same lock through fetch and atomic
        // replacement so a simultaneous invocation cannot overwrite an observation.
        let lock = open(directory.appendingPathComponent("history.lock").path, O_CREAT | O_NOFOLLOW | O_RDWR, 0o600)
        guard lock >= 0 else { throw CocoaError(.fileWriteNoPermission) }
        defer { close(lock) }
        guard flock(lock, LOCK_EX) == 0 else { throw CocoaError(.fileWriteUnknown) }

        var history = read() ?? UsageLimitHistory()
        let reading = try? client.readFromProcess(includeAccount: true)
        history.record(reading, at: now ?? .now)

        let temp = directory.appendingPathComponent(UUID().uuidString)
        let data = try JSONEncoder().encode(history)
        guard FileManager.default.createFile(atPath: temp.path, contents: data, attributes: [.posixPermissions: 0o600]) else {
            throw CocoaError(.fileWriteUnknown)
        }
        defer { try? FileManager.default.removeItem(at: temp) }
        guard rename(temp.path, file.path) == 0 else { throw CocoaError(.fileWriteUnknown) }
    }
}
