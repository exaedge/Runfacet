import Foundation

/// App-owned execution boundary: read-only surfaces share one helper process lane.
actor ReadOnlyHelperProvider {
    enum Surface { case compact, full, activity, collection, sourceSwitch, pricing }
    enum Failure: Error { case superseded }
    private struct Job {
        let surface: Surface
        let background: Bool
        let revision: Int
        let operation: @Sendable () async throws -> Data
        let continuation: CheckedContinuation<Data, Error>
    }
    private var running = false
    private var waiting: [Job] = []
    var queuedRequests: Int { waiting.count }

    func execute(surface: Surface, background: Bool = false, revision: Int = 0,
                 operation: @escaping @Sendable () async throws -> Data) async throws -> Data {
        try await withCheckedThrowingContinuation { continuation in
            let job = Job(surface: surface, background: background, revision: revision, operation: operation, continuation: continuation)
            if running {
                waiting.removeAll { old in
                    guard old.surface == surface else { return false }
                    old.continuation.resume(throwing: Failure.superseded)
                    return true
                }
                if background { waiting.append(job) } else { waiting.insert(job, at: 0) }
            } else { running = true; launch(job) }
        }
    }
    func cancelQueued(surface: Surface, olderThan revision: Int) {
        waiting.removeAll { job in
            guard job.surface == surface && job.revision < revision else { return false }
            job.continuation.resume(throwing: Failure.superseded)
            return true
        }
    }
    private func launch(_ job: Job) {
        Task {
            let result: Result<Data, Error>
            do { result = .success(try await job.operation()) } catch { result = .failure(error) }
            job.continuation.resume(with: result)
            if waiting.isEmpty { running = false }
            else { launch(waiting.removeFirst()) }
        }
    }
}
