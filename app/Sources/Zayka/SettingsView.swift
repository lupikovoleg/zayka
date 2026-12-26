import ServiceManagement
import SwiftUI

struct SettingsView: View {
    @Environment(Model.self) private var model
    @State private var name = ""
    @AppStorage("settings.tab") private var tab = "main"
    @AppStorage("icon") private var icon = "bunny"
    @State private var start = SMAppService.mainApp.status == .enabled
    @State private var checks: [Check]?
    @State private var checking = false
    @AppStorage("check.last") private var checked = ""
    @State private var allow = SMAppService.mainApp.status == .requiresApproval
    @State private var busy = ""
    @AppStorage("widget.on") private var shown = true
    @State private var remove = false
    @AppStorage("voice.key") private var key = "option"

    var body: some View {
        TabView(selection: $tab) {
            Tab("Основные", systemImage: "gearshape", value: "main") { main }
            Tab("Голос", systemImage: "mic", value: "voice") { voice }
            Tab("Обновления", systemImage: "arrow.triangle.2.circlepath", value: "updates") { UpdatesView() }
        }
        .frame(width: 520, height: 620)
        .onDisappear { model.inSettings = false }
        .onAppear { model.inSettings = true; name = model.state?.name ?? "" }.onChange(of: model.state?.name) { name = model.state?.name ?? "" }
        .alert("Не получилось", isPresented: .init(get: { model.alarm != nil && model.inSettings }, set: { if !$0 { model.alarm = nil } })) { Button("Понятно") {} } message: { Text(ru(model.alarm ?? "")) }
        .sheet(isPresented: $remove) {
            Ask(title: "Удалить \(model.state?.name ?? "Зайку") с этого Mac?", text: "Остановлю службу и сотру ключи и входы, в том числе в почту и личный Telegram. Claude Code и Codex не трону.", button: "Удалить",
                note: "Память и дела останутся в папке ~/.config/zayka: вернёшься, и всё будет на месте. Само приложение потом перетащи в Корзину.", danger: true) { try? SMAppService.mainApp.unregister(); model.act("remove") }
        }
    }
    private var main: some View {
        Form {
            Section(model.state?.name ?? "Зайка") {
                HStack {
                    TextField("Имя", text: $name).onSubmit(rename)
                    if name != model.state?.name { Button("Сохранить", action: rename) }
                }
                Picker("Говорит о себе", selection: .init(get: { model.state?.gender ?? "f" }, set: { model.act("rename", ["gender": $0]) })) { Text("Я сделала").tag("f"); Text("Я сделал").tag("m") }
            }
            Section("Иконка") {
                HStack(spacing: 24) {
                    Spacer()
                    ForEach([("bunny", "Зайчик", Mark.own), ("girl", "Девушка", Mark.girl)], id: \.0) { id, title, image in
                        Button { icon = id; Mark.wear() } label: {
                            VStack(spacing: 4) {
                                Image(nsImage: image).resizable().interpolation(.high).frame(width: 72, height: 72)
                                Text(title).fontWeight(icon == id ? .semibold : .regular)
                            }.padding(.horizontal, 14).padding(.vertical, 8)
                                .background(icon == id ? Color.pick : .clear, in: .rect(cornerRadius: 12, style: .continuous)).contentShape(.rect)
                        }.buttonStyle(.plain).accessibilityAddTraits(icon == id ? .isSelected : [])
                    }
                    Spacer()
                }
                if icon == "girl" { Text(ru("Видна, пока приложение открыто. В папке программ и после выхода остаётся зайчик.")).font(.sub).foregroundStyle(Color.soft) }
            }
            Section("Работа на этом Mac") {
                Line("Работа в фоне", busy.isEmpty ? model.state?.running == true ? "Включаюсь вместе с Mac сама и отвечаю в Telegram, даже когда окно закрыто" : "Сейчас не работаю" : busy) {
                    if !busy.isEmpty { ProgressView().controlSize(.small) }
                    else if model.state?.running == true { Button("Перезапустить") { serve("restart", "Перезапускаюсь, это до минуты") }; Button("Остановить") { serve("stop", "Останавливаюсь") } }
                    else { Button("Запустить") { serve("start", "Запускаюсь") } }
                }
                Switch("Показывать приложение при входе в Mac", "Окно, значок в строке меню и голос по клавише. В Telegram отвечаю и без этого", on: $start).onChange(of: start) {
                    do { if start { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() } } catch { start = SMAppService.mainApp.status == .enabled }
                    allow = SMAppService.mainApp.status == .requiresApproval
                }
                if allow { Line("Нужно разрешение Mac", "Основные, раздел «Объекты входа»", warn: true) { Button("Открыть настройки") { SMAppService.openSystemSettingsLoginItems() } } }
            }
            Section("Проверка") {
                Line("Всё ли в порядке", checking ? "Проверяю, это до минуты" : checked.isEmpty ? "Связь, вход, память и голосовые" : checked) {
                    if !checking, let c = checks { let ok = !c.contains { $0.state == "bad" }; Image(systemName: ok ? "checkmark.circle.fill" : "exclamationmark.triangle.fill").foregroundStyle(ok ? .green : .orange).accessibilityHidden(true) }
                    if checking { ProgressView().controlSize(.small) } else { Button(checks == nil ? "Проверить" : "Проверить снова") {
                        checking = true
                        Task { do {
                                let got: [Check] = try await Core.shared.get("check"), bad = got.filter { $0.state == "bad" }.count
                                checks = got; checked = (bad == 0 ? "Всё в порядке" : "Нужно поправить: \(bad)") + ", проверено \(Date.now.formatted(.dateTime.day().month(.wide).hour().minute().locale(Locale(identifier: "ru_RU"))))"
                            } catch { checks = nil; checked = "Не получилось проверить: \(error.localizedDescription)" }
                            checking = false }
                    } }
                }
                ForEach(Array((checks ?? []).filter { $0.state != "ok" }.enumerated()), id: \.offset) { _, c in
                    Label { Text(ru(c.text)).textSelection(.enabled) } icon: { Image(systemName: c.state == "bad" ? "xmark.circle.fill" : "info.circle.fill").foregroundStyle(c.state == "bad" ? .red : .secondary) }
                }
            }
            Section { Line("Удалить с этого Mac", "Память и дела останутся в папке настроек") { Button("Удалить…", role: .destructive) { remove = true } } }
        }
        .formStyle(.grouped)
    }

    private var voice: some View {
        Form {
            Section("Голос") {
                Picker("Позвать поверх экрана", selection: $key) { ForEach(Voice.keys, id: \.id) { Text($0.title).tag($0.id) } }.onChange(of: key) { Voice.shared.listenKey() }
                Text(ru(Voice.shared.keyTaken ? "Это сочетание занято другой программой. Выбери второе." : "Держи и говори, отпусти, и я начну. Или нажми коротко: пойму сама, когда ты закончишь. Речь распознаётся на этом Mac.")).font(.sub).foregroundStyle(Voice.shared.keyTaken ? AnyShapeStyle(Color.warn) : AnyShapeStyle(Color.soft))
            }
            Section { SpeechLine() }
            Section("Виджет") {
                Switch("Показывать поверх всех окон", "Кружок у края экрана: сказать, написать, бросить ссылку. Слушаю, только когда нажмёшь", on: .init(get: { Voice.shared.widget && shown }, set: { shown = $0; Voice.shared.setWidget($0) }))
            }
        }
        .formStyle(.grouped)
    }

    private func serve(_ act: String, _ word: String) {
        busy = word
        Task { do { try await Core.shared.raw("serve", ["act": act]) } catch { model.alarm = error.localizedDescription }; model.reload(); busy = "" }
    }
    private func rename() { model.act("rename", ["name": name]) }
}
