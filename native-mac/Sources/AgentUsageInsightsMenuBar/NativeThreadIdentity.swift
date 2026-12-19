import AppKit
import CryptoKit
import Darwin
import SwiftUI

enum NativeThreadIdentity {
    private static let indexName = "session_index.jsonl"
    private static let maxLineBytes = 16 * 1024

    static func indexURL(bundle: Bundle = .main, codexHome: String? = ProcessInfo.processInfo.environment["CODEX_HOME"]) -> URL {
        let adjacent = bundle.bundleURL.deletingLastPathComponent()
        if bundle.object(forInfoDictionaryKey: "AUIThreadIndexFixture") as? Bool == true {
            return adjacent.appendingPathComponent(indexName)
        }
        if bundle.object(forInfoDictionaryKey: "AUIManagedHookTest") as? Bool == true {
            return adjacent.appendingPathComponent("onboarding-fixture/codex/" + indexName)
        }
        let home = codexHome.flatMap { $0.hasPrefix("/") ? URL(fileURLWithPath: $0, isDirectory: true) : nil }
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".codex", isDirectory: true)
        return home.appendingPathComponent(indexName)
    }

    static func resolve(_ rowID: String, index: URL) async -> String? {
        let lookup = Task.detached(priority: .userInitiated) { lookupID(rowID, index: index) }
        return await withTaskCancellationHandler {
            await lookup.value
        } onCancel: {
            lookup.cancel()
        }
    }

    private struct IndexRecord: Decodable { let id: String }

    private static func lookupID(_ rowID: String, index: URL) -> String? {
        guard !Task.isCancelled, rowID.hasPrefix("hook:"), index.isFileURL,
              index.path.hasPrefix("/"), index.lastPathComponent == indexName else { return nil }
        let hash = rowID.utf8.dropFirst(5)
        guard hash.count == 64, hash.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }) else { return nil }

        var expected = [UInt8]()
        expected.reserveCapacity(32)
        var digits = hash.makeIterator()
        while let high = digits.next(), let low = digits.next() {
            func nibble(_ value: UInt8) -> UInt8 { value < 58 ? value - 48 : value - 87 }
            expected.append((nibble(high) << 4) | nibble(low))
        }

        let descriptor = Darwin.open(index.path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
        guard descriptor >= 0 else { return nil }
        let stream = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
        defer { try? stream.close() }
        var info = stat()
        guard fstat(descriptor, &info) == 0, info.st_mode & S_IFMT == S_IFREG,
              info.st_uid == getuid() else { return nil }
        // Read only complete lines within the size observed at open. An invalid
        // or oversized record cannot hide the following records.
        var remaining = info.st_size
        var line = Data()
        var oversized = false
        let decoder = JSONDecoder()
        while remaining > 0, !Task.isCancelled,
              let chunk = try? stream.read(upToCount: Int(min(remaining, 64 * 1024))), !chunk.isEmpty {
            remaining -= off_t(chunk.count)
            var start = chunk.startIndex
            while start < chunk.endIndex {
                let newline = chunk[start...].firstIndex(of: 10)
                let end = newline ?? chunk.endIndex
                if !oversized, line.count + (end - start) <= maxLineBytes {
                    line.append(contentsOf: chunk[start..<end])
                } else {
                    oversized = true
                }
                guard newline != nil else { break }
                if !oversized, let record = try? decoder.decode(IndexRecord.self, from: line),
                   let id = safeThreadID(record.id), SHA256.hash(data: Data(id.utf8)).elementsEqual(expected) {
                    return id
                }
                line.removeAll(keepingCapacity: true)
                oversized = false
                start = end + 1
            }
        }
        return nil
    }

    static func copy(_ id: String?, write: (String) -> Bool) -> Bool {
        guard let id = id.flatMap(safeThreadID) else { return false }
        return write(id)
    }
}

struct NativeThreadIdentityView: View {
    let rowID: String
    let source: FullUsageSource
    let recordedID: String?
    let language: FullLanguage
    @State private var resolvedID: String?
    @State private var lookupFinished = false
    @State private var copySucceeded: Bool?

    private var threadID: String? {
        source == .codexHook ? resolvedID : recordedID.flatMap(safeThreadID)
    }

    var body: some View {
        let resolving = source == .codexHook && !lookupFinished
        VStack(alignment: .leading, spacing: 4) {
            Text(language.text("Codex Thread ID")).font(.caption).foregroundStyle(.secondary)
            Text(threadID ?? language.text(resolving ? "Looking up thread ID…" : "Unavailable"))
                .font(.body.monospaced()).textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
            Button(language.text(copySucceeded == true ? "Copied" : "Copy thread ID")) {
                copySucceeded = NativeThreadIdentity.copy(threadID) { id in
                    NSPasteboard.general.clearContents()
                    return NSPasteboard.general.setString(id, forType: .string)
                }
            }.buttonStyle(NativeActionButtonStyle(compact: true))
                .disabled(threadID == nil)
                .accessibilityIdentifier("copy-codex-thread-id")
            if copySucceeded == false {
                language.localized("Copy failed. Try again.").font(.caption).foregroundStyle(.orange)
            }
        }
        .task(id: rowID) {
            guard source == .codexHook else { return }
            let result = await NativeThreadIdentity.resolve(rowID, index: NativeThreadIdentity.indexURL())
            guard !Task.isCancelled else { return }
            resolvedID = result
            lookupFinished = true
        }
    }
}
