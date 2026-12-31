import Foundation
import Security

enum GustNativeError: LocalizedError {
    case invalidRequest, signInRequired, storage, recording, transferPending
    var errorDescription: String? {
        switch self {
        case .invalidRequest: return "Gust refused an invalid request."
        case .signInRequired: return "Sign in to access recordings for this account."
        case .storage: return "Gust could not read or save data on this iPhone."
        case .transferPending: return "This recording is already uploading. Retry after it finishes."
        case .recording: return "Gust could not complete the recording. Check the saved drafts."
        }
    }
}

struct GustResponse: Sendable {
    let status: Int
    let body: String
    let requestId: String?
}

/// Owner-scoped, file-protected, backup-excluded cache for the startup workspace snapshot.
/// Never persists cookies, auth tokens, or CSRF tokens: `csrf_token` is stripped before writing.
/// All disk reads, writes, and clears are serialized on `ioQueue` so clear/write cannot race.
private enum GustBootstrapCache {
    private static let folderName = "GustCache"
    private static let ioQueue = DispatchQueue(label: "ca.gustapp.ios.cache-io", qos: .userInitiated)

    private static func rootDirectory() throws -> URL {
        let files = FileManager.default
        var root = try files.url(
            for: .applicationSupportDirectory,
            in: .userDomainMask,
            appropriateFor: nil,
            create: true
        ).appendingPathComponent(folderName, isDirectory: true)
        try files.createDirectory(
            at: root,
            withIntermediateDirectories: true,
            attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication]
        )
        var resources = URLResourceValues()
        resources.isExcludedFromBackup = true
        try root.setResourceValues(resources)
        return root
    }

    private static func snapshotURL(owner: UUID) throws -> URL {
        let ownerFolder = try rootDirectory().appendingPathComponent(owner.uuidString, isDirectory: true)
        try FileManager.default.createDirectory(
            at: ownerFolder,
            withIntermediateDirectories: true,
            attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication]
        )
        return ownerFolder.appendingPathComponent("bootstrap.json", isDirectory: false)
    }

    static func sanitize(owner: UUID, rawBody: String) -> String? {
        guard let data = rawBody.data(using: .utf8),
              var payload = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              payload["signed_in"] as? Bool == true,
              let user = payload["user"] as? [String: Any],
              let id = user["id"] as? String,
              UUID(uuidString: id) == owner else {
            return nil
        }
        // Fail closed on token storage: never persist CSRF or auth tokens to disk.
        payload["csrf_token"] = NSNull()
        payload["cached_at"] = Int(Date().timeIntervalSince1970 * 1000)
        guard let encoded = try? JSONSerialization.data(withJSONObject: payload) else {
            return nil
        }
        return String(decoding: encoded, as: UTF8.self)
    }

    static func read(owner: UUID) -> String? {
        ioQueue.sync {
            guard let url = try? snapshotURL(owner: owner),
                  let data = try? Data(contentsOf: url),
                  let raw = String(data: data, encoding: .utf8) else {
                return nil
            }
            return sanitize(owner: owner, rawBody: raw)
        }
    }

    static func writeAsync(owner: UUID, sanitizedJSON: String) {
        ioQueue.async {
            guard let url = try? snapshotURL(owner: owner),
                  let data = sanitizedJSON.data(using: .utf8) else {
                return
            }
            try? data.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        }
    }

    static func clearAllAsync() {
        ioQueue.async {
            guard let root = try? FileManager.default.url(
                for: .applicationSupportDirectory,
                in: .userDomainMask,
                appropriateFor: nil,
                create: false
            ).appendingPathComponent(folderName, isDirectory: true) else {
                return
            }
            try? FileManager.default.removeItem(at: root)
        }
    }
}

final class GustTransport: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    static let shared = GustTransport()

    struct Session: Codable {
        var cookies: [String: String] = [:]
        var owner: UUID?
    }

    private let cookieNames = ["gust_access_token", "gust_refresh_token", "gust_csrf_token"]
    private var state = Session()
    private var keychainLoaded = false
    private var sessionEpoch: UInt64 = 0
    private var origin: URL?
    private var cachedSnapshot: String?
    private var cachedSnapshotOwner: UUID?
    private var inflightBootstrap: Task<GustResponse, Error>?
    private var completedBootstrap: (epoch: UInt64, response: GustResponse)?
    private let keychain: [String: String] = [
        kSecClass as String: kSecClassGenericPassword as String,
        kSecAttrService as String: "ca.gustapp.ios.session",
        kSecAttrAccount as String: "session"
    ]
    private lazy var session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.httpShouldSetCookies = false
        config.httpCookieStorage = nil
        config.urlCache = nil
        config.timeoutIntervalForRequest = 100
        config.timeoutIntervalForResource = 120
        return URLSession(configuration: config, delegate: self, delegateQueue: nil)
    }()

    var owner: UUID? { state.owner }
    var hasStoredSession: Bool { !state.cookies.isEmpty && state.owner != nil }

    @MainActor
    private func loadKeychainIfNeeded() throws {
        guard !keychainLoaded else { return }
        var query: [String: Any] = keychain
        query[kSecReturnData as String] = true
        var stored: CFTypeRef?
        let result = SecItemCopyMatching(query as CFDictionary, &stored)
        if result == errSecSuccess, let data = stored as? Data {
            if let decoded = try? JSONDecoder().decode(Session.self, from: data) {
                state = decoded
            } else {
                state = Session()
                SecItemDelete(keychain as CFDictionary)
                GustBootstrapCache.clearAllAsync()
            }
        } else if result != errSecItemNotFound {
            throw GustNativeError.storage
        }
        keychainLoaded = true
    }

    @MainActor
    func configure(localPort: Int?) throws {
        let base: URL
        #if targetEnvironment(simulator)
        if let localPort {
            guard (1024...65535).contains(localPort) else { throw GustNativeError.invalidRequest }
            base = URL(string: "http://127.0.0.1:\(localPort)")!
        } else {
            base = URL(string: "https://api.gustapp.ca")!
        }
        #else
        guard localPort == nil else { throw GustNativeError.invalidRequest }
        base = URL(string: "https://api.gustapp.ca")!
        #endif
        try loadKeychainIfNeeded()
        guard origin == nil else {
            if origin != base { throw GustNativeError.invalidRequest }
            return
        }
        origin = base
    }

    /// Starts Keychain + snapshot warm-up and (on device) a parallel network bootstrap at T=0ms
    /// while WKWebView is still initializing.
    func startLaunchPrefetch() {
        Task { @MainActor in
            do {
                try self.loadKeychainIfNeeded()
            } catch {
                return
            }
            if let owner = self.state.owner, !self.state.cookies.isEmpty {
                let expectedEpoch = self.sessionEpoch
                #if !targetEnvironment(simulator)
                if (try? self.configure(localPort: nil)) != nil {
                    self.startBootstrapTaskIfNeeded()
                }
                #endif
                let loaded = await Task.detached(priority: .userInitiated) {
                    GustBootstrapCache.read(owner: owner)
                }.value
                if self.sessionEpoch == expectedEpoch, self.state.owner == owner, self.cachedSnapshot == nil {
                    self.cachedSnapshot = loaded
                    self.cachedSnapshotOwner = owner
                }
            } else {
                #if !targetEnvironment(simulator)
                self.warmBackendHealthIfSignedOut()
                #endif
            }
        }
    }

    @MainActor
    private func warmBackendHealthIfSignedOut() {
        guard let url = URL(string: "https://api.gustapp.ca/health") else { return }
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 10
        request.setValue("capacitor://localhost", forHTTPHeaderField: "Origin")
        let transportSession = self.session
        Task.detached(priority: .utility) {
            _ = try? await transportSession.data(for: request)
        }
    }

    @MainActor
    func saveSnapshot(owner: UUID, rawBody: String) {
        guard self.state.owner == owner,
              let sanitized = GustBootstrapCache.sanitize(owner: owner, rawBody: rawBody) else {
            return
        }
        cachedSnapshot = sanitized
        cachedSnapshotOwner = owner
        GustBootstrapCache.writeAsync(owner: owner, sanitizedJSON: sanitized)
    }

    @MainActor
    func invalidateBootstrapState(clearDisk: Bool) {
        inflightBootstrap?.cancel()
        inflightBootstrap = nil
        completedBootstrap = nil
        if clearDisk {
            cachedSnapshot = nil
            cachedSnapshotOwner = nil
            GustBootstrapCache.clearAllAsync()
        }
    }

    @MainActor
    private func fetchBootstrapOrSession() async throws -> GustResponse {
        let response = try await self.send(path: "/auth/session/bootstrap", method: "GET")
        if response.status == 404 {
            // Backwards-compatible fallback while an older backend is still deployed.
            return try await self.send(path: "/auth/session", method: "GET")
        }
        return response
    }

    @MainActor
    private func startBootstrapTaskIfNeeded() {
        guard inflightBootstrap == nil, completedBootstrap == nil, hasStoredSession else { return }
        let startEpoch = sessionEpoch
        inflightBootstrap = Task { @MainActor [weak self] in
            guard let self else { throw CancellationError() }
            defer {
                if self.sessionEpoch == startEpoch {
                    self.inflightBootstrap = nil
                }
            }
            let response = try await self.fetchBootstrapOrSession()
            if self.sessionEpoch == startEpoch {
                self.completedBootstrap = (epoch: startEpoch, response: response)
            }
            return response
        }
    }

    @MainActor
    func peekBootstrap(localPort: Int?) throws -> (hasSession: Bool, snapshot: String?, live: GustResponse?) {
        try configure(localPort: localPort)
        if let completed = completedBootstrap, completed.epoch == sessionEpoch {
            completedBootstrap = nil
            return (hasSession: true, snapshot: nil, live: completed.response)
        }
        guard hasStoredSession, let owner = state.owner else {
            return (hasSession: false, snapshot: nil, live: nil)
        }
        if cachedSnapshotOwner != owner {
            cachedSnapshot = GustBootstrapCache.read(owner: owner)
            cachedSnapshotOwner = owner
        }
        startBootstrapTaskIfNeeded()
        return (hasSession: true, snapshot: cachedSnapshot, live: nil)
    }

    @MainActor
    func awaitBootstrap(localPort: Int?) async throws -> GustResponse {
        try configure(localPort: localPort)
        if let completed = completedBootstrap, completed.epoch == sessionEpoch {
            completedBootstrap = nil
            return completed.response
        }
        if let active = inflightBootstrap {
            let response = try await active.value
            if completedBootstrap?.epoch == sessionEpoch {
                completedBootstrap = nil
            }
            return response
        }
        return try await fetchBootstrapOrSession()
    }

    private func persist() throws {
        let data = try JSONEncoder().encode(state)
        let values: [String: Any] = [kSecValueData as String: data]
        let status = SecItemUpdate(keychain as CFDictionary, values as CFDictionary)
        if status == errSecItemNotFound {
            var attributes = keychain as [String: Any]
            attributes[kSecValueData as String] = data
            attributes[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            guard SecItemAdd(attributes as CFDictionary, nil) == errSecSuccess else {
                throw GustNativeError.storage
            }
        } else if status != errSecSuccess {
            throw GustNativeError.storage
        }
    }

    private static let identifier = "[0-9a-fA-F-]{36}"
    private static let routes: [(String, String)] = [
        ("GET", "/health"),
        ("GET", "/auth/session(/bootstrap)?"), ("POST", "/auth/session/(login|dev-login|logout)"),
        ("PUT", "/auth/session/timezone"),
        ("GET", "/(tasks|groups|captures/pending-tasks|settings/(notifications|agent-access|ai|apple-push|voice))"),
        ("POST", "/(tasks|groups|captures/(text|voice))"),
        ("GET|PATCH|DELETE", "/tasks/\(identifier)"), ("PATCH|DELETE|PUT", "/groups/\(identifier)"),
        ("POST", "/tasks/\(identifier)/(complete|reopen|restore|subtasks)"),
        ("PATCH|PUT|DELETE", "/tasks/\(identifier)/subtasks/\(identifier)"),
        ("GET", "/captures/\(identifier)/extracted-tasks"),
        ("POST", "/captures/\(identifier)/(approve-all|discard-all|complete|re-extract)"),
        ("POST", "/captures/\(identifier)/extracted-tasks/(approve-all|discard-all)"),
        ("PATCH|PUT", "/captures/\(identifier)/extracted-tasks/\(identifier)"),
        ("POST", "/captures/\(identifier)/extracted-tasks/\(identifier)/(approve|discard)"),
        ("GET", "/settings/agent-access/activity"), ("PUT", "/settings/(agent-access|ai|apple-push|voice)"),
        ("POST", "/settings/(agent-access/tokens|apple-push/test)"),
        ("DELETE", "/settings/agent-access/tokens/\(identifier)"),
        ("PATCH", "/settings/notifications")
    ]

    private static func timeoutFor(path: String, method: String) -> TimeInterval {
        if method == "POST" && (path == "/captures/voice" || path == "/captures/text" || path.hasSuffix("/re-extract")) {
            return 100
        }
        return 15
    }

    @MainActor
    func send(path: String, method: String, json: String? = nil, file: URL? = nil,
              contentType: String? = nil, transferKey: String? = nil) async throws -> GustResponse {
        guard let origin, let relative = URLComponents(string: path),
              path.hasPrefix("/"), !path.hasPrefix("//"), relative.host == nil,
              relative.scheme == nil, relative.fragment == nil,
              Self.routes.contains(where: { methods, pattern in
                  methods.split(separator: "|").contains(Substring(method)) &&
                  relative.percentEncodedPath.range(of: "^" + pattern + "$", options: .regularExpression) != nil
              }),
              let url = URL(string: path, relativeTo: origin)?.absoluteURL,
              url.host == origin.host, url.scheme == origin.scheme, url.port == origin.port else {
            throw GustNativeError.invalidRequest
        }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.timeoutInterval = Self.timeoutFor(path: relative.path, method: method)
        request.setValue("capacitor://localhost", forHTTPHeaderField: "Origin")
        if !state.cookies.isEmpty {
            let value = cookieNames.compactMap { name in state.cookies[name].map { "\(name)=\($0)" } }
            request.setValue(value.joined(separator: "; "), forHTTPHeaderField: "Cookie")
        }
        if method != "GET", let csrf = state.cookies["gust_csrf_token"] {
            request.setValue(csrf, forHTTPHeaderField: "X-CSRF-Token")
        }
        let requestEpoch = sessionEpoch
        let isAuthRequest = relative.path.hasPrefix("/auth/session")
        let result: (Data, URLResponse)
        if let file, let transferKey {
            request.setValue(contentType, forHTTPHeaderField: "Content-Type")
            result = try await GustBackgroundUpload.shared.upload(request, file: file, key: transferKey)
        } else {
            if let json {
                request.setValue("application/json", forHTTPHeaderField: "Content-Type")
                request.httpBody = Data(json.utf8)
            }
            result = try await session.data(for: request)
        }
        guard let response = result.1 as? HTTPURLResponse else { throw GustNativeError.invalidRequest }
        let bodyString = String(decoding: result.0, as: UTF8.self)
        if !(300..<400).contains(response.statusCode), isAuthRequest || requestEpoch == sessionEpoch {
            try applyCookies(response: response, url: url, path: relative.path, data: result.0, bodyString: bodyString)
        }
        return GustResponse(
            status: response.statusCode,
            body: bodyString,
            requestId: response.value(forHTTPHeaderField: "X-Request-ID")
        )
    }

    @MainActor
    private func applyCookies(response: HTTPURLResponse, url: URL, path: String, data: Data, bodyString: String) throws {
        let previous = state
        let headers = response.allHeaderFields as? [String: String] ?? [:]
        for cookie in HTTPCookie.cookies(withResponseHeaderFields: headers, for: url)
            where cookieNames.contains(cookie.name) {
            if cookie.value.isEmpty || (cookie.expiresDate.map { $0 <= Date() } ?? false) {
                state.cookies.removeValue(forKey: cookie.name)
            } else {
                state.cookies[cookie.name] = cookie.value
            }
        }
        var shouldClearCache = false
        var shouldPersistSnapshot = false
        if response.statusCode == 401 || (response.statusCode == 403 && path.hasPrefix("/auth/session")) {
            state = Session()
            sessionEpoch &+= 1
            shouldClearCache = true
        } else if (200..<300).contains(response.statusCode), path.hasPrefix("/auth/session") {
            let payload = try JSONSerialization.jsonObject(with: data) as? [String: Any]
            if path == "/auth/session/logout" || payload?["signed_in"] as? Bool == false {
                state = Session()
                sessionEpoch &+= 1
                shouldClearCache = true
            } else if let user = payload?["user"] as? [String: Any],
                      let id = user["id"] as? String {
                let nextOwner = UUID(uuidString: id)
                if state.owner != nextOwner {
                    sessionEpoch &+= 1
                    shouldClearCache = true
                }
                state.owner = nextOwner
                if path == "/auth/session/bootstrap", nextOwner != nil {
                    shouldPersistSnapshot = true
                }
            }
        } else if state.cookies.isEmpty && previous.owner != nil {
            state.owner = nil
            sessionEpoch &+= 1
            shouldClearCache = true
        }
        if shouldClearCache {
            invalidateBootstrapState(clearDisk: true)
        }
        if previous.cookies != state.cookies || previous.owner != state.owner {
            do { try persist() } catch {
                state = Session()
                sessionEpoch &+= 1
                SecItemDelete(keychain as CFDictionary)
                invalidateBootstrapState(clearDisk: true)
                throw error
            }
        }
        if shouldPersistSnapshot, let owner = state.owner,
           let sanitized = GustBootstrapCache.sanitize(owner: owner, rawBody: bodyString) {
            cachedSnapshot = sanitized
            cachedSnapshotOwner = owner
            GustBootstrapCache.writeAsync(owner: owner, sanitizedJSON: sanitized)
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}
