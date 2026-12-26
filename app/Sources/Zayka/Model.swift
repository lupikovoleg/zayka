import SwiftUI

enum Part: String, CaseIterable, Identifiable {
    case home, memory, tasks, groups, connections, skills, rights, usage
    var id: String { rawValue }
    var title: String {
        switch self {
        case .home: "Зайка"; case .memory: "Память"; case .tasks: "Дела"; case .groups: "Группы"
        case .connections: "Подключения"; case .skills: "Умения"; case .rights: "Разрешения"; case .usage: "Расход"
        }
    }
    var icon: String {
        switch self {
        case .home: "person.crop.circle"; case .memory: "text.book.closed"; case .tasks: "clock"; case .groups: "person.2"
        case .connections: "powerplug"; case .skills: "sparkle"; case .rights: "checkmark.shield"; case .usage: "chart.bar"
        }
    }
}

@MainActor @Observable
final class Model {
    static let shared = Model()
    var section: Part? = .home
    var state: Zayka?
    var tasks = Tasks()
    var notes = Notes()
    var groups = Places()
    var skills = Skills()
    var rights = Rights()
    var logins: [String: Login] = [:]
    var speech: Speech?
    var loaded: Int?            // сколько процентов распознавания речи уже скачано
    var inherited: [String: Int] = [:]
    var catalogs: [String: Catalog] = [:]
    var alarm: String?          // не получилось то, что человек только что нажал
    var inSettings = false      // ошибку показывает то окно, где нажали
    var lost: String?           // с программой нет связи совсем
    var pair: [String: Any] = [:]
    var task: TaskPick?         // что открыто справа в «Делах»
    var seen = false            // данные пришли хоть раз: до этого пустой список ничего не значит
    @ObservationIgnored var drafts: [String: [String]] = [:]       // недописанное: ушёл на другую запись, вернулся, и всё на месте
    @ObservationIgnored private var loading = false
    @ObservationIgnored private var again = false

    func start() {
        Core.shared.onEvent = { [weak self] e in
            guard let self else { return }
            switch e["event"] as? String {
            case "hello": self.lost = nil; self.reload(); self.slow()
            case "changed": self.reload()
            case "pair": self.pair.merge(e) { $1 }
            case "speech": self.loaded = e["percent"] as? Int
            default: break
            }
        }
        Core.shared.onLost = { [weak self] why in self?.lost = why }
        Core.shared.start()
    }

    /// Всё сразу: данные лежат рядом на диске, и разделы потом открываются без ожидания.
    func reload() {
        if loading { again = true; return }
        loading = true
        Task {
            async let s: Zayka = Core.shared.get("state", ["app": Swap.own])
            async let t: Tasks = Core.shared.get("tasks")
            async let n: Notes = Core.shared.get("notes")
            async let g: Places = Core.shared.get("groups")
            async let k: Skills = Core.shared.get("skills")
            async let r: Rights = Core.shared.get("rights")
            // Одинаковое не присваиваем: иначе окно перерисовывалось бы зря.
            if let v = try? await s, v != state { let woke = v.ready != state?.ready; state = v; if woke { Voice.shared.wake() } }
            if let state { Swap.shared.look(state) }
            if let v = try? await t, v != tasks { tasks = v }
            if let v = try? await n { if v != notes { notes = v }; seen = true }
            if let v = try? await g, v != groups { groups = v }
            if let v = try? await k, v != skills { skills = v }
            if let v = try? await r, v != rights { rights = v }
            loading = false
            if again { again = false; reload() }
        }
    }

    func hear() {
        Task { if let v: Speech = try? await Core.shared.get("speech") { speech = v } }
    }

    func slow() {
        hear()
        Task { if let v: [String: Login] = try? await Core.shared.get("logins") { logins = v } }
        Task { if let v: [String: Int] = try? await Core.shared.get("inherited") { inherited = v } }
    }

    /// Список моделей спрашиваем у самой программы, поэтому один раз за запуск и когда он нужен. Не ответила: выбирать из прежнего.
    func catalog(_ brain: String) async {
        if catalogs[brain] == nil { catalogs[brain] = (try? await Core.shared.get("models", ["brain": brain])) ?? Catalog() }
    }

    /// Нажатие: сделать и сразу перечитать. Ошибку показываем словами, а не молчанием.
    func act(_ what: String, _ with: [String: Any?] = [:], then: (@MainActor () -> Void)? = nil) {
        Task {
            do { try await Core.shared.raw(what, with); then?() } catch { alarm = error.localizedDescription }
            reload()
        }
    }

    /// О себе она говорит так, как выбрал владелец.
    func she(_ f: String, _ m: String) -> String { state?.gender == "m" ? m : f }

    // ---------- как она себя чувствует ----------

    var mood: (word: String, color: Color) {
        guard let s = state else { return ("Просыпаюсь", .secondary) }
        if lost != nil { return ("Нет связи", .orange) }
        if !s.ready { return ("Нужна настройка", .orange) }
        if s.trouble != nil { return ("Нужна помощь", .orange) }
        if !s.running { return (s.service == "off" || s.service == "none" ? she("Остановлена", "Остановлен") : "Просыпаюсь", .orange) }
        if Date.now.timeIntervalSince1970 - s.polled > 180 { return ("Нет интернета", .orange) }
        return (s.now.isEmpty ? "На связи" : "Работаю", .green)
    }

    func openChat() {
        guard let bot = state?.bot, !bot.isEmpty else {
            Task {
                try? await Core.shared.raw("check")
                if let s: Zayka = try? await Core.shared.get("state") { state = s }
                if state?.bot.isEmpty == false { openChat() } else { alarm = "Не нашёлся наш бот. Проверь интернет или нажми «Проверить» в настройках." }
            }
            return
        }
        let app = URL(string: "tg://resolve?domain=\(bot)")!
        NSWorkspace.shared.open(NSWorkspace.shared.urlForApplication(toOpen: app) != nil ? app : URL(string: "https://t.me/\(bot)")!)
    }
}

enum TaskPick: Hashable { case chore(Int), reminder(Int), new }
