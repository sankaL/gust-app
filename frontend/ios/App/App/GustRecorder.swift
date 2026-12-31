import AVFoundation
import Foundation

final class GustRecorder: NSObject, AVAudioPlayerDelegate, @unchecked Sendable {
    struct Draft: Codable {
        let id: UUID
        let recordedAt: Date
        let timezone: String
        var state: String
        var captureId: String?
        var text: String?
        /// Chosen when the recording starts, so a later settings change never redirects saved audio.
        /// Missing on drafts from older versions, which were always cloud recordings.
        var engine: GustSpeechEngine?
        /// Words heard on this iPhone. Frozen once set, so every retry sends the same text.
        var transcript: String?
        /// Set before the first request that may reach the server under this draft's ID.
        var uploadStarted: Bool?

        var speechEngine: GustSpeechEngine { engine ?? .cloud }
        /// Older versions kept no record of requests, so their voice drafts count as possibly sent.
        var mayHaveReachedServer: Bool { uploadStarted == true || (engine == nil && text == nil) }
    }

    private nonisolated static let draftLock = NSLock()
    private nonisolated var files: FileManager { FileManager.default }
    nonisolated override init() { super.init() }
    private var engine: AVAudioEngine?
    private let writer = NSLock()
    private var segment: AVAudioFile?
    private var pending: URL?
    private var segmentFrames: AVAudioFramePosition = 0
    private var samples: AVAudioFramePosition = 0
    private var rate: Double = 1
    private var level: Float = 0
    private var failure = false
    private var isWriting = false
    private var recordingGeneration: UInt64 = 0
    private var limitSignaled = false
    private var onLimitReached: (@Sendable () -> Void)?
    private(set) var active: Draft?
    var activeEngine: AVAudioEngine? { engine }
    private var activeOwner: UUID?
    private var activeFolder: URL?
    private var player: AVAudioPlayer?
    private var playerOwner: UUID?
    private var playerDraftId: UUID?

    private nonisolated func directory(_ owner: UUID, _ id: UUID? = nil) throws -> URL {
        var root = try files.url(for: .applicationSupportDirectory, in: .userDomainMask,
                                 appropriateFor: nil, create: true)
            .appendingPathComponent("GustDrafts", isDirectory: true)
        try files.createDirectory(at: root, withIntermediateDirectories: true,
                                  attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication])
        var resources = URLResourceValues()
        resources.isExcludedFromBackup = true
        try root.setResourceValues(resources)
        let ownerFolder = root.appendingPathComponent(owner.uuidString, isDirectory: true)
        return id.map { ownerFolder.appendingPathComponent($0.uuidString, isDirectory: true) } ?? ownerFolder
    }

    func saveText(owner: UUID, text: String, timezone: String) throws -> Draft {
        guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, text.utf16.count <= 20_000 else {
            throw GustNativeError.invalidRequest
        }
        if let previous = try list(owner: owner).first(where: { draft in
            draft.state == "saved" && draft.text == text && draft.timezone == timezone &&
                Date().timeIntervalSince(draft.recordedAt) < 24 * 60 * 60
        }) { return previous }
        let draft = Draft(id: UUID(), recordedAt: Date(), timezone: timezone, state: "saved", text: text)
        let folder = try directory(owner, draft.id)
        try files.createDirectory(at: folder, withIntermediateDirectories: true,
                                  attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication])
        try write(draft, at: folder)
        return draft
    }

    func start(owner: UUID, timezone: String, engine speechEngine: GustSpeechEngine = .cloud,
               onLimitReached: (@Sendable () -> Void)? = nil) throws -> Draft {
        guard active == nil else { throw GustNativeError.recording }
        stopPlayback()
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playAndRecord, mode: .default, options: [.defaultToSpeaker, .allowBluetoothHFP])
        try session.setActive(true)

        let freshEngine = AVAudioEngine()
        let input = freshEngine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else {
            try? session.setActive(false, options: .notifyOthersOnDeactivation)
            throw GustNativeError.recording
        }

        let draft: Draft
        let folder: URL
        do {
            draft = Draft(id: UUID(), recordedAt: Date(), timezone: timezone, state: "recording",
                          engine: speechEngine)
            folder = try directory(owner, draft.id)
            try files.createDirectory(at: folder, withIntermediateDirectories: true,
                                      attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication])
            try write(draft, at: folder)
        } catch {
            try? session.setActive(false, options: .notifyOthersOnDeactivation)
            throw error
        }

        engine = freshEngine
        active = draft
        activeOwner = owner
        activeFolder = folder
        let generation: UInt64 = writer.withLock {
            recordingGeneration &+= 1
            isWriting = true
            segment = nil
            pending = nil
            samples = 0
            rate = format.sampleRate
            segmentFrames = 0
            level = 0
            failure = false
            limitSignaled = false
            self.onLimitReached = onLimitReached
            return recordingGeneration
        }
        input.installTap(onBus: 0, bufferSize: 2048, format: format) { [weak self] buffer, _ in
            self?.append(buffer, format: format, folder: folder, generation: generation)
        }
        do {
            try freshEngine.start()
        } catch {
            try? interrupt()
            let recorded = writer.withLock { samples }
            if recorded == 0 {
                try? files.removeItem(at: folder)
            }
            throw error
        }
        return draft
    }

    private func append(_ buffer: AVAudioPCMBuffer, format: AVAudioFormat, folder: URL, generation: UInt64) {
        let notifyLimit: (@Sendable () -> Void)? = writer.withLock {
            let maxSamples = Int64(format.sampleRate * 600)
            guard isWriting, recordingGeneration == generation, !failure, samples < maxSamples else { return nil }
            do {
                if segment == nil {
                    let url = folder.appendingPathComponent(String(format: "%012lld.open.caf", samples))
                    let fileSettings: [String: Any] = [
                        AVFormatIDKey: kAudioFormatLinearPCM,
                        AVSampleRateKey: format.sampleRate,
                        AVNumberOfChannelsKey: format.channelCount,
                        AVLinearPCMBitDepthKey: 32,
                        AVLinearPCMIsFloatKey: true,
                        AVLinearPCMIsBigEndianKey: false,
                        AVLinearPCMIsNonInterleaved: false
                    ]
                    segment = try AVAudioFile(forWriting: url, settings: fileSettings,
                                              commonFormat: format.commonFormat, interleaved: format.isInterleaved)
                    pending = url
                }
                try segment?.write(from: buffer)
                samples += Int64(buffer.frameLength)
                segmentFrames += Int64(buffer.frameLength)
                if let channel = buffer.floatChannelData?[0], buffer.frameLength > 0 {
                    let stride = max(1, Int(buffer.frameLength) / 64)
                    var square: Float = 0
                    var count: Float = 0
                    for index in Swift.stride(from: 0, to: Int(buffer.frameLength), by: stride) {
                        square += channel[index] * channel[index]
                        count += 1
                    }
                    level = min(1, sqrt(square / max(1, count)) * 4.5)
                }
                if segmentFrames >= Int64(format.sampleRate * 4) { try checkpoint() }
                if samples >= maxSamples, !limitSignaled {
                    limitSignaled = true
                    return onLimitReached
                }
                return nil
            } catch {
                failure = true
                if !limitSignaled {
                    limitSignaled = true
                    return onLimitReached
                }
                return nil
            }
        }
        notifyLimit?()
    }

    private func checkpoint() throws {
        segment = nil
        defer {
            pending = nil
            segmentFrames = 0
        }
        if let url = pending, segmentFrames > 0 {
            let name = url.lastPathComponent.replacingOccurrences(of: ".open.caf", with: ".caf")
            try files.moveItem(at: url, to: url.deletingLastPathComponent().appendingPathComponent(name))
        }
    }

    private func stopEngine() throws {
        if let activeEngine = engine {
            activeEngine.stop()
            activeEngine.inputNode.removeTap(onBus: 0)
            activeEngine.reset()
        }
        engine = nil
        active = nil
        activeOwner = nil
        activeFolder = nil

        defer {
            do {
                try AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
            } catch let error as NSError where error.domain == NSOSStatusErrorDomain &&
                error.code == Int(AVAudioSession.ErrorCode.isBusy.rawValue) {
                // Expected during an incoming phone-call interruption.
            } catch {
                // Session deactivation failure should not discard already-checkpointed audio.
            }
        }
        let failed = try writer.withLock {
            isWriting = false
            onLimitReached = nil
            level = 0
            try checkpoint()
            return failure
        }
        if failed { throw GustNativeError.storage }
    }

    func interrupt() throws {
        guard var draft = active, let folder = activeFolder else { return }
        draft.state = "interrupted"
        let recorded = writer.withLock { samples }
        do { try stopEngine() } catch {
            if hasRecoverableAudio(at: folder) {
                try write(draft, at: folder)
            } else {
                try? files.removeItem(at: folder)
            }
            throw error
        }
        if recorded > 0 || hasRecoverableAudio(at: folder) {
            try write(draft, at: folder)
        } else {
            try? files.removeItem(at: folder)
        }
    }

    private nonisolated func hasRecoverableAudio(at folder: URL) -> Bool {
        guard let items = try? files.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil) else {
            return false
        }
        return items.contains { url in
            url.lastPathComponent == "capture.m4a" ||
                (url.pathExtension == "caf" && !url.lastPathComponent.hasSuffix(".open.caf"))
        }
    }

    /// Stops recording on the caller's thread and returns the draft ID so heavy AAC encoding
    /// can run off the main actor.
    func stopForFinalization(owner: UUID) throws -> UUID {
        guard let draft = active else { throw GustNativeError.recording }
        guard activeOwner == owner else { throw GustNativeError.signInRequired }
        let folder = try directory(owner, draft.id)
        try interrupt()
        guard hasRecoverableAudio(at: folder) else { throw GustNativeError.recording }
        return draft.id
    }

    func signal() -> (level: Float, seconds: Double) {
        writer.withLock { (level, Double(samples) / rate) }
    }

    func shouldStop() -> Bool {
        guard active != nil else { return false }
        return writer.withLock { failure || samples >= Int64(rate * 600) }
    }

    nonisolated func storageBytes(owner: UUID) throws -> Int {
        let folder = try directory(owner)
        guard files.fileExists(atPath: folder.path),
              let enumerator = files.enumerator(at: folder, includingPropertiesForKeys: [.isRegularFileKey, .fileSizeKey],
                                                options: [.skipsHiddenFiles]) else { return 0 }
        var total = 0
        for case let url as URL in enumerator {
            let values = try? url.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey])
            if values?.isRegularFile == true { total += values?.fileSize ?? 0 }
        }
        return total
    }

    nonisolated func list(owner: UUID, excludingActiveId: UUID? = nil) throws -> [Draft] {
        let folder = try directory(owner)
        guard files.fileExists(atPath: folder.path) else { return [] }
        return try files.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil).compactMap { url in
            guard let id = UUID(uuidString: url.lastPathComponent), id != excludingActiveId else { return nil }
            guard let draft = try? load(owner: owner, id: id) else { return nil }
            var normalized = draft
            if normalized.state == "recording" { normalized.state = "interrupted" }
            if normalized.text == nil && normalized.state == "interrupted" && !hasRecoverableAudio(at: url) {
                try? files.removeItem(at: url)
                return nil
            }
            return normalized
        }.sorted { $0.recordedAt > $1.recordedAt }
    }

    nonisolated func load(owner: UUID, id: UUID) throws -> Draft {
        let folder = try directory(owner, id)
        return try JSONDecoder().decode(Draft.self, from: Data(contentsOf: folder.appendingPathComponent("draft.json")))
    }

    private nonisolated func write(_ draft: Draft, at folder: URL) throws {
        let data = try JSONEncoder().encode(draft)
        try data.write(to: folder.appendingPathComponent("draft.json"),
                       options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }

    @discardableResult
    private nonisolated func update(owner: UUID, id: UUID, _ change: (inout Draft) throws -> Void) throws -> Draft {
        try Self.draftLock.withLock {
            var draft = try load(owner: owner, id: id)
            try change(&draft)
            try write(draft, at: directory(owner, id))
            return draft
        }
    }

    /// Settles which on-device recognizer reads this recording. A cloud recording may move here only
    /// while no request for it can have reached the server.
    nonisolated func useLocal(owner: UUID, id: UUID, engine: GustSpeechEngine) throws -> Draft {
        try update(owner: owner, id: id) { draft in
            guard draft.text == nil, engine.isLocal else { throw GustNativeError.invalidRequest }
            guard draft.transcript == nil else { return }
            guard !draft.mayHaveReachedServer else { throw GustSpeechError.alreadySent }
            draft.engine = engine
        }
    }

    /// Keeps the first transcript. A draft that changed engine or was removed meanwhile is left alone.
    nonisolated func saveTranscript(owner: UUID, id: UUID, text: String, engine: GustSpeechEngine) throws -> Draft {
        try update(owner: owner, id: id) { draft in
            guard draft.transcript == nil else { return }
            guard draft.engine == engine, draft.uploadStarted != true else { throw GustSpeechError.alreadySent }
            draft.transcript = text
        }
    }

    /// Only an explicit choice sends a local recording to the cloud, and only before anything was sent.
    nonisolated func useCloud(owner: UUID, id: UUID) throws -> Draft {
        try update(owner: owner, id: id) { draft in
            guard draft.speechEngine.isLocal else { return }
            guard draft.uploadStarted != true else { throw GustSpeechError.alreadySent }
            draft.engine = .cloud
            draft.transcript = nil
        }
    }

    /// Records whether the server may already know this draft.
    nonisolated func markUploadStarted(owner: UUID, id: UUID, _ started: Bool = true) throws {
        try update(owner: owner, id: id) { $0.uploadStarted = started }
    }

    nonisolated func prepare(owner: UUID, id: UUID) throws -> Draft {
        let folder = try directory(owner, id)
        var draft = try load(owner: owner, id: id)
        if draft.state == "saved" || draft.state == "review" { return draft }
        let parts = try files.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)
            .filter { $0.pathExtension == "caf" && !$0.lastPathComponent.hasSuffix(".open.caf") }
            .sorted { $0.lastPathComponent < $1.lastPathComponent }
        guard let firstURL = parts.first else { throw GustNativeError.recording }
        let first = try AVAudioFile(forReading: firstURL)
        let format = first.processingFormat
        let final = folder.appendingPathComponent("capture.m4a")
        let candidate = folder.appendingPathComponent("finalizing-\(UUID().uuidString).m4a")
        defer { try? files.removeItem(at: candidate) }
        try encode(parts, at: candidate, format: format)
        let probe = try AVAudioFile(forReading: candidate)
        let length = try candidate.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
        guard probe.length > 0, length > 0 else {
            throw GustNativeError.recording
        }
        if length > 10 * 1024 * 1024 {
            let exportFallback = folder.appendingPathComponent("finalizing.m4a")
            if files.fileExists(atPath: exportFallback.path) {
                _ = try? files.replaceItemAt(exportFallback, withItemAt: candidate)
            } else {
                try? files.moveItem(at: candidate, to: exportFallback)
            }
            throw GustNativeError.recording
        }
        if files.fileExists(atPath: final.path) {
            _ = try files.replaceItemAt(final, withItemAt: candidate)
        } else {
            try files.moveItem(at: candidate, to: final)
        }
        draft.state = "saved"
        try write(draft, at: folder)
        // Reclaim uncompressed PCM segments now that the verified M4A is durably saved.
        if let contents = try? files.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil) {
            for item in contents where item.pathExtension == "caf" {
                try? files.removeItem(at: item)
            }
        }
        return draft
    }

    private nonisolated func encode(_ parts: [URL], at output: URL, format: AVAudioFormat) throws {
        // Clamp AAC bitrate for low-rate Bluetooth HFP inputs (e.g., 8 kHz mono rejects 64 kbps).
        let bitRate = max(16_000, min(64_000, Int(format.sampleRate) * 2))
        let channels = max(1, min(2, Int(format.channelCount)))
        let settings: [String: Any] = [
            AVFormatIDKey: kAudioFormatMPEG4AAC,
            AVSampleRateKey: format.sampleRate,
            AVNumberOfChannelsKey: channels,
            AVEncoderBitRateKey: bitRate
        ]
        let destination = try AVAudioFile(forWriting: output, settings: settings,
                                          commonFormat: format.commonFormat, interleaved: format.isInterleaved)
        guard let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 8192) else {
            throw GustNativeError.recording
        }
        for part in parts {
            let source = try AVAudioFile(forReading: part)
            while source.framePosition < source.length {
                try source.read(into: buffer)
                guard buffer.frameLength > 0 else { throw GustNativeError.recording }
                try destination.write(from: buffer)
            }
        }
        if #available(iOS 18, *) {
            destination.close()
        }
    }

    nonisolated func recording(owner: UUID, id: UUID) throws -> URL {
        let draft = try load(owner: owner, id: id)
        guard draft.state == "saved" || draft.state == "review" else { throw GustNativeError.recording }
        return try directory(owner, id).appendingPathComponent("capture.m4a")
    }

    nonisolated func cleanupStaleUploads(owner: UUID, id: UUID) {
        guard let folder = try? directory(owner, id),
              let items = try? files.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil) else { return }
        for item in items where item.lastPathComponent.hasPrefix("upload-") && item.pathExtension == "form" {
            try? files.removeItem(at: item)
        }
    }

    nonisolated func exportURL(owner: UUID, id: UUID) throws -> URL {
        var draft = try load(owner: owner, id: id)
        if let text = draft.text {
            let url = try directory(owner, id).appendingPathComponent("Gust draft.txt")
            try Data(text.utf8).write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
            return url
        }
        do {
            draft = try prepare(owner: owner, id: id)
            return try recording(owner: owner, id: draft.id)
        } catch {
            let candidate = try directory(owner, id).appendingPathComponent("finalizing.m4a")
            if let file = try? AVAudioFile(forReading: candidate), file.length > 0 { return candidate }
            throw error
        }
    }

    nonisolated func confirm(owner: UUID, id: UUID, capture: String) throws {
        guard UUID(uuidString: capture) != nil else { throw GustNativeError.invalidRequest }
        try update(owner: owner, id: id) { draft in
            draft.state = "review"
            draft.captureId = capture
        }
        cleanupStaleUploads(owner: owner, id: id)
    }

    func play(owner: UUID, id: UUID) throws {
        guard active == nil else { throw GustNativeError.recording }
        if player?.isPlaying == true, playerDraftId == id {
            stopPlayback()
            return
        }
        stopPlayback()
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playback, mode: .default)
        try session.setActive(true)
        let nextPlayer: AVAudioPlayer
        do {
            nextPlayer = try AVAudioPlayer(contentsOf: recording(owner: owner, id: id))
        } catch {
            try? session.setActive(false, options: .notifyOthersOnDeactivation)
            throw error
        }
        nextPlayer.delegate = self
        player = nextPlayer
        playerOwner = owner
        playerDraftId = id
        guard nextPlayer.play() else {
            stopPlayback()
            throw GustNativeError.recording
        }
    }

    func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        guard player === self.player else { return }
        stopPlayback()
    }

    func audioPlayerDecodeErrorDidOccur(_ player: AVAudioPlayer, error: Error?) {
        guard player === self.player else { return }
        stopPlayback()
    }

    func stopPlayback() {
        let hadPlayer = player != nil
        player?.stop()
        player = nil
        playerOwner = nil
        playerDraftId = nil
        if hadPlayer, active == nil {
            try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        }
    }

    func remove(owner: UUID, id: UUID) throws {
        if active?.id == id { try interrupt() }
        if playerOwner == owner, playerDraftId == id { stopPlayback() }
        let folder = try directory(owner, id)
        if files.fileExists(atPath: folder.path) { try files.removeItem(at: folder) }
    }
}
