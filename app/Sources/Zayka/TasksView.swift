import SwiftUI

struct TasksView: View {
    @Environment(Model.self) private var model
    @State private var find = ""
    @State private var goneShown = false
    @State private var closedShown = false

    private func fits(_ s: String...) -> Bool { find.isEmpty || s.contains { $0.localizedCaseInsensitiveContains(find) } }

    var body: some View {
        @Bindable var model = model
        let all = model.tasks
        let bad = all.tasks.filter { $0.failed && fits($0.name, $0.text) }
        let own = all.tasks.filter { !$0.failed && fits($0.name, $0.text, $0.words) }
        let calls = all.reminders.filter { fits($0.text) }
        let gone = all.gone.filter { fits($0.name, $0.text) }
        let owed = (all.debts ?? []).filter { fits($0.who, $0.what, $0.quote) }
        let closed = (all.closed ?? []).filter { fits($0.who, $0.what, $0.quote) }
        let bare = all.tasks.isEmpty && all.reminders.isEmpty && all.gone.isEmpty && (all.debts ?? []).isEmpty && (all.closed ?? []).isEmpty
        Group {
            if !model.seen { Waiting() } else if bare && model.task != .new {
                Nothing(pose: .happy, title: "Дел пока нет", text: "Скажи, что делать регулярно: присылать сводку, считать расходы, следить за ценой. Займусь сама.") {
                    Button("Новое дело") { model.task = .new }.buttonStyle(.glassProminent)
                    Button("Написать в Telegram") { model.openChat() }.buttonStyle(.glass)
                }
            } else {
                Page {
                    if !bad.isEmpty {
                        Box("Нужно внимание") { ForEach(bad, id: \.pick) { c in
                            Line(c.name, "На паузе: не вышло \(plural(c.fails, "раз", "раза", "раз")) подряд", icon: "exclamationmark.triangle", warn: true) {
                                Button("Включить снова") { model.act("task", ["id": c.id, "act": "resume"]) }
                            }.picks(.chore(c.id), $model.task).contextMenu { menu(c) }
                        } }
                    }
                    if !own.isEmpty {
                        Box("По расписанию") { ForEach(own, id: \.pick) { c in
                            Line(c.name, about(c), icon: "clock") {
                                Toggle(c.name, isOn: .init(get: { c.state == "on" }, set: { model.act("task", ["id": c.id, "act": $0 ? "resume" : "pause"]) }))
                                    .toggleStyle(.switch).controlSize(.small).labelsHidden()
                            }.picks(.chore(c.id), $model.task).contextMenu { menu(c) }
                        } }
                    }
                    if !calls.isEmpty {
                        Box("Напомню") { ForEach(calls, id: \.pick) { r in
                            Line(r.text, When.capital(When.full(r.at)), icon: "bell") {
                                Bin(what: "Удалить напоминание?") { drop(.reminder(r.id)) }
                            }.picks(.reminder(r.id), $model.task)
                        } }
                    }
                    if !owed.isEmpty {
                        Box("Договорённости", note: "Нахожу в личных чатах Telegram раз в день. Неточно или чего-то нет, напиши мне словами.") {
                            promises("Ждёшь ты", owed.filter { $0.side == "them" })
                            promises("Ждут от тебя", owed.filter { $0.side == "me" })
                        }
                    }
                    if !closed.isEmpty {
                        Box {
                            Fold(title: "Закрытые договорённости", right: "\(closed.count), видны 7 дней", open: $closedShown)
                            if closedShown { ForEach(closed) { d in
                                Line(d.who, When.capital(d.what), icon: "checkmark") { Button("Вернуть") { model.act("debt", ["id": d.id, "act": "open"]) } }
                            } }
                        }
                    }
                    if !gone.isEmpty {
                        Box {
                            Fold(title: "Недавно удалённые", right: "\(gone.count), хранятся 30 дней", open: $goneShown)
                            if goneShown { ForEach(gone, id: \.pick) { c in
                                Line(c.name, "Удалено \(When.date(c.gone ?? 0))", icon: "trash") { Button("Вернуть") { model.act("task", ["id": c.id, "act": "restore"]) } }
                            } }
                        }
                    }
                }
                .steps((bad + own).map { TaskPick.chore($0.id) } + calls.map { .reminder($0.id) }, $model.task)
                .onDeleteCommand { if let t = model.task { drop(t) } }
                .overlay { if !find.isEmpty && bad.isEmpty && own.isEmpty && calls.isEmpty && gone.isEmpty && owed.isEmpty && closed.isEmpty { ContentUnavailableView.search(text: find) } }
            }
        }
        .navigationTitle("Дела")
        .toolbar {
            ToolbarItem { Find(text: $find) }
            ToolbarSpacer(.fixed)
            ToolbarItem { Button("Новое дело", systemImage: "plus") { model.task = .new }.help("Новое дело (⌘N)") }
            if model.task != nil { ToolbarItem { Color.clear.frame(width: 334, height: 1).accessibilityHidden(true) }.sharedBackgroundVisibility(.hidden) }      // место над карточкой: кнопки остаются над списком
        }
        .beside(model.task != nil, width: 330) { card }
        .onChange(of: model.tasks) { // открытое могли удалить из Telegram
            if case .chore(let id) = model.task, !model.tasks.tasks.contains(where: { $0.id == id }) { model.task = nil }
            if case .reminder(let id) = model.task, !model.tasks.reminders.contains(where: { $0.id == id }) { model.task = nil }
        }
    }

    @ViewBuilder private var card: some View {
        switch model.task {
        case .chore(let id): if let c = model.tasks.tasks.first(where: { $0.id == id }) { ChoreCard(chore: c).id("c\(id)") }
        case .reminder(let id): if let r = model.tasks.reminders.first(where: { $0.id == id }) { ReminderCard(reminder: r).id("r\(id)") }
        case .new: ChoreCard(chore: nil).id("new")
        case nil: EmptyView()
        }
    }

    @ViewBuilder private func promises(_ title: String, _ all: [Debt]) -> some View {
        if !all.isEmpty {
            Text(title).font(.sub.weight(.semibold)).foregroundStyle(Color.soft).padding(.top, 4)
            ForEach(all) { d in
                let late = d.due.map { $0 < Calendar.current.startOfDay(for: .now).timeIntervalSince1970 } ?? false
                Line(d.who, When.capital(d.what) + (d.due.map { late ? ". Срок был \(When.date($0))" : ". Срок: \(When.date($0))" } ?? "") + (d.hint.isEmpty ? "" : ". Пишет: «\(d.hint)»"),
                     icon: d.side == "them" ? "arrow.down.left" : "arrow.up.right", warn: late) {
                    HStack(spacing: 6) {
                        Button("Закрыть") { model.act("debt", ["id": d.id, "act": "done"]) }
                        Menu { choices(d) } label: { Label("Ещё", systemImage: "ellipsis").labelStyle(.iconOnly) }
                            .menuStyle(.button).buttonStyle(Soft()).menuIndicator(.hidden).fixedSize().accessibilityLabel("\(d.who): ещё")
                    }
                }
                .help(d.quote.isEmpty ? "" : "«\(d.quote)», \(When.date(d.since))").contextMenu { choices(d) }
            }
        }
    }

    @ViewBuilder private func choices(_ d: Debt) -> some View {
        Button("Напомнить через неделю", systemImage: "clock") { model.act("debt", ["id": d.id, "act": "later"]) }
        Button("Это не договорённость", systemImage: "trash", role: .destructive) { model.act("debt", ["id": d.id, "act": "drop"]) }
    }

    private func about(_ c: Chore) -> String {
        guard c.state == "on", let next = c.next else { return When.capital(c.words) + ", на паузе" }
        let d = Date(timeIntervalSince1970: next)
        return When.capital(c.words) + (Calendar.current.isDateInToday(d) ? ", ближайшее сегодня" : Calendar.current.isDateInTomorrow(d) ? ", ближайшее завтра" : "")
    }

    @ViewBuilder private func menu(_ c: Chore) -> some View {
        if c.state == "on" { Button("Запустить сейчас", systemImage: "play") { model.act("task", ["id": c.id, "act": "run"]) } }
        Button("Удалить", systemImage: "trash", role: .destructive) { drop(.chore(c.id)) }
    }

    private func drop(_ t: TaskPick) {
        switch t {
        case .chore(let id): model.act("task", ["id": id, "act": "remove"])
        case .reminder(let id): model.act("drop_reminder", ["id": id])
        case .new: break
        }
        model.task = nil
    }
}

/// Поле с несколькими строками: растёт вместе с текстом.
struct Area: View {
    let hint: String
    @Binding var text: String
    var lines = 3...        // сверху не ограничено: у поля нет своей прокрутки, листается вся карточка
    var body: some View {
        TextField(hint, text: $text, axis: .vertical).textFieldStyle(.plain).lineLimit(lines).padding(10)
            .background(Color.card, in: .rect(cornerRadius: 12, style: .continuous))
    }
}

/// Большой текст: сам прокручивается и показывает полосу.
struct Paper: View {
    let hint: String
    @Binding var text: String
    var body: some View {
        TextEditor(text: $text).font(.body).lineSpacing(2).scrollContentBackground(.hidden).scrollIndicators(.visible).padding(.horizontal, 6).padding(.vertical, 10)
            .overlay(alignment: .topLeading) { if text.isEmpty { Text(hint).foregroundStyle(.tertiary).padding(.horizontal, 11).padding(.vertical, 10).allowsHitTesting(false) } }
            .background(Color.card, in: .rect(cornerRadius: 12, style: .continuous))
    }
}

struct Field<Inside: View>: View {
    let title: String
    @ViewBuilder var inside: Inside
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(.sub.weight(.semibold)).foregroundStyle(Color.soft)
            inside
        }.frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// Закрыть карточку справа.
struct Shut: View {
    @Environment(Model.self) private var model
    var body: some View { Button("Закрыть", systemImage: "xmark.circle.fill") { model.task = nil }.labelStyle(.iconOnly).buttonStyle(.plain).font(.system(size: 16)).foregroundStyle(.tertiary).keyboardShortcut(.cancelAction).help("Закрыть") }
}

/// Карточка справа: содержимое прокручивается, кнопки всегда на виду.
struct Card<Inside: View, Foot: View>: View {
    @ViewBuilder var inside: Inside
    @ViewBuilder var foot: Foot
    var body: some View {
        ScrollView { VStack(alignment: .leading, spacing: 16) { inside }.padding(.horizontal, 18).padding(.top, 8).padding(.bottom, 18) }
            .buttonStyle(Soft())
            .safeAreaBar(edge: .bottom) { HStack(spacing: 8) { foot }.buttonStyle(Soft()).padding(.horizontal, 18).padding(.vertical, 12) }
    }
}

struct ChoreCard: View {
    let chore: Chore?
    @Environment(Model.self) private var model
    @State private var name: String
    @State private var text: String
    @State private var plan: Schedule
    @State private var answer: Answer?
    @State private var saved = false

    init(chore: Chore?) {
        self.chore = chore
        let d = Model.shared.drafts.removeValue(forKey: "task:\(chore?.id ?? 0)")
        _name = State(initialValue: d?[0] ?? chore?.name ?? ""); _text = State(initialValue: d?[1] ?? chore?.text ?? "")
        _plan = State(initialValue: chore.map { Schedule(rule: $0.rule, words: $0.words) } ?? Schedule())
    }

    private var changed: Bool { chore.map { $0.name != name || $0.text != text || $0.rule != plan.rule } ?? true }
    private var good: Bool { text.trimmingCharacters(in: .whitespacesAndNewlines).count >= 3 && plan.valid }

    var body: some View {
        Card {
            HStack(alignment: .firstTextBaseline, spacing: 8) { TextField("Название", text: $name, prompt: Text("Новое дело"), axis: .vertical).textFieldStyle(.plain).font(.system(size: 19, weight: .bold)).lineLimit(1...3); Shut() }
            if let c = chore, c.failed {
                Label { Text(ru(c.why.isEmpty ? "Почему не вышло, не записано" : c.why)).textSelection(.enabled) } icon: { Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(Color.warn) }
                    .font(.sub).padding(10).frame(maxWidth: .infinity, alignment: .leading).background(Color.warnCard, in: .rect(cornerRadius: 12, style: .continuous))
            }
            Field(title: "Что сделать") { Area(hint: "Собери важное из почты за сутки и пришли коротко", text: $text) }
            Field(title: "Когда") {
                PlanView(plan: $plan)
                Text(ru("Ответ придёт тебе в Telegram")).font(.sub).foregroundStyle(Color.soft)
            }
            if let c = chore, !c.runs.isEmpty {
                Field(title: "Прошлые запуски") {
                    VStack(spacing: 0) {
                        ForEach(c.runs) { r in
                            HStack {
                                Text(When.capital(When.full(r.at))).monospacedDigit()
                                Spacer()
                                if r.running { Text("Идёт").foregroundStyle(Color.soft) } else if r.ok {
                                    Button("Ответ") { Task { do { answer = try await Core.shared.get("answer", ["id": r.id]) } catch { model.alarm = "Этот ответ уже не хранится." } } }.buttonStyle(Link())
                                } else { Text("Не вышло").foregroundStyle(Color.warn) }
                            }
                            .font(.sub).padding(.horizontal, 10).padding(.vertical, 7)
                            if r.id != c.runs.last?.id { Divider().padding(.leading, 10) }
                        }
                    }.background(Color.card, in: .rect(cornerRadius: 12, style: .continuous))
                }
            }
        } foot: {
            if let c = chore {
                Button("Удалить", role: .destructive) { model.act("task", ["id": c.id, "act": "remove"]); model.task = nil }.buttonStyle(Soft(danger: true))
                Spacer()
                if c.state == "on" && !changed { Button("Запустить", systemImage: "play.fill") { model.act("task", ["id": c.id, "act": "run"]) } }
                if c.failed && !changed { Button("Включить снова") { model.act("task", ["id": c.id, "act": "resume"]) }.buttonStyle(.glassProminent) }
            } else {
                Button("Отмена") { name = ""; text = ""; model.task = nil }
                Spacer()
            }
            if changed { Button(chore == nil ? "Создать" : "Сохранить", action: save).buttonStyle(.glassProminent).keyboardShortcut("s").disabled(!good) }
        }
        .sheet(item: $answer) { AnswerSheet(answer: $0) }
        .onChange(of: chore) { old, new in
            guard let old, let new else { return }
            if name == old.name { name = new.name }; if text == old.text { text = new.text }; if plan.rule == old.rule { plan = Schedule(rule: new.rule, words: new.words) }
        }
        .onDisappear { if !saved, name != (chore?.name ?? "") || text != (chore?.text ?? "") { model.drafts["task:\(chore?.id ?? 0)"] = [name, text] } }
    }

    private func save() {
        Task {
            do {
                let got: Made = try await Core.shared.get("save_task", ["id": chore?.id, "name": name, "text": text, "rule": plan.rule, "words": plan.words])
                saved = chore == nil; model.reload()
                if chore == nil { try? await Task.sleep(for: .milliseconds(150)); model.task = .chore(got.id) }
            } catch { model.alarm = error.localizedDescription }
        }
    }
}

struct PlanView: View {
    @Binding var plan: Schedule
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Choice(title: "Как часто", value: $plan.kind, all: Schedule.Kind.allCases.filter { $0 != .custom || !plan.rule0.isEmpty }.map { ($0, $0.title) })
                if plan.kind != .custom && plan.kind != .once { Hour(at: $plan.time) }
            }
            switch plan.kind {
            case .once: DayTime(at: $plan.time)
            case .week:
                HStack(spacing: 4) {
                    ForEach(Schedule.order, id: \.self) { d in
                        Toggle(Schedule.short[d]!, isOn: .init(get: { plan.days.contains(d) }, set: { if $0 { plan.days.insert(d) } else { plan.days.remove(d) } }))
                            .toggleStyle(.button).buttonBorderShape(.capsule).controlSize(.small)
                    }
                }
            case .month:
                Choice(title: "Число", value: $plan.date, all: (1...31).map { ($0, "\($0) числа") } + [(32, "В последний день")])
            case .custom: Text(When.capital(plan.words0)).foregroundStyle(Color.soft)
            default: EmptyView()
            }
        }
        .environment(\.locale, Locale(identifier: "ru_RU"))
        .onChange(of: plan.kind) { if plan.kind == .once && plan.time < .now { plan.time = Calendar.current.date(byAdding: .day, value: 1, to: plan.time) ?? .now } }
    }
}

struct ReminderCard: View {
    let reminder: Reminder
    @Environment(Model.self) private var model
    @State private var text: String
    @State private var at: Date
    init(reminder: Reminder) {
        self.reminder = reminder
        _text = State(initialValue: reminder.text); _at = State(initialValue: Date(timeIntervalSince1970: reminder.at))
    }
    var body: some View {
        Card {
            HStack { Text("Напоминание").font(.system(size: 19, weight: .bold)); Spacer(); Shut() }
            Field(title: "О чём") { Area(hint: "Позвонить Анне", text: $text) }
            Field(title: "Когда") { DayTime(at: $at) }
        } foot: {
            Button("Удалить", role: .destructive) { model.act("drop_reminder", ["id": reminder.id]); model.task = nil }.buttonStyle(Soft(danger: true))
            Spacer()
            Button("Сохранить") { model.act("save_reminder", ["id": reminder.id, "text": text, "at": at.timeIntervalSince1970]) }.buttonStyle(.glassProminent).keyboardShortcut("s")
                .disabled(at < .now || text.isEmpty || text == reminder.text && at.timeIntervalSince1970 == reminder.at)
        }
    }
}

struct Nothing<Buttons: View>: View {
    let pose: Pose, title: String, text: String
    @ViewBuilder var buttons: Buttons
    var body: some View {
        VStack(spacing: 8) {
            Face(size: 112, pose: pose).padding(.bottom, 8)
            Text(title).font(.title2.weight(.bold))
            Text(ru(text)).foregroundStyle(Color.soft).multilineTextAlignment(.center).lineSpacing(2).frame(maxWidth: 340).fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) { buttons }.controlSize(.large).padding(.top, 10)
        }.frame(maxWidth: .infinity, maxHeight: .infinity).padding(24)
    }
}
