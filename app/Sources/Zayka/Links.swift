import SwiftUI

/// Чем подключены Claude Code и Codex: подпиской, ключом или через другой сервис.
enum Links {
    static let names = ["claude": "Claude Code", "codex": "Codex"]
    static func plan(_ brain: String) -> String { brain == "claude" ? "Подписка Claude" : "Подписка ChatGPT" }
    static func about(_ brain: String, _ kind: String?) -> String { kind == "gateway" ? "Через другой сервис" : kind == "api_key" ? "По ключу Anthropic" : plan(brain) }
    static func router(_ brain: String) -> String { brain == "claude" ? "https://openrouter.ai/api" : "https://openrouter.ai/api/v1" }
}

/// Строка «Модель»: короткий список сразу в меню, каталог чужого сервиса отдельным окном с поиском.
struct ModelLine: View {
    let brain: String, now: String, own: Bool       // own: чужой сервис, модель там выбирают сами
    @Environment(Model.self) private var model
    @State private var open = false
    @State private var busy = false

    private var catalog: Catalog? { model.catalogs[brain] }
    private var title: String {
        if let m = catalog?.models.first(where: { $0.id == now }) { return m.shown }
        if !now.isEmpty { return now }
        let real = catalog?.now ?? ""
        return real.isEmpty ? "Обычная" : "Обычная, \(Catalog.nice(real))"
    }

    var body: some View {
        Line("Модель", "Для разговора и дел. Мелкие проверки делаю на той, что быстрее") {
            if busy { HStack(spacing: 6) { ProgressView().controlSize(.small); Text("Пробую модель").font(.sub).foregroundStyle(Color.soft) } }
            else if let c = catalog, !own, c.models.count <= 20 {
                Choice(title: "Модель", value: .init(get: { now }, set: pick), all: [("", c.now.isEmpty ? "Обычная" : "Обычная, \(Catalog.nice(c.now))")] + c.models.map { ($0.id, $0.shown) } + (now.isEmpty || c.models.contains { $0.id == now } ? [] : [(now, now)]))
            } else { Button(title) { open = true }.disabled(catalog == nil) }
        }
        .task(id: "\(brain)\(own)") { await model.catalog(brain) }
        .sheet(isPresented: $open) { ModelSheet(models: catalog?.models ?? [], now: now, usual: brain == "claude", pick: pick) }
    }

    private func pick(_ id: String) {
        guard id != now else { return }
        busy = own
        Task {
            do { try await Core.shared.raw("think_with", ["model": id, "of": brain]) } catch { model.alarm = error.localizedDescription }
            busy = false; model.reload()
        }
    }
}

struct ModelSheet: View {
    let models: [Brainy], now: String, usual: Bool
    let pick: (String) -> Void
    @State private var text = ""
    @Environment(\.dismiss) private var close
    private var found: [Brainy] { text.isEmpty ? models : models.filter { $0.id.localizedCaseInsensitiveContains(text) || $0.title.localizedCaseInsensitiveContains(text) } }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Модель").font(.headline)
            TextField("Название", text: $text, prompt: Text("Найти или вписать название")).textFieldStyle(.roundedBorder).labelsHidden()
            List {
                if usual, text.isEmpty { row("", "Обычная для Claude Code", "") }
                ForEach(found) { m in row(m.id, m.shown, m.id) }
                if !text.isEmpty, !models.contains(where: { $0.id == text }) { row(text, "Взять «\(text)»", "Попробую именно такое название") }
            }.listStyle(.inset).clipShape(.rect(cornerRadius: 10, style: .continuous)).frame(height: 300)
            HStack { Spacer(); Button("Отмена") { close() }.keyboardShortcut(.cancelAction) }
        }.padding(20).frame(width: 460)
    }

    private func row(_ id: String, _ title: String, _ about: String) -> some View {
        Button { close(); pick(id) } label: {
            HStack {
                VStack(alignment: .leading, spacing: 1) { Text(title); if !about.isEmpty, about != title { Text(about).font(.sub).foregroundStyle(Color.soft) } }
                Spacer()
                if id == now { Image(systemName: "checkmark").foregroundStyle(Color.brand).accessibilityLabel("Выбрана") }
            }.contentShape(.rect)
        }.buttonStyle(.plain)
    }
}

/// Как подключён один из двух: сначала проба, потом запись. Не вышло: работает прежнее.
struct LinkSheet: View {
    let brain: String
    @State var kind: String
    @Environment(\.dismiss) private var close
    @Environment(Model.self) private var model
    @State private var router = true
    @State private var url = ""
    @State private var key = ""
    @State private var name = ""
    @State private var busy = false
    @State private var wrong = ""
    @State private var found: [Brainy]?
    @State private var have = Bond()

    private var kinds: [(String, String)] { [("login", "Подписка")] + (brain == "claude" ? [("api_key", "Ключ Anthropic")] : []) + [("gateway", "Другой сервис")] }
    private var was: String { model.state?.links[brain] ?? "login" }
    private var address: String { router ? Links.router(brain) : url }
    /// Ключ уже есть и адрес прежний: вписывать заново не нужно.
    private var kept: Bool { kind == "api_key" ? have.api : have.key && address.trimmingCharacters(in: .whitespaces) == have.url }
    private var same: Bool { have.kind == kind && key.isEmpty && (kind == "api_key" || address == have.url && name == have.model) }
    private func hint(_ s: String) -> Text { Text(kept ? "Сохранён. Впиши новый, чтобы заменить" : s) }
    private var ready: Bool { kind == "login" || (key.count >= 8 || key.isEmpty && kept) && (kind == "api_key" || !address.isEmpty && (brain == "claude" || !name.isEmpty)) }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Подключение \(Links.names[brain]!)").font(.headline)
            Halves(title: "Способ", value: $kind, all: kinds)
            Group {
                switch kind {
                case "login": note(was == "login" ? "Сейчас так и работаю: \(Links.plan(brain))." : "Вернусь на твою подписку. Если нужен вход, он откроется в браузере.")
                case "api_key":
                    field("Ключ") { SecureField("Ключ", text: $key, prompt: hint("sk-ant-…")) }
                    note((same ? "Сейчас так и работаю. " : "") + "Хранится только на этом Mac. Платишь за расход, а не за подписку.")
                default:
                    field("Сервис") { Picker("Сервис", selection: $router) { Text("OpenRouter").tag(true); Text("Свой адрес").tag(false) }.pickerStyle(.menu).fixedSize() }
                    if !router { field("Адрес") { TextField("Адрес", text: $url, prompt: Text("https://…")) } }
                    field("Ключ") { SecureField("Ключ", text: $key, prompt: hint(router ? "sk-or-…" : "Ключ сервиса")) }
                    field("Модель") {
                        TextField("Модель", text: $name, prompt: Text(brain == "claude" ? "Обычная" : "Обязательно"))
                        if let found, !found.isEmpty { Menu("Выбрать") { ForEach(offered(found)) { m in Button(m.shown) { name = m.id } } }.fixedSize() }
                    }
                    if !router { note(brain == "claude" ? "Подойдёт сервис, который отвечает как Anthropic (Messages)." : "Подойдёт сервис, который отвечает как OpenAI Responses. Одного Chat Completions мало.") }
                    note((same ? "Сейчас так и работаю. " : "") + "Сервис увидит всё, что я читаю для тебя, включая письма. Платишь ему за расход.")
                }
            }.disabled(busy)
            if !wrong.isEmpty { Text(ru(wrong)).foregroundStyle(Color.warn).fixedSize(horizontal: false, vertical: true) }
            HStack(spacing: 8) {
                if busy { ProgressView().controlSize(.small); Text(kind == "login" ? "Жду вход" : "Пробую, это до минуты").font(.sub).foregroundStyle(Color.soft) }
                Spacer()
                Button("Отмена") { close() }.keyboardShortcut(.cancelAction).disabled(busy)
                if !(kind == "login" && was == "login") {
                    Button(kind == "login" ? "Вернуться к подписке" : same ? "Проверить снова" : "Проверить и подключить", action: connect).keyboardShortcut(.defaultAction).disabled(!ready || busy)
                }
            }
        }
        .padding(20).frame(width: 470).textFieldStyle(.roundedBorder).labelsHidden().interactiveDismissDisabled(busy)
        .onChange(of: kind) { wrong = "" }
        .task {
            guard let b: Bond = try? await Core.shared.get("link", ["brain": brain]) else { return }
            have = b
            if !b.url.isEmpty { router = b.url == Links.router(brain); if !router { url = b.url } }
            if b.kind == "gateway" { name = b.model }
        }
        .task(id: "\(kind)\(address)\(key)\(kept)") {      // список моделей, как только есть чем спросить
            found = nil
            guard kind == "gateway", key.count >= 8 || key.isEmpty && kept, address.hasPrefix("http") else { return }
            try? await Task.sleep(for: .seconds(0.7)); if Task.isCancelled { return }
            let got: [Brainy]? = try? await Core.shared.get("service_models", ["brain": brain, "url": address, "key": key])
            if !Task.isCancelled { found = got }
        }
    }

    /// Каталог бывает на сотни строк: в меню показываем подходящее к уже вписанному, а без него родное для этой программы.
    private func offered(_ all: [Brainy]) -> [Brainy] {
        let own = all.filter { $0.id.localizedCaseInsensitiveContains(brain == "claude" ? "claude" : "gpt") }
        let near = name.isEmpty ? [] : all.filter { $0.id.localizedCaseInsensitiveContains(name) && $0.id != name }
        return Array((near.isEmpty ? own.isEmpty ? all : own : near).prefix(40))
    }

    private func field<F: View>(_ title: String, @ViewBuilder _ f: () -> F) -> some View {
        HStack(spacing: 8) { Text(title).frame(width: 62, alignment: .leading); f() }.frame(maxWidth: .infinity, alignment: .leading)
    }
    private func note(_ s: String) -> some View { Text(ru(s)).font(.sub).foregroundStyle(Color.soft).fixedSize(horizontal: false, vertical: true) }

    private func connect() {
        busy = true; wrong = ""
        Task {
            do {
                if kind == "login" {
                    let got: Login = try await Core.shared.get("login", ["brain": brain])
                    guard got.state == "ok" else { throw CoreError(text: got.state == "login" ? "Вход не закончен. Пока работаю как раньше." : got.text) }
                } else { try await Core.shared.raw("connect", ["brain": brain, "kind": kind, "url": kind == "gateway" ? address : "", "key": key, "model": kind == "gateway" ? name.trimmingCharacters(in: .whitespaces) : ""]) }
                key = ""; model.catalogs[brain] = nil; model.reload(); model.slow(); await model.catalog(brain); close()
            } catch { wrong = error.localizedDescription }
            busy = false
        }
    }
}
