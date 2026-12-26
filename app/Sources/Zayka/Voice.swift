import AppKit
import Carbon
import SwiftUI

/// Разговор поверх экрана: держишь клавишу, говоришь, отпускаешь. Чужое окно остаётся активным.
@MainActor @Observable
final class Voice {
    static let shared = Voice()
    static let keys: [(id: String, title: String, mods: Int)] = [("option", "⌥ Пробел", optionKey), ("control", "⌃⌥ Пробел", optionKey | controlKey), ("off", "Не нужно", 0)]

    enum Step: Equatable {
        case warm, listen, finishing, fetch, heard, edit, ask, busy, work, yes, done, miss, mic, setup, offline, asleep, failed
    }
    var step: Step?
    var text = "" { didSet { if step == .edit { left = 3 } } }
    var answer = ""
    var levels = [Float](repeating: 0, count: 11)
    var left = 3.0
    var hover = false
    var keyTaken = false
    var ending: Double?         // замолчал: доля времени до конца записи
    var quiet = false           // слов всё ещё нет
    var link: URL?              // ссылка, которую бросили на виджет
    var open = false            // виджет раскрыт под курсором
    private(set) var asleepUntil: Date?
    @ObservationIgnored private var starting: Ear?          // микрофон ещё включается
    @ObservationIgnored private var ended = false           // «Готово» нажали раньше, чем он включился
    @ObservationIgnored private var pause = Pause(0)
    @ObservationIgnored private var watch: Task<Void, Never>?       // просьба выполняется, даже если плашка свёрнута
    @ObservationIgnored private var folded = false
    @ObservationIgnored private var ear: Ear?
    @ObservationIgnored private var job: Task<Void, Never>?
    @ObservationIgnored private var pressed = Date.distantPast
    @ObservationIgnored private var held = false        // клавишу ещё держат
    @ObservationIgnored private var sticky = false      // нажали коротко: слушаем до второго нажатия
    @ObservationIgnored private var panel: Panel?
    @ObservationIgnored private var hot: EventHotKeyRef?
    @ObservationIgnored private var esc: EventHotKeyRef?
    @ObservationIgnored private var catching = false
    @ObservationIgnored private var shrink: Task<Void, Never>?

    // ---------- клавиша ----------

    func listenKey() {
        if let hot { UnregisterEventHotKey(hot) }
        hot = nil; keyTaken = false
        let chosen = UserDefaults.standard.string(forKey: "voice.key") ?? "option"
        guard let key = Voice.keys.first(where: { $0.id == chosen }), key.mods != 0 else { return }
        if !catching {
            catching = true
            var kinds = [EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed)), EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyReleased))]
            InstallEventHandler(GetApplicationEventTarget(), { _, event, _ in
                var id = EventHotKeyID()
                GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID), nil, MemoryLayout<EventHotKeyID>.size, nil, &id)
                let down = GetEventKind(event) == UInt32(kEventHotKeyPressed), which = id.id
                MainActor.assumeIsolated {
                    if which == 2 { if down { Voice.shared.close() } } else if down { Voice.shared.down() } else { Voice.shared.up() }
                }
                return noErr
            }, 2, &kinds, nil, nil)
        }
        keyTaken = RegisterEventHotKey(UInt32(kVK_Space), UInt32(key.mods), EventHotKeyID(signature: 0x5a41, id: 1), GetApplicationEventTarget(), 0, &hot) != noErr
    }

    /// Esc отменяет, пока она слушает или собирается начать. В остальное время клавиша не наша.
    private func catchEsc(_ on: Bool) {
        if on, esc == nil { RegisterEventHotKey(UInt32(kVK_Escape), 0, EventHotKeyID(signature: 0x5a41, id: 2), GetApplicationEventTarget(), 0, &esc) }
        if !on, let e = esc { UnregisterEventHotKey(e); esc = nil }
    }

    func down() {
        if step == .listen || step == .warm { sticky = false; held = false; return finish() }
        if step == .heard { return send() }
        if step == .finishing { return }
        pressed = .now; held = true; sticky = false
        listen()
    }

    func up() {
        guard held else { return }
        held = false
        if Date.now.timeIntervalSince(pressed) < 0.35 { sticky = true } else { finish() }
    }

    /// Из меню или кнопкой: слушаем, пока не нажмут ещё раз или человек не замолчит.
    func say() { if hears { finish() } else { held = false; sticky = true; listen() } }
    var hears: Bool { step == .listen || step == .warm }
    var free: Bool { sticky }
    func write() { job?.cancel(); drop(); text = ""; link = nil; go(.ask) }
    func take(_ url: URL) { job?.cancel(); drop(); text = ""; link = url; go(.ask) }

    // ---------- виджет ----------

    /// Живёт поверх всех окон, пока включён. Для проверок в отладке по умолчанию молчит, чтобы не мешать настоящему.
    var widget: Bool {
        #if DEBUG
        if ProcessInfo.processInfo.environment["ZAYKA_WIDGET"] == nil { return false }
        #endif
        return (UserDefaults.standard.object(forKey: "widget.on") as? Bool ?? true) && (asleepUntil ?? .distantPast) < .now
    }
    func setWidget(_ on: Bool) { UserDefaults.standard.set(on, forKey: "widget.on"); asleepUntil = nil; wake() }
    func snooze() {
        asleepUntil = .now.addingTimeInterval(3600); wake()
        Task { try? await Task.sleep(for: .seconds(3601)); self.wake() }
    }
    /// Показать или убрать виджет по нынешним настройкам.
    func wake() {
        guard step == nil else { return }
        if widget, Model.shared.state?.ready == true { show() } else { panel?.orderOut(nil) }
    }
    var side = UserDefaults.standard.string(forKey: "widget.side") == "left"        // у левого края
    var edge: Bool { panel?.edge == true }
    func tap() { if Model.shared.state?.now.contains(where: \.waits) == true { Model.shared.openChat() } else { say() } }
    func drag() { panel?.follow() }
    func spread(_ on: Bool) { withAnimation(NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? nil : .smooth(duration: 0.22)) { open = on } }
    func dropped() { panel?.settle() }

    // ---------- ход разговора ----------

    private func go(_ s: Step?) {
        withAnimation(NSWorkspace.shared.accessibilityDisplayShouldReduceMotion ? nil : .smooth(duration: 0.28)) { step = s }
        catchEsc([.warm, .listen, .finishing, .heard].contains(s))
        if s == nil {
            hover = false; open = false; link = nil
            if panel?.isKeyWindow == true { panel?.orderOut(nil) }          // клавиатура возвращается той программе, где человек был
            wake()
        } else { show() }
        if s == .edit || s == .ask { panel?.makeKey() }
        if let say: String = switch s { case .listen: "Слушаю"; case .finishing: "Дописываю"; case .yes: "Нужно разрешение"; case .done: answer; default: nil } {
            NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested, userInfo: [.announcement: say, .priority: NSAccessibilityPriorityLevel.high.rawValue])
        }
        if let s, [.miss, .failed, .offline, .asleep, .mic, .setup].contains(s) { job?.cancel(); job = Task { await leave(s == .miss ? 8 : 20) } }
    }

    func close() {
        job?.cancel(); drop(); held = false; sticky = false; folded = true
        go(nil)
    }

    private func drop() { ear?.cancel(); ear = nil; starting = nil; ending = nil; quiet = false }

    func listen() {
        job?.cancel(); drop(); ended = false; folded = true
        text = ""; answer = ""; link = nil; levels = levels.map { _ in 0 }
        guard Model.shared.state?.ready == true else { return go(.setup) }
        go(.warm)
        job = Task {
            guard await Ear.allowed() else { if !Task.isCancelled { go(.mic) }; return }
            if await !Ear.ready() {
                go(.fetch)
                do { try await Ear.fetch() } catch { if !Task.isCancelled { fail("Не получилось скачать распознавание речи. Проверь интернет.") }; return }
                if Task.isCancelled { return }
                held = false; sticky = true; go(.warm)
            }
            let e = Ear()
            starting = e; pause = Pause(clock)
            do {
                try await e.start(text: { [weak self] in self?.heard($0, e) }, level: { [weak self] in self?.loud($0, e) })
            } catch { e.cancel(); if !Task.isCancelled { fail("Микрофон не отвечает. Проверь, что он подключён.") }; return }
            if Task.isCancelled { return e.cancel() }
            ear = e
            if ended || !held && !sticky { return finish() }         // отпустили раньше, чем микрофон включился
            let began = clock
            while !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(100))
                if Task.isCancelled || ear !== e { return }
                if clock - began > 180 { return finish(send: false) }      // забыли выключить: сама ничего не отправит
                guard sticky else { continue }
                let v = pause.verdict(clock)
                let next: Double? = if case .ending(let part) = v { part } else { nil }
                if ending != next { ending = next }
                if quiet != (v == .quiet) { quiet = v == .quiet }
                if v == .end { return finish() }
                if v == .nothing { drop(); return go(.miss) }
            }
        }
    }

    private var clock: Double { ProcessInfo.processInfo.systemUptime }
    private func heard(_ t: String, _ e: Ear) {
        guard starting === e, hears else { return }
        if t != text { pause.text(clock); text = t }
        if step == .warm { go(.listen) }
    }
    private func loud(_ l: Float, _ e: Ear) {
        guard starting === e, hears else { return }
        if step == .warm { pause = Pause(clock); go(.listen) }      // только теперь можно говорить
        levels = Array(levels.dropFirst()) + [l]; pause.level(l, clock)
    }

    private func finish(send: Bool = true) {
        guard let e = ear else { ended = true; return }                   // ещё включается: допишет сама listen()
        ear = nil; job?.cancel(); ending = nil; quiet = false
        go(.finishing)
        job = Task {
            let got = await within(5) { await e.finish() } ?? ""
            if Task.isCancelled { return }
            starting = nil
            text = got.isEmpty ? text : got
            if text.isEmpty { go(.miss) } else if send { count() } else { go(.edit) }
        }
    }

    /// Ждём не дольше срока: распознавание не должно подвесить разговор.
    private func within(_ s: Double, _ work: @escaping () async -> String) async -> String? {
        await withCheckedContinuation { c in
            var done = false
            Task { @MainActor in let v = await work(); if !done { done = true; c.resume(returning: v) } }
            Task { @MainActor in try? await Task.sleep(for: .seconds(s)); if !done { done = true; c.resume(returning: nil) } }
        }
    }

    private func count() {
        left = 3; go(.heard)
        job?.cancel()
        job = Task {
            while left > 0 {
                try? await Task.sleep(for: .milliseconds(100))
                if Task.isCancelled { return }
                if !hover { left -= 0.1 }
            }
            send()
        }
    }

    func edit() { job?.cancel(); go(.edit) }

    func send() {
        var what = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if let link { what = (what.isEmpty ? "Перескажи коротко главное по ссылке" : what) + "\n" + link.absoluteString }
        guard !what.isEmpty else { return }
        link = nil
        job?.cancel(); watch?.cancel(); folded = false; go(.work)
        watch = Task {
            do {
                let made: Made = try await Core.shared.get("ask", ["text": what])
                if let s = Model.shared.state {
                    if !s.running { return tell(.asleep) }
                    if Date.now.timeIntervalSince1970 - s.polled > 180 { return tell(.offline) }
                }
                while !Task.isCancelled {
                    let a: Asked = try await Core.shared.get("asked", ["id": made.id])
                    if Task.isCancelled { return }
                    switch a.status {
                    case "done":
                        guard step == nil || waiting else { return }        // уже говорит о другом: ответ ждёт в Telegram
                        answer = a.answer; go(.done); job?.cancel(); job = Task { await leave(long ? 20 : 8) }; return
                    case "new", "running":
                        let next: Step = a.waits ? .yes : a.status == "new" && a.ahead > 0 ? .busy : .work
                        if next != step { tell(next) }
                    default: if step == nil || waiting { fail(a.answer.isEmpty ? "Не получилось. Подробности в Telegram." : a.answer) }; return
                    }
                    try await Task.sleep(for: .milliseconds(500))
                }
            } catch { if !Task.isCancelled, waiting { fail(error.localizedDescription) } }
        }
    }
    private var waiting: Bool { step == .work || step == .busy || step == .yes }
    private func tell(_ s: Step) { if !folded, waiting { go(s) } }

    private func leave(_ time: Double) async {
        var rest = time
        while rest > 0 {
            try? await Task.sleep(for: .milliseconds(200))
            if Task.isCancelled { return }
            if !hover { rest -= 0.2 }
        }
        go(nil)
    }

    var long: Bool { answer.count > 70 || answer.contains("\n") }
    private func fail(_ why: String) { answer = why; go(.failed) }

    #if DEBUG
    /// Для проверок: показать нужное состояние или пройти весь путь по файлу с речью (hear).
    func demo(_ name: String) {
        let t = "Напомни завтра в десять позвонить Алле"
        switch name {
        case "hear": say(); Task { try? await Task.sleep(for: .seconds(2.5)); print("слышу:", text); self.say(); try? await Task.sleep(for: .seconds(1)); print("поняла:", text, step as Any) }
        case "rest": wake()
        case "open": wake(); open = true
        case "hover": wake(); Task { for s in [1, 0, 1, 0] { try? await Task.sleep(for: .seconds(1)); spread(s == 1) }; try? await Task.sleep(for: .seconds(1)); pose(.done, t, ""); try? await Task.sleep(for: .seconds(1)); go(nil) }
        case "talk":        // весь разговор по шагам, как голосом
            wake()
            Task {
                func wait(_ s: Double) async { try? await Task.sleep(for: .seconds(s)) }
                await wait(0.6); spread(true); await wait(0.6); pose(.warm, "", ""); await wait(0.4); pose(.listen, "", ""); await wait(0.4)
                for n in [1, 3, 5, 6] { text = t.split(separator: " ").prefix(n).joined(separator: " "); await wait(0.25) }
                text = t + " и спросить про договор на следующий год"; await wait(0.4); ending = 0.5; await wait(0.4); ending = nil
                go(.finishing); await wait(0.4); left = 2; go(.heard); await wait(0.5); go(.work); await wait(0.5); answer = "Напомню завтра в 10:00"; go(.done); await wait(0.6); go(nil)
            }
        case "ending": pose(.listen, t, ""); ending = 0.6
        case "long": pose(.done, t, "Из 22 писем важных три. Ира ждёт договор до вечера, банк просит справку, Анна перенесла встречу на 11:00.")
        default:
            let all: [String: Step] = ["listen": .listen, "warm": .warm, "finishing": .finishing, "ask": .ask, "heard": .heard, "edit": .edit, "work": .work, "busy": .busy, "yes": .yes, "done": .done, "miss": .miss, "mic": .mic, "failed": .failed, "offline": .offline]
            pose(all[name] ?? .listen, t, name == "failed" ? "Не открылся сайт." : "Напомню завтра в 10:00")
        }
    }
    func pose(_ s: Step, _ t: String, _ a: String) { text = t; answer = a; left = 2; hover = s == .heard; levels = [0.1, 0.3, 0.6, 0.3, 0.9, 0.5, 0.2, 0.6, 0.4, 0.2, 0.1]; go(s) }
    #endif

    // ---------- окно ----------

    private func show() {
        if panel == nil {
            let host = NSHostingView(rootView: VoiceView().environment(self).environment(Model.shared).tint(.brand))
            host.sizingOptions = []
            panel = Panel(host)
            NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main) { _ in MainActor.assumeIsolated { Voice.shared.panel?.replace() } }
        }
        guard let panel else { return }
        if panel.edge != widget { panel.edge = widget; if panel.isVisible { panel.replace() } }
        guard !panel.isVisible else { return }
        let at = NSEvent.mouseLocation
        panel.home = (NSScreen.screens.first { NSMouseInRect(at, $0.frame, false) } ?? NSScreen.main)?.visibleFrame ?? .zero
        panel.place(panel.frame.size)
        panel.orderFrontRegardless()
    }

    /// Окно растёт сразу, а сжимается, когда содержимое уже доехало: так стекло не обрезается на ходу.
    func fit(_ size: CGSize) {
        guard let panel, size.width > 1 else { return }
        let now = panel.frame.size
        panel.place(CGSize(width: max(now.width, size.width), height: max(now.height, size.height)))
        shrink?.cancel()
        shrink = Task { try? await Task.sleep(for: .milliseconds(420)); if !Task.isCancelled { panel.place(size) } }
    }
}

final class Panel: NSPanel {
    static let air: CGFloat = 32        // место под тень
    private let box = Canvas()
    static let top = VoiceView.high / 2 + air        // от середины кружка до верха окна: вниз плашка растёт, вверх нет
    var home = CGRect.zero
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }

    init(_ view: NSView) {
        super.init(contentRect: CGRect(x: 0, y: 0, width: 344, height: 126), styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        isFloatingPanel = true; level = .statusBar; hidesOnDeactivate = false; becomesKeyOnlyIfNeeded = true
        collectionBehavior = [.canJoinAllSpaces, .canJoinAllApplications, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        isOpaque = false; backgroundColor = .clear; hasShadow = false; animationBehavior = .none
        view.autoresizingMask = []; box.addSubview(view)
        contentView = box
        title = "Зайка поверх экрана"
    }

    var edge = false { didSet { box.lay() } }       // у края экрана, где его оставили; иначе снизу посередине
    private var grab: (mouse: CGPoint, frame: CGRect)?
    private var saved: UserDefaults { .standard }

    private var room: CGRect {
        let want = saved.string(forKey: "widget.screen")
        return (NSScreen.screens.first { $0.localizedName == want } ?? NSScreen.main ?? NSScreen.screens.first)?.visibleFrame ?? home
    }

    func place(_ s: CGSize) {
        let w = (s.width / 2).rounded(.up) * 2, h = (s.height / 2).rounded(.up) * 2       // чётные: середина не гуляет на полточки
        guard edge else { return setFrame(CGRect(x: (home.midX - w / 2).rounded(), y: home.minY + 24 - Panel.air, width: w, height: h), display: true) }
        guard grab == nil else { return }
        let r = room, part = saved.object(forKey: "widget.height") as? Double ?? 0.33
        let x = saved.string(forKey: "widget.side") == "left" ? r.minX + 12 - Panel.air : r.maxX - 12 + Panel.air - w
        let y = min(max(r.minY + r.height * part + Panel.top - h, r.minY + 8 - Panel.air), r.maxY - 8 + Panel.air - h)
        setFrame(CGRect(x: x.rounded(), y: y.rounded(), width: w, height: h), display: true)
    }
    func replace() { place(frame.size) }

    func follow() {
        guard edge else { return }
        let m = NSEvent.mouseLocation
        if grab == nil { grab = (m, frame) }
        if let g = grab { setFrameOrigin(CGPoint(x: g.frame.minX + m.x - g.mouse.x, y: g.frame.minY + m.y - g.mouse.y)) }
    }
    /// Отпустили: прилипает к ближнему краю того экрана, где отпустили.
    func settle() {
        guard grab != nil else { return }
        grab = nil
        let m = NSEvent.mouseLocation
        guard let screen = NSScreen.screens.first(where: { NSMouseInRect(m, $0.frame, false) }) else { return replace() }
        let r = screen.visibleFrame
        saved.set(screen.localizedName, forKey: "widget.screen"); saved.set(m.x < r.midX ? "left" : "right", forKey: "widget.side")
        saved.set(min(max((frame.maxY - Panel.top - r.minY) / r.height, 0.04), 0.96), forKey: "widget.height")
        Voice.shared.side = m.x < r.midX; box.lay()
        NSAnimationContext.runAnimationGroup { $0.duration = 0.2; replace() }
    }
}

/// Содержимое лежит на холсте постоянного размера, прижатом к тому же краю, что и окно, а окно только открывает его часть. Иначе окно
/// меняло бы размер посреди анимации, и лицо прыгало бы вбок.
private final class Canvas: NSView {
    static let size = CGSize(width: 640, height: 480)
    override func setFrameSize(_ s: NSSize) { super.setFrameSize(s); lay() }
    override func didAddSubview(_ v: NSView) { lay() }
    func lay() {
        let s = Canvas.size, edge = (window as? Panel)?.edge == true
        subviews.first?.frame = CGRect(x: !edge ? (bounds.width - s.width) / 2 : Voice.shared.side ? 0 : bounds.width - s.width, y: edge ? bounds.height - s.height : 0, width: s.width, height: s.height)
    }
}

/// Одна плашка на всё: кружок в покое, кнопки под курсором и весь разговор. Лицо стоит на месте, а размер между шагами не меняется:
/// растёт она только под длинный ответ и под текст, который набирают.
struct VoiceView: View {
    @Environment(Voice.self) private var voice
    @Environment(Model.self) private var model
    @FocusState private var typing: Bool
    @State private var later: Task<Void, Never>?
    static let wide: CGFloat = 360, high: CGFloat = 44

    var body: some View {
        plate.padding(Panel.air).fixedSize()
            .onGeometryChange(for: CGSize.self) { $0.size } action: { voice.fit($0) }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: !voice.widget ? .bottom : voice.side ? .topLeading : .topTrailing)
            .dropDestination(for: URL.self) { urls, _ in
                guard let u = urls.first(where: { ["http", "https"].contains($0.scheme?.lowercased()) }) else { return false }
                voice.take(u); return true
            }
    }

    private var first: Bool { !voice.widget || voice.side }       // лицо слева; у правого края экрана справа, там же, где кружок
    private var tall: Bool { voice.step == .done && voice.long }
    private var waits: Bool { model.state?.now.contains(where: \.waits) == true }
    private var busy: Bool { model.state?.now.isEmpty == false }

    private var plate: some View {
        HStack(alignment: tall ? .top : .center, spacing: 0) {
            if first { face; inside } else { inside; face }
        }
        .padding(4).frame(minHeight: Self.high)
        .glassEffect(.regular, in: .rect(cornerRadius: Self.high / 2))
        .shadow(color: .black.opacity(0.16), radius: 10, y: 4).opacity(voice.step != nil || voice.open || busy ? 1 : 0.82)
        .onHover { over in
            voice.hover = over
            later?.cancel()
            later = Task {
                try? await Task.sleep(for: .milliseconds(over ? 250 : 500))
                if !Task.isCancelled, voice.step == nil { voice.spread(over) }
            }
        }
        .contextMenu { if voice.step == nil { menu } }.accessibilityElement(children: .contain).accessibilityLabel("Зайка")
    }

    @ViewBuilder private var inside: some View {
        if voice.step != nil {
            HStack(alignment: tall ? .top : .center, spacing: 10) { content }
                .padding(.leading, first ? 10 : 12).padding(.trailing, first ? 6 : 10).frame(width: Self.wide - 44).transition(Self.swap)
        } else if voice.open {
            // Кнопки проступают, когда плашка уже начала расти: раньше они выглядывали бы из-за лица.
            HStack(spacing: 6) { buttons }.padding(first ? .leading : .trailing, 6)
                .transition(.asymmetric(insertion: .opacity.animation(.easeOut(duration: 0.15).delay(0.08)), removal: .opacity.animation(.easeOut(duration: 0.1))))
        }
    }

    private var face: some View {
        let (pose, ring): (Pose, Color?) = switch voice.step {
        case .listen, .warm: (.listen, .brand); case .miss: (.listen, nil); case .edit, .mic, .failed, .offline, .asleep: (.down, nil)
        case .work, .busy, .fetch, .finishing: (.think, nil); case .done, .setup: (.happy, nil); case .yes: (.side, .orange)
        case nil: (busy ? .think : .base, waits ? .orange : nil); default: (.base, nil)
        }
        let spins = voice.step == nil ? busy : [.work, .busy, .fetch, .finishing].contains(voice.step)
        return Face(size: 36, pose: pose)
            .overlay { Group { if let ring { Circle().strokeBorder(ring, lineWidth: 2.5) } else if spins { Spin() } }.padding(-3) }      // кольцо в поле вокруг: само лицо не меняет размера
            .geometryGroup()        // иначе картинка внутри кружка едет со своей скоростью и на миг съезжает вбок
            .contentShape(.circle).onTapGesture { if voice.step == nil { voice.tap() } }
            .gesture(DragGesture(minimumDistance: 4, coordinateSpace: .global).onChanged { _ in voice.drag() }.onEnded { _ in voice.dropped() })
            .help(voice.step != nil ? "" : waits ? "Нужно твоё разрешение, вопрос в Telegram" : "Нажми и говори, потяни, чтобы переставить")
            .accessibilityLabel(waits ? "Нужно разрешение, открыть чат" : "Сказать").accessibilityAddTraits(.isButton)
    }

    @ViewBuilder private var buttons: some View {
        Button("Сказать") { voice.say() }.buttonStyle(Pill(main: true))
        Button("Написать") { voice.write() }.buttonStyle(Pill())
        Menu { menu } label: { Image(systemName: "ellipsis").font(.system(size: 11, weight: .semibold)).frame(width: 26, height: 26).background(.quaternary.opacity(0.7), in: .circle).contentShape(.circle) }
            .menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden).accessibilityLabel("Ещё")
    }
    @ViewBuilder private var menu: some View {
        Button("Открыть чат") { model.openChat() }
        Button("Открыть окно") { (NSApp.delegate as? Delegate)?.openMain?(); NSApp.activate() }
        Divider()
        Button("Скрыть на час") { voice.snooze() }
        Button("Выключить виджет") { voice.setWidget(false) }
    }

    @ViewBuilder private var content: some View {
        switch voice.step {
        // Пока говорят и сразу после, слова стоят на одном месте: справа от них всегда одинаковое поле под кнопки.
        case .warm, .listen, .finishing, .heard:
            Group {
                if voice.step == .heard { Button { voice.edit() } label: { words(voice.text) }.buttonStyle(.plain).accessibilityHint("Исправить").transition(Self.swap) } else { words(live) }
            }
            HStack(spacing: 8) {
                if voice.step == .listen { Wave(levels: voice.levels.suffix(7)); round("Готово", "checkmark", main: true, ring: voice.ending) { voice.say() } }
                if voice.step == .heard {
                    round("Изменить", "pencil") { voice.edit() }
                    round(voice.hover ? "Подожду, пока ты здесь" : "Отправить сейчас", "arrow.up", main: true, ring: voice.left / 3) { voice.send() }
                }
                round("Отменить", "xmark") { voice.close() }
            }.frame(width: 100, alignment: .trailing)
        case .ask:
            @Bindable var voice = voice
            VStack(alignment: .leading, spacing: 3) {
                if let l = voice.link { Label(l.host() ?? l.absoluteString, systemImage: "link").font(.subheadline).lineLimit(1).opacity(0.72) }
                TextField(voice.link == nil ? "Спроси или вставь ссылку" : "Что с ней сделать?", text: $voice.text, axis: .vertical).textFieldStyle(.plain).lineLimit(1...5).focused($typing)
                    .onSubmit { voice.send() }.onExitCommand { voice.close() }.onAppear { typing = true }
            }.frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, 2)
            if voice.link != nil && voice.text.isEmpty { act("Главное") { voice.send() } } else { round("Отправить", "arrow.up", main: true) { voice.send() } }
            round("Закрыть", "xmark") { voice.close() }
        case .edit:
            @Bindable var voice = voice
            TextField("Что сделать?", text: $voice.text, axis: .vertical).textFieldStyle(.plain).lineLimit(1...5).focused($typing).frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, 2)
                .onSubmit { voice.send() }.onExitCommand { voice.close() }.onAppear { typing = true }
            round("Отправить", "arrow.up", main: true) { voice.send() }; round("Отменить", "xmark") { voice.close() }
        case .fetch: words("Готовлю распознавание речи", "Нужно один раз скачать"); round("Закрыть", "xmark") { voice.close() }
        case .work:
            words("Делаю", "Можешь заниматься своим")
            round("Остановить всё, что делаю", "stop.fill") { model.act("stop"); voice.close() }
            round("Свернуть", "minus") { voice.close() }
        case .busy: words("Заканчиваю другое дело", "Твоя просьба следующая"); round("Свернуть", "minus") { voice.close() }
        case .yes: words("Нужно разрешение", "Вопрос уже в Telegram"); act("Открыть чат") { model.openChat(); voice.close() }; round("Свернуть", "minus") { voice.close() }
        case .done:
            if voice.long {
                Text(ru(voice.answer)).lineLimit(8).lineSpacing(2).fixedSize(horizontal: false, vertical: true).frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, 9)
                VStack(spacing: 8) { round("Закрыть", "xmark") { voice.close() }; round("Открыть чат", "bubble.left.fill") { model.openChat(); voice.close() } }.padding(.vertical, 5)
            } else { words(voice.answer.isEmpty ? "Готово" : voice.answer); round("Закрыть", "xmark") { voice.close() } }
        case .miss: words(model.she("Не расслышала", "Не расслышал")); Button("Написать") { voice.edit() }.buttonStyle(Pill()); act("Ещё раз") { voice.say() }
        case .mic:
            words("Не слышу тебя", "Микрофон выключен")
            act("Включить") { NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone")!); voice.close() }; round("Закрыть", "xmark") { voice.close() }
        case .setup:
            words("Сначала познакомимся", "Это пара минут"); act("Начать") { voice.close(); NSApp.activate(); (NSApp.delegate as? Delegate)?.openMain?() }; round("Закрыть", "xmark") { voice.close() }
        case .offline: words("Нет интернета", model.she("Просьбу сохранила", "Просьбу сохранил")); round("Закрыть", "xmark") { voice.close() }
        case .asleep:
            words("Сейчас я не работаю", model.she("Просьбу сохранила", "Просьбу сохранил")); act("Запустить") { model.act("serve", ["act": "start"]); voice.close() }
            round("Закрыть", "xmark") { voice.close() }
        case .failed: words("Не получилось", voice.answer, lines: 3); round("Закрыть", "xmark") { voice.close() }
        case nil: EmptyView()
        }
    }

    /// Пока говоришь, видны последние слова.
    private var live: String {
        if voice.step == .warm { return "Включаю микрофон" }
        if voice.text.isEmpty { return voice.step == .finishing ? "Дописываю" : voice.quiet ? "Пока не слышу тебя" : "Говори" }
        return voice.text.count <= 46 ? voice.text : "…" + voice.text.suffix(44).drop { $0 != " " }.dropFirst()
    }

    /// Прежние слова сначала гаснут, потом проступают новые: иначе они накладываются.
    private static let swap = AnyTransition.asymmetric(insertion: .opacity.animation(.easeOut(duration: 0.14).delay(0.1)), removal: .opacity.animation(.easeOut(duration: 0.1)))

    /// Две строки, не больше: столько помещается, не меняя высоты.
    private func words(_ a: String, _ b: String = "", lines: Int = 1) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(ru(a)).fontWeight(.semibold).lineLimit(b.isEmpty ? 2 : 1)
            if !b.isEmpty { Text(ru(b)).font(.subheadline).opacity(0.72).lineLimit(lines) }
        }.multilineTextAlignment(.leading).fixedSize(horizontal: false, vertical: true).frame(maxWidth: .infinity, alignment: .leading).transition(Self.swap)
    }
    private func act(_ t: String, _ act: @escaping () -> Void) -> some View { Button(t, action: act).buttonStyle(Pill(main: true)).fixedSize() }
    /// ring: сколько осталось до того, как кнопка нажмётся сама.
    private func round(_ t: String, _ icon: String, main: Bool = false, ring: Double? = nil, _ act: @escaping () -> Void) -> some View {
        Button(action: act) { Image(systemName: icon).font(.system(size: 11, weight: .semibold)).foregroundStyle(main ? .white : .primary).frame(width: 26, height: 26).background(main ? AnyShapeStyle(Color.deep) : AnyShapeStyle(.quaternary.opacity(0.7)), in: .circle).contentShape(.circle) }
            .overlay { if let ring { Circle().trim(from: 0, to: min(max(ring, 0), 1)).stroke(Color.brand, style: .init(lineWidth: 2, lineCap: .round)).rotationEffect(.degrees(-90)).padding(-3).animation(.linear(duration: 0.1), value: ring) } }
            .buttonStyle(.plain).help(t).accessibilityLabel(t).transition(Self.swap)
    }
}

/// Плашка почти никогда не активное окно, а системные кнопки в неактивном окне сереют. Эта остаётся яркой.
private struct Pill: ButtonStyle {
    var main = false
    @Environment(\.colorScheme) private var scheme
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.fontWeight(main ? .medium : .regular).foregroundStyle(main ? (scheme == .dark ? Color.night : .white) : .primary).lineLimit(1).padding(.horizontal, 12).frame(height: 26)
            .background(main ? AnyShapeStyle(Color.brand) : AnyShapeStyle(.quaternary.opacity(0.7)), in: .capsule).opacity(configuration.isPressed ? 0.7 : 1).contentShape(.capsule)
    }
}

private struct Wave: View {
    let levels: ArraySlice<Float>
    var body: some View {
        HStack(spacing: 2.5) { ForEach(levels.indices, id: \.self) { Capsule().fill(Color.brand).frame(width: 2.5, height: 4 + 20 * CGFloat(levels[$0])) } }
            .frame(height: 24).animation(.linear(duration: 0.08), value: levels).accessibilityHidden(true)
    }
}

private struct Spin: View {
    @Environment(\.accessibilityReduceMotion) private var still
    @State private var on = false
    var body: some View {
        Circle().inset(by: 1.25).stroke(Color.brand.opacity(0.2), lineWidth: 2.5)
            .overlay { Circle().inset(by: 1.25).trim(from: 0, to: 0.27).stroke(Color.brand, style: .init(lineWidth: 2.5, lineCap: .round)).rotationEffect(.degrees(on ? 360 : 0)) }
            .onAppear { if !still { withAnimation(.linear(duration: 1).repeatForever(autoreverses: false)) { on = true } } }
    }
}
