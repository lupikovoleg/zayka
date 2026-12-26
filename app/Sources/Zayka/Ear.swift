import AVFoundation
import Speech

/// Слушает микрофон и распознаёт речь на самом Mac. Запись нигде не хранится.
final class Ear: @unchecked Sendable {
    enum Trouble: Error { case denied, silent }
    private let engine = AVAudioEngine()
    private var feed: AsyncStream<AnalyzerInput>.Continuation?
    private var analyzer: SpeechAnalyzer?
    private var hear: (() throws -> Void)?
    private var swap: NSObjectProtocol?
    private var reading: Task<String, Error>?

    static func allowed() async -> Bool {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: true
        case .notDetermined: await AVCaptureDevice.requestAccess(for: .audio)
        default: false
        }
    }

    /// В первый раз системе нужно скачать русскую речь.
    static func fetch() async throws {
        let t = make()
        if await AssetInventory.status(forModules: [t]) != .installed, let get = try await AssetInventory.assetInstallationRequest(supporting: [t]) { try await get.downloadAndInstall() }
    }
    static func ready() async -> Bool { await AssetInventory.status(forModules: [make()]) == .installed }

    private static func make() -> DictationTranscriber { DictationTranscriber(locale: Locale(identifier: "ru-RU"), preset: .progressiveShortDictation) }

    func start(text: @escaping @MainActor (String) -> Void, level: @escaping @MainActor (Float) -> Void) async throws {
        let t = Ear.make(), a = SpeechAnalyzer(modules: [t])
        guard let format = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [t]) else { throw Trouble.silent }
        let (stream, feed) = AsyncStream.makeStream(of: AnalyzerInput.self)
        self.feed = feed; analyzer = a
        reading = Task {
            var fixed = ""
            for try await r in t.results {
                let piece = String(r.text.characters)
                if r.isFinal { fixed += piece }
                let all = (r.isFinal ? fixed : fixed + piece).trimmingCharacters(in: .whitespacesAndNewlines)
                await text(all)
            }
            return fixed.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        #if DEBUG   // для проверки: вместо микрофона файл с речью
        if let path = ProcessInfo.processInfo.environment["ZAYKA_HEAR"] {
            let file = try AVAudioFile(forReading: URL(fileURLWithPath: path))
            let whole = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: AVAudioFrameCount(file.length))!
            try file.read(into: whole)
            if let c = AVAudioConverter(from: file.processingFormat, to: format), let b = Ear.turn(whole, c, format) { feed.yield(AnalyzerInput(buffer: b)) }
            try await a.start(inputSequence: stream)
            return
        }
        #endif
        hear = { [weak self] in
            guard let self else { return }
            let node = engine.inputNode, own = node.outputFormat(forBus: 0)
            guard own.sampleRate > 0, own.channelCount > 0, let convert = AVAudioConverter(from: own, to: format) else { throw Trouble.silent }
            node.removeTap(onBus: 0)
            node.installTap(onBus: 0, bufferSize: 2048, format: own) { buffer, _ in
                let loud = Ear.loud(buffer)
                Task { @MainActor in level(loud) }
                if let b = Ear.turn(buffer, convert, format) { feed.yield(AnalyzerInput(buffer: b)) }
            }
            engine.prepare()
            try engine.start()
        }
        try hear?()
        // Подключили наушники: у них другой формат, поэтому слушаем заново, а сказанное остаётся.
        swap = NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main) { [weak self] _ in try? self?.hear?() }
        try await a.start(inputSequence: stream)
    }

    func finish() async -> String {
        hush()
        try? await analyzer?.finalizeAndFinishThroughEndOfInput()
        let got = try? await reading?.value
        analyzer = nil; reading = nil
        return got ?? ""
    }

    func cancel() {
        hush(); reading?.cancel()
        let a = analyzer
        analyzer = nil; reading = nil
        Task { await a?.cancelAndFinishNow() }
    }

    private func hush() {
        if let swap { NotificationCenter.default.removeObserver(swap) }
        swap = nil; hear = nil
        if engine.isRunning { engine.stop() }
        engine.inputNode.removeTap(onBus: 0)
        feed?.finish(); feed = nil
    }

    private static func turn(_ from: AVAudioPCMBuffer, _ c: AVAudioConverter, _ to: AVAudioFormat) -> AVAudioPCMBuffer? {
        guard let out = AVAudioPCMBuffer(pcmFormat: to, frameCapacity: AVAudioFrameCount(Double(from.frameLength) * to.sampleRate / from.format.sampleRate) + 64) else { return nil }
        var given = false
        c.convert(to: out, error: nil) { _, status in
            status.pointee = given ? .noDataNow : .haveData
            defer { given = true }
            return given ? nil : from
        }
        return out.frameLength > 0 ? out : nil
    }

    private static func loud(_ b: AVAudioPCMBuffer) -> Float {
        guard let d = b.floatChannelData?[0], b.frameLength > 0 else { return 0 }
        var sum: Float = 0
        for i in 0..<Int(b.frameLength) { sum += d[i] * d[i] }
        return min(1, sqrt(sum / Float(b.frameLength)) * 9)
    }
}
