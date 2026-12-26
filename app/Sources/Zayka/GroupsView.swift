import SwiftUI

struct GroupsView: View {
    @Environment(Model.self) private var model
    @State private var pick: String?

    var body: some View {
        Group {
            if !model.seen { Waiting() } else if model.groups.groups.isEmpty {
                Nothing(pose: .side, title: "Пока ни в одной группе", text: "Добавь меня в группу Telegram, как обычного участника. Отвечу, когда позовут, а твоё личное там не узнают.") {
                    Button("Добавить в группу") { if let b = model.state?.bot, !b.isEmpty { NSWorkspace.shared.open(URL(string: "https://t.me/\(b)?startgroup=true")!) } else { model.openChat() } }.buttonStyle(.glassProminent)
                }
            } else {
                HStack(spacing: 0) {
                    Shelf(width: 232) {
                        VStack(spacing: 2) { ForEach(model.groups.groups) { g in Pick(title: g.name, about: about(g), on: g.chat == pick, warn: g.asks) { pick = g.chat } } }
                    }
                    .steps(model.groups.groups.map(\.chat), $pick)
                    Split()
                    Group {
                        if let g = model.groups.groups.first(where: { $0.chat == pick }) { GroupCard(place: g).id(g.chat) } else { ContentUnavailableView("Выбери группу", systemImage: "person.2") }
                    }.frame(minWidth: 0, maxWidth: .infinity, maxHeight: .infinity)
                }
            }
        }
        .navigationTitle("Группы")
        .onAppear { pick = pick ?? model.groups.groups.first?.chat }
        .onChange(of: model.groups) { if !model.groups.groups.contains(where: { $0.chat == pick }) { pick = model.groups.groups.first?.chat } }
    }

    private func about(_ g: Place) -> String {
        if g.asks { return "Ждёт твоего решения" }
        if g.pause > 0 { return "Молчу" }
        return g.last.map { model.she("Ответила", "Ответил") + " \(Calendar.current.isDateInToday(Date(timeIntervalSince1970: $0)) ? "в " + When.time($0) : When.date($0))" } ?? "Пока не звали"
    }
}

struct GroupCard: View {
    let place: Place
    @Environment(Model.self) private var model
    @State private var edit: Edit?
    @State private var folder = false

    struct Edit: Identifiable { let key: String, title: String, hint: String, note: String; var text: String; var id: String { key } }

    var body: some View {
        Page(lead: 20) {
            if place.asks {
                Box { Line("Меня добавил кто-то другой", "Пока молчу. Разрешить или уйти можно кнопкой в нашем чате", icon: "questionmark.bubble", warn: true) { Button("Открыть чат") { model.openChat() } } }
            }
            Box("Что здесь знаю") {
                Line("Справка", place.about.isEmpty ? "Цены, сроки, правила: по ней отвечаю людям" : place.about, icon: "doc.text") {
                    Button(place.about.isEmpty ? "Добавить" : "Изменить") {
                        edit = Edit(key: "about", title: "Справка для «\(place.name)»", hint: "Цены, сроки, правила работы", note: "По ней отвечаю в этой группе. Её может увидеть любой участник.", text: place.about) }
                }
                Line(place.project.isEmpty ? "Папка проекта" : "Папка «\((place.project as NSString).lastPathComponent)»", place.project.isEmpty ? "Поищу ответ там, когда не хватит справки" : "Только чтение. Ключи и настройки закрыты", icon: "folder") {
                    if place.project.isEmpty { Button("Выбрать") { folder = true } } else { Button("Убрать доступ") { save(["project": ""]) } }
                }
            }
            Box("Память группы", note: "Хранится 90 дней. Твоего личного я здесь не знаю: память, почта и дела сюда не попадают.") {
                if place.facts.isEmpty { Text(model.she("Пока ничего не запомнила", "Пока ничего не запомнил")).foregroundStyle(Color.soft) }
                ForEach(place.facts) { f in
                    Line(f.text, "\(f.who.isEmpty ? "" : f.who + ", ")\(When.date(f.at))") {
                        Bin(what: "Забыть «\(f.text.prefix(60))»?") { model.act("forget_fact", ["id": f.id]) }
                    }
                }
            }
            if !place.asks { Box("Как себя веду") {
                Switch("Отвечаю в этой группе", place.pause > 0 ? (place.pause - Date.now.timeIntervalSince1970 > 30 * 86400 ? "Молчу, пока не включишь" : "Молчу до \(When.full(place.pause))") : "Когда зовут или пишут в ответ", icon: "bubble.left.and.bubble.right",
                       on: .init(get: { place.pause == 0 }, set: { save(["pause": $0 ? 0 : Date.now.timeIntervalSince1970 + 3650 * 86400]) }))
                Line("Манера", place.manner.isEmpty ? "Как обычно" : place.manner, icon: "theatermasks") {
                    Button("Изменить") { edit = Edit(key: "manner", title: "Как вести себя в «\(place.name)»", hint: "На «вы», коротко, без шуток", note: "Пиши обычными словами.", text: place.manner) }
                }
                Line("Итоги дня", model.groups.digests ? (place.digest == nil ? "Что обсуждали и что решили" : place.digest?.to == "group" ? "Пришлю в саму группу" : "Пришлю тебе") : "Нужен личный Telegram: сама вижу только обращения ко мне", icon: "text.badge.checkmark") {
                    if model.groups.digests {
                        Choice(title: "Итоги", value: .init(get: { place.digest?.hour ?? -1 }, set: { save(["digest": $0 < 0 ? "" : ["to": place.digest?.to ?? "me", "hour": $0] as [String: Any]]) }),
                               all: [(-1, "Не присылать")] + (0..<24).map { ($0, "В \($0):00") })
                    } else { Button("Подключить") { model.section = .connections } }
                }
            } }
        }
        .toolbar { ToolbarItem { Button("Помолчать час", systemImage: "moon.zzz") { save(["pause": Date.now.timeIntervalSince1970 + 3600]) }.labelStyle(.titleAndIcon).help("Помолчать час").disabled(place.pause > 0) } }
        .sheet(item: $edit) { e in EditSheet(edit: e) { save([e.key: $0]) } }
        .fileImporter(isPresented: $folder, allowedContentTypes: [.folder]) { if case .success(let url) = $0 { save(["project": url.path]) } }
    }
    private func save(_ what: [String: Any]) { model.act("save_group", what.merging(["chat": place.chat]) { a, _ in a }) }
}

struct EditSheet: View {
    let edit: GroupCard.Edit
    let done: (String) -> Void
    @Environment(\.dismiss) private var close
    @State private var text = ""
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(ru(edit.title)).font(.headline).lineLimit(2)
            Paper(hint: edit.hint, text: $text).frame(height: 240)
            HStack {
                Text(ru(edit.note)).font(.sub).foregroundStyle(Color.soft); Spacer()
                Button("Отмена") { close() }.keyboardShortcut(.cancelAction)
                Button("Сохранить") { done(text); close() }.keyboardShortcut("s").buttonStyle(.glassProminent).disabled(text == edit.text)
            }
        }.padding(20).frame(width: 520).onAppear { text = edit.text }
    }
}
