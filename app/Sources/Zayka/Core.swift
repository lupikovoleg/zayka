import Foundation

/// Ядро говорит с окном строками JSON. Окно ничего не решает само: только показывает и передаёт нажатия.
struct CoreError: LocalizedError {
    let text: String
    var errorDescription: String? { text }
}

final class Core: @unchecked Sendable {
    static let shared = Core()
    var onEvent: (@MainActor ([String: Any]) -> Void)?
    var onLost: (@MainActor (String) -> Void)?

    private let queue = DispatchQueue(label: "zayka.core")
    private var process: Process?
    private var input: FileHandle?
    private var rest = Data()
    private var waiting: [Int: CheckedContinuation<Data, Error>] = [:]
    private var number = 0
    private var fails = 0

    /// Где лежит код. Установленная Зайка главнее, но прежние версии с окном говорить не умели: для них своя копия внутри приложения.
    static func locate() -> (python: String, code: String)? {
        let env = ProcessInfo.processInfo.environment, files = FileManager.default
        let prefix = env["ZAYKA_PREFIX"] ?? NSHomeDirectory() + "/.local/share/zayka"
        let bundled = Bundle.main.resourcePath.map { $0 + "/core/zayka" }
        let own = Bundle.main.resourcePath.map { $0 + "/python/bin/python3" }
        let code = [env["ZAYKA_CODE"], prefix + "/current/zayka", bundled].compactMap { $0 }.first { files.fileExists(atPath: $0 + "/app.py") }
        let chosen = (try? String(contentsOfFile: prefix + "/python", encoding: .utf8))?.trimmingCharacters(in: .whitespacesAndNewlines)
        let python = [env["ZAYKA_PYTHON"], chosen, own, "/opt/homebrew/bin/python3"].compactMap { $0 }.first { files.isExecutableFile(atPath: $0) }
        guard let code, let python else { return nil }
        return (python, code)
    }

    /// У программ с рабочего стола PATH короткий. Берём тот, с которым живёт служба, и обычные места.
    private static func path() -> String {
        let plist = NSDictionary(contentsOfFile: NSHomeDirectory() + "/Library/LaunchAgents/zayka.agent.plist")
        let kept = (plist?["EnvironmentVariables"] as? [String: String])?["PATH"]
        let usual = [NSHomeDirectory() + "/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
        var seen = Set<String>()
        return ((kept?.split(separator: ":").map(String.init) ?? []) + usual).filter { seen.insert($0).inserted }.joined(separator: ":")
    }

    func start() { queue.async { self.launch() } }

    private func launch() {
        guard process == nil else { return }
        #if DEBUG   // проверочная сборка не должна открыть настоящие данные, даже если её запустили случайно
        guard ProcessInfo.processInfo.environment["ZAYKA_HOME"] != nil else { return lost("Это проверочная сборка, ей нужна своя папка ZAYKA_HOME.") }
        #endif
        guard let (python, code) = Core.locate() else { return lost("Не нашла свою программу. Скачай Зайку заново.") }
        let p = Process(), into = Pipe(), out = Pipe()
        p.executableURL = URL(fileURLWithPath: python)
        p.arguments = ["-u", code, "app"]
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = Core.path(); env["PYTHONUTF8"] = "1"; if code.hasPrefix(Bundle.main.bundlePath) { env["PYTHONDONTWRITEBYTECODE"] = "1" }    // подписанную папку менять нельзя
        env["ZAYKA_TURN"] = nil
        p.environment = env
        p.standardInput = into; p.standardOutput = out; p.standardError = FileHandle.nullDevice
        out.fileHandleForReading.readabilityHandler = { [weak self] h in
            let data = h.availableData
            if data.isEmpty { h.readabilityHandler = nil } else { self?.queue.async { self?.take(data) } }
        }
        p.terminationHandler = { [weak self] _ in self?.queue.async { self?.ended() } }
        do { try p.run() } catch { return lost("Не получилось запуститься. Проверь, что Python на месте.") }
        process = p; input = into.fileHandleForWriting; rest = Data()
    }

    private func ended() {
        process = nil; input = nil
        let left = waiting; waiting = [:]
        for w in left.values { w.resume(throwing: CoreError(text: "Связь прервалась. Попробуй ещё раз.")) }
        fails += 1
        if fails == 3 { lost("Не могу связаться со своей программой.") }
        queue.asyncAfter(deadline: .now() + min(30, Double(fails))) { self.launch() }
    }

    private func lost(_ why: String) { Task { @MainActor in self.onLost?(why) } }

    private func take(_ data: Data) {
        rest.append(data)
        while let end = rest.firstIndex(of: 10) {
            let line = rest[rest.startIndex..<end]
            rest = Data(rest[rest.index(after: end)...])
            guard let got = try? JSONSerialization.jsonObject(with: line) as? [String: Any] else { continue }
            fails = 0
            if let id = got["id"] as? Int, let w = waiting.removeValue(forKey: id) {
                if let why = got["error"] as? String { w.resume(throwing: CoreError(text: why)); continue }
                let body = (try? JSONSerialization.data(withJSONObject: got["ok"] ?? NSNull(), options: .fragmentsAllowed)) ?? Data("null".utf8)
                w.resume(returning: body)
            } else if got["event"] != nil {
                Task { @MainActor in self.onEvent?(got) }
            }
        }
    }

    @discardableResult
    func raw(_ what: String, _ with: [String: Any?] = [:]) async throws -> Data {
        try await withCheckedThrowingContinuation { w in
            queue.async {
                guard let input = self.input else { return w.resume(throwing: CoreError(text: "Ещё не проснулась. Подожди пару секунд.")) }
                self.number += 1
                let args = with.compactMapValues { $0 }
                guard var line = try? JSONSerialization.data(withJSONObject: ["id": self.number, "do": what, "with": args]) else {
                    return w.resume(throwing: CoreError(text: "Не получилось передать просьбу."))
                }
                line.append(10)
                self.waiting[self.number] = w
                do { try input.write(contentsOf: line) } catch {
                    self.waiting.removeValue(forKey: self.number)?.resume(throwing: CoreError(text: "Связь прервалась. Попробуй ещё раз."))
                }
            }
        }
    }

    func get<T: Decodable>(_ what: String, _ with: [String: Any?] = [:]) async throws -> T {
        try JSONDecoder().decode(T.self, from: try await raw(what, with))
    }
}
