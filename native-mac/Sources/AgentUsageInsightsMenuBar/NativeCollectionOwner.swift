import AppKit
import Foundation
import Combine
import UniformTypeIdentifiers

enum NativeSourceKind { case sessions, metadata, pricing }

struct NativeSourceSelection: Codable, Equatable {
    var sessions: Data?
    var metadata: [Data] = []
    var pricing: Data?
    var storeName = UUID().uuidString
}

/// The UI obtains this request before showing a dialog. Confirmation applies
/// only to the exact selection/count that the user reviewed.
struct NativeSourceRemovalConfirmation: Identifiable {
    let id = UUID()
    let kind: NativeSourceKind
    fileprivate let selection: NativeSourceSelection
    let count: Int
    var title: String {
        switch kind {
        case .sessions: return "Remove sessions access?"
        case .metadata: return "Remove \(count) metadata grants?"
        case .pricing: return "Remove pricing import access?"
        }
    }
    var message: String {
        switch kind {
        case .sessions:
            return "Remove this app's sessions bookmark? Collection will stop until a sessions folder is selected. Source files and saved usage data will be kept."
        case .metadata:
            return "Remove this app's access to \(count) metadata JSON files? Source files and saved usage data will be kept. New collections will have Unknown enrichment until metadata is selected again."
        case .pricing:
            return "Remove this app's pricing import bookmark? The source file and saved pricing copies will be kept. New collections will use bundled pricing."
        }
    }
}

@MainActor protocol NativeSourcePicking {
    func choose(_ kind: NativeSourceKind) -> [URL]
}

@MainActor protocol NativeSourceBookmarking {
    func create(_ url: URL) throws -> Data
    func resolve(_ data: Data) throws -> URL
    func begin(_ url: URL) -> Bool
    func end(_ url: URL)
}

@MainActor protocol NativeCollectionStoring {
    func loadSelection() throws -> NativeSourceSelection?
    func saveSelection(_ selection: NativeSourceSelection) throws
    func lastProjection() throws -> URL?
    func storeRoot(_ selection: NativeSourceSelection) throws -> URL
    func requestConfig(_ selection: NativeSourceSelection, sessions: URL, metadata: [URL], pricing: URL?) throws -> URL
    func publish(database: URL, pricing: URL) throws -> URL
    func renewUnpublishedCandidate(_ selection: NativeSourceSelection) throws -> NativeSourceSelection
}

extension NativeCollectionStoring {
    // Existing injected stores remain source-compatible and conservative.
    func renewUnpublishedCandidate(_ selection: NativeSourceSelection) throws -> NativeSourceSelection { selection }
}

protocol NativeCollectionRunning: Sendable {
    func prepare()
    func run(config: URL) async throws -> Data
    func cancel()
}

enum NativeCollectionFailure: Error, Equatable {
    case expiredGrant, missingSessions, invalidStore, invalidReply, unavailable, oversizedOutput, exit(Int32), deadline
}

@MainActor struct NativeSourcePicker: NativeSourcePicking {
    func choose(_ kind: NativeSourceKind) -> [URL] {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = kind == .sessions
        panel.canChooseFiles = kind != .sessions
        panel.allowsMultipleSelection = kind == .metadata
        panel.canCreateDirectories = false
        panel.prompt = "Choose"
        if kind != .sessions { panel.allowedContentTypes = [.json] }
        return panel.runModal() == .OK ? panel.urls : []
    }
}

@MainActor struct NativeSourceBookmarks: NativeSourceBookmarking {
    func create(_ url: URL) throws -> Data {
        try url.bookmarkData(options: [.withSecurityScope, .securityScopeAllowOnlyReadAccess], includingResourceValuesForKeys: nil, relativeTo: nil)
    }
    func resolve(_ data: Data) throws -> URL {
        var stale = false
        let url = try URL(resolvingBookmarkData: data, options: [.withSecurityScope, .withoutUI, .withoutMounting], relativeTo: nil, bookmarkDataIsStale: &stale)
        guard !stale else { throw NativeCollectionFailure.expiredGrant }
        return url
    }
    func begin(_ url: URL) -> Bool { url.startAccessingSecurityScopedResource() }
    func end(_ url: URL) { url.stopAccessingSecurityScopedResource() }
}

/// Only bookmarks and private derived/config files live here. Source URLs are never chmod'd.
@MainActor final class NativeCollectionStorage: NativeCollectionStoring {
    let root: URL
    init(root: URL) throws {
        self.root = root.standardizedFileURL
        try directory(self.root)
        try directory(self.root.appendingPathComponent("collections"))
        try directory(self.root.appendingPathComponent("requests"))
    }
    static func applicationSupport() throws -> NativeCollectionStorage {
        let support = try FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask, appropriateFor: nil, create: true)
        let app = support.appendingPathComponent("Agent Usage Insights Native", isDirectory: true)
        if !FileManager.default.fileExists(atPath: app.path) {
            try FileManager.default.createDirectory(at: app, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        }
        return try NativeCollectionStorage(root: app.appendingPathComponent("Collection", isDirectory: true))
    }
    private func safe(_ url: URL) throws {
        guard url.isFileURL, url.standardizedFileURL.path == url.resolvingSymlinksInPath().path else { throw NativeCollectionFailure.invalidStore }
    }
    private func directory(_ url: URL) throws {
        try safe(url)
        if !FileManager.default.fileExists(atPath: url.path) {
            try FileManager.default.createDirectory(at: url, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        }
        let attrs = try FileManager.default.attributesOfItem(atPath: url.path)
        guard attrs[.type] as? FileAttributeType == .typeDirectory,
              (attrs[.ownerAccountID] as? NSNumber)?.uint32Value == getuid(),
              (attrs[.posixPermissions] as? NSNumber)?.intValue == 0o700 else { throw NativeCollectionFailure.invalidStore }
    }
    private func read<T: Decodable>(_ name: String, as: T.Type) throws -> T? {
        let path = root.appendingPathComponent(name)
        try safe(path)
        guard FileManager.default.fileExists(atPath: path.path) else { return nil }
        let attrs = try FileManager.default.attributesOfItem(atPath: path.path)
        guard attrs[.type] as? FileAttributeType == .typeRegular,
              (attrs[.ownerAccountID] as? NSNumber)?.uint32Value == getuid(),
              (attrs[.posixPermissions] as? NSNumber)?.intValue == 0o600,
              ((attrs[.size] as? NSNumber)?.intValue ?? Int.max) <= 256 * 1024 else { throw NativeCollectionFailure.invalidStore }
        return try JSONDecoder().decode(T.self, from: Data(contentsOf: path))
    }
    private func write<T: Encodable>(_ value: T, to url: URL) throws {
        try safe(url)
        let data = try JSONEncoder().encode(value)
        guard data.count <= 256 * 1024 else { throw NativeCollectionFailure.invalidStore }
        let temporary = url.deletingLastPathComponent().appendingPathComponent(".write-" + UUID().uuidString)
        guard FileManager.default.createFile(atPath: temporary.path, contents: nil, attributes: [.posixPermissions: 0o600]) else { throw NativeCollectionFailure.invalidStore }
        defer { try? FileManager.default.removeItem(at: temporary) }
        try data.write(to: temporary)
        guard rename(temporary.path, url.path) == 0 else { throw NativeCollectionFailure.invalidStore }
    }
    func loadSelection() throws -> NativeSourceSelection? {
        let result = try read("selection.json", as: NativeSourceSelection.self)
        if let result { _ = try storeRoot(result) }
        return result
    }
    func saveSelection(_ selection: NativeSourceSelection) throws { try write(selection, to: root.appendingPathComponent("selection.json")) }
    func storeRoot(_ selection: NativeSourceSelection) throws -> URL {
        guard UUID(uuidString: selection.storeName) != nil, selection.metadata.count <= 16 else { throw NativeCollectionFailure.invalidStore }
        return root.appendingPathComponent("collections").appendingPathComponent(selection.storeName, isDirectory: true)
    }
    func lastProjection() throws -> URL? {
        let value = try read("published.json", as: [String: String].self)
        guard let name = value?["config"], UUID(uuidString: name) != nil else { return nil }
        let config = root.appendingPathComponent("requests").appendingPathComponent(name + ".json")
        try safe(config)
        return FileManager.default.fileExists(atPath: config.path) ? config : nil
    }
    func requestConfig(_ selection: NativeSourceSelection, sessions: URL, metadata: [URL], pricing: URL?) throws -> URL {
        struct Request: Encodable {
            let version = 1
            let app_store_root: String
            let sessions_root: String
            let metadata_json_sources: [String]
            let pricing_import: String?
            // Null is part of the helper's exact typed schema.
            func encode(to encoder: Encoder) throws {
                var c = encoder.container(keyedBy: Keys.self)
                try c.encode(version, forKey: .version); try c.encode(app_store_root, forKey: .app_store_root)
                try c.encode(sessions_root, forKey: .sessions_root); try c.encode(metadata_json_sources, forKey: .metadata_json_sources)
                if let pricing_import { try c.encode(pricing_import, forKey: .pricing_import) } else { try c.encodeNil(forKey: .pricing_import) }
            }
            enum Keys: String, CodingKey { case version, app_store_root, sessions_root, metadata_json_sources, pricing_import }
        }
        let file = root.appendingPathComponent("requests").appendingPathComponent(UUID().uuidString + ".json")
        try write(Request(app_store_root: storeRoot(selection).path, sessions_root: sessions.path,
                          metadata_json_sources: metadata.map(\.path), pricing_import: pricing?.path), to: file)
        return file
    }
    func publish(database: URL, pricing: URL) throws -> URL {
        let name = UUID().uuidString
        let file = root.appendingPathComponent("requests").appendingPathComponent(name + ".json")
        try write(["database": database.path, "pricing_profile": pricing.path], to: file)
        try write(["config": name], to: root.appendingPathComponent("published.json"))
        return file
    }
    func renewUnpublishedCandidate(_ selection: NativeSourceSelection) throws -> NativeSourceSelection {
        let candidate = try storeRoot(selection)
        try safe(candidate)
        guard FileManager.default.fileExists(atPath: candidate.path) else { return selection }
        if let projection = try lastProjection() {
            let attrs = try FileManager.default.attributesOfItem(atPath: projection.path)
            guard attrs[.type] as? FileAttributeType == .typeRegular,
                  (attrs[.ownerAccountID] as? NSNumber)?.uint32Value == getuid(),
                  (attrs[.posixPermissions] as? NSNumber)?.intValue == 0o600,
                  ((attrs[.size] as? NSNumber)?.intValue ?? Int.max) <= 16 * 1024 else { throw NativeCollectionFailure.invalidStore }
            let config = try JSONDecoder().decode([String: String].self, from: Data(contentsOf: projection))
            guard Set(config.keys) == ["database", "pricing_profile"] else { throw NativeCollectionFailure.invalidStore }
            if config["database"] == candidate.appendingPathComponent("recent-72h.sqlite3").path {
                // A successfully published root must retain its population/cache.
                return selection
            }
        }
        // An interrupted initial marker/profile publication cannot authorize
        // adopting the existing candidate directory. Preserve it unchanged and
        // claim another new root on retry, including after application restart.
        var next = selection
        next.storeName = UUID().uuidString
        try saveSelection(next)
        return next
    }
}

/// Bounded fixed bundled command. Cancellation/deadline signal only this owned Process.
final class NativeCollectionRunner: NativeCollectionRunning, @unchecked Sendable {
    private let bundleRoot: URL
    private let timeout: TimeInterval
    private let lock = NSLock()
    private var child: Process?
    private var cancelled = false
    init(bundleRoot: URL, timeout: TimeInterval = 120) { self.bundleRoot = bundleRoot; self.timeout = timeout }
    func prepare() { lock.lock(); cancelled = false; lock.unlock() }
    func cancel() {
        lock.lock(); defer { lock.unlock() }
        cancelled = true
        if let child, child.isRunning { kill(child.processIdentifier, SIGKILL) }
    }
    func run(config: URL) async throws -> Data {
        return try await withTaskCancellationHandler {
            try await Task.detached { [self] in try runBlocking(config) }.value
        } onCancel: { self.cancel() }
    }
    private func runBlocking(_ config: URL) throws -> Data {
        let process = Process()
        process.executableURL = bundleRoot.appendingPathComponent("python/bin/python3.13")
        process.arguments = ["-I", "-B", bundleRoot.appendingPathComponent("collection_helper.py").path, "collect", config.path]
        process.environment = ["PATH": "/usr/bin:/bin", "PYTHONNOUSERSITE": "1"]
        process.standardInput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        let output = Pipe(); process.standardOutput = output
        lock.lock()
        guard !cancelled, child == nil else { lock.unlock(); throw CancellationError() }
        do { try process.run(); child = process; lock.unlock() } catch { lock.unlock(); throw error }
        let deadline = DispatchWorkItem { [weak self] in self?.killOwned(process) }
        DispatchQueue.global().asyncAfter(deadline: .now() + timeout, execute: deadline)
        defer {
            deadline.cancel()
            killOwned(process)
            process.waitUntilExit()
            try? output.fileHandleForReading.close()
            lock.lock(); child = nil; lock.unlock()
        }
        var data = Data()
        while let bytes = try output.fileHandleForReading.read(upToCount: min(4096, 16 * 1024 + 1 - data.count)), !bytes.isEmpty {
            data.append(bytes)
            guard data.count <= 16 * 1024 else { throw NativeCollectionFailure.oversizedOutput }
        }
        process.waitUntilExit()
        lock.lock(); let wasCancelled = cancelled; lock.unlock()
        if wasCancelled { throw CancellationError() }
        guard process.terminationReason == .exit else { throw NativeCollectionFailure.deadline }
        guard process.terminationStatus == 0 else { throw NativeCollectionFailure.exit(process.terminationStatus) }
        return data
    }
    private func killOwned(_ process: Process) {
        lock.lock(); defer { lock.unlock() }
        if child === process && process.isRunning { kill(process.processIdentifier, SIGKILL) }
    }
}

private final class CollectionCancellation: @unchecked Sendable {
    private let lock = NSLock()
    private var value = false
    func cancel() { lock.lock(); value = true; lock.unlock() }
    func check() throws { lock.lock(); defer { lock.unlock() }; if value { throw CancellationError() } }
}

@MainActor final class NativeCollectionOwner: ObservableObject {
    @Published private(set) var selection: NativeSourceSelection
    @Published private(set) var status = "Choose a sessions folder to collect local usage."
    @Published private(set) var isCollecting = false
    @Published private(set) var projectionConfig: URL?
    var canCollect: Bool { selection.sessions != nil }
    private let picker: NativeSourcePicking
    private let bookmarks: NativeSourceBookmarking
    private let storage: NativeCollectionStoring
    private let runner: NativeCollectionRunning
    private let provider: ReadOnlyHelperProvider
    private let onPublished: (URL) -> Void
    private var task: Task<Void, Never>?
    private var cancellation: CollectionCancellation?
    private var pending = false
    private var terminating = false
    private var revision = 0

    init(provider: ReadOnlyHelperProvider, runner: NativeCollectionRunning, storage: NativeCollectionStoring,
         picker: NativeSourcePicking? = nil, bookmarks: NativeSourceBookmarking? = nil,
         onPublished: @escaping (URL) -> Void = { _ in }) throws {
        self.provider = provider; self.runner = runner; self.storage = storage
        self.picker = picker ?? NativeSourcePicker(); self.bookmarks = bookmarks ?? NativeSourceBookmarks(); self.onPublished = onPublished
        selection = try storage.loadSelection() ?? NativeSourceSelection()
        projectionConfig = try storage.lastProjection()
        if projectionConfig != nil { status = "Saved collection available. Refresh to update." }
    }
    func chooseSessions() { choose(.sessions) }
    func addMetadata() { choose(.metadata) }
    func importPricing() { choose(.pricing) }
    func removalRequest(_ kind: NativeSourceKind) -> NativeSourceRemovalConfirmation? {
        guard !terminating else { return nil }
        let count: Int
        switch kind {
        case .sessions: count = selection.sessions == nil ? 0 : 1
        case .metadata: count = selection.metadata.count
        case .pricing: count = selection.pricing == nil ? 0 : 1
        }
        guard count > 0 else { return nil }
        return NativeSourceRemovalConfirmation(kind: kind, selection: selection, count: count)
    }
    @discardableResult func confirmRemoval(_ confirmation: NativeSourceRemovalConfirmation) -> Bool {
        guard !terminating, confirmation.selection == selection else {
            status = "Source selection changed. Review removal again."
            return false
        }
        var next = selection
        switch confirmation.kind {
        case .sessions: next.sessions = nil
        case .metadata: next.metadata = []
        case .pricing: next.pricing = nil
        }
        next.storeName = UUID().uuidString
        do {
            try storage.saveSelection(next)
            selection = next
            status = "Source access removed. Saved collection retained."
            if isCollecting {
                cancellation?.cancel()
                runner.cancel()
                pending = canCollect
            } else {
                pending = false
            }
            return true
        } catch {
            status = "Source access could not be removed. Saved selection retained."
            return false
        }
    }
    private func choose(_ kind: NativeSourceKind) {
        guard !terminating else { return }
        let urls = picker.choose(kind)
        guard !urls.isEmpty else { return }
        do {
            let data = try urls.map { try bookmarks.create($0) }
            var next = selection
            switch kind {
            case .sessions: next.sessions = data[0]
            case .metadata:
                guard next.metadata.count + data.count <= 16 else { throw NativeCollectionFailure.invalidStore }
                next.metadata += data
            case .pricing: next.pricing = data[0]
            }
            next.storeName = UUID().uuidString
            try storage.saveSelection(next)
            selection = next
            status = "Source selection saved. Start collection to update."
            if isCollecting { cancellation?.cancel(); runner.cancel(); pending = true }
        } catch { status = "Source selection unavailable. Choose the source again." }
    }
    /// Shared initial/manual/stat-differential path; no independent timer.
    func startCollection() {
        guard !terminating, canCollect else { return }
        if isCollecting { pending = true; return }
        do { selection = try storage.renewUnpublishedCandidate(selection) }
        catch { status = "Collection storage unavailable. Saved collection retained."; return }
        isCollecting = true; status = "Collecting local usage…"
        runner.prepare()
        revision += 1
        let currentRevision = revision
        let requested = selection
        let token = CollectionCancellation(); cancellation = token
        task = Task { [weak self, provider] in
            guard let self else { return }
            do {
                let data = try await provider.execute(surface: .collection, revision: currentRevision) { [weak self] in
                    try token.check()
                    guard let self else { throw CancellationError() }
                    return try await self.perform(requested, cancellation: token)
                }
                try token.check()
                guard requested == self.selection, !self.terminating else { throw CancellationError() }
                try self.accept(data, selection: requested)
            } catch is CancellationError { self.status = "Collection cancelled. Saved collection retained." }
            catch { self.status = "Collection unavailable. Saved collection retained; retry or choose sources again." }
            self.isCollecting = false; self.task = nil; self.cancellation = nil
            let again = self.pending && !self.terminating
            self.pending = false
            if again { self.startCollection() }
        }
    }
    private func perform(_ selection: NativeSourceSelection, cancellation: CollectionCancellation) async throws -> Data {
        var active: [URL] = []
        defer { for url in active.reversed() { bookmarks.end(url) } }
        func scope(_ data: Data) throws -> URL {
            try cancellation.check()
            let url = try bookmarks.resolve(data)
            guard bookmarks.begin(url) else { throw NativeCollectionFailure.expiredGrant }
            active.append(url)
            return url
        }
        guard let source = selection.sessions else { throw NativeCollectionFailure.missingSessions }
        let sessions = try scope(source)
        let metadata = try selection.metadata.map(scope)
        let pricing = try selection.pricing.map(scope)
        let config = try storage.requestConfig(selection, sessions: sessions, metadata: metadata, pricing: pricing)
        try cancellation.check()
        return try await runner.run(config: config)
    }
    private func accept(_ data: Data, selection: NativeSourceSelection) throws {
        let keys: Set<String> = ["status", "reason", "retryable", "snapshot_id", "generated_at", "scanned_files", "changed_files", "database", "pricing_profile", "pricing_source"]
        guard data.count <= 16 * 1024,
              let value = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              Set(value.keys) == keys,
              let result = value["status"] as? String, ["partial", "complete"].contains(result),
              let snapshot = value["snapshot_id"] as? String, snapshot.count == 32,
              snapshot.allSatisfy({ "0123456789abcdef".contains($0) }),
              let generated = value["generated_at"] as? String,
              validTimestamp(generated),
              let scanned = value["scanned_files"] as? Int, scanned >= 0,
              let changed = value["changed_files"] as? Int, changed >= 0, changed <= scanned,
              value["retryable"] as? Bool == false,
              ["imported", "bundled"].contains(value["pricing_source"] as? String ?? ""),
              let db = value["database"] as? String, let pricing = value["pricing_profile"] as? String else { throw NativeCollectionFailure.invalidReply }
        let root = try storage.storeRoot(selection)
        let database = root.appendingPathComponent("recent-72h.sqlite3")
        let profile = root.appendingPathComponent("pricing-profile.json")
        guard db == database.path, pricing == profile.path else { throw NativeCollectionFailure.invalidReply }
        let config = try storage.publish(database: database, pricing: profile)
        projectionConfig = config
        status = result == "partial" ? "Updated · Partial: supplemental metadata supports explicitly selected JSON only." : "Collection updated."
        onPublished(config)
    }
    private func validTimestamp(_ value: String) -> Bool {
        guard value.count <= 64 else { return false }
        let format = ISO8601DateFormatter()
        format.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return format.date(from: value) != nil
    }
    func cancel() {
        pending = false; cancellation?.cancel(); runner.cancel()
    }
    /// Await this before quitting, so the owned child is reaped and every scope is closed.
    func terminate() async {
        terminating = true; cancel()
        await task?.value
    }
}
