import LocalAuthentication
import SwiftUI

struct RightsView: View {
    @Environment(Model.self) private var model
    @State private var log = true

    private let levels = [("free", "Никогда", "Сразу удаляю, отправляю и плачу. Вернуть можно не всё"), ("trust", "Только об опасном", "В мелочах решаю сама"),
                          ("normal", "О важном", "Удалить, отправить, заплатить, установить"), ("ask", "Обо всём", "Кроме чтения, напоминаний и файлов в своей папке")]

    var body: some View {
        Page {
            Box("Спрашивать тебя") {
                ForEach(levels, id: \.0) { id, title, about in
                    Button { level(id) } label: {
                        HStack(spacing: 10) {
                            let on = model.rights.level == id
                            Circle().strokeBorder(on ? Color.deep : Color.pair(0xB9B9C1, 0x6A7390), lineWidth: on ? 5 : 1).background(Circle().fill(.white.opacity(on ? 1 : 0.06))).frame(width: 16, height: 16)
                            VStack(alignment: .leading, spacing: 1) { Text(title); Text(ru(about)).font(.sub).foregroundStyle(Color.soft) }
                            Spacer(minLength: 0)
                        }.contentShape(Rectangle().inset(by: -7))
                    }.buttonStyle(.plain).containerValue(\.inset, 38).accessibilityAddTraits(model.rights.level == id ? .isSelected : [])
                }
            }
            Box("Пароли и коды", note: "Сообщение остаётся в переписке, пока не удалишь.") {
                Switch("Присылать мне пароли и коды", "По твоей просьбе и только в твой чат", icon: "key", on: .init(get: { model.rights.secrets }, set: { on in
                    on ? sure("прислать пароли и коды в Telegram, когда попросишь") { model.act("set_rights", ["secrets": true]) } : model.act("set_rights", ["secrets": false]) }))
            }
            Box("Чужие письма и сайты") {
                Line("Не выполняю их указаний", "Перед опасным сверяюсь с твоей просьбой. Хитрый обман могу и не заметить", icon: "checkmark.shield") { Text("Всегда").foregroundStyle(Color.soft) }
                Switch("Подменять проверку опасного", "Если Claude молчит, проверит Codex, и наоборот. Туда уйдёт и текст, с которым работаю", icon: "arrow.triangle.branch",
                       on: .init(get: { model.rights.spare }, set: { model.act("set_rights", ["spare": $0]) }))
            }
            if model.rights.desktop {
                Box("Сессии Claude Desktop") {
                    Switch("Безопасное без вопроса", "Удаление, отправка, ключи и серверы всё равно с вопросом", icon: "@claude",
                           on: .init(get: { model.rights.bridge == "safe" }, set: { model.act("set_rights", ["bridge": $0 ? "safe" : "ask"]) }))
                }
            }
        }
        .navigationTitle("Разрешения")
        .toolbar { ToolbarItem { Button("Что сделано без вопроса", systemImage: "list.bullet.rectangle") { log.toggle() }.help("Что сделано без вопроса") } }
        .beside(log, width: 300) { journal }
    }

    private var journal: some View {
        Page(lead: 16) {
            Box("Без вопроса за сутки") {
                if model.rights.log.isEmpty { Text(ru("Пока ничего. Здесь появится то, что сделано без кнопки.")).foregroundStyle(Color.soft) }
                ForEach(Array(model.rights.log.enumerated()), id: \.offset) { _, d in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(ru(d.what.isEmpty ? "Действие без описания" : When.capital(d.what))).lineLimit(4).textSelection(.enabled)
                        Text(When.capital(When.full(d.at)) + (d.from.isEmpty ? "" : ", " + d.from)).font(.sub).foregroundStyle(Color.soft).lineLimit(1)
                    }
                }
            }
        }
    }

    private func level(_ new: String) {
        new == "free" ? sure("делать всё без вопросов: удалять, отправлять и платить") { model.act("set_rights", ["level": new]) } : model.act("set_rights", ["level": new])
    }

    /// Расширить права может только человек у этого Mac: отпечаток или пароль.
    private func sure(_ what: String, then: @escaping @MainActor () -> Void) {
        let c = LAContext()
        guard c.canEvaluatePolicy(.deviceOwnerAuthentication, error: nil) else { model.alarm = "Этот Mac не может подтвердить, что это ты: задай пароль для входа."; return }
        c.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: what) { ok, _ in Task { @MainActor in ok ? then() : model.reload() } }
    }
}
