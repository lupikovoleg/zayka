import AppKit

/// Замена приложения новой версией. Скачала и проверила её служба, а меняет само приложение: другой программе macOS этого не даст.
/// Работу делает скачанная копия: ждёт, пока прежняя закроется, одним действием меняет их местами и открывает новую.
@MainActor
final class Swap {
    enum Why { case hand, start, idle }
    static let shared = Swap()
    nonisolated static let own = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""
    private let born = Date.now
    var left = Date.now         // когда из приложения ушли в другое
    private var fresh: Fresh?
    private var timer: Timer?
    private var going = false

    /// Меняем только то, что лежит в «Программах» и открыто оттуда: не с диска и не из «Загрузок».
    private var home: URL? {
        let u = Bundle.main.bundleURL, up = u.deletingLastPathComponent()
        return ["/Applications", NSHomeDirectory() + "/Applications"].contains(up.path) && FileManager.default.isWritableFile(atPath: up.path) ? u : nil
    }

    /// Открыли прямо с диска или из «Загрузок»: переносим себя в «Программы» и открываемся оттуда. Человек уже разрешил запуск,
    /// поэтому метку «скачано» не переносим: с ней macOS запускала бы нас из временной папки, где не обновиться.
    func settle() -> Bool {
        let from = Bundle.main.bundleURL, to = URL(fileURLWithPath: "/Applications/Зайка.app")
        guard home == nil, from.path.hasPrefix("/Volumes/") || from.path.contains("/AppTranslocation/") || from.path.hasPrefix(NSHomeDirectory() + "/Downloads/") else { return false }
        if !FileManager.default.fileExists(atPath: to.path) {
            let new = to.deletingLastPathComponent().appendingPathComponent(".zayka-\(UUID().uuidString).app")
            guard Swap.run("/usr/bin/ditto", "--noqtn", from.path, new.path), (try? FileManager.default.moveItem(at: new, to: to)) != nil else {
                try? FileManager.default.removeItem(at: new)
                let a = NSAlert(); a.messageText = "Перетащи меня в «Программы»"; a.informativeText = "Сама не смогла: нет доступа к этой папке. Потом открой Зайку оттуда."; a.runModal()
                return true
            }
        } else if let b = Bundle(url: to), b.bundleIdentifier != Bundle.main.bundleIdentifier || b.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String != Swap.own { return false }
        if let there = NSRunningApplication.runningApplications(withBundleIdentifier: Bundle.main.bundleIdentifier ?? "").first(where: { $0.bundleURL?.path == to.path }) { return there.activate() }
        return Swap.run("/usr/bin/open", "-n", to.path)
    }

    private static func run(_ exe: String, _ args: String...) -> Bool {
        let p = Process(); p.executableURL = URL(fileURLWithPath: exe); p.arguments = args
        do { try p.run() } catch { return false }
        p.waitUntilExit(); return p.terminationStatus == 0
    }

    func look(_ s: Zayka) {
        fresh = s.fresh
        guard let f = fresh, home != nil, tried != f.version else { return }
        if Date.now.timeIntervalSince(born) < 8 { return go(f, by: .start) }       // только открыли, работы ещё нет
        if timer == nil { timer = .scheduledTimer(withTimeInterval: 60, repeats: true) { _ in Task { @MainActor in Swap.shared.quietly() } } }
    }

    /// Сама пробует каждую версию один раз: если замена не вышла, приложение не должно перезапускаться по кругу.
    private var tried: String? {
        get { UserDefaults.standard.string(forKey: "swap.tried") }
        set { UserDefaults.standard.set(newValue, forKey: "swap.tried") }
    }

    private func quietly() {
        let seen = NSApp.windows.contains { $0.canBecomeMain && ($0.isVisible || $0.isMiniaturized) }
        // Окно часто держат открытым днями: тогда ждём час, пока к нему не возвращаются. Недописанное не теряем.
        guard let f = fresh, tried != f.version, !NSApp.isActive, !seen || Date.now.timeIntervalSince(left) > 3600, Model.shared.task == nil, Model.shared.drafts.isEmpty,
              !NSApp.windows.contains(where: { $0.attachedSheet != nil }), Voice.shared.step == nil, !Voice.shared.open else { return }
        go(f, by: .idle)
    }

    func go(_ f: Fresh, by why: Why) {
        guard let home else { Model.shared.alarm = "Перенеси приложение в «Программы», и я смогу обновиться."; return }
        guard !going else { return }
        tried = f.version
        guard launch(f, home, open: why == .idle ? "quiet" : "open") else { if why == .hand { Model.shared.alarm = "Не получилось начать обновление. Попробуй ещё раз." }; return }
        going = true
        NSApp.terminate(nil)
    }

    /// Приложение закрывают: самое время, открывать заново не нужно.
    func leave() {
        guard !going, let f = fresh, let home, tried != f.version else { return }
        tried = f.version
        _ = launch(f, home, open: "no")
    }

    private func launch(_ f: Fresh, _ home: URL, open: String) -> Bool {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: f.path + "/Contents/MacOS/Zayka")
        p.arguments = ["--swap", home.path, String(ProcessInfo.processInfo.processIdentifier), open]
        p.standardInput = FileHandle.nullDevice; p.standardOutput = FileHandle.nullDevice; p.standardError = FileHandle.nullDevice
        do { try p.run(); return true } catch { return false }
    }

    /// Тот же файл программы, запущенный как помощник: без окна.
    struct Job {
        let target: URL, pid: pid_t, open: String
        nonisolated init?(_ a: [String]) {
            guard a.count == 5, a[1] == "--swap", a[2].hasSuffix(".app"), let pid = pid_t(a[3]) else { return nil }
            target = URL(fileURLWithPath: a[2]); self.pid = pid; open = a[4]
        }

        nonisolated func run() {
            for _ in 0..<300 where kill(pid, 0) == 0 { usleep(100_000) }
            guard kill(pid, 0) != 0 else { return }     // не закрылось: ничего не трогаем
            let new = target.deletingLastPathComponent().appendingPathComponent(".zayka-\(UUID().uuidString).app"), files = FileManager.default
            defer { try? files.removeItem(at: new) }
            let same = Bundle(url: target)?.bundleIdentifier == Bundle.main.bundleIdentifier
            if same, (try? files.copyItem(at: Bundle.main.bundleURL, to: new)) != nil {
                _ = renamex_np(new.path, target.path, UInt32(RENAME_SWAP))      // местами, одним действием. Не вышло: прежняя на месте
            }
            guard open != "no" else { return }
            let p = Process()
            p.executableURL = URL(fileURLWithPath: "/usr/bin/open")
            p.arguments = (open == "quiet" ? ["-g"] : []) + [target.path]
            try? p.run(); p.waitUntilExit()
        }
    }
}
