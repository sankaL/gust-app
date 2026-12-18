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

struct GustResponse {
    let status: Int
    let body: String
    let requestId: String?
}

final class GustTransport: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    struct Session: Codable {
        var cookies: [String: String] = [:]
        var owner: UUID?
    }

    private let cookieNames = ["gust_access_token", "gust_refresh_token", "gust_csrf_token"]
    private var state = Session()
    private var sessionEpoch: UInt64 = 0
    private var origin: URL?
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
        guard origin == nil else {
            if origin != base { throw GustNativeError.invalidRequest }
            return
        }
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
            }
        } else if result != errSecItemNotFound {
            throw GustNativeError.storage
        }
        origin = base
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
        ("GET", "/auth/session"), ("POST", "/auth/session/(login|dev-login|logout)"),
        ("PUT", "/auth/session/timezone"),
        ("GET", "/(tasks|groups|captures/pending-tasks|settings/(notifications|agent-access|ai|apple-push))"),
        ("POST", "/(tasks|groups|captures/(text|voice))"),
        ("GET|PATCH|DELETE", "/tasks/\(identifier)"), ("PATCH|DELETE|PUT", "/groups/\(identifier)"),
        ("POST", "/tasks/\(identifier)/(complete|reopen|restore|subtasks)"),
        ("PATCH|PUT|DELETE", "/tasks/\(identifier)/subtasks/\(identifier)"),
        ("GET", "/captures/\(identifier)/extracted-tasks"),
        ("POST", "/captures/\(identifier)/(approve-all|discard-all|complete|re-extract)"),
        ("POST", "/captures/\(identifier)/extracted-tasks/(approve-all|discard-all)"),
        ("PATCH|PUT", "/captures/\(identifier)/extracted-tasks/\(identifier)"),
        ("POST", "/captures/\(identifier)/extracted-tasks/\(identifier)/(approve|discard)"),
        ("GET", "/settings/agent-access/activity"), ("PUT", "/settings/(agent-access|ai|apple-push)"),
        ("POST", "/settings/(agent-access/tokens|apple-push/test)"),
        ("DELETE", "/settings/agent-access/tokens/\(identifier)"),
        ("PATCH", "/settings/notifications")
    ]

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
        if !(300..<400).contains(response.statusCode), isAuthRequest || requestEpoch == sessionEpoch {
            try applyCookies(response: response, url: url, path: relative.path, data: result.0)
        }
        return GustResponse(
            status: response.statusCode,
            body: String(decoding: result.0, as: UTF8.self),
            requestId: response.value(forHTTPHeaderField: "X-Request-ID")
        )
    }

    private func applyCookies(response: HTTPURLResponse, url: URL, path: String, data: Data) throws {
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
        if response.statusCode == 401 {
            state = Session()
            sessionEpoch &+= 1
        } else if (200..<300).contains(response.statusCode), path.hasPrefix("/auth/session") {
            let payload = try JSONSerialization.jsonObject(with: data) as? [String: Any]
            if path == "/auth/session/logout" || payload?["signed_in"] as? Bool == false {
                state = Session()
                sessionEpoch &+= 1
            } else if let user = payload?["user"] as? [String: Any],
                      let id = user["id"] as? String {
                let nextOwner = UUID(uuidString: id)
                if state.owner != nextOwner {
                    sessionEpoch &+= 1
                }
                state.owner = nextOwner
            }
        }
        if previous.cookies != state.cookies || previous.owner != state.owner {
            do { try persist() } catch {
                state = Session()
                sessionEpoch &+= 1
                SecItemDelete(keychain as CFDictionary)
                throw error
            }
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}
