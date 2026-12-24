// «Зайка Календарь»: прочитать запрос, сделать одно действие в Календаре, записать ответ, выйти.
// Что можно, а что нельзя, решает Python (__init__.py). Здесь правил нет, только исполнение.
import AppKit
import EventKit

umask(0o077)
let args = CommandLine.arguments
guard args.count == 3, let raw = FileManager.default.contents(atPath: args[1]),
      let ask = (try? JSONSerialization.jsonObject(with: raw)) as? [String: Any],
      let op = ask["op"] as? String, let nonce = ask["nonce"] as? String, let until = ask["until"] as? Double else { exit(2) }

struct Refusal: Error { let code: String; var more: [String: Any] = [:] }

func finish(_ answer: [String: Any]) -> Never {
    let all = answer.merging(["nonce": nonce]) { a, _ in a }
    guard let data = try? JSONSerialization.data(withJSONObject: all),
          (try? data.write(to: URL(fileURLWithPath: args[2]), options: .atomic)) != nil else { exit(4) }
    exit(0)
}

// После этого часа ответа уже не ждут, и писать в календарь поздно.
let left = until - Date().timeIntervalSince1970
if left <= 0 { exit(3) }
DispatchQueue.global().asyncAfter(deadline: .now() + left) { exit(3) }

func access() -> String {
    switch EKEventStore.authorizationStatus(for: .event) {
    case .fullAccess: return "full"
    case .notDetermined: return "unknown"
    case .writeOnly: return "write"
    case .restricted: return "restricted"
    default: return "denied"
    }
}

let store = EKEventStore()

// ---------- чтение ----------

let days: DateFormatter = {
    let f = DateFormatter()
    f.locale = Locale(identifier: "en_US_POSIX")
    f.calendar = Calendar(identifier: .gregorian)
    f.dateFormat = "yyyy-MM-dd"
    return f
}()

func base(_ id: String?) -> String { (id ?? "").components(separatedBy: "/RID=")[0] }

func show(_ r: EKRecurrenceRule) -> Any {
    // Такое правило мы не умеем записать обратно, поэтому и не притворяемся, что поняли.
    for odd in [r.monthsOfTheYear, r.weeksOfTheYear, r.daysOfTheYear, r.setPositions] where !(odd ?? []).isEmpty { return NSNull() }
    var out: [String: Any] = ["freq": r.frequency.rawValue, "interval": r.interval,
                              "days": (r.daysOfTheWeek ?? []).map { [$0.dayOfTheWeek.rawValue, $0.weekNumber] },
                              "month_days": (r.daysOfTheMonth ?? []).map { $0.intValue }]
    if let end = r.recurrenceEnd {
        if let d = end.endDate { out["until"] = d.timeIntervalSince1970 } else { out["count"] = end.occurrenceCount }
    }
    return out
}

func show(_ e: EKEvent) -> [String: Any] {
    let rules = e.recurrenceRules ?? []
    let repeats = !rules.isEmpty || e.isDetached
    let me = (e.attendees ?? []).first { $0.isCurrentUser }
    var out: [String: Any] = [
        "id": base(e.eventIdentifier), "title": e.title ?? "", "place": e.location ?? "", "note": e.notes ?? "",
        "calendar": ["id": e.calendar?.calendarIdentifier ?? "", "title": e.calendar?.title ?? ""],
        "writable": e.calendar?.allowsContentModifications ?? false,
        "guests": e.hasAttendees || e.organizer != nil,
        "off": e.status == .canceled || me?.participantStatus == .declined,
        "free": e.availability == .free, "repeats": repeats,
        "occ": repeats ? (e.occurrenceDate ?? e.startDate).timeIntervalSince1970.rounded() : 0,
        "rule": rules.count == 1 ? show(rules[0]) : NSNull(),
        "alarms": (e.alarms ?? []).filter { $0.absoluteDate == nil }.map { Int((-$0.relativeOffset / 60).rounded()) }]
    if e.isAllDay {
        out["when"] = ["day": days.string(from: e.startDate), "last": days.string(from: max(e.startDate, e.endDate.addingTimeInterval(-1)))]
    } else {
        out["when"] = ["start": e.startDate.timeIntervalSince1970, "end": e.endDate.timeIntervalSince1970,
                       "zone": e.timeZone?.identifier ?? ""]
    }
    return out
}

func between() throws -> [EKEvent] {
    guard let a = ask["from"] as? Double, let b = ask["to"] as? Double, a < b else { throw Refusal(code: "request") }
    return store.events(matching: store.predicateForEvents(withStart: Date(timeIntervalSince1970: a),
                                                           end: Date(timeIntervalSince1970: b), calendars: nil))
}

func calendar(_ id: String) -> EKCalendar? { store.calendars(for: .event).first { $0.calendarIdentifier == id } }

func found() throws -> EKEvent {
    guard let id = ask["id"] as? String, let occ = ask["occ"] as? Double, let all = ask["all"] as? Bool else { throw Refusal(code: "request") }
    let one = occ == 0 || all ? store.event(withIdentifier: id)
        : try between().first { base($0.eventIdentifier) == id && abs(($0.occurrenceDate ?? $0.startDate).timeIntervalSince1970 - occ) < 2 }
    guard let one else { throw Refusal(code: "missing", more: ["calendar": calendar(ask["calendar"] as? String ?? "") != nil]) }
    return one
}

// ---------- запись ----------

func rule(_ r: [String: Any]) throws -> EKRecurrenceRule {
    guard let n = r["freq"] as? Int, let freq = EKRecurrenceFrequency(rawValue: n), let every = r["interval"] as? Int, every > 0 else {
        throw Refusal(code: "request")
    }
    var end: EKRecurrenceEnd?
    if let t = r["until"] as? Double { end = EKRecurrenceEnd(end: Date(timeIntervalSince1970: t)) }
    if let n = r["count"] as? Int { end = EKRecurrenceEnd(occurrenceCount: n) }
    let week = try (r["days"] as? [[Int]] ?? []).map { d -> EKRecurrenceDayOfWeek in
        guard d.count == 2, let day = EKWeekday(rawValue: d[0]) else { throw Refusal(code: "request") }
        return EKRecurrenceDayOfWeek(day, weekNumber: d[1])
    }
    let month = (r["month_days"] as? [Int] ?? []).map { NSNumber(value: $0) }
    return EKRecurrenceRule(recurrenceWith: freq, interval: every, daysOfTheWeek: week.isEmpty ? nil : week,
                            daysOfTheMonth: month.isEmpty ? nil : month, monthsOfTheYear: nil, weeksOfTheYear: nil,
                            daysOfTheYear: nil, setPositions: nil, end: end)
}

func fill(_ e: EKEvent) throws {
    guard let f = ask["fields"] as? [String: Any] else { throw Refusal(code: "request") }
    if let t = f["title"] as? String { e.title = t }
    if let t = f["place"] as? String { e.location = t.isEmpty ? nil : t }
    if let t = f["note"] as? String { e.notes = t.isEmpty ? nil : t }
    if let w = f["when"] as? [String: Any] {
        if let a = w["day"] as? String, let b = w["last"] as? String, let first = days.date(from: a), let last = days.date(from: b) {
            e.isAllDay = true
            e.timeZone = nil
            e.startDate = first
            e.endDate = Calendar.current.date(bySettingHour: 23, minute: 59, second: 59, of: last) ?? last
        } else if let a = w["start"] as? Double, let b = w["end"] as? Double {
            e.isAllDay = false
            e.timeZone = TimeZone(identifier: w["zone"] as? String ?? "") ?? TimeZone.current
            e.startDate = Date(timeIntervalSince1970: a)
            e.endDate = Date(timeIntervalSince1970: b)
        } else {
            throw Refusal(code: "request")
        }
    }
    // Не каждый календарь умеет отмечать время свободным. Что вышло, Python увидит в ответе.
    if let free = f["free"] as? Bool, e.calendar?.supportedEventAvailabilities.contains(free ? .free : .busy) == true {
        e.availability = free ? .free : .busy
    }
    if let a = f["alarms"] as? [Int] { e.alarms = a.map { EKAlarm(relativeOffset: TimeInterval(-60 * $0)) } }
    if let r = f["rule"] as? [String: Any] { e.recurrenceRules = [try rule(r)] } else if f["rule"] is NSNull { e.recurrenceRules = nil }
}

func late() throws { if Date().timeIntervalSince1970 >= until { throw Refusal(code: "late") } }

func work() throws -> [String: Any] {
    if op == "status" { return ["access": access()] }
    guard access() == "full" else { throw Refusal(code: "access") }
    let span: EKSpan = ask["all"] as? Bool == true ? .futureEvents : .thisEvent
    switch op {
    case "calendars":
        let main = store.defaultCalendarForNewEvents
        return ["calendars": store.calendars(for: .event).map {
            ["id": $0.calendarIdentifier, "title": $0.title, "source": $0.source?.title ?? "", "writable": $0.allowsContentModifications,
             "near": $0.source != nil && $0.source?.sourceIdentifier == main?.source?.sourceIdentifier] as [String: Any]
        }]
    case "ensure":
        guard let title = ask["title"] as? String, let source = store.defaultCalendarForNewEvents?.source else { throw Refusal(code: "create") }
        try late()
        let new = EKCalendar(for: .event, eventStore: store)
        new.title = title
        new.source = source
        new.color = .systemPink
        do { try store.saveCalendar(new, commit: true) } catch { throw Refusal(code: "create") }
        return ["id": new.calendarIdentifier]
    case "list":
        return ["events": try between().map { show($0) }]
    case "get":
        return ["event": show(try found())]
    case "add":
        guard let home = calendar(ask["calendar"] as? String ?? "") else { throw Refusal(code: "calendar") }
        let e = EKEvent(eventStore: store)
        e.calendar = home
        try fill(e)
        try late()
        try store.save(e, span: .thisEvent, commit: true)
        // Читаем заново: в ответе то, что и правда лежит в календаре.
        // Хранилище держим до конца чтения: без него событие теряет календарь.
        let fresh = EKEventStore()
        return withExtendedLifetime(fresh) { ["event": show(fresh.event(withIdentifier: e.eventIdentifier) ?? e)] }
    case "change":
        let e = try found()
        try fill(e)
        try late()
        try store.save(e, span: span, commit: true)
        return ["event": show(e)]
    case "remove":
        let e = try found()
        try late()
        try store.remove(e, span: span, commit: true)
        return [:]
    default:
        throw Refusal(code: "request")
    }
}

if op == "request" {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    app.activate(ignoringOtherApps: true)
    store.requestFullAccessToEvents { _, _ in finish(["access": access()]) }
    app.run()
}
do {
    finish(try work())
} catch let e as Refusal {
    finish(e.more.merging(["error": e.code]) { _, b in b })
} catch {
    finish(["error": "eventkit", "text": error.localizedDescription])
}
