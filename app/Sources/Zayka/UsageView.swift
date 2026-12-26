import Charts
import SwiftUI

struct Spent: Decodable, Equatable {
    var input = 0, cache_write = 0, cache_read = 0, output = 0, runs = 0, failed = 0
    var day: String?, what: String?, brain: String?, model: String?
    var fresh: Int { input + cache_write }
}
struct Usage: Decodable, Equatable { var since = "", days: [Spent] = [], uses: [Spent] = [], models: [Spent] = [], links: [String] = [], usd: Double?, old = 0, old_from = 0.0 }

/// Чтение из кеша стоит в разы дешевле, поэтому с остальным не складываем: иначе одно оно и было бы видно.
enum Meter: String, CaseIterable {
    case fresh = "Новое", output = "Ответы", cache = "Из кеша"
    func of(_ s: Spent) -> Int { switch self { case .fresh: s.fresh; case .output: s.output; case .cache: s.cache_read } }
}

struct UsageView: View {
    @Environment(Model.self) private var model
    @State private var got: Usage?
    @State private var wrong = ""
    @State private var days = 30
    @State private var meter = Meter.fresh
    @State private var over: Date?

    static let uses = ["talk": ("Разговор с тобой", "bubble.left"), "tasks": ("Дела по расписанию", "clock"), "check": ("Проверки перед действиями", "checkmark.shield"),
                       "inbox": ("Почта и личный Telegram", "envelope"), "scout": ("Присмотр в фоне", "binoculars"), "places": ("Группы", "person.2"),
                       "memory": ("Порядок в памяти", "text.book.closed"), "plaud": ("Записи Plaud", "mic"), "images": ("Картинки", "photo"), "setup": ("Проба подключения", "powerplug")]

    var body: some View {
        Group {
            if let got {
                if got.days.isEmpty { Nothing(pose: .side, title: "Пока считать нечего", text: "Начну с первого же ответа: покажу, сколько ушло по дням и на что." + before(got)) { Button("Написать в Telegram") { model.openChat() }.buttonStyle(.glassProminent) } }
                else { shown(got) }
            } else if wrong.isEmpty { Waiting() } else { Nothing(pose: .down, title: "Не могу посчитать", text: wrong) { Button("Попробовать снова") { Task { await load() } }.buttonStyle(.glassProminent) } }
        }
        .navigationTitle("Расход")
        .toolbar { if got?.days.isEmpty == false { ToolbarItem { Picker("Срок", selection: $days) { Text("7 дней").tag(7); Text("30 дней").tag(30); Text("90 дней").tag(90) }.pickerStyle(.segmented) } } }
        .task(id: "\(days)\(model.state?.now.count ?? 0)\(model.state?.today.count ?? 0)") { await load() }
    }

    private func load() async { do { got = try await Core.shared.get("usage", ["days": days]); wrong = "" } catch { wrong = error.localizedDescription } }

    private func shown(_ u: Usage) -> some View {
        let all = u.days.reduce(into: Spent()) { $0.input += $1.input; $0.cache_write += $1.cache_write; $0.cache_read += $1.cache_read; $0.output += $1.output }
        return Page {
            HStack(spacing: 12) {
                number("Прочитано нового", all.fresh); number("Написано", all.output); number("Перечитано из кеша", all.cache_read)
            }
            Box("По дням") {
                VStack(alignment: .leading, spacing: 12) {
                    HStack { Text(caption(u)).font(.sub).foregroundStyle(Color.soft).monospacedDigit(); Spacer(); Halves(title: "Что показать", value: $meter, all: Meter.allCases.map { ($0, $0.rawValue) }) }
                    chart(u)
                }.padding(.vertical, 4)
            }
            Box("На что ушло") { bars(u.uses) { Self.uses[$0.what ?? ""] ?? ("Остальное", "ellipsis") } }
            Box("Модели", note: ru("Токен это кусочек слова: так модели считают текст. Повторное чтение того же разговора идёт из кеша и стоит намного дешевле нового." + before(u))) {
                bars(u.models) { (Catalog.nice($0.model ?? ""), $0.brain == "codex" ? "@codex" : "@claude-code") }
            }
            Box("Деньги") { Line(money(u).0, money(u).1, icon: "creditcard") }
        }
    }

    private func number(_ title: String, _ n: Int) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(Self.short(n)).font(.system(size: 22, weight: .semibold)).monospacedDigit(); Text(title).font(.sub).foregroundStyle(Color.soft)
        }.frame(maxWidth: .infinity, alignment: .leading).padding(12).background(Color.card, in: .rect(cornerRadius: 12, style: .continuous)).accessibilityElement(children: .combine)
    }

    private func chart(_ u: Usage) -> some View {
        Chart(u.days, id: \.day) { d in
            let at = Self.date(d.day), dim = over.map { !Calendar.current.isDate($0, inSameDayAs: at) } ?? false
            BarMark(x: .value("День", at, unit: .day), y: .value("Токены", meter.of(d)), width: .ratio(0.7))
                .foregroundStyle(Color.deep.opacity(dim ? 0.4 : 1)).cornerRadius(3)
                .accessibilityLabel(When.date(at.timeIntervalSince1970)).accessibilityValue(Self.short(meter.of(d)))
        }
        .chartXSelection(value: $over)
        .chartXScale(domain: span(u))
        .chartXAxis { AxisMarks(values: .stride(by: .day, count: max(1, slots(u) / 6))) { AxisValueLabel(format: .dateTime.day().month(.abbreviated).locale(Locale(identifier: "ru_RU")), centered: true) } }
        .chartYAxis { AxisMarks(values: .automatic(desiredCount: 4)) { v in AxisGridLine().foregroundStyle(Color.sep); AxisValueLabel { if let n = v.as(Int.self) { Text(Self.short(n)) } } } }
        .frame(height: 180)
    }

    /// Пока дней мало, место под неделю: один столбец на всю ширину выглядел бы поломкой.
    private func slots(_ u: Usage) -> Int { max(7, u.days.count) }
    private func span(_ u: Usage) -> ClosedRange<Date> {
        let end = Calendar.current.date(byAdding: .day, value: 1, to: Self.date(u.days.last?.day))!
        return Calendar.current.date(byAdding: .day, value: -slots(u), to: end)!...end
    }

    private func caption(_ u: Usage) -> String {
        if let over, let d = u.days.first(where: { Calendar.current.isDate(Self.date($0.day), inSameDayAs: over) }) {
            return "\(When.capital(When.date(over.timeIntervalSince1970))): \(Self.short(meter.of(d))), \(plural(d.runs, "запуск", "запуска", "запусков"))" + (d.failed > 0 ? ", не вышло \(d.failed)" : "")
        }
        return "Токены за день"
    }

    private func bars(_ all: [Spent], _ look: @escaping (Spent) -> (String, String)) -> some View {
        let rows = all.sorted { meter.of($0) > meter.of($1) }, most = max(1, rows.first.map(meter.of) ?? 1), sum = max(1, rows.reduce(0) { $0 + meter.of($1) })
        return ForEach(Array(rows.enumerated()), id: \.offset) { _, s in
            let n = meter.of(s), (title, icon) = look(s)
            HStack(spacing: 10) {
                Tile(icon: icon)
                VStack(alignment: .leading, spacing: 5) {
                    HStack { Text(title); Spacer(); Text("\(Self.short(n)), \(share(n, sum))").foregroundStyle(Color.soft).monospacedDigit() }
                    GeometryReader { g in Capsule().fill(Color.deep).frame(width: n == 0 ? 0 : max(4, g.size.width * CGFloat(n) / CGFloat(most))) }.frame(height: 4).background(Color.pill, in: .capsule).accessibilityHidden(true)
                }
            }.padding(.vertical, 2).containerValue(\.inset, 48).accessibilityElement(children: .combine)
        }
    }
    private func share(_ n: Int, _ sum: Int) -> String { n > 0 && n * 100 < sum ? "меньше 1%" : "\(Int((Double(n) / Double(sum) * 100).rounded()))%" }

    private func money(_ u: Usage) -> (String, String) {
        if let usd = u.usd { return ("Примерно $" + usd.formatted(.number.precision(.fractionLength(2)).locale(Locale(identifier: "ru_RU"))), "По прайсу Anthropic для ключа API. Точный счёт в кабинете Anthropic") }
        if u.links == ["login"] { return ("Входит в подписку", "Отдельно за токены не платишь, но у подписки есть лимит") }
        return ("Цену знает твой сервис", "Токены идут через другой адрес, сколько он берёт за них, мне не видно")
    }

    private func before(_ u: Usage) -> String {
        guard u.old > 0 else { return "" }
        return " Раньше \(model.she("я считала", "я считал")) всё одним числом, вместе с кешем: \(Self.short(u.old)) с \(When.date(u.old_from).replacingOccurrences(of: "\u{00A0}", with: " "))."
    }

    static func short(_ n: Int) -> String {
        let l = Locale(identifier: "ru_RU"), d = Double(n)
        if n >= 999_950 { return (d / 1e6).formatted(.number.precision(.fractionLength(0...1)).locale(l)) + "\u{00A0}млн" }
        return n >= 1000 ? (d / 1e3).formatted(.number.precision(.fractionLength(0...(n < 10_000 ? 1 : 0))).locale(l)) + "\u{00A0}тыс." : "\(n)"
    }
    private static let days: DateFormatter = { let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX"); f.dateFormat = "yyyy-MM-dd"; return f }()
    static func date(_ s: String?) -> Date { s.flatMap(days.date) ?? .now }
}
