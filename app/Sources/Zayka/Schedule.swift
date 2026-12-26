import Foundation

/// Расписание, как его видит человек. В ядре это запись cron и слова. Чего окно не понимает, то не трогает.
struct Schedule: Equatable {
    enum Kind: String, CaseIterable, Identifiable {
        case daily, workdays, week, month, once, custom
        var id: String { rawValue }
        var title: String {
            switch self {
            case .daily: "Каждый день"; case .workdays: "По будням"; case .week: "По дням недели"
            case .month: "Раз в месяц"; case .once: "Один раз"; case .custom: "Как сейчас"
            }
        }
    }
    var kind = Kind.daily
    var time = Calendar.current.date(bySettingHour: 9, minute: 0, second: 0, of: .now)!     // у «один раз» вместе с датой
    var days: Set<Int> = [5]        // 0 воскресенье … 6 суббота, как в cron
    var date = 1                    // 32: последний день месяца
    var rule0 = "", words0 = ""     // исходное, для «как сейчас»

    static let order = [1, 2, 3, 4, 5, 6, 0]
    static let short = [0: "Вс", 1: "Пн", 2: "Вт", 3: "Ср", 4: "Чт", 5: "Пт", 6: "Сб"]
    private static let on = [0: "воскресеньям", 1: "понедельникам", 2: "вторникам", 3: "средам", 4: "четвергам", 5: "пятницам", 6: "субботам"]
    private static let stamp: DateFormatter = { let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX"); f.dateFormat = "yyyy-MM-dd HH:mm"; return f }()

    init() {}
    init(rule: String, words: String) {
        rule0 = rule; words0 = words; kind = .custom
        if let d = Self.stamp.date(from: rule) { kind = .once; time = d; return }
        let f = rule.split(separator: " ").map(String.init)
        guard f.count == 5, let m = Int(f[0]), let h = Int(f[1]), (0..<60).contains(m), (0..<24).contains(h), f[3] == "*",
              let at = Calendar.current.date(bySettingHour: h, minute: m, second: 0, of: .now) else { return }
        if f[2] == "*", f[4] == "*" { kind = .daily } else if f[2] == "*", f[4] == "1-5" { kind = .workdays } else if f[2] == "*" {
            let got = f[4].split(separator: ",").map { Int($0).map { $0 % 7 } }
            guard !got.isEmpty, !got.contains(nil) else { return }
            kind = .week; days = Set(got.compactMap { $0 })
        } else if f[4] == "*", let d = f[2].uppercased() == "L" ? 32 : Int(f[2]), (1...32).contains(d) { kind = .month; date = d } else { return }
        time = at
    }

    var rule: String {
        let c = Calendar.current.dateComponents([.hour, .minute], from: time), at = "\(c.minute!) \(c.hour!)"
        switch kind {
        case .daily: return "\(at) * * *"
        case .workdays: return "\(at) * * 1-5"
        case .week: return "\(at) * * \(Self.order.filter(days.contains).map(String.init).joined(separator: ","))"
        case .month: return "\(at) \(date == 32 ? "L" : String(date)) * *"
        case .once: return Self.stamp.string(from: time)
        case .custom: return rule0
        }
    }

    var words: String {
        let at = When.time(time.timeIntervalSince1970)
        switch kind {
        case .daily: return "каждый день в \(at)"
        case .workdays: return "по будням в \(at)"
        case .week:
            let d = Self.order.filter(days.contains).compactMap { Self.on[$0] }
            return "по " + (d.count > 1 ? d.dropLast().joined(separator: ", ") + " и " + d.last! : d.first ?? "дням") + " в \(at)"
        case .month: return date == 32 ? "в последний день месяца в \(at)" : "каждый месяц \(date) числа в \(at)"
        case .once: return "\(When.date(time.timeIntervalSince1970).replacingOccurrences(of: "\u{00A0}", with: " ")) в \(at)"
        case .custom: return words0
        }
    }
    var valid: Bool { kind != .week || !days.isEmpty }
}
