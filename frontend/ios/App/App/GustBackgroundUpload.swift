import Foundation

/// Owns file-backed uploads when UIKit suspends the app. Gust's server receipt reconciles
/// transfers that finish while no WebView is attached.
final class GustBackgroundUpload: NSObject, URLSessionDataDelegate, @unchecked Sendable {
    static let shared = GustBackgroundUpload()
    static let identifier = "ca.gustapp.ios.capture-upload"

    private struct LiveRequest {
        let completion: CheckedContinuation<(Data, URLResponse), Error>
        var body = Data()
    }

    private let lock = NSLock()
    private var pending: [Int: LiveRequest] = [:]
    private var earlyCancelled: Set<Int> = []
    private var wakeCompletions: [() -> Void] = []
    private lazy var session: URLSession = {
        #if targetEnvironment(simulator)
        let config = URLSessionConfiguration.ephemeral
        #else
        let config = URLSessionConfiguration.background(withIdentifier: Self.identifier)
        config.sessionSendsLaunchEvents = true
        config.isDiscretionary = false
        #endif
        config.httpShouldSetCookies = false
        config.httpCookieStorage = nil
        config.urlCache = nil
        config.timeoutIntervalForRequest = 100
        config.timeoutIntervalForResource = 180
        return URLSession(configuration: config, delegate: self, delegateQueue: nil)
    }()

    @MainActor
    func resumeWake(completion: @escaping () -> Void) {
        lock.withLock { wakeCompletions.append(completion) }
        _ = session
    }

    /// Uses one transfer per owner and capture. Retries first check the system's existing jobs.
    @MainActor
    func upload(_ request: URLRequest, file: URL, key: String) async throws -> (Data, URLResponse) {
        try Task.checkCancellation()
        let tasks = await session.allTasks
        let existing = tasks.first { $0.taskDescription == key } as? URLSessionUploadTask
        if existing != nil {
            throw GustNativeError.transferPending
        }
        let task = session.uploadTask(with: request, fromFile: file)
        task.taskDescription = key
        let taskId = task.taskIdentifier
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { completion in
                let shouldCancel: Bool = lock.withLock {
                    if Task.isCancelled || earlyCancelled.remove(taskId) != nil {
                        return true
                    }
                    pending[taskId] = LiveRequest(completion: completion)
                    return false
                }
                if shouldCancel {
                    task.cancel()
                    completion.resume(throwing: CancellationError())
                } else {
                    task.resume()
                }
            }
        } onCancel: {
            let live: LiveRequest? = lock.withLock {
                if let active = pending.removeValue(forKey: taskId) {
                    return active
                }
                earlyCancelled.insert(taskId)
                return nil
            }
            task.cancel()
            live?.completion.resume(throwing: CancellationError())
        }
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        lock.withLock {
            guard let count = pending[dataTask.taskIdentifier]?.body.count else { return }
            if count + data.count > 6 * 1024 * 1024 {
                dataTask.cancel()
                return
            }
            pending[dataTask.taskIdentifier]?.body.append(data)
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        let live: LiveRequest? = lock.withLock {
            earlyCancelled.remove(task.taskIdentifier)
            return pending.removeValue(forKey: task.taskIdentifier)
        }
        guard let live else { return }
        if let error { live.completion.resume(throwing: error) }
        else if let response = task.response { live.completion.resume(returning: (live.body, response)) }
        else { live.completion.resume(throwing: GustNativeError.invalidRequest) }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }

    func urlSessionDidFinishEvents(forBackgroundURLSession session: URLSession) {
        let completions: [() -> Void] = lock.withLock {
            let current = wakeCompletions
            wakeCompletions.removeAll()
            return current
        }
        DispatchQueue.main.async {
            for finish in completions { finish() }
        }
    }
}
