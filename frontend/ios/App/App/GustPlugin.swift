import AVFoundation
import Capacitor
import LocalAuthentication
import UIKit
import UserNotifications

final class GustPlugin: CAPPlugin, CAPBridgedPlugin, @unchecked Sendable {
    let identifier = "GustPlugin"
    let jsName = "GustNative"
    let pluginMethods = [
        "request", "bootstrap", "awaitBootstrap", "saveSnapshot", "setTheme",
        "record", "stop", "interrupt", "recordingState", "drafts", "useDraft",
        "takePushTask", "saveText", "upload", "discard", "play", "shareDraft", "unlock",
        "openSettings", "enablePush", "pushState", "haptic",
        "voiceState", "setVoiceConfig", "downloadVoice", "cancelVoiceDownload", "removeVoice",
        "transcribe", "switchToCloud"
    ].compactMap { CAPPluginMethod(name: $0, returnType: CAPPluginReturnPromise) }

    private let transport = GustTransport.shared
    private let recorder = GustRecorder()
    private var authPending: Task<Void, Never>?
    private var recorderPending: Task<Void, Never>?
    private var authorizedOwner: UUID?
    private var polling: Timer?
    private var transcribing: [UUID: Task<GustRecorder.Draft, Error>] = [:]
    private var observers: [NSObjectProtocol] = []

    override func load() {
        let center = NotificationCenter.default
        observers.append(center.addObserver(forName: GustPush.changed, object: nil, queue: .main) {
            [weak self] _ in self?.notifyListeners("pushChanged", data: [:])
        })
        observers.append(center.addObserver(
            forName: AVAudioSession.interruptionNotification, object: nil, queue: .main
        ) { [weak self] notification in
            guard let raw = notification.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
                  raw == AVAudioSession.InterruptionType.began.rawValue else { return }
            self?.scheduleInterrupt()
        })
        observers.append(center.addObserver(
            forName: AVAudioSession.routeChangeNotification, object: nil, queue: .main
        ) { [weak self] notification in
            guard let self, self.recorder.active != nil,
                  let raw = notification.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt,
                  let reason = AVAudioSession.RouteChangeReason(rawValue: raw) else { return }
            if reason == .oldDeviceUnavailable {
                self.scheduleInterrupt()
            } else if reason == .categoryChange,
                      AVAudioSession.sharedInstance().category != .playAndRecord {
                // Ignore the .categoryChange notification fired by our own start() setCategory(.playAndRecord).
                self.scheduleInterrupt()
            }
        })
        observers.append(center.addObserver(
            forName: .AVAudioEngineConfigurationChange, object: nil, queue: .main
        ) { [weak self] notification in
            guard let self, let activeEngine = self.recorder.activeEngine,
                  notification.object as AnyObject === activeEngine else { return }
            self.scheduleInterrupt()
        })
        observers.append(center.addObserver(
            forName: AVAudioSession.mediaServicesWereResetNotification, object: nil, queue: .main
        ) { [weak self] _ in
            self?.scheduleInterrupt()
        })
    }

    deinit {
        for observer in observers { NotificationCenter.default.removeObserver(observer) }
        let timer = polling
        if let timer {
            if Thread.isMainThread { timer.invalidate() }
            else { DispatchQueue.main.async { timer.invalidate() } }
        }
        authPending?.cancel()
        recorderPending?.cancel()
    }

    private enum Lane { case concurrent, auth, recorder }

    private func respond(_ call: CAPPluginCall, lane: Lane = .concurrent,
                         operation: @escaping @MainActor () async throws -> JSObject) {
        DispatchQueue.main.async {
            let run: @MainActor () async -> Void = {
                do {
                    try Task.checkCancellation()
                    call.resolve(try await operation())
                } catch {
                    if let speech = error as? GustSpeechError {
                        call.reject(speech.localizedDescription, speech.rawValue)
                        return
                    }
                    let message = (error as? GustNativeError)?.errorDescription ??
                        (error is URLError ? "Gust could not reach the server." : "Gust could not complete this action.")
                    call.reject(message)
                }
            }
            switch lane {
            case .concurrent:
                let authBarrier = self.authPending
                Task { @MainActor in
                    await authBarrier?.value
                    await run()
                }
            case .auth:
                let previous = self.authPending
                self.authPending = Task { @MainActor in
                    await previous?.value
                    await run()
                }
            case .recorder:
                let previous = self.recorderPending
                self.recorderPending = Task { @MainActor in
                    await previous?.value
                    await run()
                }
            }
        }
    }

    private func owner() throws -> UUID {
        guard let owner = transport.owner, owner == authorizedOwner else {
            throw GustNativeError.signInRequired
        }
        return owner
    }

    private func draftId(_ call: CAPPluginCall) throws -> UUID {
        guard let value = call.getString("id"), let id = UUID(uuidString: value) else {
            throw GustNativeError.invalidRequest
        }
        return id
    }

    @MainActor
    private func syncAuthorizedOwnerAfterAuthResponse(path: String, status: Int) {
        if path.hasPrefix("/auth/session"), (200..<300).contains(status) {
            self.authorizedOwner = self.transport.owner
        }
        if self.transport.owner != self.authorizedOwner {
            self.polling?.invalidate()
            self.recorder.stopPlayback()
            try? self.recorder.interrupt()
            self.endAuthorizedSession()
        }
    }

    @MainActor
    private func endAuthorizedSession() {
        // Vocabulary can hold group names, so it leaves with the session. The engine choice stays.
        if let owner = authorizedOwner { try? GustVoiceConfig.forgetHints(owner: owner) }
        authorizedOwner = nil
        GustPush.task = nil
        GustPush.openReview = false
    }

    @objc func bootstrap(_ call: CAPPluginCall) {
        respond(call) {
            let peek = try self.transport.peekBootstrap(localPort: call.getInt("localPort"))
            var result: JSObject = ["hasSession": peek.hasSession]
            if let live = peek.live {
                self.syncAuthorizedOwnerAfterAuthResponse(path: "/auth/session/bootstrap", status: live.status)
                result["live"] = self.payload(live)
            } else if let snapshot = peek.snapshot {
                result["snapshot"] = snapshot
            }
            return result
        }
    }

    @objc func awaitBootstrap(_ call: CAPPluginCall) {
        respond(call, lane: .auth) {
            let response = try await self.transport.awaitBootstrap(localPort: call.getInt("localPort"))
            self.syncAuthorizedOwnerAfterAuthResponse(path: "/auth/session/bootstrap", status: response.status)
            return self.payload(response)
        }
    }

    @objc func saveSnapshot(_ call: CAPPluginCall) {
        respond(call) {
            let owner = try self.owner()
            guard let body = call.getString("body") else { throw GustNativeError.invalidRequest }
            self.transport.saveSnapshot(owner: owner, rawBody: body)
            return [:]
        }
    }

    @objc func setTheme(_ call: CAPPluginCall) {
        let preference = call.getString("preference") ?? "light"
        let normalized = ["light", "dark", "system"].contains(preference) ? preference : "light"
        DispatchQueue.main.async {
            UserDefaults.standard.set(normalized, forKey: GustThemeChrome.defaultsKey)
            if let controller = self.bridge?.viewController as? GustViewController {
                controller.applySurfaceChrome(preference: normalized)
            }
            call.resolve([:])
        }
    }

    @objc func request(_ call: CAPPluginCall) {
        let path = call.getString("path") ?? ""
        let isAuthMutation = ["/auth/session/login", "/auth/session/dev-login", "/auth/session/logout"].contains(path)
        let isSessionRead = path == "/auth/session" || path == "/auth/session/bootstrap"
        respond(call, lane: (isAuthMutation || isSessionRead) ? .auth : .concurrent) {
            try self.transport.configure(localPort: call.getInt("localPort"))
            guard let path = call.getString("path"), let method = call.getString("method"),
                  path != "/captures/voice" else { throw GustNativeError.invalidRequest }
            if isAuthMutation {
                self.transport.invalidateBootstrapState(clearDisk: true)
                self.polling?.invalidate()
                try? self.recorder.interrupt()
                self.recorder.stopPlayback()
                self.endAuthorizedSession()
            }
            let response = try await self.transport.send(path: path, method: method, json: call.getString("body"))
            self.syncAuthorizedOwnerAfterAuthResponse(path: path, status: response.status)
            return self.payload(response)
        }
    }

    private func payload(_ response: GustResponse) -> JSObject {
        var result: JSObject = ["status": response.status, "body": response.body]
        if let id = response.requestId { result["requestId"] = id }
        return result
    }

    @objc func unlock(_ call: CAPPluginCall) {
        respond(call, lane: .auth) {
            try self.transport.configure(localPort: call.getInt("localPort"))
            guard let owner = self.transport.owner else { throw GustNativeError.signInRequired }
            let authentication = LAContext()
            guard try await authentication.evaluatePolicy(.deviceOwnerAuthentication,
                                                           localizedReason: "Open saved Gust recordings") else {
                throw GustNativeError.signInRequired
            }
            self.authorizedOwner = owner
            return ["unlocked": true]
        }
    }

    @objc func record(_ call: CAPPluginCall) {
        respond(call, lane: .recorder) { [self] in
            let owner = try self.owner()
            if self.recorder.active != nil { return ["recording": true] }
            let granted: Bool
            if #available(iOS 17, *) {
                granted = await AVAudioApplication.requestRecordPermission()
            } else {
                granted = await withCheckedContinuation { result in
                    AVAudioSession.sharedInstance().requestRecordPermission { result.resume(returning: $0) }
                }
            }
            guard granted else { return ["recording": false, "denied": true] }
            let currentOwner = try self.owner()
            guard currentOwner == owner else { throw GustNativeError.signInRequired }
            if self.recorder.active != nil { return ["recording": true] }
            _ = try self.recorder.start(
                owner: currentOwner, timezone: call.getString("timezone") ?? TimeZone.current.identifier,
                engine: GustVoiceConfig.load(owner: currentOwner).engine
            ) { [weak self] in
                self?.scheduleInterrupt()
            }
            self.polling?.invalidate()
            self.polling = Timer.scheduledTimer(withTimeInterval: 0.15, repeats: true) { [weak self] timer in
                guard let self, self.recorder.active != nil else { timer.invalidate(); return }
                if UIApplication.shared.applicationState == .active {
                    let signal = self.recorder.signal()
                    self.notifyListeners("level", data: ["level": signal.level, "seconds": signal.seconds])
                }
            }
            return ["recording": true]
        }
    }

    @objc func stop(_ call: CAPPluginCall) {
        respond(call, lane: .recorder) {
            self.polling?.invalidate()
            let owner = try self.owner()
            let draftId = try self.recorder.stopForFinalization(owner: owner)
            let recorder = self.recorder
            let draft = try await Task.detached(priority: .userInitiated) {
                try recorder.prepare(owner: owner, id: draftId)
            }.value
            UIImpactFeedbackGenerator(style: .light).impactOccurred()
            return self.describe(draft)
        }
    }

    @objc func interrupt(_ call: CAPPluginCall) {
        respond(call, lane: .recorder) {
            _ = try self.owner()
            try self.recorder.interrupt()
            self.polling?.invalidate()
            return [:]
        }
    }

    private func scheduleInterrupt() {
        DispatchQueue.main.async {
            let previous = self.recorderPending
            self.recorderPending = Task { @MainActor in
                await previous?.value
                guard self.recorder.active != nil else { return }
                self.polling?.invalidate()
                do {
                    try self.recorder.interrupt()
                    self.notifyListeners("interrupted", data: [:])
                } catch {
                    self.notifyListeners("interrupted", data: ["saveError": true])
                }
            }
        }
    }

    @objc func recordingState(_ call: CAPPluginCall) {
        respond(call, lane: .recorder) {
            _ = try self.owner()
            return ["recording": self.recorder.active != nil, "seconds": self.recorder.signal().seconds]
        }
    }

    private func describe(_ draft: GustRecorder.Draft) -> JSObject {
        var result: JSObject = [
            "id": draft.id.uuidString.lowercased(), "state": draft.state,
            "recordedAt": ISO8601DateFormatter().string(from: draft.recordedAt)
        ]
        result["kind"] = draft.text == nil ? "voice" : "text"
        if draft.text == nil { result["engine"] = draft.speechEngine.rawValue }
        if let transcript = draft.transcript { result["transcript"] = transcript }
        if draft.mayHaveReachedServer { result["uploadStarted"] = true }
        if let capture = draft.captureId { result["captureId"] = capture }
        return result
    }

    @objc func drafts(_ call: CAPPluginCall) {
        let includeBytes = call.getBool("includeBytes") ?? true
        respond(call) {
            let owner = try self.owner()
            let recorder = self.recorder
            let activeId = self.recorder.active?.id
            let (drafts, bytes) = try await Task.detached(priority: .userInitiated) {
                let items = try recorder.list(owner: owner, excludingActiveId: activeId)
                let size = includeBytes ? try recorder.storageBytes(owner: owner) : nil
                return (items, size)
            }.value
            var response: JSObject = ["drafts": drafts.map(self.describe)]
            if let bytes { response["storageBytes"] = bytes }
            return response
        }
    }

    @objc func saveText(_ call: CAPPluginCall) {
        respond(call) {
            guard let text = call.getString("text") else { throw GustNativeError.invalidRequest }
            let draft = try self.recorder.saveText(
                owner: self.owner(), text: text, timezone: call.getString("timezone") ?? TimeZone.current.identifier
            )
            return self.describe(draft)
        }
    }

    @objc func useDraft(_ call: CAPPluginCall) {
        respond(call, lane: .recorder) {
            let owner = try self.owner()
            let id = try self.draftId(call)
            guard self.recorder.active?.id != id else { throw GustNativeError.recording }
            let recorder = self.recorder
            let draft = try await Task.detached(priority: .userInitiated) {
                try recorder.prepare(owner: owner, id: id)
            }.value
            return self.describe(draft)
        }
    }

    @objc func play(_ call: CAPPluginCall) {
        respond(call, lane: .recorder) {
            try self.recorder.play(owner: self.owner(), id: self.draftId(call))
            return [:]
        }
    }

    @objc func shareDraft(_ call: CAPPluginCall) {
        respond(call, lane: .recorder) {
            let owner = try self.owner()
            let id = try self.draftId(call)
            guard self.recorder.active?.id != id else { throw GustNativeError.recording }
            let recorder = self.recorder
            let url = try await Task.detached(priority: .userInitiated) {
                try recorder.exportURL(owner: owner, id: id)
            }.value
            guard let presenter = self.bridge?.viewController, presenter.presentedViewController == nil else {
                throw GustNativeError.invalidRequest
            }
            let picker = UIActivityViewController(activityItems: [url], applicationActivities: nil)
            if let popover = picker.popoverPresentationController {
                popover.sourceView = presenter.view
                popover.sourceRect = CGRect(x: presenter.view.bounds.midX, y: presenter.view.bounds.midY, width: 0, height: 0)
                popover.permittedArrowDirections = []
            }
            presenter.present(picker, animated: true)
            return [:]
        }
    }

    @objc func discard(_ call: CAPPluginCall) {
        respond(call, lane: .recorder) {
            try self.recorder.remove(owner: self.owner(), id: self.draftId(call))
            return [:]
        }
    }

    private static func writeMultipartForm(source: URL, destination: URL, boundary: String,
                                           fields: [String: String]) throws {
        FileManager.default.createFile(
            atPath: destination.path,
            contents: nil,
            attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication]
        )
        let output = try FileHandle(forWritingTo: destination)
        defer { try? output.close() }
        for (key, value) in fields.sorted(by: { $0.key < $1.key }) {
            try output.write(contentsOf: Data("--\(boundary)\r\nContent-Disposition: form-data; name=\"\(key)\"\r\n\r\n\(value)\r\n".utf8))
        }
        try output.write(contentsOf: Data("--\(boundary)\r\nContent-Disposition: form-data; name=\"audio\"; filename=\"capture.m4a\"\r\nContent-Type: audio/mp4\r\n\r\n".utf8))
        let input = try FileHandle(forReadingFrom: source)
        defer { try? input.close() }
        while let chunk = try input.read(upToCount: 65_536), !chunk.isEmpty {
            try output.write(contentsOf: chunk)
        }
        try output.write(contentsOf: Data("\r\n--\(boundary)--\r\n".utf8))
    }

    @objc func upload(_ call: CAPPluginCall) {
        respond(call) {
            let owner = try self.owner()
            let id = try self.draftId(call)
            let retryFailed = call.getBool("retryFailed") == true
            let draft = try self.recorder.load(owner: owner, id: id)
            if draft.text == nil, draft.speechEngine.isLocal, draft.transcript == nil {
                // Fail closed: audio recorded for on-device speech is never uploaded here.
                throw GustSpeechError.needsTranscript
            }
            if let text = draft.text ?? draft.transcript {
                var fields: [String: Any] = [
                    "text": text, "client_capture_id": id.uuidString.lowercased(),
                    "recorded_at": ISO8601DateFormatter().string(from: draft.recordedAt),
                    "recorded_timezone": draft.timezone, "retry_failed": retryFailed
                ]
                if draft.text == nil { fields["local_engine"] = draft.speechEngine.rawValue }
                let json = String(decoding: try JSONSerialization.data(withJSONObject: fields), as: UTF8.self)
                let background = GustBackgroundTime(name: "Gust capture")
                defer { background.end() }
                let response = try await self.sendTracked(draft, owner: owner) {
                    try await self.transport.send(path: "/captures/text", method: "POST", json: json)
                }
                return try await self.confirmUpload(response, owner: owner, id: id, isVoice: draft.text == nil)
            }
            let transferKey = "\(owner.uuidString):\(id.uuidString)"
            try await GustBackgroundUpload.shared.reserve(key: transferKey)
            defer { GustBackgroundUpload.shared.release(key: transferKey) }
            self.recorder.cleanupStaleUploads(owner: owner, id: id)
            let source = try self.recorder.recording(owner: owner, id: id)
            let boundary = UUID().uuidString
            let form = source.deletingLastPathComponent().appendingPathComponent("upload-\(boundary).form")
            defer {
                do { try FileManager.default.removeItem(at: form) } catch {
                    if FileManager.default.fileExists(atPath: form.path) {
                        self.notifyListeners("cleanupFailed", data: [:])
                    }
                }
            }
            let fields = [
                "client_capture_id": id.uuidString.lowercased(),
                "recorded_at": ISO8601DateFormatter().string(from: draft.recordedAt),
                "recorded_timezone": draft.timezone,
                "retry_failed": retryFailed ? "true" : "false"
            ]
            try await Task.detached(priority: .userInitiated) {
                try Self.writeMultipartForm(source: source, destination: form, boundary: boundary, fields: fields)
            }.value
            GustBackgroundUpload.shared.beginPostWork()
            defer { GustBackgroundUpload.shared.endPostWork() }
            let result = try await self.sendTracked(draft, owner: owner) {
                try await self.transport.send(
                    path: "/captures/voice", method: "POST", file: form,
                    contentType: "multipart/form-data; boundary=\(boundary)",
                    transferKey: transferKey
                )
            }
            return try await self.confirmUpload(result, owner: owner, id: id, isVoice: true)
        }
    }

    /// Marks the draft before its request leaves, so a restart retries the same payload under the same
    /// ID. Only errors that prove no connection was made undo a first attempt's mark.
    @MainActor
    private func sendTracked(_ draft: GustRecorder.Draft, owner: UUID,
                             _ request: () async throws -> GustResponse) async throws -> GustResponse {
        try recorder.markUploadStarted(owner: owner, id: draft.id)
        do {
            return try await request()
        } catch let error as URLError where !draft.mayHaveReachedServer && [
            .notConnectedToInternet, .cannotFindHost, .cannotConnectToHost, .dnsLookupFailed, .dataNotAllowed
        ].contains(error.code) {
            try recorder.markUploadStarted(owner: owner, id: draft.id, false)
            throw error
        }
    }

    private func speechEngine(_ call: CAPPluginCall, _ key: String = "engine") throws -> GustSpeechEngine {
        guard let value = call.getString(key), let engine = GustSpeechEngine(rawValue: value) else {
            throw GustNativeError.invalidRequest
        }
        return engine
    }

    @MainActor
    private func describeVoice(owner: UUID) async -> JSObject {
        let config = GustVoiceConfig.load(owner: owner)
        var result: JSObject = [
            "engine": config.engine.rawValue,
            "apple_speech": await GustSpeech.state(of: .apple).rawValue,
            "tinyasr": await GustSpeech.state(of: .tiny).rawValue
        ]
        if let fallback = config.offlineFallback { result["offlineFallback"] = fallback.rawValue }
        return result
    }

    @objc func voiceState(_ call: CAPPluginCall) {
        respond(call) { await self.describeVoice(owner: try self.owner()) }
    }

    @objc func setVoiceConfig(_ call: CAPPluginCall) {
        respond(call) {
            let owner = try self.owner()
            var config = GustVoiceConfig.load(owner: owner)
            if call.getString("engine") != nil {
                let engine = try self.speechEngine(call)
                if engine.isLocal, engine != config.engine, await GustSpeech.state(of: engine) != .ready {
                    throw GustSpeechError.notInstalled
                }
                config.engine = engine
            }
            if let fallback = call.getString("offlineFallback") {
                if fallback == "none" {
                    config.offlineFallback = nil
                } else {
                    let engine = try self.speechEngine(call, "offlineFallback")
                    guard engine.isLocal else { throw GustNativeError.invalidRequest }
                    guard await GustSpeech.state(of: engine) == .ready else { throw GustSpeechError.notInstalled }
                    config.offlineFallback = engine
                }
            }
            if let hints = call.getArray("hints") as? [String] { config.hints = GustSpeech.bounded(hints) }
            guard try self.owner() == owner else { throw GustNativeError.signInRequired }
            try config.save(owner: owner)
            return await self.describeVoice(owner: owner)
        }
    }

    @objc func downloadVoice(_ call: CAPPluginCall) {
        respond(call) {
            let owner = try self.owner()
            let engine = try self.speechEngine(call)
            let meter = GustProgressMeter()
            try await GustSpeech.install(engine) { value in
                guard let percent = meter.step(value) else { return }
                DispatchQueue.main.async {
                    self.notifyListeners("voiceDownload", data: ["engine": engine.rawValue, "percent": percent])
                }
            }
            return await self.describeVoice(owner: owner)
        }
    }

    @objc func cancelVoiceDownload(_ call: CAPPluginCall) {
        respond(call) {
            _ = try self.owner()
            GustSpeechPack.shared.cancel()
            return [:]
        }
    }

    /// Apple manages its own speech files; only the TinyASR download is Gust's to delete.
    @objc func removeVoice(_ call: CAPPluginCall) {
        respond(call) {
            let owner = try self.owner()
            try GustSpeechPack.shared.remove()
            return await self.describeVoice(owner: owner)
        }
    }

    /// Turns one saved recording into text on this iPhone. Repeated taps join the same work, and the
    /// recording is untouched whatever happens.
    @objc func transcribe(_ call: CAPPluginCall) {
        respond(call) {
            let owner = try self.owner()
            let id = try self.draftId(call)
            guard self.recorder.active?.id != id else { throw GustNativeError.recording }
            let requested = call.getString("engine") == nil ? nil : try self.speechEngine(call)
            if let running = self.transcribing[id] { return self.describe(try await running.value) }
            let recorder = self.recorder
            let config = GustVoiceConfig.load(owner: owner)
            let work = Task.detached(priority: .userInitiated) {
                let saved = try recorder.load(owner: owner, id: id)
                let engine = requested ?? saved.speechEngine
                let draft = try recorder.useLocal(owner: owner, id: id, engine: engine)
                if draft.transcript != nil { return draft }
                let text = try await GustSpeech.transcribe(
                    recorder.recording(owner: owner, id: id), engine: engine, hints: config.hints ?? []
                )
                return try recorder.saveTranscript(owner: owner, id: id, text: text, engine: engine)
            }
            self.transcribing[id] = work
            let background = GustBackgroundTime(name: "Gust transcription")
            defer {
                self.transcribing[id] = nil
                background.end()
            }
            let draft = try await work.value
            guard try self.owner() == owner else { throw GustNativeError.signInRequired }
            return self.describe(draft)
        }
    }

    @objc func switchToCloud(_ call: CAPPluginCall) {
        respond(call) {
            let id = try self.draftId(call)
            guard self.transcribing[id] == nil else { throw GustNativeError.transferPending }
            return self.describe(try self.recorder.useCloud(owner: self.owner(), id: id))
        }
    }

    @MainActor
    private func confirmUpload(_ result: GustResponse, owner: UUID, id: UUID, isVoice: Bool) async throws -> JSObject {
        if (200..<300).contains(result.status),
           let payload = try JSONSerialization.jsonObject(with: Data(result.body.utf8)) as? [String: Any],
           let capture = payload["capture_id"] as? String,
           let status = payload["status"] as? String,
           ["ready_for_review", "completed", "submitted"].contains(status) {
            try recorder.confirm(owner: owner, id: id, capture: capture)
            if status == "ready_for_review" {
                await notifyCaptureReadyIfBackgrounded(
                    captureId: capture, alert: GustCaptureAlert.wording(in: payload), isVoice: isVoice
                )
            }
        }
        return payload(result)
    }

    @MainActor
    private func notifyCaptureReadyIfBackgrounded(captureId: String, alert: [String: String], isVoice: Bool) async {
        guard UIApplication.shared.applicationState == .background else { return }
        let center = UNUserNotificationCenter.current()
        let settings = await center.notificationSettings()
        guard UIApplication.shared.applicationState == .background,
              settings.authorizationStatus == .authorized ||
              settings.authorizationStatus == .provisional else { return }
        try? await center.add(GustCaptureAlert.request(capture: captureId, alert: alert, isVoice: isVoice))
    }

    @objc func haptic(_ call: CAPPluginCall) {
        let style = call.getString("style") ?? "light"
        DispatchQueue.main.async {
            switch style {
            case "success":
                let generator = UINotificationFeedbackGenerator()
                generator.prepare()
                generator.notificationOccurred(.success)
            case "error":
                let generator = UINotificationFeedbackGenerator()
                generator.prepare()
                generator.notificationOccurred(.error)
            case "warning":
                let generator = UINotificationFeedbackGenerator()
                generator.prepare()
                generator.notificationOccurred(.warning)
            default:
                let generator = UIImpactFeedbackGenerator(style: .light)
                generator.prepare()
                generator.impactOccurred()
            }
            call.resolve([:])
        }
    }

    @objc func openSettings(_ call: CAPPluginCall) {
        respond(call) {
            if let url = URL(string: UIApplication.openSettingsURLString) { await UIApplication.shared.open(url) }
            return [:]
        }
    }

    @objc func enablePush(_ call: CAPPluginCall) {
        respond(call) {
            _ = try self.owner()
            let allowed = try await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge])
            if allowed { UIApplication.shared.registerForRemoteNotifications() }
            return ["allowed": allowed]
        }
    }

    @objc func takePushTask(_ call: CAPPluginCall) {
        respond(call) {
            _ = try self.owner()
            let task = GustPush.task
            let openReview = GustPush.openReview
            GustPush.task = nil
            GustPush.openReview = false
            var response: JSObject = [:]
            if let task { response["taskId"] = task }
            if openReview { response["openReview"] = true }
            return response
        }
    }

    @objc func pushState(_ call: CAPPluginCall) {
        respond(call) {
            _ = try self.owner()
            let settings = await UNUserNotificationCenter.current().notificationSettings()
            var response: JSObject = ["allowed": settings.authorizationStatus == .authorized ||
                                      settings.authorizationStatus == .provisional]
            if let token = GustPush.token { response["token"] = token }
            if let error = GustPush.error { response["error"] = error }
            response["environment"] = Bundle.main.object(forInfoDictionaryKey: "GustPushEnvironment") as? String
                ?? "development"
            return response
        }
    }
}

/// Asks iOS for a little extra time so a capture finishes when the app is left mid-way.
@MainActor
private final class GustBackgroundTime {
    private var identifier = UIBackgroundTaskIdentifier.invalid

    init(name: String) {
        identifier = UIApplication.shared.beginBackgroundTask(withName: name) { [weak self] in
            MainActor.assumeIsolated { self?.end() }
        }
    }

    func end() {
        guard identifier != .invalid else { return }
        UIApplication.shared.endBackgroundTask(identifier)
        identifier = .invalid
    }
}

/// Turns frequent download callbacks into whole-percent steps.
private final class GustProgressMeter: @unchecked Sendable {
    private let lock = NSLock()
    private var last = -1

    func step(_ value: Double) -> Int? {
        let percent = Int((min(1, max(0, value)) * 100).rounded(.down))
        return lock.withLock {
            guard percent > last else { return nil }
            last = percent
            return percent
        }
    }
}

@MainActor
enum GustPush {
    nonisolated static let changed = Notification.Name("gustPushChanged")
    static var token: String?
    static var task: String?
    static var openReview = false
    static var error: String?
}
