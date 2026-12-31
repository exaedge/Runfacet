import Foundation
import Darwin

struct SyntheticCompactHelper: Sendable {
    enum Command: String, Sendable { case snapshot, crash, activity }
    enum Failure: Error, Equatable { case exit(Int32), signal(Int32), oversizedOutput, missingConfig, invalidReply, allRowsLimit, allBytesLimit }

    let root: URL
    var readOnly = false
    var config: URL? = nil

    var claudeCode = false
    var claudeAccount: String?
    var provider: ReadOnlyHelperProvider? = nil

    func snapshot(_ command: Command, query: CompactHelperQuery? = nil) async throws -> UsageSnapshot {
        var arguments: [String] = []
        var input: Data?
        if readOnly && command == .snapshot {
            guard let config else { throw Failure.missingConfig }
            arguments.append(config.path)
            if var query {
                let assignments = query.color_assignments
                query.color_assignments = nil
                let encoded = try JSONEncoder().encode(query)
                guard encoded.count <= 64 * 1024 else { throw Failure.invalidReply }
                arguments.append(String(decoding: encoded, as: UTF8.self))
                if let assignments {
                    input = try JSONEncoder().encode(assignments)
                    guard input!.count <= 128 * 1024 * 1024 else { throw Failure.oversizedOutput }
                    arguments.append("--palette-stdin")
                }
            }
        }
        let data = try await request(script: readOnly ? "read_only_helper.py" : "synthetic_helper.py",
                                     command: command, arguments: arguments, limit: 16 * 1024, surface: .compact, revision: query?.revision ?? 0, input: input)
        let snapshot = try JSONDecoder().decode(UsageSnapshot.self, from: data)
        if readOnly, command == .snapshot, let query {
            guard snapshot.comparison?.matches(query) == true else { throw Failure.invalidReply }
        }
        return snapshot
    }

    func full(_ query: FullQuery, background: Bool = false, probingSource: Bool = false) async throws -> FullSnapshot {
        guard readOnly, claudeCode || config != nil else { throw Failure.missingConfig }
        let encoded = try JSONEncoder().encode(query)
        guard encoded.count <= 64 * 1024 else { throw Failure.invalidReply }
        let data: Data
        do { data = try await request(script: "full_read_only_helper.py", command: claudeCode ? "claude-snapshot" : "snapshot",
                                     arguments: [config?.path ?? "", String(decoding: encoded, as: UTF8.self)],
                                     limit: 128 * 1024 * 1024, surface: probingSource ? .sourceSwitch : .full, background: background, revision: query.revision)
        } catch Failure.exit(3) { throw Failure.allRowsLimit }
          catch Failure.exit(4) { throw Failure.allBytesLimit }
        let result = try decodeFullStream(data, query: query)
        guard result.effective_query == query,
              result.comparison.query_revision == query.revision else { throw Failure.invalidReply }
        return result
    }

    func activity(_ scope: FullActivityScope, background: Bool, revision: Int) async throws -> FullActivitySnapshot {
        guard readOnly, claudeCode || config != nil else { throw Failure.missingConfig }
        let encoded = try JSONEncoder().encode(scope)
        guard encoded.count <= 64 * 1024 else { throw Failure.invalidReply }
        let data = try await request(script: "full_read_only_helper.py", command: claudeCode ? "claude-activity" : "activity",
                                     arguments: [config?.path ?? "", String(decoding: encoded, as: UTF8.self)],
                                     limit: 512 * 1024, surface: .activity, background: background, revision: revision)
        return try JSONDecoder().decode(FullActivitySnapshot.self, from: data)
    }

    func managedHook(_ action: String, location: ManagedHookLocation) async throws -> ManagedHookReply {
        var arguments = [location.root.path, location.codexHome.path]
        if let telemetry = location.telemetryLog { arguments.append(telemetry.path) }
        let data = try await request(script: "managed_hook.py", command: action,
                                     arguments: arguments, limit: 16 * 1024, surface: .collection)
        return try JSONDecoder().decode(ManagedHookReply.self, from: data)
    }

    func managedPricing(_ action: String, location: ManagedHookLocation, input: Data? = nil) async throws -> ManagedPricingReply {
        let data = try await request(script: "managed_pricing.py", command: action,
                                     arguments: [location.root.path], limit: 1024 * 1024,
                                     surface: .pricing, input: input)
        return try JSONDecoder().decode(ManagedPricingReply.self, from: data)
    }

    private func request(script: String, command: Command, arguments: [String], limit: Int,
                         surface: ReadOnlyHelperProvider.Surface, background: Bool = false, revision: Int = 0, input: Data? = nil) async throws -> Data {
        try await request(script: script, command: command.rawValue, arguments: arguments, limit: limit,
                          surface: surface, background: background, revision: revision, input: input)
    }

    private func request(script: String, command: String, arguments: [String], limit: Int,
                         surface: ReadOnlyHelperProvider.Surface, background: Bool = false, revision: Int = 0, input: Data? = nil) async throws -> Data {
        let operation: @Sendable () async throws -> Data = {
            try await Task.detached(priority: .userInitiated) {
            let child = Process()
            child.executableURL = root.appendingPathComponent("python/bin/python3.13")
            child.arguments = ["-I", "-B", root.appendingPathComponent(script).path, command]
            child.arguments! += arguments
            child.currentDirectoryURL = root
            child.environment = ["HOME": root.path, "CODEX_HOME": root.path]
            if command == "claude-snapshot" || command == "claude-activity" {
                child.environment?["RUNFACET_CLAUDE_ACCOUNT"] = claudeAccount
                child.environment?["RUNFACET_CLAUDE_PROJECTS"] = FileManager.default.homeDirectoryForCurrentUser
                    .appendingPathComponent(".claude/projects").path
            }
            let stdinPipe = input == nil ? nil : Pipe()
            if let stdinPipe { child.standardInput = stdinPipe } else { child.standardInput = FileHandle.nullDevice }
            child.standardError = FileHandle.nullDevice
            let pipe = Pipe()
            child.standardOutput = pipe
            try child.run()
            // A blocked pipe/SQLite read cannot hold Compact's Refresh forever.
            // This Process remains owned and unreaped until the read completes.
            let timeout = DispatchWorkItem {
                if child.isRunning { kill(child.processIdentifier, SIGKILL) }
            }
            DispatchQueue.global().asyncAfter(deadline: .now() + 8, execute: timeout)
            defer { timeout.cancel() }
            // Start writing only after launch and watchdog installation. Closing our
            // reader makes early child exit unblock the writer with EPIPE.
            var writer: BoundedPaletteWriter?
            defer {
                if child.isRunning {
                    child.terminate()
                    child.waitUntilExit()
                }
                _ = writer?.finish()
            }
            try stdinPipe?.fileHandleForReading.close()
            writer = input.flatMap { data in stdinPipe.map { BoundedPaletteWriter(data: data, handle: $0.fileHandleForWriting) } }
            var reply = Data()
            while let chunk = try pipe.fileHandleForReading.read(upToCount: min(64 * 1024, limit + 1 - reply.count)), !chunk.isEmpty {
                reply.append(chunk)
                guard reply.count <= limit else { throw Failure.oversizedOutput }
            }
            child.waitUntilExit()
            if child.terminationReason == .uncaughtSignal { throw Failure.signal(child.terminationStatus) }
            guard child.terminationStatus == 0 else { throw Failure.exit(child.terminationStatus) }
            if let writer, !writer.finish() { throw Failure.invalidReply }
                return reply
            }.value
        }
        if readOnly, let provider { return try await provider.execute(surface: surface, background: background, revision: revision, operation: operation) }
        return try await operation()
    }
}


/// A single joined writer for the fixed typed palette input; no orphan task survives a request.
private final class BoundedPaletteWriter: @unchecked Sendable {
    private let completion = DispatchGroup()
    private let lock = NSLock()
    private var succeeded = false
    init(data: Data, handle: FileHandle) {
        completion.enter()
        DispatchQueue.global(qos: .userInitiated).async { [self] in
            defer { try? handle.close(); completion.leave() }
            // Suppress SIGPIPE on this descriptor only, without process-wide changes.
            guard fcntl(handle.fileDescriptor, F_SETNOSIGPIPE, 1) == 0 else { return }
            let written = data.withUnsafeBytes { bytes -> Bool in
                var offset = 0
                while offset < bytes.count {
                    let count = Darwin.write(handle.fileDescriptor, bytes.baseAddress!.advanced(by: offset), min(64 * 1024, bytes.count - offset))
                    if count < 0 && errno == EINTR { continue }
                    guard count > 0 else { return false }
                    offset += count
                }
                return true
            }
            lock.lock(); succeeded = written; lock.unlock()
        }
    }
    @discardableResult func finish() -> Bool {
        completion.wait()
        lock.lock(); defer { lock.unlock() }
        return succeeded
    }
}
