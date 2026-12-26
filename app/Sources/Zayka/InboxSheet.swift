import SwiftUI

struct Mailbox: Decodable, Identifiable, Equatable { let email: String; let service: String; var id: String { email } }
struct MailService: Decodable, Identifiable, Equatable { let id: String; let title: String; let host: String; let domains: [String]; let help: String; let page: String }
struct Accounts: Decodable, Equatable { var mail: [Mailbox] = [], telegram = false, name = "", keys = false, services: [MailService] = [], debts: Bool? }
struct TelegramStep: Decodable, Equatable { let next: String; let wrong: String; let name: String }

/// Почтовые ящики и личный Telegram: добавить, сменить, отключить. Пароли уходят в ядро, назад не возвращаются.
struct InboxSheet: View {
    enum Step: Equatable { case list, mail(String), telegram }
    enum Drop: Equatable { case mail(String), telegram }
    @State var step = Step.list
    @Environment(\.dismiss) private var close
    @Environment(Model.self) private var model
    @State private var have: Accounts?
    @State private var drop: Drop?
    @State private var busy = false
    @State private var wrong = ""

    var body: some View {
        Group {
            switch step {
            case .list: list
            case .mail(let email): MailForm(services: have?.services ?? [], email: email, renew: !email.isEmpty, back: back)
            case .telegram: TelegramForm(keys: have?.keys ?? false, change: have?.telegram ?? false, back: back)
            }
        }
        .padding(20).frame(width: 480).task { await load() }
        .confirmationDialog(asked, isPresented: .init(get: { drop != nil }, set: { if !$0 { drop = nil } }), presenting: drop) { d in
            Button("Отключить", role: .destructive) { remove(d) }
            Button("Отмена", role: .cancel) {}
        } message: { d in Text(d == .telegram ? "Забуду вход, и он исчезнет из списка устройств в Telegram. Сами чаты останутся на месте." : "Забуду пароль и перестану читать этот ящик. Сами письма останутся на месте.") }
    }

    private var asked: String {
        switch drop { case .mail(let m): "Отключить \(m)?"; default: "Отключить личный Telegram?" }
    }

    private var list: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Почта и личный Telegram").font(.headline)
            if let have {
                Box("Почта") {
                    ForEach(have.mail) { m in
                        Line(m.email, m.service, icon: "envelope.fill", hue: .blue) {
                            more("Ящик \(m.email)") {
                                Button("Обновить пароль…") { step = .mail(m.email) }
                                Button("Отключить…", role: .destructive) { drop = .mail(m.email) }
                            }
                        }
                    }
                    Line(have.mail.isEmpty ? "Почта не подключена" : "Ещё один ящик", "Яндекс, Gmail, iCloud, Mail.ru или другой") { Button("Добавить") { step = .mail("") } }
                }
                Box("Личный Telegram", note: "Сообщение уйдёт, только если нажмёшь «Отправить» под готовым текстом.") {
                    if have.telegram {
                        Line(have.name.isEmpty ? "Подключён" : have.name, have.name.isEmpty ? "" : "Подключён", icon: "paperplane.fill", hue: .sky) {
                            more("Личный Telegram") {
                                Button("Сменить аккаунт…") { step = .telegram }
                                Button("Отключить…", role: .destructive) { drop = .telegram }
                            }
                        }
                    } else { Line("Не подключён", "Замечу важное в чатах и подготовлю ответ", icon: "paperplane.fill", hue: .sky) { Button("Подключить") { step = .telegram } } }
                    if have.telegram, let debts = have.debts {
                        Switch("Вести договорённости", "Раз в день ИИ читает новые личные сообщения и записывает в «Дела», кто кому что обещал", icon: "checklist",
                               on: .init(get: { debts }, set: { on in self.have?.debts = on; model.act("debts_set", ["on": on]) }))
                    }
                }
            } else { ProgressView().frame(maxWidth: .infinity, minHeight: 200) }
            if !wrong.isEmpty { Text(ru(wrong)).foregroundStyle(Color.warn).fixedSize(horizontal: false, vertical: true) }
            HStack { if busy { ProgressView().controlSize(.small); Text("Отключаю").font(.sub).foregroundStyle(Color.soft) }; Spacer(); Button("Готово") { close() }.keyboardShortcut(.defaultAction) }
        }.buttonStyle(Soft()).disabled(busy)
    }

    private func more<Items: View>(_ title: String, @ViewBuilder _ items: () -> Items) -> some View {
        Menu { items() } label: { Label("Изменить", systemImage: "chevron.down").labelStyle(.titleOnly) }
            .menuStyle(.button).buttonStyle(Soft()).menuIndicator(.hidden).fixedSize().accessibilityLabel("\(title): изменить")
    }

    private func back() { step = .list; Task { await load() }; model.reload() }
    private func load() async {
        do { have = try await Core.shared.get("accounts") } catch { wrong = error.localizedDescription }
    }
    private func remove(_ d: Drop) {
        busy = true; wrong = ""
        Task {
            do {
                switch d { case .mail(let m): try await Core.shared.raw("mail_drop", ["email": m]); case .telegram: try await Core.shared.raw("tg_drop") }
            } catch { wrong = error.localizedDescription }
            busy = false; back()
        }
    }
}

/// Общий вид шага: заголовок, поля, ошибка, кнопки.
private struct StepForm<Fields: View>: View {
    let title: String, wait: String, button: String
    let ready: Bool, busy: Bool, wrong: String
    let back: () -> Void, go: () -> Void
    @ViewBuilder var fields: Fields
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(title).font(.headline)
            Group { fields }.disabled(busy)
            if !wrong.isEmpty { Text(ru(wrong)).foregroundStyle(Color.warn).fixedSize(horizontal: false, vertical: true) }
            HStack(spacing: 8) {
                if busy { ProgressView().controlSize(.small); Text(wait).font(.sub).foregroundStyle(Color.soft) }
                Spacer()
                Button("Отмена", action: back).keyboardShortcut(.cancelAction)
                Button(button, action: go).keyboardShortcut(.defaultAction).disabled(!ready || busy)
            }
        }.textFieldStyle(.roundedBorder).labelsHidden().interactiveDismissDisabled()
    }
}

private struct InputLine<Inside: View>: View {
    let title: String
    @ViewBuilder var inside: Inside
    init(_ title: String, @ViewBuilder _ inside: () -> Inside) { self.title = title; self.inside = inside() }
    var body: some View { HStack(spacing: 8) { Text(title).frame(width: 74, alignment: .leading); inside }.frame(maxWidth: .infinity, alignment: .leading) }
}

private struct Hint: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View { Text(ru(text)).font(.sub).foregroundStyle(Color.soft).fixedSize(horizontal: false, vertical: true) }
}

private struct MailForm: View {
    let services: [MailService]
    @State var email: String
    let renew: Bool
    let back: () -> Void
    @State private var chosen: String?          // выбрал сам; пока нет, угадываем по адресу
    @State private var host = ""
    @State private var port = "993"
    @State private var password = ""
    @State private var busy = false
    @State private var wrong = ""

    private var mail: String { email.trimmingCharacters(in: .whitespaces) }
    private var service: String {
        if let chosen { return chosen }
        let domain = mail.split(separator: "@").last.map { $0.lowercased() } ?? ""
        return services.first { $0.domains.contains(domain) }?.id ?? (mail.contains("@") && domain.contains(".") ? "other" : "gmail")
    }
    private var about: MailService? { services.first { $0.id == service } }
    private var ready: Bool { mail.contains("@") && !password.isEmpty && (about != nil || !host.isEmpty) }

    var body: some View {
        StepForm(title: renew ? "Новый пароль" : "Добавить ящик", wait: "Пробую войти", button: "Проверить и подключить", ready: ready, busy: busy, wrong: wrong, back: back, go: go) {
            InputLine("Адрес") { TextField("Адрес", text: $email, prompt: Text("name@gmail.com")).disabled(renew) }
            InputLine("Сервис") {
                Picker("Сервис", selection: .init(get: { service }, set: { chosen = $0 })) {
                    ForEach(services) { Text($0.title).tag($0.id) }
                    Text("Другой, по IMAP").tag("other")
                }.pickerStyle(.menu).fixedSize()
            }
            if about == nil {
                InputLine("Сервер") { TextField("Сервер", text: $host, prompt: Text("imap.example.com")); TextField("Порт", text: $port).frame(width: 60) }
            }
            InputLine("Пароль") { SecureField("Пароль", text: $password, prompt: Text("Пароль приложения")) }
            if let about {
                Hint(about.help + " Обычный пароль от почты не подойдёт.")
                Button("Создать пароль приложения") { NSWorkspace.shared.open(URL(string: about.page)!) }
            } else { Hint("Outlook и Hotmail по паролю не пускают, их подключить пока нельзя.") }
        }
    }

    private func go() {
        busy = true; wrong = ""
        Task {
            do {
                try await Core.shared.raw("mail_add", ["email": mail, "password": password, "service": about?.id ?? "", "host": about == nil ? host : "", "port": about == nil ? port : "993"])
                password = ""; back()
            } catch { wrong = error.localizedDescription }
            busy = false
        }
    }
}

private struct TelegramForm: View {
    let keys: Bool, change: Bool
    let back: () -> Void
    @State private var ask = "phone"
    @State private var phone = ""
    @State private var id = ""
    @State private var hash = ""
    @State private var code = ""
    @State private var password = ""
    @State private var busy = false
    @State private var wrong = ""
    @State private var gone = false

    private var ready: Bool {
        switch ask { case "phone": phone.count > 7 && (keys || !id.isEmpty && !hash.isEmpty); case "code": code.count > 3; default: !password.isEmpty }
    }

    var body: some View {
        StepForm(title: change ? "Сменить аккаунт Telegram" : "Подключить личный Telegram", wait: ask == "phone" ? "Прошу Telegram прислать код" : "Проверяю", button: ask == "phone" ? "Получить код" : ask == "code" ? "Дальше" : "Войти",
             ready: ready, busy: busy, wrong: wrong, back: leave, go: go) {
            switch ask {
            case "phone":
                InputLine("Номер") { TextField("Номер", text: $phone, prompt: Text("+7 900 000-00-00")) }
                if !keys {
                    InputLine("api_id") { TextField("api_id", text: $id, prompt: Text("Только цифры")) }
                    InputLine("api_hash") { SecureField("api_hash", text: $hash, prompt: Text("32 знака")) }
                    Hint("Эти два значения Telegram выдаёт один раз: войди на my.telegram.org, открой API development tools и создай приложение с любым названием.")
                    Button("Открыть my.telegram.org") { NSWorkspace.shared.open(URL(string: "https://my.telegram.org")!) }
                }
                Hint(change ? "Нынешний аккаунт останется подключён, пока новый не войдёт." : "Telegram пришлёт код в приложение, а в списке устройств появится новый вход.")
            case "code":
                InputLine("Код") { TextField("Код", text: $code, prompt: Text("Из сообщения от Telegram")) }
                Hint("Код пришёл в Telegram на \(phone). Вписывай его только сюда, в чат не присылай.")
            default:
                InputLine("Пароль") { SecureField("Пароль", text: $password, prompt: Text("Облачный пароль Telegram")) }
                Hint("У аккаунта включена двухэтапная проверка. Пароль не сохраню.")
            }
        }.onDisappear { if !gone { stop() } }
    }

    private func stop() { gone = true; Task { try? await Core.shared.raw("tg_stop") } }
    private func leave() { stop(); back() }

    private func go() {
        busy = true; wrong = ""
        Task {
            do {
                let got: TelegramStep = switch ask {
                case "phone": try await Core.shared.get("tg_start", ["phone": phone, "api_id": id, "api_hash": hash])
                case "code": try await Core.shared.get("tg_answer", ["code": code])
                default: try await Core.shared.get("tg_answer", ["password": password])
                }
                if gone { return }
                wrong = got.wrong; password = ""; code = ""
                if got.next == "done" { gone = true; back() } else { ask = got.next }
            } catch { if gone { return }; wrong = error.localizedDescription; ask = "phone"; code = ""; password = "" }
            busy = false
        }
    }
}
