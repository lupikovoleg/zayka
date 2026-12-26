import Foundation

struct Now: Decodable, Identifiable, Equatable { let id: Int; let title: String; let at: Double; let waits: Bool }
struct Done: Decodable, Identifiable, Equatable { let id: Int; let at: Double; let title: String; let about: String; let kind: String }
struct Soon: Decodable, Identifiable, Equatable {
    let kind: String; let id: Int; let title: String; let at: Double
    var key: String { "\(kind)\(id)" }
}
struct Trouble: Decodable, Equatable { let kind: String; let brain: String; let at: Double }

struct Zayka: Decodable, Equatable {
    var name: String, gender: String, language: String, brain: String, links: [String: String], models: [String: String], level: String
    var ready: Bool, running: Bool, service: String, installed: Bool, version: String, bot: String, update: String
    var now: [Now], today: [Done], soon: [Soon], trouble: Trouble?, polled: Double, queue: Int
    var fresh: Fresh?
    var updating: Moving?
    var looping: Bool?          // падает сразу после каждого запуска
    var unreached: Double?      // когда последний раз не достучалась до Telegram
    /// Пока обновление ждёт или проверяет, важнее то, чем она занята: вопрос, лимит, вход. Перезапуск важнее всего.
    func shows(_ m: Moving) -> Bool { m.step == "switch" || m.going && now.isEmpty && trouble == nil && running }
}
/// Почему она не отвечает. Перезапуск помогает только в первых двух случаях.
enum Ill { case hung, stuck, waking, offline, blocked }
/// Ход обновления ядра. Начать его могли и в Telegram, и ночью: шаг пишет само обновление.
struct Moving: Decodable, Equatable {
    var step = "", version = "", at = 0.0, part: Double?, held: Bool?, why: String?
    var going: Bool { !step.isEmpty && !["done", "failed", "ask"].contains(step) }
    /// Доля всего пути. Назад не идёт. nil: ждём, и сколько, неизвестно.
    var all: Double? {
        switch step {
        case "fetch": 0.05
        case "test": 0.1 + 0.8 * (part ?? 0)
        case "wait": held == true ? 0.9 : nil
        case "switch": 0.95
        default: nil
        }
    }
    var word: String {
        switch step {
        case "wait": "Сначала закончу текущее дело"
        case "fetch": "Скачиваю"
        case "test": "Проверяю новую версию"
        case "switch": "Перезапускаюсь, скоро вернусь"
        default: "Начинаю"
        }
    }
    var count: String { switch step { case "fetch": "Шаг 1 из 3"; case "test": "Шаг 2 из 3"; case "switch": "Шаг 3 из 3"; default: "" } }
}
/// Новая версия приложения: скачана, проверена и ждёт замены.
struct Fresh: Decodable, Equatable { let version: String; let path: String }

struct Run: Decodable, Identifiable, Equatable { let id: Int; let at: Double; let ok: Bool; let running: Bool; let answer: String }
struct Chore: Decodable, Identifiable, Equatable {
    let id: Int; let name: String; let text: String; let rule: String; let words: String; let state: String
    let next: Double?; let fails: Int; let why: String; let gone: Double?; let runs: [Run]
    var pick: TaskPick { .chore(id) }
    var failed: Bool { state == "paused" && fails >= 3 }
}
struct Reminder: Decodable, Identifiable, Equatable {
    let id: Int; let text: String; let at: Double
    var pick: TaskPick { .reminder(id) }        // номера у дел и напоминаний свои, и в одном списке они совпадают
}
/// Договорённость: side "them" ждёшь ты, "me" ждут от тебя.
struct Debt: Decodable, Identifiable, Equatable { let id: Int; let side: String; let who: String; let what: String; let quote: String; let since: Double; let hint: String; let due: Double? }
struct Tasks: Decodable, Equatable { var tasks: [Chore] = []; var gone: [Chore] = []; var reminders: [Reminder] = []; var debts: [Debt]?; var closed: [Debt]? }

struct Note: Decodable, Identifiable, Equatable {
    let name: String; let about: String; let text: String; let rule: Bool; let at: Double; let from: String; let older: Bool?; var itself: Bool?; var quote: String?
    var id: String { name }
    var title: String { name.prefix(1).uppercased() + name.dropFirst() }
}
/// Правка, которую Зайка сделала сама, и разбор целиком.
struct Tidied: Decodable, Equatable { let how: String; let name: String; let about: String; let quote: String; let into: String }
struct Pass: Decodable, Identifiable, Equatable { let id: Int; let at: Double; let undone: Bool; let ops: [Tidied] }
struct Tidy: Decodable, Equatable { var on = true, tell = true, wrong = "", busy = false, passes: [Pass] = []; var thoughts: Bool? }
struct Notes: Decodable, Equatable { var on = true; var tidy: Tidy?; var notes: [Note] = []; var gone: [Note] = []; var inherit: [String] = []; var me: String? }

struct Fact: Decodable, Identifiable, Equatable { let id: Int; let text: String; let who: String; let at: Double }
struct Digest: Decodable, Equatable { let to: String; let hour: Int }
struct Place: Decodable, Identifiable, Equatable {
    let chat: String; let name: String; let asks: Bool; let manner: String; let about: String; let project: String
    let digest: Digest?; let pause: Double; let last: Double?; let facts: [Fact]
    var id: String { chat }
}
struct Places: Decodable, Equatable { var groups: [Place] = []; var digests = false }

struct Skill: Decodable, Identifiable, Equatable { let name: String; let title: String; let about: String; let on: Bool; let can: Bool; var id: String { name } }
struct Skills: Decodable, Equatable { var skills: [Skill] = []; var learned: [Skill] = []; var later = false }

struct Deed: Decodable, Equatable { let at: Double; let what: String; let from: String }
struct Rights: Decodable, Equatable { var level = "normal"; var secrets = false; var bridge = "ask"; var desktop = false; var spare = false; var log: [Deed] = [] }

/// Модели, из которых можно выбрать, и та, что работает, пока не выбрали.
struct Brainy: Decodable, Identifiable, Equatable {
    let id: String; let title: String; var real: String?
    var shown: String { let r = real ?? ""; return r.isEmpty || r == title ? Catalog.nice(title) : Catalog.nice(r) }
}
struct Catalog: Decodable, Equatable {
    var now = "", models: [Brainy] = []
    /// claude-opus-5-5 → Opus 5.5, gpt-6.2-sol → GPT-6.2 Sol. Чужие названия не трогаем.
    static func nice(_ s: String) -> String {
        if let m = s.wholeMatch(of: #/claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?(?:\[1m\])?/#) { return m.1.capitalized + " \(m.2)" + (m.3.map { ".\($0)" } ?? "") }
        if let m = s.lowercased().wholeMatch(of: #/gpt-([\d.]+)(?:-([a-z]+))?/#) { return "GPT-\(m.1)" + (m.2.map { " " + $0.capitalized } ?? "") }
        return s
    }
}

/// Нынешнее подключение. Ключа здесь нет, только отметка, что он сохранён.
struct Bond: Decodable, Equatable { var kind = "login", model = "", url = "", key = false, api = false }

struct Pack: Decodable, Equatable { var version: String?, url: String?, notes: String?, how: String? }
struct Versions: Decodable, Equatable { var core = "", own = false, new = "", auto = false, notes = "", app = Pack(), looked = 0.0 }

struct Speech: Decodable, Equatable { let on: Bool; let size: Int; let busy: Bool }
struct Login: Decodable, Equatable { let state: String; let text: String }
struct Check: Decodable, Equatable { let part: String; let state: String; let text: String }
struct Answer: Decodable, Equatable { let ask: String; let answer: String; let at: Double }
struct Asked: Decodable, Equatable { let status: String; let answer: String; let waits: Bool; let ahead: Int }
struct Made: Decodable { let id: Int }
