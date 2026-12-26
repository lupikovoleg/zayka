import SwiftUI

enum NotePick: Hashable { case note(String), gone(String), new, me, about }

struct MemoryView: View {
    @Environment(Model.self) private var model
    @State private var pick: NotePick?
    @State private var find = ""
    @State private var goneShown = false
    init() {
        #if DEBUG
        if ProcessInfo.processInfo.environment["ZAYKA_TASK"] == "about" { _pick = State(initialValue: .about) }
        if ProcessInfo.processInfo.environment["ZAYKA_TASK"] == "me" { _pick = State(initialValue: .me) }
        #endif
    }

    private func fits(_ n: Note) -> Bool { find.isEmpty || "\(n.name) \(n.text)".localizedCaseInsensitiveContains(find) }

    var body: some View {
        let own = model.notes.notes.filter(fits), rules = own.filter(\.rule), facts = own.filter { !$0.rule }, gone = model.notes.gone.filter(fits)
        Group {
            if !model.seen { Waiting() } else if !model.notes.on {
                Nothing(pose: .think, title: "Память выключена", text: "Включи её, и я буду помнить о тебе главное и твои правила между разговорами.") {
                    Button("Включить") { model.act("skill", ["name": "memory", "on": true]) }.buttonStyle(.glassProminent)
                }
            } else if model.notes.notes.isEmpty && model.notes.gone.isEmpty && (model.notes.me ?? "").isEmpty && pick != .new {
                Nothing(pose: .listen, title: "Пока ничего не помню", text: "Расскажи о себе в Telegram или запиши здесь. Например: «запомни, кофе я пью без сахара».") {
                    Button("Добавить здесь") { pick = .new }.buttonStyle(.glassProminent)
                    Button("Написать в Telegram") { model.openChat() }.buttonStyle(.glass)
                }
            } else {
                HStack(spacing: 0) {
                    Shelf {
                            if !facts.isEmpty { some("О тебе", facts) }
                            if !rules.isEmpty { some("Правила", rules) }
                            if !gone.isEmpty {
                                VStack(spacing: 2) {
                                    Fold(title: "Недавно забытое", about: "\(plural(gone.count, "запись", "записи", "записей")), можно вернуть", open: $goneShown).padding(.horizontal, 12).padding(.vertical, 6)
                                    if goneShown { ForEach(gone) { n in Pick(title: n.title, about: n.about, on: pick == .gone(n.name)) { pick = .gone(n.name) } } }
                                }
                            }
                    }
                    .safeAreaInset(edge: .bottom) {
                        VStack(spacing: 6) {
                            Rectangle().fill(Color.sep).frame(height: 1)
                            Pick(title: "О себе", about: model.she("Чему научилась с тобой", "Чему научился с тобой"), on: pick == .me) { pick = .me }
                            Pick(title: "Как устроена память", about: "Сама навожу порядок", on: pick == .about) { pick = .about }
                        }.padding(.horizontal, 12).padding(.bottom, 10).background(Color.page)
                    }.frame(width: 264)
                    .steps((facts + rules).map { NotePick.note($0.name) } + (goneShown ? gone.map { .gone($0.name) } : []), $pick)
                    .onDeleteCommand { if case .note(let n) = pick { model.act("forget", ["name": n]) } }
                    .overlay { if own.isEmpty && gone.isEmpty { ContentUnavailableView.search(text: find) } }
                    Split()
                    detail.frame(minWidth: 0, maxWidth: .infinity, maxHeight: .infinity)
                }
            }
        }
        .navigationTitle("Память")
        .toolbar { if model.notes.on { ToolbarItem { Find(text: $find) }; ToolbarSpacer(.fixed) }; if model.notes.on { ToolbarItem { Button("Запомнить новое", systemImage: "plus") { pick = .new }.help("Запомнить новое") } } }
        .onAppear(perform: settle).onChange(of: model.notes) { settle() }
    }

    /// Всегда что-то открыто: пустая правая половина ничего не говорит.
    private func settle() {
        let have = model.notes.notes.map(\.name)
        switch pick {
        case .new, .me, .about: return
        case .note(let n) where have.contains(n): return
        case .gone(let n) where model.notes.gone.contains { $0.name == n }: return
        default: pick = (model.notes.notes.first { !$0.rule } ?? model.notes.notes.first).map { .note($0.name) }
        }
    }

    private func some(_ title: String, _ all: [Note]) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).fontWeight(.bold).padding(.horizontal, 12).padding(.bottom, 4).accessibilityAddTraits(.isHeader)
            ForEach(all) { n in
                Pick(title: n.title, about: n.about, on: pick == .note(n.name)) { pick = .note(n.name) }
                    .contextMenu { Button("Забыть", systemImage: "trash", role: .destructive) { model.act("forget", ["name": n.name]) } }
            }
        }
    }

    @ViewBuilder private var detail: some View {
        switch pick {
        case .new: NoteCard(note: nil) { pick = $0.map { .note($0) } }.id("new")
        case .note(let name): if let n = model.notes.notes.first(where: { $0.name == name }) { NoteCard(note: n) { pick = $0.map { .note($0) } }.id(name) }
        case .gone(let name): if let n = model.notes.gone.first(where: { $0.name == name }) {
            Card { Text(n.title).font(.title2.weight(.bold)); Text(ru(n.text)).foregroundStyle(Color.soft).textSelection(.enabled) } foot: {
                Text("Забыто \(When.date(n.at))").font(.sub).foregroundStyle(Color.soft); Spacer()
                Button("Вернуть") { model.act("restore_note", ["name": n.name]) { pick = .note(n.name) } }.buttonStyle(.glassProminent)
            }
        }
        case .me: SelfCard(page: model.notes.me ?? "")
        case .about: how
        case nil: ContentUnavailableView("Выбери запись", systemImage: "book.closed")
        }
    }
}

extension MemoryView {
    /// Общие настройки памяти: к отдельной записи они не относятся, поэтому живут отдельно.
    fileprivate var how: some View {
        Page {
            Text("Как устроена память").font(.system(size: 19, weight: .bold))
            Box { Switch("Помню между разговорами", "Выключишь, и записи останутся, но пользоваться ими не буду", icon: "text.book.closed",
                         on: .init(get: { model.notes.on }, set: { model.act("skill", ["name": "memory", "on": $0]) })) }
            if let t = model.notes.tidy { TidyBox(tidy: t) }
            Box("Читаю записи других помощников", note: "Только читаю, ничего там не меняю. Найденное увидит ИИ, которым я думаю.") {
                ForEach([("claude", "Claude Code", "@claude-code"), ("codex", "Codex", "@codex")], id: \.0) { key, title, icon in
                    Switch(title, model.inherited[key].map { $0 == 0 ? "Записей нет" : "Можно читать: " + plural($0, "запись", "записи", "записей") } ?? "Считаю записи", icon: icon,
                           on: .init(get: { model.notes.inherit.contains(key) }, set: { model.act("inherit_from", ["source": key, "on": $0]) }))
                }
            }
            Box { Line("У групп своя память", "Сюда она не попадает, а твоя не попадает туда", icon: "person.2") { Button("Открыть группы") { model.section = .groups } } }
        }
    }
}

/// Порядок в памяти: включён сам, кнопка только ускоряет, а любой разбор можно вернуть.
private struct TidyBox: View {
    let tidy: Tidy
    @Environment(Model.self) private var model
    @State private var open: Set<Int> = []

    private var last: String {
        if tidy.busy { return "Перечитываю разговоры" }
        switch tidy.wrong {
        case "limit": return "Кончился лимит ИИ. Записи целы, попробую позже"
        case "login": return "Нужен вход в ИИ, это в «Подключениях». Записи целы"
        case "failed": return "Не получилось. Записи целы, попробую позже"
        default: return tidy.passes.first.map { "Последний раз \(When.full($0.at))" + ($0.ops.isEmpty ? ", ничего нового" : "") } ?? (tidy.on ? "Начну ближайшей ночью" : "Ещё не \(model.she("наводила", "наводил"))")
        }
    }

    var body: some View {
        Box("Порядок в памяти", note: "О тебе записываю только твои слова. Пересланное, письма и группы не считаю, пароли не записываю, правила сама не придумываю. То, что ты правишь здесь, не трогаю.") {
            Switch("Сама навожу порядок".replacingOccurrences(of: "Сама", with: model.she("Сама", "Сам")), "Раз в день перечитываю наши разговоры, записываю важное, убираю повторы и устаревшее", icon: "sparkles", on: .init(get: { tidy.on }, set: { model.act("tidy_set", ["on": $0]) }))
            if tidy.on { Switch("Писать, что изменилось", "Одно сообщение утром, и только если что-то поменялось", icon: "paperplane", on: .init(get: { tidy.tell }, set: { model.act("tidy_set", ["tell": $0]) })) }
            if tidy.on, let own = tidy.thoughts { Switch("Оставлять свои мысли", "Иногда записываю одну мысль о наших разговорах и потом к ней возвращаюсь. Она на странице «О себе»", icon: "lightbulb", on: .init(get: { own }, set: { model.act("tidy_set", ["thoughts": $0]) })) }
            Line("Навести порядок сейчас", last, icon: "arrow.clockwise", warn: !tidy.wrong.isEmpty && !tidy.busy) {
                if tidy.busy { ProgressView().controlSize(.small) } else { Button("Начать") { model.act("tidy_now") } }
            }
        }
        let done = tidy.passes.filter { !$0.ops.isEmpty }
        if !done.isEmpty {
            Box("Что \(model.she("меняла", "менял"))") {
                ForEach(done) { p in
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text(When.capital(When.full(p.at)))
                            Spacer()
                            if p.undone { Text("Возвращено").font(.sub).foregroundStyle(Color.soft) } else { Button("Вернуть как было") { model.act("tidy_undo", ["id": p.id]) } }
                        }
                        if !p.undone { ForEach(Array(p.ops.enumerated()), id: \.offset) { _, op in row(op) } }
                    }
                }
            }
        }
    }

    private func row(_ op: Tidied) -> some View {
        let word = switch op.how { case "new": model.she("Записала", "Записал"); case "changed": model.she("Обновила", "Обновил"); case "merged": model.she("Объединила", "Объединил"); default: model.she("Убрала", "Убрал") }
        return VStack(alignment: .leading, spacing: 1) {
            Text(ru("\(word): \(op.name)" + (op.into.isEmpty ? "" : " → \(op.into)")))
            Text(ru(op.quote.isEmpty ? op.about : "\(op.about). Твои слова: «\(op.quote)»")).font(.sub).foregroundStyle(Color.soft)
        }.fixedSize(horizontal: false, vertical: true)
    }
}

/// Чему Зайка научилась сама. Пишет её она, владелец может поправить или начать заново.
private struct SelfCard: View {
    let page: String
    @Environment(Model.self) private var model
    @State private var text: String
    @State private var sure = false
    init(page: String) { self.page = page; _text = State(initialValue: Model.shared.drafts.removeValue(forKey: "self")?[0] ?? page) }
    private var changed: Bool { text.trimmingCharacters(in: .whitespacesAndNewlines) != page }

    var body: some View {
        Card {
            Text("О себе").font(.title2.weight(.bold)).accessibilityAddTraits(.isHeader)
            Text(ru("Свои ошибки, наши споры и чем они кончились, а ещё одна мысль, к которой хочу вернуться. Держу это в голове, когда советую. Раз в день переписываю \(model.she("сама", "сам")), решаешь всё равно ты."))
                .foregroundStyle(Color.soft).fixedSize(horizontal: false, vertical: true)
            Area(hint: "Пока пусто. Появится, когда мы поработаем вместе", text: $text, lines: 6...)
        } foot: {
            if !page.isEmpty { Button("Начать заново", role: .destructive) { sure = true }.buttonStyle(Soft(danger: true)) }
            Spacer()
            if changed { Button("Сохранить") { model.act("save_self", ["text": text]) }.buttonStyle(.glassProminent).keyboardShortcut("s") }
        }
        .confirmationDialog("Стереть всё, чему \(model.she("научилась", "научился"))?", isPresented: $sure) {
            Button("Стереть", role: .destructive) { text = ""; model.act("save_self", ["text": ""]) }
            Button("Отмена", role: .cancel) {}
        } message: { Text("Записи о тебе и твои правила останутся.") }
        .onChange(of: page) { old, new in if text.trimmingCharacters(in: .whitespacesAndNewlines) == old { text = new } }
        .onDisappear { if changed { model.drafts["self"] = [text] } }
    }
}

struct NoteCard: View {
    let note: Note?
    let moved: (String?) -> Void
    @Environment(Model.self) private var model
    @State private var name: String
    @State private var text: String
    @State private var rule: Bool
    @State private var saved = false

    init(note: Note?, moved: @escaping (String?) -> Void) {
        self.note = note; self.moved = moved
        let d = Model.shared.drafts.removeValue(forKey: "note:\(note?.name ?? "")")
        _name = State(initialValue: d?[0] ?? note?.title ?? ""); _text = State(initialValue: d?[1] ?? note?.text ?? ""); _rule = State(initialValue: d.map { $0[2] == "1" } ?? note?.rule ?? false)
    }
    private var changed: Bool { note.map { $0.title != name || $0.text != text || $0.rule != rule } ?? true }

    var body: some View {
        Card {
            TextField("Название", text: $name, prompt: Text("Как назвать")).textFieldStyle(.plain).font(.title2.weight(.bold))
            Field(title: "Что помнить") { Area(hint: "Стоматолог Анна, принимает по вторникам", text: $text, lines: 4...) }
            Box { Switch("Это правило", "Соблюдаю всегда, а не только когда к слову", on: $rule) }
            if let n = note {
                HStack(spacing: 12) {
                    Text(ru(n.itself == true ? "\(model.she("Записала", "Записал")) \(model.she("сама", "сам")) \(When.date(n.at))" + (n.quote.map { $0.isEmpty ? "" : ". Твои слова: «\($0)»" } ?? "")
                            : "Эта запись сделана \(When.date(n.at))" + (n.from.isEmpty ? "" : ", взята из \(n.from)"))).foregroundStyle(Color.soft).fixedSize(horizontal: false, vertical: true)
                    if n.older == true { Button("Прежний текст") { model.act("restore_note", ["name": n.name]) }.buttonStyle(Link()).help("Поменять местами с нынешним") }
                }.font(.sub)
            }
        } foot: {
            if let n = note { Button("Забыть эту запись", role: .destructive) { model.act("forget", ["name": n.name]) }.buttonStyle(Soft(danger: true)) } else { Button("Отмена") { moved(nil) }.keyboardShortcut(.cancelAction) }
            Spacer()
            if changed {
                Button("Сохранить") {
                    let key = name.trimmingCharacters(in: .whitespaces).lowercased()
                    model.act("save_note", ["name": key, "text": text, "rule": rule, "before": note?.name]) { saved = true; moved(key) }
                }.buttonStyle(.glassProminent).keyboardShortcut("s").disabled(name.trimmingCharacters(in: .whitespaces).isEmpty || text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .onChange(of: note) { old, new in       // запись поменялась снаружи: берём новое, если здесь ничего не правили
            guard let old, let new else { return }
            if name == old.title { name = new.title }; if text == old.text { text = new.text }; if rule == old.rule { rule = new.rule }
            saved = false
        }
        .onDisappear { if changed, !saved, !(note == nil && name.isEmpty && text.isEmpty) { model.drafts["note:\(note?.name ?? "")"] = [name, text, rule ? "1" : ""] } }
    }
}
