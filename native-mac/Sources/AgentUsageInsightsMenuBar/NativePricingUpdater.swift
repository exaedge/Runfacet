import AppKit
import CryptoKit
import Foundation

struct ManagedPricingReply: Decodable {
    struct Rate: Decodable {
        let input, cached_input, cache_write, output: Double
        var entries: [(String, Double)] {
            [("Input", input), ("Cached input", cached_input), ("Cache write", cache_write), ("Output", output)]
        }
    }
    struct Change: Decodable, Identifiable {
        let model: String
        let before: Rate?
        let after: Rate
        let preserved: Bool
        var id: String { model }
    }
    let error: String?
    let profile_version: String?
    let checked_at: String?
    let applied_at: String?
    let previous_version: String?
    let can_restore: Bool?
    let restore_token: String?
    let available: Bool?
    let review: String?
    let version: String?
    let changes: [Change]?
}

struct PricingCatalogEnvelope {
    static let maximumPayload = 1024 * 1024
    struct Signed: Decodable { let payload: Data; let signature: Data }
    struct Identity: Decodable { let sequence: Int; let next_url: String? }
    let payload: Data
    let sequence: Int
    let nextURL: URL?
    let digest: String

    init(data: Data, key: Data) throws {
        let signed = try JSONDecoder().decode(Signed.self, from: data)
        guard signed.payload.count <= Self.maximumPayload, signed.signature.count == 64,
              try Curve25519.Signing.PublicKey(rawRepresentation: key).isValidSignature(signed.signature, for: signed.payload)
        else { throw PricingCatalogError.invalidSignature }
        let identity = try JSONDecoder().decode(Identity.self, from: signed.payload)
        guard identity.sequence > 0, identity.sequence <= 9_007_199_254_740_991 else { throw PricingCatalogError.invalidCatalog }
        if let target = identity.next_url {
            guard let url = Self.endpoint(target) else { throw PricingCatalogError.invalidCatalog }
            nextURL = url
        } else { nextURL = nil }
        payload = signed.payload
        sequence = identity.sequence
        digest = SHA256.hash(data: payload).map { String(format: "%02x", $0) }.joined()
    }

    static func endpoint(_ value: String) -> URL? {
        guard let components = URLComponents(string: value), components.scheme == "https",
              let host = components.host, !host.isEmpty, components.user == nil, components.password == nil,
              components.port == nil || components.port == 443, components.query == nil, components.fragment == nil
        else { return nil }
        return components.url
    }
}

enum PricingCatalogError: Error {
    case noKey, invalidSignature, invalidCatalog, olderCatalog, unavailable
    case local(String)

    var message: String {
        switch self {
        case .noKey: return "Pricing catalog distribution is unavailable."
        case .invalidSignature: return "The pricing catalog signature could not be verified."
        case .invalidCatalog: return "The pricing catalog is invalid."
        case .olderCatalog: return "An older pricing catalog was rejected."
        case .unavailable: return "Could not check for a pricing catalog update."
        case .local(let message): return message
        }
    }
}

/// A release-asset redirect may use GitHub's CDN. A move to another host requires a signed migration URL.
private final class PricingCatalogRedirects: NSObject, URLSessionTaskDelegate {
    let originalHost: String?
    init(url: URL) { originalHost = url.host }
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
        guard let url = request.url, url.scheme == "https", url.user == nil, url.password == nil,
              url.port == nil || url.port == 443,
              url.host == originalHost || (originalHost == "github.com" && url.host == "release-assets.githubusercontent.com")
        else { completionHandler(nil); return }
        completionHandler(request)
    }
}

struct PricingCatalogTransport {
    static let defaultEndpoint = URL(string: "https://github.com/exaedge/Runfacet/releases/download/pricing-catalog-combined/catalog.json")!
    let key: Data?
    let endpoint: URL
    let fetch: (URL) async throws -> Data

    static func bundled() -> Self {
        let bundle = Bundle.main
        let encodedKey = bundle.object(forInfoDictionaryKey: "RunfacetPricingPublicKey") as? String
        let key = encodedKey.flatMap { Data(base64Encoded: $0) }.flatMap { $0.count == 32 ? $0 : nil }
        let endpoint = (bundle.object(forInfoDictionaryKey: "RunfacetPricingEndpoint") as? String)
            .flatMap(PricingCatalogEnvelope.endpoint) ?? defaultEndpoint
        // Only the isolated onboarding-test bundle accepts a fixture instead of a network request.
        if bundle.object(forInfoDictionaryKey: "AUIManagedHookTest") as? Bool == true,
           let file = bundle.object(forInfoDictionaryKey: "RunfacetPricingTestEnvelope") as? String {
            return Self(key: key, endpoint: endpoint, fetch: { _ in try Data(contentsOf: URL(fileURLWithPath: file)) })
        }
        return Self(key: key, endpoint: endpoint, fetch: Self.download)
    }

    private static func download(_ url: URL) async throws -> Data {
        let config = URLSessionConfiguration.ephemeral
        config.httpCookieStorage = nil
        config.urlCredentialStorage = nil
        config.httpShouldSetCookies = false
        config.urlCache = nil
        config.timeoutIntervalForRequest = 15
        config.timeoutIntervalForResource = 30
        let session = URLSession(configuration: config)
        defer { session.invalidateAndCancel() }
        let (bytes, response) = try await session.bytes(for: URLRequest(url: url), delegate: PricingCatalogRedirects(url: url))
        let limit = 2 * PricingCatalogEnvelope.maximumPayload
        guard let http = response as? HTTPURLResponse, http.statusCode == 200,
              response.expectedContentLength <= Int64(limit) else { throw PricingCatalogError.unavailable }
        var data = Data()
        for try await byte in bytes {
            guard data.count < limit else { throw PricingCatalogError.invalidCatalog }
            data.append(byte)
        }
        return data
    }
}

@MainActor
final class NativePricingUpdater: ObservableObject {
    static let automaticInterval: TimeInterval = 24 * 60 * 60
    private static let prefix = "runfacet.pricing."
    @Published private(set) var automaticEnabled: Bool
    @Published private(set) var busy = false
    @Published private(set) var status: ManagedPricingReply?
    @Published private(set) var review: ManagedPricingReply?
    @Published private(set) var notice: String?
    @Published private(set) var error = false
    @Published private(set) var lastChecked: Date?
    private let helper: SyntheticCompactHelper
    private let location: ManagedHookLocation
    private let transport: PricingCatalogTransport
    private let preferences: UserDefaults
    private let onChanged: () -> Void
    private var pending: PricingCatalogEnvelope?
    private var timer: Timer?
    private var wakeObserver: NSObjectProtocol?
    private var task: Task<Void, Never>?
    private var runningAutomatic = false
    private var loaded = false
    private var stopped = false
    private var suspended = false

    init(helper: SyntheticCompactHelper, location: ManagedHookLocation, preferences: UserDefaults,
         transport: PricingCatalogTransport = .bundled(), onChanged: @escaping () -> Void) {
        self.helper = helper
        self.location = location
        self.preferences = preferences
        self.transport = transport
        self.onChanged = onChanged
        automaticEnabled = preferences.bool(forKey: Self.prefix + "automatic")
        lastChecked = preferences.object(forKey: Self.prefix + "checked") as? Date
    }

    var distributionAvailable: Bool { transport.key != nil }

    func start() {
        guard wakeObserver == nil, !stopped else { return }
        wakeObserver = NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.didWakeNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.schedule() }
        }
        schedule()
    }

    func stop() {
        stopped = true
        timer?.invalidate(); timer = nil
        task?.cancel()
        if let wakeObserver { NSWorkspace.shared.notificationCenter.removeObserver(wakeObserver) }
        wakeObserver = nil
    }

    func suspend() {
        suspended = true
        timer?.invalidate(); timer = nil
        task?.cancel()
        pending = nil; review = nil; loaded = false
    }

    func resume() {
        guard suspended, !stopped else { return }
        suspended = false
        schedule()
    }

    func setAutomatic(_ enabled: Bool) {
        guard !stopped, !suspended else { return }
        automaticEnabled = enabled
        preferences.set(enabled, forKey: Self.prefix + "automatic")
        if !enabled && runningAutomatic { task?.cancel() }
        schedule()
    }

    static func nextCheck(lastAttempt: Date?, now: Date, stagger: TimeInterval) -> Date {
        guard let lastAttempt, lastAttempt <= now else { return now.addingTimeInterval(stagger) }
        return max(lastAttempt.addingTimeInterval(automaticInterval), now.addingTimeInterval(stagger))
    }

    private func schedule() {
        timer?.invalidate(); timer = nil
        guard automaticEnabled, distributionAvailable, !stopped, !suspended, !busy else { return }
        let last = preferences.object(forKey: Self.prefix + "attempted") as? Date
        let next = Self.nextCheck(lastAttempt: last, now: Date(), stagger: Double.random(in: 1...900))
        let timer = Timer(fire: next, interval: 0, repeats: false) { [weak self] _ in
            Task { @MainActor in self?.check(automatic: true) }
        }
        timer.tolerance = 60
        RunLoop.main.add(timer, forMode: .common)
        self.timer = timer
    }

    func loadStatus() {
        guard !loaded, !busy, !stopped, !suspended else { return }
        run { [self] in
            status = try await local("status")
            loaded = true
        }
    }

    func check(automatic: Bool = false) {
        guard !stopped, !suspended, !busy, !automatic || automaticEnabled else { return }
        guard let key = transport.key else { report(PricingCatalogError.noKey); return }
        timer?.invalidate(); timer = nil
        pending = nil; review = nil
        preferences.set(Date(), forKey: Self.prefix + "attempted")
        runningAutomatic = automatic
        run { [self] in
            let endpoint = (preferences.string(forKey: Self.prefix + "endpoint")).flatMap(PricingCatalogEnvelope.endpoint) ?? transport.endpoint
            let envelope = try PricingCatalogEnvelope(data: await transport.fetch(endpoint), key: key)
            try Task.checkCancellation()
            let highest = preferences.integer(forKey: Self.prefix + "sequence")
            let digest = preferences.string(forKey: Self.prefix + "digest")
            guard envelope.sequence > highest || (envelope.sequence == highest && envelope.digest == digest)
            else { throw PricingCatalogError.olderCatalog }
            let result = try await local("preview", payload: envelope.payload)
            try Task.checkCancellation()
            preferences.set(envelope.sequence, forKey: Self.prefix + "sequence")
            preferences.set(envelope.digest, forKey: Self.prefix + "digest")
            if let target = envelope.nextURL { preferences.set(target.absoluteString, forKey: Self.prefix + "endpoint") }
            let checked = Date()
            preferences.set(checked, forKey: Self.prefix + "checked")
            lastChecked = checked
            status = result
            loaded = true
            review = result.available == true ? result : nil
            pending = result.available == true ? envelope : nil
            notice = result.available == true ? "Pricing catalog update available." : "Pricing catalog is up to date."
        }
    }

    func cancelReview() {
        review = nil; pending = nil; notice = nil; error = false
    }

    func apply() {
        guard let pending, let token = review?.review, !busy, !stopped, !suspended else { return }
        run { [self] in
            status = try await local("apply", payload: pending.payload, reviewToken: token)
            try Task.checkCancellation()
            self.pending = nil; review = nil
            notice = "Pricing catalog applied."
            onChanged()
        }
    }

    func restore(token: String) {
        guard !busy, !stopped, !suspended else { return }
        run { [self] in
            status = try await local("restore", restoreToken: token)
            try Task.checkCancellation()
            pending = nil; review = nil
            notice = "Previous pricing catalog restored."
            onChanged()
        }
    }

    private func run(_ operation: @escaping @MainActor () async throws -> Void) {
        guard !busy, !stopped, !suspended else { return }
        busy = true; notice = nil; error = false
        task = Task { [weak self] in
            guard let self else { return }
            defer { busy = false; runningAutomatic = false; task = nil; schedule() }
            do { try await operation() }
            catch is CancellationError { }
            catch { if !Task.isCancelled { report(error) } }
        }
    }

    private func report(_ failure: Error) {
        error = true
        notice = (failure as? PricingCatalogError)?.message ?? PricingCatalogError.unavailable.message
    }

    private func local(_ action: String, payload: Data? = nil, reviewToken: String? = nil,
                       restoreToken: String? = nil) async throws -> ManagedPricingReply {
        var input: [String: String] = [:]
        input["payload"] = payload?.base64EncodedString()
        input["review"] = reviewToken
        input["restore_token"] = restoreToken
        let data = try JSONEncoder().encode(input)
        let result = try await helper.managedPricing(action, location: location, input: data)
        if let message = result.error { throw PricingCatalogError.local(message) }
        guard result.profile_version != nil else { throw PricingCatalogError.invalidCatalog }
        return result
    }
}
