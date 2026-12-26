import SwiftUI

/// То, где нужен вход с вопросами, пока спрашивает Терминал: открываем его сразу с нужной командой.
@MainActor
enum Terminal {
    static func setup(_ step: String) {
        let file = FileManager.default.temporaryDirectory.appending(path: "Зайка, настройка.command")
        let prefix = ProcessInfo.processInfo.environment["ZAYKA_PREFIX"] ?? NSHomeDirectory() + "/.local/share/zayka"
        let quoted = "'" + (prefix + "/bin/zayka").replacingOccurrences(of: "'", with: "'\\''") + "'"
        do {
            try "#!/bin/bash\nclear\n\(quoted) setup \(step)\n".write(to: file, atomically: true, encoding: .utf8)
            try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: file.path)
            NSWorkspace.shared.open(file)
        } catch { Model.shared.alarm = "Не получилось открыть Терминал." }
    }
}

struct ConnectionsView: View {
    @Environment(Model.self) private var model
    @State private var link: Linked?
    @State private var wait: Skill?
    @State private var inbox = false

    static let looks: [String: (icon: String, hue: Hue, about: String)] = [
        "inbox": ("envelope.fill", .blue, "Нахожу важное и готовлю ответы"), "calendar": ("calendar", .red, "Ставлю встречи и предупреждаю о них"),
        "plaud": ("mic.fill", .black, "Выполняю просьбы из записей"), "desktop": ("@claude", .black, "Читаю другие сессии и пишу в них")]

    var body: some View {
        Page {
            Box("ИИ") {
                if let s = model.state {
                    Line("Чем думаю", "Память и диалоги читаю и там, и там") {
                        Halves(title: "Чем думаю", value: .init(get: { s.brain }, set: { model.act("think_with", ["brain": $0]) }), all: [("claude", "Claude"), ("codex", "Codex")])
                    }
                    ModelLine(brain: s.brain, now: s.models[s.brain] ?? "", own: s.links[s.brain] == "gateway").id(s.brain)
                }
                brain("claude", "Claude Code", "@claude-code")
                brain("codex", "Codex", "@codex")
            }
            Box("Сервисы", note: model.skills.later ? "Изменения подействуют, как только закончу текущие дела." : "") {
                ForEach(model.skills.skills.filter { Self.looks[$0.name] != nil }) { s in
                    let look = Self.looks[s.name]!
                    Line(s.name == "inbox" ? "Почта и личный Telegram" : s.title, look.about, icon: look.icon, hue: look.hue) {
                        if s.name == "inbox" { Button(s.on || s.can ? "Настроить" : "Подключить") { inbox = true } }
                        if s.on || s.can { Toggle(s.title, isOn: .init(get: { s.on }, set: { model.act("skill", ["name": s.name, "on": $0]) })).toggleStyle(.switch).controlSize(.small).labelsHidden() }
                        else if s.name == "calendar" { Wait("Подключить", "Жду доступ") { try await Core.shared.raw("put_calendar") } }
                        else if s.name != "inbox" { Button("Подключить") { wait = s } }
                    }
                }
            }
            Box("Как со мной говорить") {
                Line(model.state.map { $0.bot.isEmpty ? "Бот в Telegram" : "@" + $0.bot } ?? "Бот в Telegram", model.state?.running == true ? "Работает" : "Сейчас не отвечает", icon: "paperplane.fill", hue: .sky) {
                    Button("Открыть чат") { model.openChat() }
                }
            }
        }
        .navigationTitle("Подключения").onAppear {
            model.slow()
            #if DEBUG
            let env = ProcessInfo.processInfo.environment
            if env["ZAYKA_LINK"] == "inbox" { DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { inbox = true } }
            else if let id = env["ZAYKA_LINK"] { DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { link = Linked(id: id, kind: env["ZAYKA_KIND"] ?? "") } }
            #endif
        }
        .sheet(item: $link) { LinkSheet(brain: $0.id, kind: $0.kind.isEmpty ? model.state?.links[$0.id] ?? "login" : $0.kind) }
        .sheet(isPresented: $inbox) {
            #if DEBUG
            let kind = ProcessInfo.processInfo.environment["ZAYKA_KIND"]
            InboxSheet(step: kind == "mail" ? .mail("") : kind == "telegram" ? .telegram : .list)
            #else
            InboxSheet()
            #endif
        }
        .sheet(item: $wait) { s in
            Ask(title: "Подключить: \(s.title)", text: s.about, button: "Открыть Терминал", note: "Вход спросит Терминал: ответь на его вопросы, пароли на экране не видны.") { Terminal.setup("modules") }
        }
    }

    private func brain(_ id: String, _ title: String, _ icon: String) -> some View {
        let l = model.logins[id]
        return Line(title, l.map { $0.state == "ok" ? Links.about(id, model.state?.links[id]) : $0.state == "login" ? "Нужен вход" : "Не установлен на этом Mac" } ?? "Проверяю", icon: icon, warn: l?.state == "login" && model.state?.brain == id) {
            if let l {
                if l.state != "none" { HStack(spacing: 8) {
                    if l.state == "ok" { Image(systemName: "checkmark.circle.fill").foregroundStyle(.green).accessibilityLabel("Подключён") }
                    if l.state == "login" { LoginButton(brain: id) }
                    Button("Изменить") { link = Linked(id: id) }.help("Подписка, ключ или другой сервис")
                } }
                else { PutButton(brain: id) }
            } else { ProgressView().controlSize(.small) }
        }
    }
}

/// Кнопка с долгим делом: пока идёт, вместо неё видно, чего ждём.
struct Wait: View {
    let title: String, word: String, work: () async throws -> Void
    @Environment(Model.self) private var model
    @State private var busy = false
    init(_ title: String, _ word: String, work: @escaping () async throws -> Void) { self.title = title; self.word = word; self.work = work }
    var body: some View {
        if busy { HStack(spacing: 6) { ProgressView().controlSize(.small); Text(word).font(.sub).foregroundStyle(Color.soft) } } else {
            Button(title) {
                busy = true
                Task { do { try await work() } catch { model.alarm = error.localizedDescription }; busy = false; model.reload() }
            }
        }
    }
}

/// Поставить Claude Code или Codex их же установщиком, без Терминала.
struct PutButton: View {
    let brain: String
    @Environment(Model.self) private var model
    var body: some View { Wait("Установить", "Ставлю, это пара минут") { model.logins[brain] = try await Core.shared.get("put_brain", ["brain": brain]) } }
}

/// Голосовые в Telegram: распознавание скачивается один раз.
struct SpeechLine: View {
    var icon: String?
    @Environment(Model.self) private var model
    var body: some View {
        let s = model.speech
        Line("Голосовые в Telegram", s?.on == true ? "Понимаю. Звук остаётся на этом Mac" : "Чтобы понимать их, скачаю распознавание речи\(s.map { $0.size > 0 ? ", \($0.size) МБ" : "" } ?? ""). Звук останется на этом Mac", icon: icon) {
            if s?.on == true { Image(systemName: "checkmark.circle.fill").foregroundStyle(.green).accessibilityLabel("Готово") }
            else if let n = model.loaded { HStack(spacing: 6) { ProgressView(value: Double(n), total: 100).frame(width: 70); Text("\(n)%").font(.sub).monospacedDigit().foregroundStyle(Color.soft) } }
            else if s != nil {
                Button("Скачать") {
                    model.loaded = 0
                    Task { do { try await Core.shared.raw("put_speech") } catch { model.alarm = error.localizedDescription }; model.loaded = nil; model.hear() }
                }
            }
        }
    }
}

/// Обычный вход самого Claude или Codex: он откроется в браузере.
struct LoginButton: View {
    let brain: String
    @Environment(Model.self) private var model
    @State private var busy = false
    var body: some View {
        if busy { HStack(spacing: 6) { ProgressView().controlSize(.small); Text("Жду вход в браузере").font(.sub).foregroundStyle(Color.soft) } } else {
            Button("Войти") {
                busy = true
                Task {
                    do { model.logins[brain] = try await Core.shared.get("login", ["brain": brain]) } catch { model.alarm = error.localizedDescription }
                    busy = false; model.reload()
                }
            }
        }
    }
}

struct Linked: Identifiable { let id: String; var kind = "" }

struct Ask: View {
    let title: String, text: String, button: String
    var note = "", danger = false
    let act: () -> Void
    @Environment(\.dismiss) private var close
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(ru(title)).font(.headline)
            Text(ru(text)).fixedSize(horizontal: false, vertical: true).lineSpacing(2)
            if !note.isEmpty { Text(ru(note)).font(.sub).foregroundStyle(Color.soft).fixedSize(horizontal: false, vertical: true) }
            HStack { Spacer(); Button("Отмена") { close() }.keyboardShortcut(.cancelAction)
                Button(button, role: danger ? .destructive : nil) { act(); close() }.keyboardShortcut(danger ? nil : .defaultAction) }
        }.padding(20).frame(width: 440)
    }
}
