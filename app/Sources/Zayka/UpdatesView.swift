import SwiftUI

/// Приложение обновляется следом за ядром: скачивает его служба, а заменяет себя оно само, когда им не пользуются.
struct UpdatesView: View {
    @Environment(Model.self) private var model
    @State private var now = Versions()
    @State private var looking = false
    @State private var going = ""
    @State private var wrong = ""
    private var own: String { Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "" }

    var body: some View {
        Form {
            Section {
                Line("Зайка", "Ядро: отвечает в Telegram, помнит и делает дела") { Text(now.core.isEmpty ? "Не установлено" : now.core.prefix { $0 != "-" }).foregroundStyle(Color.soft) }
                if !now.new.isEmpty {
                    Line("Вышла версия \(now.new)", going == now.new ? "Обновляюсь, это пара минут. Итог напишу в Telegram" : "Обновлюсь вместе с приложением за пару минут. Не получится, вернётся прежняя") {
                        if going == now.new { ProgressView().controlSize(.small) } else { Button("Обновить") { going = now.new; model.act("update", ["version": now.new]) } }
                    }
                    if !now.notes.isEmpty { what(now.notes) }
                }
                Switch("Обновлять самой", "Ночью в 4:30, только готовые выпуски. Новая версия работает с твоими правами на этом Mac", on: .init(get: { now.auto }, set: auto)).disabled(!now.own)
            }
            Section {
                Line("Приложение", "Окно, голос и значок в строке меню") { Text(own).foregroundStyle(Color.soft) }
                if let f = model.state?.fresh {
                    Line("Версия \(f.version) готова", "Поставлю сама, когда приложением не пользуются, или прямо сейчас") { Button("Перезапустить") { Swap.shared.go(f, by: .hand) } }
                } else if now.app.how == "soon", let v = now.app.version {
                    Line("Вышла версия \(v)", "Скачиваю") { ProgressView().controlSize(.small) }
                } else if now.app.how == "after", let v = now.app.version {
                    Line("Вышла версия \(v)", "Придёт сразу за обновлением Зайки")
                } else if let v = now.app.version, let url = now.app.url.flatMap(URL.init(string:)) {
                    Line("Вышла версия \(v)", "Скачай и перетащи в «Программы» вместо прежней. Память и дела останутся") { Button("Скачать") { NSWorkspace.shared.open(url) } }
                    if let n = now.app.notes, !n.isEmpty { what(n) }
                }
            }
            Section {
                Line("Проверить обновления", looking ? "Смотрю на GitHub" : now.looked == 0 ? "Сама смотрю раз в сутки" : (now.new.isEmpty && now.app.version == nil ? "Новых версий нет, " : "") + "проверено \(When.full(now.looked))") {
                    if looking { ProgressView().controlSize(.small) } else { Button("Проверить") { Task { await ask(true) } } }
                }
                if !wrong.isEmpty { Text(ru(wrong)).foregroundStyle(Color.warn) }
            }
        }
        .formStyle(.grouped)
        .task { await ask(false) }
        .onChange(of: model.state?.version) { going = ""; Task { await ask(false) } }
    }

    private func what(_ s: String) -> some View { Text(ru(s)).font(.sub).foregroundStyle(Color.soft).textSelection(.enabled) }
    private func ask(_ look: Bool) async {
        looking = look; wrong = ""
        do { now = try await Core.shared.get("versions", ["app": own, "look": look]) } catch { wrong = error.localizedDescription }
        looking = false
    }
    private func auto(_ on: Bool) {
        Task { do { try await Core.shared.raw("auto_update", ["on": on]) } catch { wrong = error.localizedDescription }; if wrong.isEmpty { await ask(false) } }
    }
}
