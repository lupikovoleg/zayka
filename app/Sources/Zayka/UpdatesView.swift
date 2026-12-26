import SwiftUI

/// Приложение обновляется следом за ядром: скачивает его служба, а заменяет себя оно само, когда им не пользуются.
struct UpdatesView: View {
    @Environment(Model.self) private var model
    @State private var now = Versions()
    @State private var looking = false
    @State private var pressed = false      // нажали, а обновление ещё не отозвалось
    @State private var reading = false
    @State private var wrong = ""
    private var own: String { Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "" }

    var body: some View {
        Form {
            Section {
                Line("Зайка", "Ядро: отвечает в Telegram, помнит и делает дела") { Text(now.core.isEmpty ? "Не установлено" : now.core.prefix { $0 != "-" }).foregroundStyle(Color.soft) }
                if let m = moving { MovingLine(m: m, again: start) } else if !now.new.isEmpty {
                    Line("Вышла версия \(now.new)", "Займёт несколько минут. Не получится, останется прежняя") {
                        Button("Обновить", action: start).disabled(pressed)
                    }.frame(minHeight: MovingLine.high, alignment: .top)
                }
                if !now.new.isEmpty || moving != nil, !now.notes.isEmpty { news(now.notes) }
                Switch("Обновлять самой", "Ночью в 4:30, только готовые выпуски. Новая версия работает с твоими правами на этом Mac", on: .init(get: { now.auto }, set: auto)).disabled(!now.own)
            }
            Section {
                if let f = model.state?.fresh {
                    Line("Приложение", "Версия \(f.version) готова. Поставлю сама, когда закроешь приложение, или прямо сейчас") { Button("Перезапустить") { Swap.shared.go(f, by: .hand) } }
                } else if now.app.how == "soon", let v = now.app.version {
                    Line("Приложение", "Скачиваю версию \(v)") { ProgressView().controlSize(.small) }
                } else if now.app.how == "after", let v = now.app.version {
                    Line("Приложение", "Обновится до \(v) следом за Зайкой") { Text(own).foregroundStyle(Color.soft) }
                } else if let v = now.app.version, let url = now.app.url.flatMap(URL.init(string:)) {
                    Line("Приложение", "Вышла версия \(v). Скачай и перетащи в «Программы» вместо прежней") { Button("Скачать") { NSWorkspace.shared.open(url) } }
                    if let n = now.app.notes, !n.isEmpty { news(n) }
                } else { Line("Приложение", "Окно, голос и значок в строке меню") { Text(own).foregroundStyle(Color.soft) } }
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
        .onChange(of: model.state?.fresh) { Task { await ask(false) } }
        .onChange(of: model.state?.version) { Task { await ask(false) } }
    }

    /// Идёт, сорвалось или только что закончилось. Старые итоги не показываем.
    private var moving: Moving? {
        guard let m = model.state?.updating else { return nil }
        if m.going || m.step == "failed" && m.version == now.new { return m }
        if m.step == "ask" && m.version != now.new { return nil }
        return m.step != "failed" && Date.now.timeIntervalSince1970 - m.at < 600 ? m : nil
    }
    private func start() {
        pressed = true
        model.act("update", ["version": now.new])
        Task { try? await Task.sleep(for: .seconds(3)); pressed = false }
    }
    /// Описание бывает длинным: в строке только первая фраза, остальное в отдельном окошке, чтобы раскладка не прыгала.
    private func news(_ s: String) -> some View {
        Line("Что нового", s.split(separator: "\n").first.map(String.init) ?? "") {
            Button("Показать") { reading = true }.popover(isPresented: $reading, arrowEdge: .trailing) {
                ScrollView { Text(ru(s)).lineSpacing(2).textSelection(.enabled).padding(16).frame(maxWidth: .infinity, alignment: .leading) }.frame(width: 380, height: 360)
            }
        }
    }
    private func ask(_ look: Bool) async {
        looking = look; wrong = ""
        do {
            var v: Versions = try await Core.shared.get("versions", ["app": own, "look": look])
            if v.notes.isEmpty, v.new == now.new || moving != nil { v.notes = now.notes }       // описание приходит только при проверке
            if v != now { now = v }
        } catch { wrong = error.localizedDescription }
        looking = false
    }
    private func auto(_ on: Bool) {
        Task { do { try await Core.shared.raw("auto_update", ["on": on]) } catch { return wrong = error.localizedDescription }; await ask(false) }
    }
}

/// Ход обновления в одной строке. Высота одна на все шаги: меняются только слова и полоса.
private struct MovingLine: View {
    static let high: CGFloat = 48
    let m: Moving
    let again: () -> Void
    @Environment(Model.self) private var model
    @Environment(\.accessibilityReduceMotion) private var still

    var body: some View {
        Group {
            switch m.step {
            case "done": Line("Готово, теперь \(m.version)", "Память и настройки на месте") { Image(systemName: "checkmark.circle.fill").foregroundStyle(.green).accessibilityHidden(true) }
            case "failed": Line("\(model.she("Не обновилась", "Не обновился")) до \(m.version)", why, warn: true) { Button("Ещё раз", action: again) }
            case "ask": Line("Версия \(m.version) готова", "В коде есть свои правки. Ответь мне в Telegram, ставить ли её")
            default: going
            }
        }
        .frame(minHeight: Self.high, alignment: .top)
        .onChange(of: m.step) { AccessibilityNotification.Announcement(m.going ? m.word : m.step == "done" ? "Готово" : m.step == "ask" ? "Ответь мне в Telegram" : "Обновиться не вышло").post() }
    }

    private var why: String {
        let w = m.why ?? "", first = w.prefix(1).uppercased() + w.dropFirst()
        return first.lowercased().contains("прежняя") ? first : "\(first). Работаю на прежней"
    }

    private var going: some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(ru("Обновляюсь до \(m.version)"))
            HStack(spacing: 8) { Text(ru("\(m.word)\(m.step == "switch" ? "" : ". Окно можно закрыть")")); Spacer(minLength: 0); Text(m.count).monospacedDigit() }
                .font(.sub).foregroundStyle(Color.soft).lineLimit(1)
            Group { if let all = m.all { ProgressView(value: all) } else if still { ProgressView(value: 0) } else { ProgressView() } }
                .progressViewStyle(.linear).tint(Color.brand).frame(height: 15).animation(still ? nil : .easeOut(duration: 0.3), value: m.all)
                .accessibilityLabel("Обновление").accessibilityValue(m.all.map { "\(m.word), \(Int($0 * 100))%" } ?? m.word)
        }
    }
}
