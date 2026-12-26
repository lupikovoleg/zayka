import SwiftUI

@main
enum Start {
    static func main() { if let job = Swap.Job(CommandLine.arguments) { job.run() } else { ZaykaApp.main() } }
}

struct ZaykaApp: App {
    @NSApplicationDelegateAdaptor(Delegate.self) private var delegate
    @State private var model = Model.shared

    var body: some Scene {
        Window("Зайка", id: "main") {
            Root().environment(model).environment(Voice.shared).tint(.deep).buttonBorderShape(.capsule)
                .frame(minWidth: 0, maxWidth: .infinity, minHeight: 0, maxHeight: .infinity)    // списки и карточка не диктуют окну свой размер: иначе оно вытягивается, а AppKit падает
                .frame(minWidth: 940, minHeight: 560)
        }
        .defaultSize(width: 1040, height: 700)
        .windowResizability(.contentMinSize)
        .commands {
            SidebarCommands()
            CommandGroup(replacing: .appInfo) { Info() }
            CommandGroup(replacing: .newItem) {
                Button("Новое дело") { model.section = .tasks; model.task = .new }.keyboardShortcut("n")
            }
            CommandMenu("Разговор") {
                Button("Сказать") { Voice.shared.say() }.keyboardShortcut("l")
                Button("Открыть чат в Telegram") { model.openChat() }.keyboardShortcut("t")
            }
            CommandMenu("Раздел") {
                ForEach(Array(Part.allCases.enumerated()), id: \.element) { n, s in
                    Button(s.title) { model.section = s }.keyboardShortcut(KeyEquivalent(Character("\(n + 1)")))
                }
            }
        }
        Settings { SettingsView().environment(model).environment(Voice.shared).tint(.deep).buttonBorderShape(.capsule) }
        MenuBarExtra { Tray().environment(model) } label: { Image(nsImage: Mark.bunny).accessibilityLabel("Зайка") }
    }
}

/// Лицо приложения: зайчик или девушка. В Finder и у закрытого приложения всегда зайчик: подписанную программу менять нельзя.
@MainActor
enum Mark {
    static let bunny: NSImage = {
        let i = Bundle.main.url(forResource: "bunny", withExtension: "svg").flatMap { NSImage(contentsOf: $0) } ?? NSImage()
        i.size = NSSize(width: 18, height: 18); i.isTemplate = true
        return i
    }()
    static let girl = Bundle.main.url(forResource: "girl", withExtension: "png").flatMap { NSImage(contentsOf: $0) } ?? NSImage()
    static let own = NSWorkspace.shared.icon(forFile: Bundle.main.bundlePath)
    static func wear() { NSApp.applicationIconImage = UserDefaults.standard.string(forKey: "icon") == "girl" ? girl : nil }
}

private struct Info: View {
    @Environment(\.openSettings) private var settings
    @AppStorage("settings.tab") private var tab = "main"
    var body: some View {
        Button("О приложении «Зайка»") {
            let p = NSMutableParagraphStyle(); p.alignment = .center; p.paragraphSpacing = 6
            let text = NSMutableAttributedString(string: "Личная помощница в Telegram и на Mac.\n")
            for (i, (name, url)) in [("Сайт", "https://zayka-agent.ru/"), ("Код на GitHub", "https://github.com/lupikovoleg/zayka"), ("Что нового", "https://github.com/lupikovoleg/zayka/releases")].enumerated() {
                if i > 0 { text.append(NSAttributedString(string: "   ")) }
                text.append(NSAttributedString(string: name, attributes: [.link: URL(string: url)!]))
            }
            let all = NSRange(location: 0, length: text.length)
            text.addAttributes([.paragraphStyle: p, .font: NSFont.systemFont(ofSize: 11)], range: all)
            text.enumerateAttribute(.link, in: all) { v, r, _ in if v == nil { text.addAttribute(.foregroundColor, value: NSColor.secondaryLabelColor, range: r) } }
            NSApp.orderFrontStandardAboutPanel(options: [.credits: text, .version: ""])
            NSApp.activate()
        }
        Button("Проверить обновления…") { tab = "updates"; settings(); NSApp.activate() }
    }
}

struct Tray: View {
    @Environment(Model.self) private var model
    @Environment(\.openWindow) private var open
    var body: some View {
        Text(model.mood.word)
        Divider()
        Button("Сказать") { Voice.shared.say() }
        Button("Открыть чат в Telegram") { model.openChat() }
        Button("Открыть окно") { open(id: "main"); NSApp.activate() }
        Toggle("Виджет поверх экрана", isOn: .init(get: { Voice.shared.widget }, set: { Voice.shared.setWidget($0) }))
        SettingsLink { Text("Настройки…") }
        if let s = model.state, s.ready, model.lost == nil {
            let off = !s.running && s.service != "on"
            Button(off ? "Запустить Зайку" : "Перезапустить Зайку") { model.serve(off ? "start" : "restart") }
                .disabled(!model.serving.isEmpty || s.updating?.step == "switch")
        }
        Divider()
        Button("Выйти") { NSApp.terminate(nil) }
    }
}

final class Delegate: NSObject, NSApplicationDelegate {
    var openMain: (() -> Void)?
    func applicationDidFinishLaunching(_ n: Notification) {
        #if !DEBUG
        if Swap.shared.settle() { return NSApp.terminate(nil) }
        #endif
        // Для проверок: открыть сразу нужный раздел и карточку.
        let env = ProcessInfo.processInfo.environment
        if let s = env["ZAYKA_SHOW"].flatMap(Part.init(rawValue:)) { Model.shared.section = s }
        if let id = env["ZAYKA_TASK"].flatMap(Int.init) { Model.shared.task = id == 0 ? .new : id < 0 ? .reminder(-id) : .chore(id) }
        if let look = env["ZAYKA_LOOK"], !look.isEmpty { NSApp.appearance = NSAppearance(named: look == "dark" ? .darkAqua : .aqua) }
        Mark.wear()
        Model.shared.start()
        Voice.shared.listenKey()
        #if DEBUG
        if let wide = env["ZAYKA_SIZE"]?.split(separator: "x").compactMap({ Double($0) }), wide.count == 2 {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) { NSApp.windows.first { $0.canBecomeMain }?.setContentSize(NSSize(width: wide[0], height: wide[1])) }
        }
        if env["ZAYKA_STAGE"] != nil { Stage.set() }
        if let v = env["ZAYKA_VOICE"] { DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { Voice.shared.demo(v) } }
        #endif
    }
    func applicationWillTerminate(_ n: Notification) { Swap.shared.leave() }
    func applicationDidResignActive(_ n: Notification) { Swap.shared.left = .now }
    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { false }
}

struct Root: View {
    @Environment(Model.self) private var model
    @Environment(\.openWindow) private var open
    @Environment(\.openSettings) private var settings
    @AppStorage("welcome.step") private var step = 0
    @State private var welcome = false

    var body: some View {
        Group { if welcome { Welcome { welcome = false }.navigationTitle("").toolbarBackgroundVisibility(.hidden, for: .windowToolbar) } else { main } }
            .onChange(of: model.state?.ready, initial: true) { _, ready in if ready == false || (ready == true && step > 0) { welcome = true } }
            #if DEBUG
            .task { if ProcessInfo.processInfo.environment["ZAYKA_SHOW"] == "settings" { settings() } }
            #endif
            .onAppear { let open = open; (NSApp.delegate as? Delegate)?.openMain = { open(id: "main") } }
            .alert("Не получилось", isPresented: .init(get: { model.alarm != nil && !model.inSettings }, set: { if !$0 { model.alarm = nil } })) {
                Button("Понятно") {}
            } message: { Text(ru(model.alarm ?? "")) }
    }

    private var main: some View {
        NavigationSplitView {
            Sidebar()
        } detail: {
            ZStack { Color.page.ignoresSafeArea(); part }.frame(minWidth: 0, maxWidth: .infinity, minHeight: 0, maxHeight: .infinity)
        }.navigationSplitViewStyle(.balanced).foregroundStyle(Color.ink)
    }

    @ViewBuilder private var part: some View {
            switch model.section ?? .home {
            case .home: Home()
            case .memory: MemoryView()
            case .tasks: TasksView()
            case .groups: GroupsView()
            case .connections: ConnectionsView()
            case .skills: SkillsView()
            case .rights: RightsView()
            case .usage: UsageView()
            }
    }
}

struct Sidebar: View {
    @Environment(Model.self) private var model

    var body: some View {
        @Bindable var model = model
        let mood = model.mood
        ScrollView {
            VStack(alignment: .leading, spacing: 0) {
                item(.home) {
                    HStack(spacing: 10) {
                        Face(size: 36)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(model.state?.name ?? "Зайка").font(.body.weight(.bold)).lineLimit(1)
                            HStack(spacing: 5) {
                                Circle().fill(mood.color).frame(width: 7, height: 7)
                                Text(mood.word).font(.sub).foregroundStyle(Color.soft).lineLimit(1)
                            }
                        }
                    }.padding(.vertical, 7)
                }
                group("Что знает и делает", [.memory, .tasks, .groups])
                group("Настройка", [.connections, .skills, .rights, .usage])
            }.padding(.horizontal, 10)
        }
        .steps(Part.allCases, $model.section)
        .background { LinearGradient(stops: [.init(color: .pair(0xDEE6F8, 0x262E4A), location: 0), .init(color: .pair(0xE9EBF6, 0x222945), location: 0.6), .init(color: .pair(0xF3E9E6, 0x1E2336), location: 1)],
                                     startPoint: .top, endPoint: .bottom).opacity(0.62).ignoresSafeArea() }
        .safeAreaInset(edge: .bottom) {
            SettingsLink { name("Настройки", "gearshape").frame(maxWidth: .infinity, alignment: .leading).frame(height: 30).contentShape(.rect) }.buttonStyle(.plain).padding(.horizontal, 20).padding(.bottom, 10)
        }
        .navigationSplitViewColumnWidth(min: 190, ideal: 216, max: 240)
        .background { Smooth() }
    }

    @ViewBuilder private func group(_ title: String, _ all: [Part]) -> some View {
        Text(title).font(.system(size: 11, weight: .bold)).foregroundStyle(Color.pair(0x50566A, 0xB4BDD6)).padding(.leading, 10).padding(.top, 14).padding(.bottom, 4).accessibilityAddTraits(.isHeader)
        ForEach(all, id: \.self) { s in
            item(s) {
                HStack {
                    name(s.title, s.icon, bold: model.section == s)
                    Spacer(minLength: 4)
                    let bad = s == .tasks ? model.tasks.tasks.filter(\.failed).count : 0
                    if bad > 0 { Text("\(bad)").font(.sub.weight(.medium)).foregroundStyle(Color.warn).accessibilityLabel("Нужно внимание: \(bad)") }
                }.frame(height: 30)
            }
        }
    }

    private func item<V: View>(_ s: Part, @ViewBuilder _ inside: () -> V) -> some View {
        Button { model.section = s } label: {
            inside().padding(.horizontal, 10).frame(maxWidth: .infinity, alignment: .leading)
                .background(model.section == s ? Color.pick : .clear, in: .rect(cornerRadius: 9, style: .continuous)).contentShape(.rect)
        }.buttonStyle(.plain).accessibilityElement(children: .combine).accessibilityAddTraits(model.section == s ? .isSelected : [])
    }

    private func name(_ title: String, _ icon: String, bold: Bool = false) -> some View {
        HStack(spacing: 9) { Image(systemName: icon).font(.system(size: 14)).foregroundStyle(Color.brand).frame(width: 20); Text(title).fontWeight(bold ? .semibold : .regular).foregroundStyle(Color.ink) }
    }
}

/// Боковая колонка сворачивается и разворачивается плавно. Сама система сдвигает соседнюю колонку целиком за край окна,
/// а в последнем кадре резко сжимает. С ограничениями вёрстки сосед с самого начала помещается в окно.
private struct Smooth: NSViewRepresentable {
    func makeNSView(context: Context) -> Probe { Probe() }
    func updateNSView(_ v: Probe, context: Context) {}
    final class Probe: NSView {
        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            var v: NSView? = self
            while let now = v, !(now is NSSplitView) { v = now.superview }
            guard let c = (v as? NSSplitView)?.delegate as? NSSplitViewController else { return }
            c.splitViewItems.first?.collapseBehavior = .useConstraints
        }
    }
}
