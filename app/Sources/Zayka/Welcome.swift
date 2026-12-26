import SwiftUI

/// Знакомство: пять шагов вместо обычного окна, пока нет бота и владельца. Можно закрыть и вернуться.
struct Welcome: View {
    @Environment(Model.self) private var model
    @AppStorage("welcome.step") private var step = 0
    @AppStorage("welcome.bot") private var tail = ""
    @State private var token = ""
    @State private var busy = false
    @State private var turn = 0         // «Назад» бросает начатое ожидание
    @State private var wrong = ""
    @State private var key = false
    let finish: () -> Void

    var body: some View {
        Group { if step == 0 { hello } else { steps } }
            .onAppear {
                if tail.isEmpty { tail = String((0..<4).map { _ in "abcdefghjkmnpqrstuvwxyz23456789".randomElement()! }) }
                if model.state?.ready == true { step = 5 } else if step > 3 { step = 3 }
                model.slow()
            }
            .sheet(isPresented: $key) { LinkSheet(brain: "claude", kind: "api_key") }
    }

    private var hello: some View {
        ZStack(alignment: .bottomTrailing) {
            Color.clear
            Portrait(pose: .base, alive: false).frame(width: 640, height: 640).shadow(color: Color.night.opacity(0.35), radius: 26, x: -8, y: 8).offset(x: 40, y: 44)
            VStack(alignment: .leading, spacing: 14) {
                (Text("Привет,\n") + Text("я Зайка").font(.custom("Lora-Italic", size: 52)).foregroundStyle(Color.cream)).font(.system(size: 52, weight: .bold)).lineSpacing(-4).fixedSize()
                Text(ru("Буду жить на твоём Mac, помнить важное и помогать в Telegram.")).font(.title2).lineSpacing(3).frame(width: 300, alignment: .leading)
                Button("Начать") { step = 1 }.buttonStyle(CreamButton()).keyboardShortcut(.defaultAction).padding(.vertical, 6)
                Text(ru("Понадобится Telegram и подписка Claude или ChatGPT. Ключ API тоже подойдёт.")).font(.sub).lineSpacing(2).frame(width: 260, alignment: .leading)
            }.foregroundStyle(.white).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading).padding(.leading, 56)
        }.background { Rectangle().fill(.hero).ignoresSafeArea() }.clipShape(.rect.offset(y: -60).size(width: 9000, height: 9000))
    }

    private var look: (pose: Pose, title: String, sub: String) {
        switch step {
        case 1: (.side, "Чем мне думать?", "Можно подключить оба. Думать буду одним, а память и диалоги прочитаю и там, и там.")
        case 2: (.side, "Создай мне бота", "Через него мы будем переписываться. Слова для BotFather уже готовы.")
        case 3: (.down, "Вставь ключ бота", "Он в последнем сообщении BotFather. Скопируй ответ целиком, ключ достану сама.")
        case 4: (.listen, "Это ты?", "Открой наш чат и нажми «Старт». Слушаться я буду только тебя.")
        default: (.happy, "Готово, я на связи", "Попроси о чём-нибудь прямо в Telegram.")
        }
    }

    private var steps: some View {
        HStack(spacing: 0) {
            ZStack(alignment: .bottom) {
                LinearGradient(colors: [Color(0x6476B2), Color(0x7587C4), Color(0x7D8EC9)], startPoint: .top, endPoint: .bottom)
                Portrait(pose: look.pose).frame(width: 400, height: 400).offset(x: -6, y: 36)
            }.frame(width: 264).clipped().ignoresSafeArea()
            VStack(alignment: .leading, spacing: 8) {
                Spacer(minLength: 0)
                Text(look.title).font(.system(size: 26, weight: .bold))
                Text(ru(look.sub)).font(.title3).foregroundStyle(Color.soft).lineSpacing(2).fixedSize(horizontal: false, vertical: true)
                VStack(alignment: .leading, spacing: 0) { inside }.padding(.horizontal, 14).padding(.vertical, 6).frame(maxWidth: .infinity, alignment: .leading).buttonStyle(Soft()).background(Color.card, in: .rect(cornerRadius: 14, style: .continuous)).padding(.top, 12)
                if !wrong.isEmpty { Label(ru(wrong), systemImage: "exclamationmark.triangle.fill").foregroundStyle(Color.warn).font(.sub).padding(.top, 6).fixedSize(horizontal: false, vertical: true) }
                Spacer(minLength: 12)
                HStack(spacing: 8) {
                    HStack(spacing: 6) { ForEach(1..<6) { Circle().fill($0 == step ? Color.deep : .secondary.opacity(0.3)).frame(width: 7, height: 7) } }.accessibilityElement().accessibilityLabel("Шаг \(step) из 5")
                    Spacer()
                    if step < 5 { Button("Назад") { back() } }
                    next
                }.buttonStyle(Soft()).controlSize(.large)
            }.padding(EdgeInsets(top: 12, leading: 40, bottom: 24, trailing: 40)).frame(maxWidth: 760).frame(maxWidth: .infinity).background(Color.page.ignoresSafeArea())
        }
    }

    @ViewBuilder private var inside: some View {
        switch step {
        case 1:
            who("claude", "Claude Code", "@claude-code"); Divider()
            who("codex", "Codex", "@codex"); Divider()
            Line("Ключ или другой сервис", "Если подписки нет", icon: "key") { if (model.state?.links["claude"] ?? "login") != "login" { good } else { Button("Добавить") { key = true } } }.padding(.vertical, 6)
        case 2:
            let bot = "zayka_\(tail)_bot"
            Line("1. Отправь команду", "Она уже написана, останется нажать «Отправить»") { Button("Открыть Telegram") { open("https://t.me/BotFather?text=/newbot") } }.padding(.vertical, 6); Divider()
            Line("2. Когда спросит имя", model.state?.name ?? "Зайка") { Copy(text: model.state?.name ?? "Зайка") }.padding(.vertical, 6); Divider()
            Line("3. Когда спросит username", bot) { HStack { Button("Занят") { tail = String((0..<5).map { _ in "abcdefghjkmnpqrstuvwxyz23456789".randomElement()! }) }.buttonStyle(Link()); Copy(text: bot) } }.padding(.vertical, 6)
        case 3:
            HStack(spacing: 8) {
                SecureField("Ключ бота", text: $token, prompt: Text("Вставь ответ BotFather или только ключ")).textFieldStyle(.roundedBorder).onSubmit(connect)
                Button("Вставить") { token = NSPasteboard.general.string(forType: .string) ?? "" }
            }.padding(.vertical, 8)
            Text(ru("Ключ останется на этом Mac. В переписку с ИИ его не вставляй.")).font(.sub).foregroundStyle(Color.soft).padding(.bottom, 8)
        case 4:
            if let who = model.pair["who"] as? String {
                Line(who, "Пишет нам прямо сейчас", icon: "person.fill") {
                    HStack { Button("Нет, не я") { answer(false) }; Button("Да, это я") { answer(true) }.buttonStyle(.glassProminent).keyboardShortcut(.defaultAction) }
                }.padding(.vertical, 8)
            } else if let bot = model.pair["bot"] as? String, let code = model.pair["code"] as? String {
                Line("Нажми «Старт» в чате @\(bot)", "Или отправь туда код \(code)", icon: "paperplane.fill", hue: .sky) { Button("Открыть чат") { open("https://t.me/\(bot)?start=\(code)") } }.padding(.vertical, 8)
                Text(ru("Жду. Код действует 10 минут, никому его не показывай.")).font(.sub).foregroundStyle(Color.soft).padding(.bottom, 8)
            } else { HStack { ProgressView().controlSize(.small); Text("Проверяю ключ") }.padding(.vertical, 10) }
        default:
            ForEach(["Напомни завтра в десять позвонить маме", "Запомни, кофе я пью без сахара", "Каждое утро присылай сводку новостей"], id: \.self) { t in
                Line("«\(t)»") { Copy(text: t) }.padding(.vertical, 5); if t.first != "К" { Divider() }
            }
        }
    }

    private var good: some View { HStack(spacing: 5) { Image(systemName: "checkmark.circle.fill").foregroundStyle(.green); Text("Готово").foregroundStyle(Color.soft) } }

    private func who(_ id: String, _ title: String, _ icon: String) -> some View {
        let l = model.logins[id]
        return Line(title, l.map { $0.state == "ok" ? "Уже на этом Mac и готов к работе" : $0.state == "login" ? "Откроется обычный вход в браузере" : "Сначала установи его" } ?? "Проверяю", icon: icon) {
            if l?.state == "ok" { good } else if l?.state == "login" { LoginButton(brain: id) } else if l != nil {
                Button("Установить") { open(id == "claude" ? "https://claude.com/claude-code" : "https://openai.com/codex") }
            } else { ProgressView().controlSize(.small) }
        }.padding(.vertical, 6)
    }

    @ViewBuilder private var next: some View {
        switch step {
        case 1:
            let ok = model.logins.values.contains { $0.state == "ok" } || (model.state?.links["claude"] ?? "login") != "login"
            Button("Проверить снова") { model.slow() }
            Button("Продолжить") {
                if model.logins["claude"]?.state != "ok", (model.state?.links["claude"] ?? "login") == "login" { model.act("think_with", ["brain": "codex"]) }
                step = 2
            }.buttonStyle(.glassProminent).keyboardShortcut(.defaultAction).disabled(!ok)
        case 2: Button("Продолжить") { step = 3 }.buttonStyle(.glassProminent).keyboardShortcut(.defaultAction)
        case 3: Button("Подключить", action: connect).buttonStyle(.glassProminent).keyboardShortcut(.defaultAction).disabled(token.isEmpty || busy)
        case 4: if busy { ProgressView().controlSize(.small) }
        default:
            Button("Открыть окно") { step = 0; finish() }
            Button("Открыть чат") { model.openChat() }.buttonStyle(.glassProminent).keyboardShortcut(.defaultAction)
        }
    }

    private func back() {
        if step == 4 { model.act("pair_stop"); turn += 1; busy = false }
        wrong = ""; step -= 1
    }
    private func answer(_ yes: Bool) { model.pair["who"] = nil; model.act("pair_answer", ["yes": yes]) }
    private func open(_ s: String) { NSWorkspace.shared.open(URL(string: s)!) }

    private func connect() {
        let found = token.firstMatch(of: #/\d{5,}:[A-Za-z0-9_-]{30,}/#).map { String($0.output) }
        guard let found else { wrong = "Ключа здесь не видно. Скопируй сообщение BotFather целиком."; return }
        token = ""; wrong = ""; model.pair = [:]; busy = true; step = 4; turn += 1
        let mine = turn
        Task {
            do {
                try await Core.shared.raw("bot", ["token": found])
                guard mine == turn else { return }
                try await Core.shared.raw("settle")
                try await Core.shared.raw("serve", ["act": "start"])
                step = 5
            } catch { guard mine == turn else { return }; wrong = error.localizedDescription; step = 3 }
            busy = false; model.pair = [:]; model.reload()
        }
    }
}

struct Copy: View {
    let text: String
    @State private var done = false
    var body: some View {
        Button(done ? "Скопировано" : "Скопировать") {
            NSPasteboard.general.clearContents(); NSPasteboard.general.setString(text, forType: .string); done = true
            Task { try? await Task.sleep(for: .seconds(1.5)); done = false }
        }
    }
}
