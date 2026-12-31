import AVFoundation
import CryptoKit
import Foundation
import Speech
#if canImport(TinyASR)
import TinyASR
#endif

/// Where a recording is turned into text. Raw values are shared with the web layer and the API.
enum GustSpeechEngine: String, Codable, Sendable {
    case cloud
    case apple = "apple_speech"
    case tiny = "tinyasr"

    var isLocal: Bool { self != .cloud }
}

enum GustSpeechError: String, LocalizedError {
    case unavailable, notInstalled, noSpeech, damagedPack, lowStorage, download, cancelled
    case needsTranscript, alreadySent, failed

    var errorDescription: String? {
        switch self {
        case .unavailable: return "This on-device recognizer is not available on this iPhone."
        case .notInstalled: return "Download the on-device speech files in Settings first."
        case .noSpeech: return "No speech was detected in this recording."
        case .damagedPack: return "The speech download was damaged. Download it again in Settings."
        case .lowStorage: return "Free up about 120 MB on this iPhone, then try the download again."
        case .download: return "The speech download did not finish. Check your connection and try again."
        case .cancelled: return "The speech download was cancelled."
        case .needsTranscript: return "This recording is set to stay on this iPhone. Transcribe it here first."
        case .alreadySent: return "This recording was already sent. Retry it to finish."
        case .failed: return "This iPhone could not transcribe the recording. It is still saved."
        }
    }
}

/// Speech choices for one account on this iPhone. They stay on the device because another phone
/// may not have the same recognizer installed.
struct GustVoiceConfig: Codable, Equatable, Sendable {
    var engine: GustSpeechEngine = .cloud
    var offlineFallback: GustSpeechEngine?
    /// The last vocabulary Gust sent, so names are still recognized without a connection.
    var hints: [String]?

    private static func key(_ owner: UUID) -> String { "gust.voice.\(owner.uuidString)" }

    static func load(owner: UUID) -> GustVoiceConfig {
        guard let data = UserDefaults.standard.data(forKey: key(owner)),
              let config = try? JSONDecoder().decode(GustVoiceConfig.self, from: data) else {
            return GustVoiceConfig()
        }
        return config
    }

    func save(owner: UUID) throws {
        UserDefaults.standard.set(try JSONEncoder().encode(self), forKey: Self.key(owner))
    }

    static func forgetHints(owner: UUID) throws {
        var config = load(owner: owner)
        guard config.hints != nil else { return }
        config.hints = nil
        try config.save(owner: owner)
    }
}

enum GustSpeechState: String, Sendable {
    case ready, downloadable, downloading, unsupported
}

enum GustSpeech {
    static func state(of engine: GustSpeechEngine) async -> GustSpeechState {
        switch engine {
        case .cloud:
            return .ready
        case .apple:
            guard #available(iOS 26, macOS 26, *) else { return .unsupported }
            return await GustAppleSpeech.state()
        case .tiny:
            return GustTinySpeech.state()
        }
    }

    static func install(_ engine: GustSpeechEngine,
                        progress: @escaping @Sendable (Double) -> Void) async throws {
        switch engine {
        case .cloud:
            return
        case .apple:
            guard #available(iOS 26, macOS 26, *) else { throw GustSpeechError.unavailable }
            try await GustAppleSpeech.install(progress: progress)
        case .tiny:
            guard GustTinySpeech.isSupported else { throw GustSpeechError.unavailable }
            try await GustSpeechPack.shared.install(progress: progress)
        }
    }

    /// The backend already ranks and checks hints; this only guards the native boundary.
    static func bounded(_ hints: [String]) -> [String] {
        Array(hints.filter { !$0.isEmpty && $0.count <= 50 }.prefix(50))
    }

    /// Reads one saved recording. Audio never leaves this process.
    static func transcribe(_ recording: URL, engine: GustSpeechEngine, hints: [String]) async throws -> String {
        let words = bounded(hints)
        let text: String
        switch engine {
        case .cloud:
            throw GustSpeechError.unavailable
        case .apple:
            guard #available(iOS 26, macOS 26, *) else { throw GustSpeechError.unavailable }
            text = try await GustAppleSpeech.transcribe(recording, hints: words)
        case .tiny:
            text = try await Task.detached(priority: .userInitiated) {
                try GustTinySpeech.transcribe(recording, hints: words)
            }.value
        }
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { throw GustSpeechError.noSpeech }
        return trimmed
    }
}

// MARK: - Apple

@available(iOS 26, macOS 26, *)
private enum GustAppleSpeech {
    private enum Recognizer {
        case speech(SpeechTranscriber)
        case dictation(DictationTranscriber)

        var module: any SpeechModule {
            switch self {
            case .speech(let module): return module
            case .dictation(let module): return module
            }
        }

        func text() async throws -> String {
            var text = ""
            switch self {
            case .speech(let module):
                for try await result in module.results where result.isFinal {
                    text += String(result.text.characters)
                }
            case .dictation(let module):
                for try await result in module.results where result.isFinal {
                    text += String(result.text.characters)
                }
            }
            return text
        }
    }

    /// The newer speech model when this device has it, otherwise the system dictation model.
    private static func recognizer() async -> Recognizer? {
        let locale = Locale.current
        if SpeechTranscriber.isAvailable,
           let supported = await SpeechTranscriber.supportedLocale(equivalentTo: locale) {
            return .speech(SpeechTranscriber(locale: supported, preset: .transcription))
        }
        if let supported = await DictationTranscriber.supportedLocale(equivalentTo: locale) {
            return .dictation(DictationTranscriber(locale: supported, preset: .longDictation))
        }
        return nil
    }

    static func state() async -> GustSpeechState {
        guard let recognizer = await recognizer() else { return .unsupported }
        switch await AssetInventory.status(forModules: [recognizer.module]) {
        case .installed: return .ready
        case .downloading: return .downloading
        case .supported: return .downloadable
        case .unsupported: return .unsupported
        @unknown default: return .unsupported
        }
    }

    static func install(progress: @escaping @Sendable (Double) -> Void) async throws {
        guard let recognizer = await recognizer() else { throw GustSpeechError.unavailable }
        do {
            guard let request = try await AssetInventory.assetInstallationRequest(
                supporting: [recognizer.module]
            ) else { return }
            let observation = request.progress.observe(\.fractionCompleted) { value, _ in
                progress(value.fractionCompleted)
            }
            defer { observation.invalidate() }
            try await request.downloadAndInstall()
        } catch is CancellationError {
            throw GustSpeechError.cancelled
        } catch {
            throw GustSpeechError.download
        }
    }

    static func transcribe(_ recording: URL, hints: [String]) async throws -> String {
        guard let recognizer = await recognizer() else { throw GustSpeechError.unavailable }
        guard await AssetInventory.status(forModules: [recognizer.module]) == .installed else {
            throw GustSpeechError.notInstalled
        }
        do {
            let analyzer = SpeechAnalyzer(modules: [recognizer.module])
            if !hints.isEmpty {
                let context = AnalysisContext()
                context.contextualStrings[.general] = hints
                // Hints are optional help; a recognizer that refuses them still transcribes.
                try? await analyzer.setContext(context)
            }
            async let text = recognizer.text()
            if let end = try await analyzer.analyzeSequence(from: AVAudioFile(forReading: recording)) {
                try await analyzer.finalizeAndFinish(through: end)
            } else {
                await analyzer.cancelAndFinishNow()
            }
            return try await text
        } catch let error as GustSpeechError {
            throw error
        } catch {
            throw GustSpeechError.failed
        }
    }
}

// MARK: - TinyASR

private enum GustTinySpeech {
    static let language = "en"
    private static let sampleRate = 16_000.0

    static var isSupported: Bool {
        #if canImport(TinyASR)
        return true
        #else
        return false
        #endif
    }

    static func state() -> GustSpeechState {
        guard isSupported else { return .unsupported }
        if GustSpeechPack.shared.isInstalling { return .downloading }
        return GustSpeechPack.shared.isReady ? .ready : .downloadable
    }

    static func transcribe(_ recording: URL, hints: [String]) throws -> String {
        #if canImport(TinyASR)
        let pack = try GustSpeechPack.shared.load()
        var message = [CChar](repeating: 0, count: 512)
        let models = pack.model.withUnsafeBytes { model in
            pack.voiceActivity.withUnsafeBytes { activity in
                tinyasr_load(
                    model.bindMemory(to: UInt8.self).baseAddress, model.count,
                    activity.bindMemory(to: UInt8.self).baseAddress, activity.count,
                    &message, message.count
                )
            }
        }
        guard let models else {
            // Fail closed: an unreadable pack must be downloaded again, never silently replaced.
            try? GustSpeechPack.shared.remove()
            throw GustSpeechError.damagedPack
        }
        defer { tinyasr_free(models) }
        guard let file = tinyasr_file_new(models, language, 0, &message, message.count) else {
            throw GustSpeechError.failed
        }
        defer { tinyasr_file_free(file) }
        if !hints.isEmpty {
            tinyasr_file_set_context(file, hints.joined(separator: ", "), nil, nil, 0)
        }

        var pieces: [String] = []
        func drain() throws {
            while let json = tinyasr_file_next(file) {
                let words = try JSONDecoder().decode([Piece].self, from: Data(String(cString: json).utf8))
                pieces.append(contentsOf: words.map(\.text))
            }
        }
        // A moment of silence first: speech that starts on the first sample can otherwise be missed.
        let lead = [Float](repeating: 0, count: Int(sampleRate * 0.3))
        tinyasr_file_push(file, lead, lead.count)
        try readSamples(recording) { samples in
            tinyasr_file_push(file, samples.baseAddress, samples.count)
            try drain()
        }
        tinyasr_file_finish(file)
        try drain()
        return pieces.joined(separator: " ")
        #else
        throw GustSpeechError.unavailable
        #endif
    }

    private struct Piece: Decodable { let text: String }

    /// Streams the recording as mono 16 kHz float, so a ten-minute capture stays small in memory.
    private static func readSamples(_ url: URL, body: (UnsafeBufferPointer<Float>) throws -> Void) throws {
        let source = try AVAudioFile(forReading: url)
        guard let target = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: sampleRate,
                                         channels: 1, interleaved: false),
              let converter = AVAudioConverter(from: source.processingFormat, to: target),
              let input = AVAudioPCMBuffer(pcmFormat: source.processingFormat, frameCapacity: 16_384),
              let output = AVAudioPCMBuffer(pcmFormat: target, frameCapacity: 16_384) else {
            throw GustSpeechError.failed
        }
        converter.downmix = true
        while true {
            try Task.checkCancellation()
            var readFailure: Error?
            var conversionFailure: NSError?
            let status = converter.convert(to: output, error: &conversionFailure) { _, flag in
                guard source.framePosition < source.length else {
                    flag.pointee = .endOfStream
                    return nil
                }
                do {
                    try source.read(into: input)
                    flag.pointee = .haveData
                    return input
                } catch {
                    readFailure = error
                    flag.pointee = .endOfStream
                    return nil
                }
            }
            if readFailure != nil || conversionFailure != nil || status == .error {
                throw GustSpeechError.failed
            }
            if output.frameLength > 0, let channel = output.floatChannelData?[0] {
                try body(UnsafeBufferPointer(start: channel, count: Int(output.frameLength)))
            }
            if status == .endOfStream { return }
        }
    }
}

// MARK: - TinyASR download

/// The pinned TinyASR model files. Downloaded only when asked, verified before use, and shared by
/// every account on this iPhone because they hold no personal data.
final class GustSpeechPack: @unchecked Sendable {
    static let shared = GustSpeechPack()

    private struct Item {
        let name: String
        let sha256: String
        let size: Int
    }

    // Keep in step with frontend/src/lib/speech/pack.ts.
    private static let revision = "0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239"
    private static let source = URL(
        string: "https://huggingface.co/TelegramMessenger/TinyASR/resolve/\(revision)/models/"
    )!
    private static let model = Item(
        name: "en-ru-uk.tzf",
        sha256: "5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53", size: 38_257_705
    )
    private static let voiceActivity = Item(
        name: "silero_vad.onnx",
        sha256: "4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13", size: 2_204_103
    )
    private static let neededBytes: Int64 = 120_000_000

    private let lock = NSLock()
    private var installing: Task<Void, Error>?

    var isInstalling: Bool { lock.withLock { installing != nil } }

    var isReady: Bool {
        guard let folder = try? folder() else { return false }
        return [Self.model, Self.voiceActivity].allSatisfy { item in
            let url = folder.appendingPathComponent(item.name)
            return (try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize) == item.size
        }
    }

    private func root() throws -> URL {
        try FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask,
                                    appropriateFor: nil, create: true)
            .appendingPathComponent("GustSpeech", isDirectory: true)
    }

    private func folder() throws -> URL {
        try root().appendingPathComponent(Self.revision, isDirectory: true)
    }

    func load() throws -> (model: Data, voiceActivity: Data) {
        guard isReady else { throw GustSpeechError.notInstalled }
        let folder = try folder()
        return (try Data(contentsOf: folder.appendingPathComponent(Self.model.name), options: .mappedIfSafe),
                try Data(contentsOf: folder.appendingPathComponent(Self.voiceActivity.name)))
    }

    func remove() throws {
        cancel()
        let root = try root()
        if FileManager.default.fileExists(atPath: root.path) { try FileManager.default.removeItem(at: root) }
    }

    func cancel() {
        lock.withLock { installing }?.cancel()
    }

    /// Repeated calls join the download that is already running.
    func install(progress: @escaping @Sendable (Double) -> Void) async throws {
        let task: Task<Void, Error> = lock.withLock {
            if let installing { return installing }
            let started = Task.detached(priority: .userInitiated) {
                defer { self.lock.withLock { self.installing = nil } }
                try await self.fetch(progress: progress)
            }
            installing = started
            return started
        }
        try await task.value
    }

    private func fetch(progress: @escaping @Sendable (Double) -> Void) async throws {
        guard !isReady else { return }
        var root = try root()
        let folder = try folder()
        // Leftovers from an interrupted download or an older revision are never reused.
        if FileManager.default.fileExists(atPath: root.path) { try FileManager.default.removeItem(at: root) }
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        var resources = URLResourceValues()
        resources.isExcludedFromBackup = true
        try root.setResourceValues(resources)
        let free = try root.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey])
            .volumeAvailableCapacityForImportantUsage ?? 0
        guard free >= Self.neededBytes else { throw GustSpeechError.lowStorage }

        do {
            try await fetch(Self.voiceActivity, into: folder) { progress($0 * 0.05) }
            try await fetch(Self.model, into: folder) { progress(0.05 + $0 * 0.95) }
        } catch {
            try? FileManager.default.removeItem(at: root)
            if let error = error as? GustSpeechError { throw error }
            let cancelled = error is CancellationError || (error as? URLError)?.code == .cancelled
            throw cancelled ? GustSpeechError.cancelled : GustSpeechError.download
        }
    }

    private func fetch(_ item: Item, into folder: URL, progress: @escaping @Sendable (Double) -> Void) async throws {
        try Task.checkCancellation()
        let packed = folder.appendingPathComponent(item.name + ".gz")
        defer { try? FileManager.default.removeItem(at: packed) }
        try await Self.download(Self.source.appendingPathComponent(item.name + ".gz"), to: packed, progress: progress)
        try Task.checkCancellation()
        let data = try Data(contentsOf: packed, options: .mappedIfSafe)
        let digest = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
        guard digest == item.sha256, let unpacked = Self.gunzip(data), unpacked.count == item.size else {
            throw GustSpeechError.damagedPack
        }
        #if os(iOS)
        let options: Data.WritingOptions = [.atomic, .completeFileProtectionUntilFirstUserAuthentication]
        #else
        let options: Data.WritingOptions = [.atomic]
        #endif
        try unpacked.write(to: folder.appendingPathComponent(item.name), options: options)
    }

    private static func download(_ url: URL, to destination: URL,
                                 progress: @escaping @Sendable (Double) -> Void) async throws {
        // A separate session with no cookies: this is a public file, not a Gust request.
        let configuration = URLSessionConfiguration.ephemeral
        configuration.httpShouldSetCookies = false
        configuration.httpCookieStorage = nil
        configuration.urlCache = nil
        configuration.timeoutIntervalForRequest = 30
        configuration.timeoutIntervalForResource = 900
        let session = URLSession(configuration: configuration)
        defer { session.finishTasksAndInvalidate() }
        let running = RunningDownload()
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (done: CheckedContinuation<Void, Error>) in
                let task = session.downloadTask(with: url) { file, response, error in
                    running.finish()
                    do {
                        if let error { throw error }
                        guard let file, (response as? HTTPURLResponse)?.statusCode == 200 else {
                            throw GustSpeechError.download
                        }
                        try FileManager.default.moveItem(at: file, to: destination)
                        done.resume()
                    } catch {
                        done.resume(throwing: error)
                    }
                }
                running.start(task, progress: progress)
            }
        } onCancel: {
            running.cancel()
        }
    }

    private final class RunningDownload: @unchecked Sendable {
        private let lock = NSLock()
        private var task: URLSessionTask?
        private var observation: NSKeyValueObservation?
        private var isCancelled = false

        func start(_ task: URLSessionTask, progress: @escaping @Sendable (Double) -> Void) {
            let observation = task.progress.observe(\.fractionCompleted) { value, _ in
                progress(value.fractionCompleted)
            }
            let cancelled = lock.withLock {
                self.task = task
                self.observation = observation
                return isCancelled
            }
            task.resume()
            if cancelled { task.cancel() }
        }

        func finish() {
            lock.withLock { observation?.invalidate(); observation = nil }
        }

        func cancel() {
            let task = lock.withLock { isCancelled = true; return self.task }
            task?.cancel()
        }
    }

    /// Unpacks a gzip file made without optional header fields other than a file name.
    static func gunzip(_ data: Data) -> Data? {
        guard data.count > 18, data[data.startIndex] == 0x1f, data[data.startIndex + 1] == 0x8b,
              data[data.startIndex + 2] == 8, data[data.startIndex + 3] & ~0x08 == 0 else { return nil }
        var start = data.startIndex + 10
        if data[data.startIndex + 3] & 0x08 != 0 {
            guard let end = data[start...].firstIndex(of: 0) else { return nil }
            start = end + 1
        }
        guard start < data.endIndex - 8 else { return nil }
        // Foundation's zlib algorithm reads the raw deflate stream inside the gzip wrapper.
        return try? (Data(data[start..<(data.endIndex - 8)]) as NSData).decompressed(using: .zlib) as Data
    }
}
