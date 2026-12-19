import Darwin
import Foundation

struct CodexUsageLimits: Decodable, Sendable {
    struct Window: Decodable, Sendable {
        static let weeklyMinutes = 7 * 24 * 60

        let usedPercent: Double
        let windowDurationMins: Int?
        let resetsAt: Double?

        var title: String {
            guard let minutes = windowDurationMins, minutes > 0 else { return "Usage window" }
            if minutes == Self.weeklyMinutes { return "Weekly window" }
            if minutes.isMultiple(of: 1440) { return "\(minutes / 1440)-day window" }
            if minutes.isMultiple(of: 60) { return "\(minutes / 60)-hour window" }
            return "\(minutes)-minute window"
        }

        var reset: Date? {
            resetsAt.flatMap { (0..<253_402_300_800).contains($0) ? Date(timeIntervalSince1970: $0) : nil }
        }

        var used: Double { max(0, usedPercent) }
        var left: Double { max(0, 100 - used) }
    }

    struct Credits: Decodable, Sendable {
        let unlimited: Bool
        let balance: String?

        var display: String? {
            if unlimited { return "Unlimited" }
            guard let balance else { return nil }

            let locale = Locale(identifier: "en_US")
            guard balance.range(of: #"\A[+-]?[0-9]+(?:\.[0-9]+)?\z"#, options: .regularExpression) != nil,
                  let amount = Decimal(string: balance, locale: locale) else { return balance }

            return amount.formatted(.number.locale(locale).precision(.fractionLength(0)).rounded(rule: .towardZero))
        }
    }

    struct Bucket: Decodable, Sendable {
        let limitId: String?
        let limitName: String?
        let primary: Window?
        let secondary: Window?
        let credits: Credits?

        var windows: [Window] { [primary, secondary].compactMap { $0 } }
    }

    struct ResetCredits: Decodable, Sendable {
        struct Credit: Decodable, Sendable {
            let status: String
            let expiresAt: Double?
        }
        let availableCount: Int
        let credits: [Credit]?

        func nextExpiry(at date: Date) -> Date? {
            guard availableCount > 0 else { return nil }
            return credits?.lazy
                .filter { $0.status == "available" }
                .compactMap(\.expiresAt)
                .filter { (date.timeIntervalSince1970..<253_402_300_800).contains($0) }
                .min()
                .map { Date(timeIntervalSince1970: $0) }
        }
    }

    let rateLimits: Bucket?
    let rateLimitsByLimitId: [String: Bucket]?
    let rateLimitResetCredits: ResetCredits?

    private enum CodingKeys: String, CodingKey {
        case rateLimits, rateLimitsByLimitId, rateLimitResetCredits
    }

    init(from decoder: Decoder) throws {
        let body = try decoder.container(keyedBy: CodingKeys.self)
        guard body.contains(.rateLimits) || body.contains(.rateLimitsByLimitId) ||
                body.contains(.rateLimitResetCredits) else {
            throw CodexUsageLimitsError.unavailable
        }
        rateLimits = try body.decodeIfPresent(Bucket.self, forKey: .rateLimits)
        rateLimitsByLimitId = try body.decodeIfPresent([String: Bucket].self, forKey: .rateLimitsByLimitId)
        rateLimitResetCredits = try body.decodeIfPresent(ResetCredits.self, forKey: .rateLimitResetCredits)
    }

    var buckets: [(id: String, bucket: Bucket)] {
        if let byID = rateLimitsByLimitId, !byID.isEmpty {
            var ids = byID.keys.sorted()
            if let codex = ids.firstIndex(of: "codex") { ids.insert(ids.remove(at: codex), at: 0) }
            return ids.compactMap { id in byID[id].map { (id, $0) } }
        }
        return rateLimits.map { [($0.limitId ?? "codex", $0)] } ?? []
    }

    var credits: Credits? {
        rateLimitsByLimitId?["codex"]?.credits ?? rateLimits?.credits ??
            buckets.lazy.compactMap { $0.bucket.credits }.first
    }

    var hasWindows: Bool { buckets.contains { !$0.bucket.windows.isEmpty } }
}

enum CodexUsageLimitsError: Error, Equatable {
    case missingCLI, unsupported, signInRequired, timedOut, unavailable
}

struct CodexUsageLimitsReading: Sendable {
    let snapshot: CodexUsageLimits
    var accountScope: UsageLimitAccount? = nil
}

struct UsageLimitAccount: Sendable {
    let identifier: String
    let plan: String?
    let workspace: String
}

struct CodexUsageLimitsClient: Sendable {
    private struct Envelope: Decodable {
        struct RPCError: Decodable {
            let code: Int
            let message: String

            var status: CodexUsageLimitsError {
                if code == -32601 { return .unsupported }
                let reason = message.lowercased()
                if code == 401 || ["401 unauthorized", "sign in", "log in", "login required",
                                    "not logged in", "not authenticated", "requires chatgpt",
                                    "authentication required"].contains(where: { reason.contains($0) }) {
                    return .signInRequired
                }
                return .unavailable
            }
        }

        enum CodingKeys: String, CodingKey { case id, method, error }

        let id: Int?
        let method: String?
        let error: RPCError?

        init(from decoder: Decoder) throws {
            let payload = try decoder.container(keyedBy: CodingKeys.self)
            id = try? payload.decode(Int.self, forKey: .id)
            method = try payload.decodeIfPresent(String.self, forKey: .method)
            error = try payload.decodeIfPresent(RPCError.self, forKey: .error)
        }
    }

    private struct ReadResponse: Decodable {
        let result: CodexUsageLimits
    }

    private struct AccountResponse: Decodable {
        struct Result: Decodable {
            struct Account: Decodable {
                let type: String
                let email: String?
                let planType: String?
                let workspaceName: String?
            }
            let account: Account?
            let userId: String?

            var scope: UsageLimitAccount? {
                guard let account, account.type == "chatgpt",
                      let identifier = userId ?? account.email, !identifier.isEmpty else { return nil }
                return UsageLimitAccount(identifier: identifier, plan: account.planType,
                                         workspace: account.workspaceName ?? "")
            }
        }
        let result: Result
    }

    private static let initialize = """
    {"id":1,"method":"initialize","params":{"clientInfo":{"name":"runfacet","title":"Runfacet","version":"1.0"}}}

    """
    private static let readLimits = """
    {"method":"initialized","params":{}}
    {"id":2,"method":"account/rateLimits/read"}

    """

    private static let readAccount = """
    {"id":3,"method":"account/read","params":{"refreshToken":false}}

    """

    let executable: URL?
    let environment: [String: String]
    var timeout: TimeInterval = 12

    static func local(bundle: Bundle = .main, environment: [String: String] = ProcessInfo.processInfo.environment,
                      home: URL = FileManager.default.homeDirectoryForCurrentUser) -> Self {
        if bundle.object(forInfoDictionaryKey: "AUIUsageLimitsFixture") as? Bool == true {
            let directory = bundle.bundleURL.deletingLastPathComponent()
            let fixture = directory.appendingPathComponent("codex-usage-limits-fixture")
            return Self(executable: FileManager.default.isExecutableFile(atPath: fixture.path) ? fixture : nil,
                        environment: ["HOME": directory.path, "CODEX_HOME": directory.path, "PATH": "/usr/bin:/bin"])
        }
        let syntheticFlags = ["AUISyntheticHelper", "AUIManagedHookTest", "AUIThreadIndexFixture"]
        // Unbundled test runners can render Native Full without access to the installed account.
        if bundle.bundleURL.pathExtension != "app" ||
            syntheticFlags.contains(where: { bundle.object(forInfoDictionaryKey: $0) as? Bool == true }) {
            return Self(executable: nil, environment: [:])
        }
        let standardPaths = [home.appendingPathComponent(".local/bin").path, "/opt/homebrew/bin", "/usr/local/bin",
                             "/Applications/Codex.app/Contents/Resources",
                             home.appendingPathComponent("Applications/Codex.app/Contents/Resources").path,
                             "/usr/bin", "/bin"]
        let paths = (environment["PATH"] ?? "").split(separator: ":")
            .map(String.init).filter { $0.hasPrefix("/") } + standardPaths
        let executable = paths.lazy.map { URL(fileURLWithPath: $0).appendingPathComponent("codex") }
            .first { FileManager.default.isExecutableFile(atPath: $0.path) }
        let allowed = ["HOME", "CODEX_HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL",
                       "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY",
                       "https_proxy", "http_proxy", "all_proxy", "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR"]
        var childEnvironment = environment.filter { allowed.contains($0.key) }
        childEnvironment["HOME"] = home.path
        childEnvironment["PATH"] = paths.joined(separator: ":")
        childEnvironment["RUST_LOG"] = "off"
        return Self(executable: executable, environment: childEnvironment)
    }

    func fetch() async throws -> CodexUsageLimits {
        try await fetchReading(includeAccount: false).snapshot
    }

    func fetchReading(includeAccount: Bool) async throws -> CodexUsageLimitsReading {
        let worker = Task.detached(priority: .utility) { try readFromProcess(includeAccount: includeAccount) }
        return try await withTaskCancellationHandler {
            try await worker.value
        } onCancel: {
            worker.cancel()
        }
    }

    func readFromProcess(includeAccount: Bool) throws -> CodexUsageLimitsReading {
        try Task.checkCancellation()
        guard let executable else { throw CodexUsageLimitsError.missingCLI }
        let child = try AppServerConnection(executable: executable, environment: environment)
        defer { child.shutdown() }
        let deadline = ProcessInfo.processInfo.systemUptime + timeout
        try child.send(Self.initialize)
        var initialized = false
        var snapshot: CodexUsageLimits?
        let decoder = JSONDecoder()
        while true {
            let data: Data
            do {
                guard let line = try child.nextLine(deadline: deadline) else { break }
                data = line
            } catch {
                if let snapshot, !Task.isCancelled { return CodexUsageLimitsReading(snapshot: snapshot) }
                throw error
            }
            // Notifications and server-initiated requests share stdout with responses.
            guard let response = try? decoder.decode(Envelope.self, from: data) else { continue }
            if response.method == "account/chatgptAuthTokens/refresh" {
                throw CodexUsageLimitsError.signInRequired
            }
            guard response.method == nil else { continue }
            if !initialized, response.id == 1 {
                if let error = response.error { throw error.status }
                initialized = true
                try child.send(Self.readLimits)
            } else if initialized, response.id == 2, snapshot == nil {
                if let error = response.error { throw error.status }
                guard let body = try? decoder.decode(ReadResponse.self, from: data) else {
                    throw CodexUsageLimitsError.unavailable
                }
                guard includeAccount else { return CodexUsageLimitsReading(snapshot: body.result) }
                snapshot = body.result
                try child.send(Self.readAccount)
            } else if response.id == 3, let snapshot {
                let account = try? decoder.decode(AccountResponse.self, from: data)
                return CodexUsageLimitsReading(snapshot: snapshot, accountScope: account?.result.scope)
            }
        }
        if let snapshot { return CodexUsageLimitsReading(snapshot: snapshot) }
        throw CodexUsageLimitsError.unavailable
    }
}

// A private stdio connection to a child launched for this one read. waitpid owns the
// child through reaping, so cleanup cannot target a reused PID or another Codex instance.
private final class AppServerConnection {
    private let socket: Int32
    private let pid: pid_t
    private var pending = Data()
    private var received = 0

    init(executable: URL, environment: [String: String]) throws {
        var fds: [Int32] = [-1, -1]
        guard socketpair(AF_UNIX, SOCK_STREAM, 0, &fds) == 0 else { throw CodexUsageLimitsError.unavailable }
        let local = fds[0], remote = fds[1]
        var spawned = false
        defer {
            close(remote)
            if !spawned { close(local) }
        }
        var enabled: Int32 = 1
        guard setsockopt(local, SOL_SOCKET, SO_NOSIGPIPE, &enabled, socklen_t(MemoryLayout<Int32>.size)) == 0,
              fcntl(local, F_SETFL, O_NONBLOCK) != -1 else { throw CodexUsageLimitsError.unavailable }

        var actions: posix_spawn_file_actions_t?
        var attributes: posix_spawnattr_t?
        guard posix_spawn_file_actions_init(&actions) == 0 else { throw CodexUsageLimitsError.unavailable }
        defer { posix_spawn_file_actions_destroy(&actions) }
        guard posix_spawnattr_init(&attributes) == 0 else { throw CodexUsageLimitsError.unavailable }
        defer { posix_spawnattr_destroy(&attributes) }
        guard posix_spawnattr_setflags(&attributes, Int16(POSIX_SPAWN_CLOEXEC_DEFAULT)) == 0,
              posix_spawn_file_actions_adddup2(&actions, remote, STDIN_FILENO) == 0,
              posix_spawn_file_actions_adddup2(&actions, remote, STDOUT_FILENO) == 0,
              posix_spawn_file_actions_addchdir_np(&actions, "/") == 0,
              posix_spawn_file_actions_addopen(&actions, STDERR_FILENO, "/dev/null", O_WRONLY, 0) == 0
        else { throw CodexUsageLimitsError.unavailable }

        var argv = [strdup(executable.path), strdup("app-server"), nil]
        var envp = environment.map { strdup("\($0.key)=\($0.value)") } + [nil]
        defer { (argv + envp).forEach { free($0) } }
        var child: pid_t = 0
        let status = posix_spawn(&child, executable.path, &actions, &attributes, &argv, &envp)
        guard status == 0 else { throw CodexUsageLimitsError.unavailable }
        socket = local
        pid = child
        spawned = true
    }

    func send(_ text: String) throws {
        let data = Data(text.utf8)
        let count = data.withUnsafeBytes { Darwin.write(socket, $0.baseAddress, $0.count) }
        guard count == data.count else { throw CodexUsageLimitsError.unavailable }
    }

    func nextLine(deadline: TimeInterval) throws -> Data? {
        var chunk = [UInt8](repeating: 0, count: 8192)
        while true {
            try Task.checkCancellation()
            let remaining = deadline - ProcessInfo.processInfo.systemUptime
            guard remaining > 0 else { throw CodexUsageLimitsError.timedOut }
            if let newline = pending.firstIndex(of: 10) {
                let line = Data(pending[..<newline])
                pending.removeSubrange(...newline)
                return line
            }
            var event = pollfd(fd: socket, events: Int16(POLLIN), revents: 0)
            let ready = poll(&event, 1, Int32(min(100, ceil(remaining * 1000))))
            if ready == 0 || (ready < 0 && errno == EINTR) { continue }
            guard ready > 0 else { throw CodexUsageLimitsError.unavailable }
            let count = Darwin.read(socket, &chunk, chunk.count)
            if count == 0 { return nil }
            if count < 0 && (errno == EAGAIN || errno == EINTR) { continue }
            guard count > 0 else { throw CodexUsageLimitsError.unavailable }
            received += count
            guard received <= 4 * 1024 * 1024 else { throw CodexUsageLimitsError.unavailable }
            pending.append(contentsOf: chunk.prefix(count))
        }
    }

    func shutdown() {
        close(socket)
        if waitForExit() { return }
        kill(pid, SIGTERM)
        if waitForExit() { return }
        kill(pid, SIGKILL)
        while waitpid(pid, nil, 0) == -1 && errno == EINTR {}
    }

    private func waitForExit() -> Bool {
        let deadline = ProcessInfo.processInfo.systemUptime + 0.15
        repeat {
            let result = waitpid(pid, nil, WNOHANG)
            if result == pid || (result == -1 && errno == ECHILD) { return true }
            usleep(10_000)
        } while ProcessInfo.processInfo.systemUptime < deadline
        return false
    }
}
