import Foundation
import UserNotifications

/// Builds the "ready to review" alert. The server words it so the task details setting applies,
/// and iOS shows the full body when the alert is held.
enum GustCaptureAlert {
    static func wording(in payload: [String: Any]) -> [String: String] {
        (payload["alert"] as? [String: Any])?.compactMapValues { $0 as? String } ?? [:]
    }

    static func request(capture: String, alert: [String: String], isVoice: Bool) -> UNNotificationRequest {
        let content = UNMutableNotificationContent()
        content.title = alert["title"] ?? (isVoice ? "Recording ready to review" : "Capture ready to review")
        content.subtitle = alert["subtitle"] ?? ""
        content.body = alert["body"] ?? "Open Gust to review and save."
        content.sound = .default
        content.userInfo = ["capture_id": capture]
        return UNNotificationRequest(identifier: "gust-capture-\(capture)", content: content, trigger: nil)
    }
}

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
    private var orphanBodies: [Int: Data] = [:]
    private var reservedKeys: Set<String> = []
    private var earlyCancelled: Set<Int> = []
    private var wakeCompletions: [() -> Void] = []
    private var activePostWork = 0
    private var eventsFinished = false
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
        lock.withLock {
            eventsFinished = false
            wakeCompletions.append(completion)
        }
        _ = session
    }

    func beginPostWork() {
        lock.withLock { activePostWork += 1 }
    }

    func endPostWork() {
        let completions: [() -> Void] = lock.withLock {
            activePostWork = max(0, activePostWork - 1)
            guard eventsFinished, activePostWork == 0, !wakeCompletions.isEmpty else { return [] }
            let current = wakeCompletions
            wakeCompletions.removeAll()
            return current
        }
        if !completions.isEmpty {
            DispatchQueue.main.async {
                for finish in completions { finish() }
            }
        }
    }

    /// Synchronously reserves `key` and verifies no background upload is already running for it.
    @MainActor
    func reserve(key: String) async throws {
        try Task.checkCancellation()
        let inserted: Bool = lock.withLock { reservedKeys.insert(key).inserted }
        guard inserted else { throw GustNativeError.transferPending }
        let tasks = await session.allTasks
        let existing = tasks.first { $0.taskDescription == key } as? URLSessionUploadTask
        if existing != nil {
            lock.withLock { _ = reservedKeys.remove(key) }
            throw GustNativeError.transferPending
        }
    }

    @MainActor
    func release(key: String) {
        lock.withLock { _ = reservedKeys.remove(key) }
    }

    /// Uses one transfer per owner and capture. Caller must hold a reservation via `reserve(key:)`.
    @MainActor
    func upload(_ request: URLRequest, file: URL, key: String) async throws -> (Data, URLResponse) {
        try Task.checkCancellation()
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
            if let count = pending[dataTask.taskIdentifier]?.body.count {
                if count + data.count > 6 * 1024 * 1024 {
                    dataTask.cancel()
                    return
                }
                pending[dataTask.taskIdentifier]?.body.append(data)
            } else {
                let current = orphanBodies[dataTask.taskIdentifier] ?? Data()
                if current.count + data.count > 6 * 1024 * 1024 {
                    dataTask.cancel()
                    return
                }
                orphanBodies[dataTask.taskIdentifier, default: Data()].append(data)
            }
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        let (live, orphan): (LiveRequest?, Data?) = lock.withLock {
            earlyCancelled.remove(task.taskIdentifier)
            return (
                pending.removeValue(forKey: task.taskIdentifier),
                orphanBodies.removeValue(forKey: task.taskIdentifier)
            )
        }
        if let live {
            if let error { live.completion.resume(throwing: error) }
            else if let response = task.response { live.completion.resume(returning: (live.body, response)) }
            else { live.completion.resume(throwing: GustNativeError.invalidRequest) }
            return
        }
        // Cold background wake: reconcile the completed upload on disk and notify if ready.
        guard error == nil,
              let response = task.response as? HTTPURLResponse,
              (200..<300).contains(response.statusCode),
              let key = task.taskDescription,
              let body = orphan,
              let payload = try? JSONSerialization.jsonObject(with: body) as? [String: Any],
              let capture = payload["capture_id"] as? String,
              let status = payload["status"] as? String,
              ["ready_for_review", "completed", "submitted"].contains(status) else { return }
        let parts = key.split(separator: ":")
        guard parts.count == 2,
              let owner = UUID(uuidString: String(parts[0])),
              let draftId = UUID(uuidString: String(parts[1])) else { return }
        let alert = GustCaptureAlert.wording(in: payload)
        beginPostWork()
        Task {
            defer { self.endPostWork() }
            let recorder = GustRecorder()
            try? recorder.confirm(owner: owner, id: draftId, capture: capture)
            if status == "ready_for_review" {
                let center = UNUserNotificationCenter.current()
                let settings = await center.notificationSettings()
                guard settings.authorizationStatus == .authorized ||
                      settings.authorizationStatus == .provisional else { return }
                try? await center.add(GustCaptureAlert.request(capture: capture, alert: alert, isVoice: true))
            }
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }

    func urlSessionDidFinishEvents(forBackgroundURLSession session: URLSession) {
        let completions: [() -> Void] = lock.withLock {
            eventsFinished = true
            guard activePostWork == 0 else { return [] }
            let current = wakeCompletions
            wakeCompletions.removeAll()
            return current
        }
        if !completions.isEmpty {
            DispatchQueue.main.async {
                for finish in completions { finish() }
            }
        }
    }
}
