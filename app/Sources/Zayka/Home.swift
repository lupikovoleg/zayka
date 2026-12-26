import SwiftUI

struct Home: View {
    @Environment(Model.self) private var model
    @Environment(Voice.self) private var voice
    @State private var answer: Answer?

    var body: some View {
        VStack(spacing: 0) {
            Hero()
            Page(top: 16) {
                if let s = model.state {
                    if !s.today.isEmpty { today(s) }
                    if !s.soon.isEmpty { soon(s) }
                    if s.today.isEmpty && s.soon.isEmpty {
                        Box { Line("Сегодня пока тихо", "Попроси о чём-нибудь в Telegram или заведи дело, которое я буду делать сама.", icon: "sun.max") {
                            Button("Новое дело") { model.section = .tasks; model.task = .new }
                        } }
                    }
                    Box("Чем думаю") {
                        Line("Claude или Codex", "Память и характер те же, последние сообщения передам") {
                            Halves(title: "Чем думаю", value: .init(get: { s.brain }, set: { model.act("think_with", ["brain": $0]) }), all: [("claude", "Claude"), ("codex", "Codex")])
                        }
                    }
                }
            }
        }
        .ignoresSafeArea(edges: .top)
        .navigationTitle("")
        .toolbar {
            ToolbarItem { Button(voice.hears ? "Готово" : "Сказать", systemImage: voice.hears ? "stop.fill" : "mic") { voice.say() }.labelStyle(.titleAndIcon).help(voice.hears ? "Закончить запись" : "Сказать голосом") }
            ToolbarSpacer(.fixed)
            ToolbarItem { Button("Открыть чат", systemImage: "paperplane") { model.openChat() }.labelStyle(.titleAndIcon).help("Открыть чат в Telegram") }
        }
        .toolbarBackgroundVisibility(.hidden, for: .windowToolbar)
        .sheet(item: $answer) { AnswerSheet(answer: $0) }
    }

    private func today(_ s: Zayka) -> some View {
        Box("Сегодня") {
            ForEach(s.today.prefix(6)) { d in
                Button { Task { do { answer = try await Core.shared.get("answer", ["id": d.id]) } catch { model.alarm = "Этот ответ уже не хранится." } } } label: {
                    Line(d.title, d.about, icon: d.kind == "task" ? "clock" : "bubble.left") {
                        Text(When.time(d.at)).font(.sub).foregroundStyle(Color.soft).monospacedDigit()
                    }.contentShape(Rectangle().inset(by: -7))
                }.buttonStyle(.plain).containerValue(\.inset, 48).accessibilityHint("Показать ответ целиком")
            }
        }
    }

    private func soon(_ s: Zayka) -> some View {
        Box("Скоро") {
            ForEach(s.soon.prefix(4), id: \.key) { e in
                Button { model.task = e.kind == "task" ? .chore(e.id) : .reminder(e.id); model.section = .tasks } label: {
                    Line(e.title, icon: e.kind == "task" ? "clock" : "bell") {
                        HStack(spacing: 6) {
                            Text(When.full(e.at)).font(.sub).monospacedDigit()
                            Image(systemName: "chevron.right").font(.caption.weight(.semibold)).foregroundStyle(.tertiary)
                        }.foregroundStyle(Color.soft)
                    }.contentShape(Rectangle().inset(by: -7))
                }.buttonStyle(.plain).containerValue(\.inset, 48)
            }
        }
    }
}

extension Answer: Identifiable { var id: Double { at } }

struct AnswerSheet: View {
    let answer: Answer
    @Environment(\.dismiss) private var close
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 3) {
                Text(ru(answer.ask)).font(.headline).lineLimit(3)
                Text(When.capital(When.full(answer.at))).font(.sub).foregroundStyle(Color.soft)
            }
            ScrollView { Text(ru(answer.answer)).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading).lineSpacing(3) }
            HStack { Spacer(); Button("Готово") { close() }.keyboardShortcut(.defaultAction) }
        }
        .padding(20).frame(width: 480).frame(minHeight: 220, maxHeight: 520)
    }
}

/// Шапка: что она делает сейчас или что ей мешает, и одна главная кнопка.
struct Hero: View {
    @Environment(Model.self) private var model
    @Environment(\.colorScheme) private var scheme

    private struct Words { var top: String, big: String, sub = "", button = "", icon = "", pose = Pose.base; var act: () -> Void = {} }

    private var words: Words {
        guard let s = model.state else {
            return Words(top: "Секунду", big: model.lost ?? "Просыпаюсь", pose: model.lost == nil ? .side : .down)
        }
        let him = s.brain == "codex" ? "Codex" : "Claude", other = s.brain == "codex" ? "Claude" : "Codex", spare = s.brain == "codex" ? "claude" : "codex"
        if !s.ready { return Words(top: "Начнём", big: "Давай познакомимся", sub: "Подключим бота и выберем, чем мне думать.", pose: .happy) }
        if let m = s.updating, s.shows(m) { return Words(top: "Сейчас", big: "Обновляюсь до \(m.version)", sub: "\(m.word). Память и дела останутся.", pose: .think) }
        if !model.serving.isEmpty { return Words(top: "Секунду", big: model.serving, sub: "Это до минуты. Память и дела останутся.", pose: .side) }
        if !s.running, s.service != "on" {
            return Words(top: "Сейчас", big: model.she("Я остановлена", "Я остановлен"), sub: "Память цела. Могу запуститься прямо сейчас.", button: "Запустить", icon: "play.fill", pose: .down) { model.serve("start") }
        }
        switch model.ill {
        case .hung: return Words(top: "Нужна помощь", big: model.she("Я зависла и не отвечаю", "Я завис и не отвечаю"), sub: "Память цела. Перезапусти меня, это до минуты.", button: "Перезапустить", icon: "arrow.clockwise", pose: .down) { model.serve("restart") }
        case .stuck: return Words(top: "Нужна помощь", big: "Не могу запуститься", sub: "Память цела. Если перезапуск не поможет, нажми «Проверить» в настройках.", button: "Перезапустить", icon: "arrow.clockwise", pose: .down) { model.serve("restart") }
        default: if !s.running { return Words(top: "Секунду", big: "Просыпаюсь", pose: .side) }
        }
        if let t = s.trouble, s.now.isEmpty {
            if t.kind == "limit" {
                return Words(top: "Нужна помощь", big: "У \(him) кончился лимит", sub: "Последнее дело могло остаться недоделанным.", button: "Продолжить через \(other)", icon: "arrow.triangle.2.circlepath", pose: .think) {
                    model.act("think_with", ["brain": spare]) }
            }
            return Words(top: "Нужна помощь", big: "\(him) просит войти заново", sub: "Память цела, дела подождут.", button: "Войти", icon: "person.badge.key", pose: .down) { model.act("login", ["brain": t.brain]) }
        }
        if let n = s.now.first {
            return Words(top: n.waits ? "Жду тебя" : "Сейчас", big: n.title, sub: n.waits ? "Вопрос с кнопками уже в Telegram." : s.queue > 0 ? "Следом ещё \(plural(s.queue, "просьба", "просьбы", "просьб"))." : "Работаю с \(When.time(n.at)).",
                         button: n.waits ? "Открыть чат" : "Остановить", icon: n.waits ? "bubble.left.fill" : "stop.fill", pose: n.waits ? .side : .think) { n.waits ? model.openChat() : model.act("stop") }
        }
        switch model.ill {
        case .offline: return Words(top: "Сейчас", big: "Нет интернета", sub: model.she("Вернусь сама, когда он появится.", "Вернусь сам, когда он появится."), pose: .listen)
        case .blocked: return Words(top: "Сейчас", big: "Нет связи с Telegram", sub: model.she("Сеть есть, но он не отвечает. Вернусь сама, когда заработает.", "Сеть есть, но он не отвечает. Вернусь сам, когда заработает."), pose: .listen)
        case .waking: return Words(top: "Секунду", big: "Просыпаюсь", pose: .side)
        default: break
        }
        if !s.update.isEmpty { return Words(top: "На связи", big: "Вышла версия \(s.update)", sub: "Займёт несколько минут. Память и дела останутся.", button: "Обновить", icon: "arrow.down.circle", pose: .happy) { model.act("update", ["version": s.update]) } }
        let next = s.soon.first.map { "Ближайшее: \(When.full($0.at))." } ?? "Напиши мне в Telegram, и я займусь делом."
        return Words(top: "На связи", big: model.she("Свободна и готова помочь", "Свободен и готов помочь"), sub: next)
    }

    var body: some View {
        let w = words
        ZStack(alignment: .topTrailing) {
            Rectangle().fill(.hero)
            Portrait(pose: w.pose).frame(width: 336)
                .shadow(color: Color(0x243354).opacity(0.35), radius: 22, x: -6, y: 8).offset(x: -4, y: 40)
            if scheme == .dark { Color(0x0C1020).opacity(0.16) }
            VStack(alignment: .leading, spacing: 6) {
                Text(w.top).font(.body.weight(.semibold))
                Text(ru(w.big)).font(.system(size: 26, weight: .bold)).lineLimit(2).fixedSize(horizontal: false, vertical: true)
                if !w.sub.isEmpty { Text(ru(w.sub)).font(.title3).lineLimit(2).fixedSize(horizontal: false, vertical: true) }
                if !w.button.isEmpty { Button(w.button, systemImage: w.icon, action: w.act).buttonStyle(CreamButton()).padding(.top, 8) }
            }
            .foregroundStyle(.white).shadow(color: Color(0x243354).opacity(0.25), radius: 6, y: 1)
            .frame(maxWidth: 400, alignment: .leading).frame(maxWidth: .infinity, alignment: .leading).padding(.leading, 24).padding(.trailing, 230).padding(.top, 66)
            .accessibilityElement(children: .contain)
        }
        .frame(height: 264).clipped()
    }
}
