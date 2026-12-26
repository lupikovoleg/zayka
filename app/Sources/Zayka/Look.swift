import SwiftUI

extension Color {
    init(_ hex: UInt32) { self.init(.sRGB, red: Double(hex >> 16 & 255) / 255, green: Double(hex >> 8 & 255) / 255, blue: Double(hex & 255) / 255) }
    /// Третий и четвёртый цвета для «Увеличить контраст» в настройках Mac.
    static func pair(_ light: UInt32, _ dark: UInt32, _ strong: UInt32? = nil, _ strongDark: UInt32? = nil) -> Color {
        Color(nsColor: NSColor(name: nil) {
            switch $0.bestMatch(from: [.aqua, .darkAqua, .accessibilityHighContrastAqua, .accessibilityHighContrastDarkAqua]) {
            case .darkAqua?: NSColor(Color(dark)); case .accessibilityHighContrastAqua?: NSColor(Color(strong ?? light))
            case .accessibilityHighContrastDarkAqua?: NSColor(Color(strongDark ?? dark)); default: NSColor(Color(light))
            }
        })
    }
    static let brand = pair(0x4662AE, 0x8FA8F0), deep = pair(0x4662AE, 0x5570BE)      // значки и ссылки; заливка кнопок и переключателей
    static let ink = pair(0x1D1D1F, 0xF2F4FA), soft = pair(0x5C5E66, 0xB4BDD6, 0x33353B, 0xE2E7F5), page = pair(0xFFFFFF, 0x1A1E2A), card = pair(0xF5F5F7, 0x232838)
    static let tint = pair(0xE6EBF8, 0x2E3859), pill = pair(0xE7E7EA, 0x3B4050, 0xCDCED4, 0x566080), sep = pair(0xE4E4E7, 0x343949, 0x8A8C94, 0x8D96B0)
    static let pick = Color(nsColor: NSColor(name: nil) { $0.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua ? NSColor(white: 1, alpha: 0.13) : NSColor(srgbRed: 0.118, green: 0.176, blue: 0.373, alpha: 0.13) })
    static let warn = pair(0x9A5200, 0xFFC98A), warnCard = pair(0xFFF1DE, 0x3B3024), red = pair(0xC4271B, 0xFF8A7E)
    static let cream = Color(0xFFEBCF), night = Color(0x243354)
}

extension Font { static let sub = Font.system(size: 12) }

extension ShapeStyle where Self == LinearGradient {
    static var hero: LinearGradient {
        LinearGradient(stops: [.init(color: Color(0x4A5F9C), location: 0), .init(color: Color(0x566BA9), location: 0.38), .init(color: Color(0x6E80BE), location: 0.66),
                               .init(color: Color(0x7D8EC9), location: 1)], startPoint: .leading, endPoint: .trailing)
    }
}

/// Предлог и частица не остаются в конце строки, число не отрывается от своего слова.
func ru(_ text: String) -> String {
    let all = NSRange(text.startIndex..., in: text)
    return Glue.short.stringByReplacingMatches(in: text, range: all, withTemplate: "$1\u{00A0}").replacingOccurrences(of: " —", with: "\u{00A0}—")
}

private enum Glue {
    static let short = try! NSRegularExpression(pattern: #"(?<![\p{L}\d])(\p{L}{1,2}|не|для|без|при|про|над|под|или|что|как|\d+) (?=[\p{L}\d«])"#)
}

func plural(_ n: Int, _ one: String, _ few: String, _ many: String) -> String {
    let word = (11...14).contains(n % 100) ? many : n % 10 == 1 ? one : (2...4).contains(n % 10) ? few : many
    return "\(n)\u{00A0}\(word)"
}

enum Pose: String, CaseIterable { case base, side, down, listen, think, happy }

@MainActor
enum Pictures {
    static private var ready: [Pose: NSImage] = [:]
    static func get(_ p: Pose) -> NSImage {
        if let got = ready[p] { return got }
        let env = ProcessInfo.processInfo.environment["ZAYKA_PICTURES"]
        let url = env.map { URL(fileURLWithPath: "\($0)/\(p.rawValue).heic") } ?? Bundle.main.url(forResource: p.rawValue, withExtension: "heic")
        let image = url.flatMap { NSImage(contentsOf: $0) } ?? NSImage()
        ready[p] = image
        return image
    }
}

/// Живой портрет: спокойная моргает и иногда поглядывает на текст. С «Уменьшить движение» не двигается, в закрытом окне тоже.
struct Portrait: View {
    let pose: Pose
    var alive = true
    @Environment(\.accessibilityReduceMotion) private var still
    @State private var sprite = Sprite()
    @State private var seen = false

    var body: some View {
        let moves = alive && pose == .base && seen && !still
        ZStack {
            if pose == .base, let frame = sprite.now { Image(decorative: frame, scale: 2).resizable().interpolation(.high) }
            else { Image(nsImage: Pictures.get(pose)).resizable().interpolation(.high).id(pose).transition(.opacity) }
        }
        .aspectRatio(1, contentMode: .fit)
        .animation(still ? nil : .easeInOut(duration: 0.16), value: pose)
        .compositingGroup()         // тень снаружи одна на всю картинку: у двух наложенных она удваивалась, и фон темнел
        .background { if alive { Seen(seen: $seen) } }
        .accessibilityHidden(true)
        .task(id: moves) { if moves { await sprite.live() } }
    }
}

/// Готовые кадры. На экране всегда ровно один.
@MainActor @Observable
final class Sprite {
    private(set) var now: CGImage?
    @ObservationIgnored private var ready: [String: CGImage] = [:]
    private static let blink = (1...8).map { String(format: "blink_%02d", $0) }, glance = (1...16).map { String(format: "glance_%02d", $0) }

    nonisolated private static func read(_ name: String) -> CGImage? {
        guard let url = Bundle.main.url(forResource: name, withExtension: "heic", subdirectory: "frames"), let s = CGImageSourceCreateWithURL(url as CFURL, nil) else { return nil }
        return CGImageSourceCreateImageAtIndex(s, 0, [kCGImageSourceShouldCacheImmediately: true] as CFDictionary)
    }

    /// Раскодируем заранее и не на главном потоке, иначе первый кадр запнётся.
    private func load(_ names: [String]) async {
        let need = names.filter { ready[$0] == nil }
        for (n, i) in await Task.detached(operation: { need.compactMap { n in Self.read(n).map { (n, $0) } } }).value { ready[n] = i }
    }

    private func play(_ names: [String]) async throws {
        let clock = ContinuousClock(), start = clock.now
        for (i, n) in names.enumerated() {
            if let image = ready[n] { now = image }
            try await clock.sleep(until: start + .seconds(Double(i + 1) / 30), tolerance: .milliseconds(3))
        }
    }

    /// Жизнь в покое. Отмена задачи возвращает спокойное лицо.
    func live() async {
        await load(["rest_00"] + Self.blink)
        let calm = ready["rest_00"]
        now = calm
        defer { now = calm; ready = [:] }
        do {
            while true {
                for _ in 0..<Int.random(in: 2...4) {
                    try await Task.sleep(for: .seconds(.random(in: 3.5...7)))
                    try await play(Self.blink); now = calm
                }
                await load(Self.glance)
                try await play(Self.glance)
                try await Task.sleep(for: .seconds(.random(in: 1.2...2.4)))
                try await play(Self.glance.dropLast().reversed()); now = calm
                for n in Self.glance { ready[n] = nil }
            }
        } catch {}
    }
}

/// Видно ли окно на самом деле: свёрнутое, закрытое другим окном или на другом столе не считается.
private struct Seen: NSViewRepresentable {
    @Binding var seen: Bool
    func makeNSView(context: Context) -> Probe { let v = Probe(); v.tell = { on in Task { @MainActor in if seen != on { seen = on } } }; return v }
    func updateNSView(_ v: Probe, context: Context) {}
    final class Probe: NSView {
        var tell: ((Bool) -> Void)?
        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            NotificationCenter.default.removeObserver(self)
            if let window { NotificationCenter.default.addObserver(self, selector: #selector(look), name: NSWindow.didChangeOcclusionStateNotification, object: window) }
            look()
        }
        @objc func look() { tell?(window?.occlusionState.contains(.visible) ?? false) }
    }
}

/// Кружок с лицом: голова в картинке стоит чуть выше середины.
struct Face: View {
    var size: CGFloat
    var pose: Pose = .base
    var body: some View {
        Portrait(pose: pose, alive: false)
            .frame(width: size * 1.5, height: size * 1.5).offset(x: size * -0.05, y: size * 0.16)
            .frame(width: size, height: size).background(Color(0x7083BE)).clipShape(.circle)
    }
}

/// Цвета чужих сервисов.
enum Hue {
    case blue, sky, red, black
    var fill: LinearGradient {
        let c: (UInt32, UInt32) = switch self { case .blue: (0x4C8DF5, 0x2566DC); case .sky: (0x4AABE6, 0x1F7FC2); case .red: (0xF0604F, 0xD23A2D); case .black: (0x4A4C55, 0x1E1F25) }
        return LinearGradient(colors: [Color(c.0), Color(c.1)], startPoint: .top, endPoint: .bottom)
    }
}

/// Значок раздела. Цветной только у чужих сервисов. «@codex» значит настоящий значок программы из Resources.
struct Tile: View {
    let icon: String
    var hue: Hue?
    @MainActor private static var arts: [String: NSImage] = [:]
    @MainActor private static func art(_ name: String) -> NSImage {
        if let got = arts[name] { return got }
        let image = Bundle.main.url(forResource: name, withExtension: "png").flatMap { NSImage(contentsOf: $0) } ?? NSImage()
        arts[name] = image
        return image
    }
    var body: some View {
        Group {
            if icon.hasPrefix("@") { Image(nsImage: Self.art(String(icon.dropFirst()))).resizable().interpolation(.high) } else {
                Image(systemName: icon).font(.system(size: 13, weight: .medium)).foregroundStyle(hue == nil ? Color.brand : .white)
                    .frame(width: 26, height: 26).background(hue.map { AnyShapeStyle($0.fill) } ?? AnyShapeStyle(Color.tint))
            }
        }
        .frame(width: 26, height: 26).clipShape(.rect(cornerRadius: 7, style: .continuous)).accessibilityHidden(true)
    }
}

extension ContainerValues { @Entry var inset: CGFloat = 12; @Entry var picked = false }

/// Экран раздела: прокрутка и карточки с одинаковыми полями.
struct Page<Inside: View>: View {
    var lead: CGFloat = 24, top: CGFloat = 8
    @ViewBuilder var inside: Inside
    var body: some View {
        ScrollView { VStack(alignment: .leading, spacing: 16) { inside }.frame(maxWidth: 760, alignment: .leading).padding(EdgeInsets(top: top, leading: lead, bottom: 24, trailing: 24)).frame(maxWidth: .infinity) }
            .buttonStyle(Soft())
    }
}

/// Карточка со строками: линии между ними ставит сама, вровень с текстом.
struct Box<Inside: View>: View {
    var title = "", note = ""
    let inside: Inside
    init(_ title: String = "", note: String = "", @ViewBuilder inside: () -> Inside) { self.title = title; self.note = note; self.inside = inside() }
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if !title.isEmpty { Text(title).font(.body.weight(.bold)).padding(.horizontal, 12).accessibilityAddTraits(.isHeader) }
            VStack(spacing: 0) {
                Group(subviews: inside) { rows in
                    ForEach(rows) { r in
                        r.padding(.horizontal, 12).padding(.vertical, 7).frame(maxWidth: .infinity, alignment: .leading).background(r.containerValues.picked ? Color.tint : .clear)
                        if r.id != rows.last?.id { Rectangle().fill(Color.sep).frame(height: 1).padding(.leading, r.containerValues.inset).padding(.trailing, 12) }
                    }
                }
            }
            .padding(.vertical, 2).background(Color.card).clipShape(.rect(cornerRadius: 12, style: .continuous))
            if !note.isEmpty { Text(ru(note)).font(.sub).foregroundStyle(Color.soft).fixedSize(horizontal: false, vertical: true).padding(.horizontal, 12) }
        }
    }
}

/// Строка списка слева: выбранная залита синим.
struct Pick: View {
    let title: String, about: String
    var on = false, warn = false
    let act: () -> Void
    @State private var over = false
    var body: some View {
        Button(action: act) {
            VStack(alignment: .leading, spacing: 1) {
                Text(title).fontWeight(.medium).lineLimit(2)
                Text(about).font(.sub).lineLimit(1).foregroundStyle(on ? .white.opacity(0.9) : warn ? Color.warn : Color.soft)
            }
            .fixedSize(horizontal: false, vertical: true).foregroundStyle(on ? .white : Color.ink).padding(.horizontal, 12).padding(.vertical, 6).frame(maxWidth: .infinity, alignment: .leading)
            .background(on ? Color.deep : over ? Color.card : .clear, in: .rect(cornerRadius: 9, style: .continuous)).contentShape(.rect)
        }.buttonStyle(.plain).onHover { over = $0 }.accessibilityAddTraits(on ? .isSelected : [])
    }
}

/// Кнопка в строке: серая капсула.
struct Soft: ButtonStyle {
    var danger = false
    @Environment(\.isEnabled) private var on
    @Environment(\.controlSize) private var size
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.fontWeight(.medium).lineLimit(1).foregroundStyle(danger ? Color.red : Color.ink).padding(.horizontal, 12).frame(height: size == .large ? 32 : 24)
            .background(danger ? .clear : Color.pill, in: .capsule).opacity(on ? configuration.isPressed ? 0.6 : 1 : 0.45).contentShape(.capsule)
    }
}
struct Link: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View { configuration.label.fontWeight(.medium).foregroundStyle(Color.brand).opacity(configuration.isPressed ? 0.6 : 1).contentShape(.rect) }
}

/// Выбор из списка в такой же капсуле.
struct Choice<Value: Hashable>: View {
    let title: String
    @Binding var value: Value
    let all: [(Value, String)]
    var body: some View {
        Menu { Picker(title, selection: $value) { ForEach(all, id: \.0) { Text($0.1).tag($0.0) } }.pickerStyle(.inline).labelsHidden() } label: {
            HStack(spacing: 6) { Text(all.first { $0.0 == value }?.1 ?? ""); Image(systemName: "chevron.down").font(.system(size: 9, weight: .semibold)).foregroundStyle(Color.soft) }
        }.menuStyle(.button).buttonStyle(Soft()).menuIndicator(.hidden).fixedSize().accessibilityLabel(title)
    }
}

/// Два положения рядом, выбранное белое.
struct Halves<Value: Hashable>: View {
    let title: String
    @Binding var value: Value
    let all: [(Value, String)]
    var body: some View {
        HStack(spacing: 0) {
            ForEach(all, id: \.0) { v, name in
                Button { value = v } label: {
                    Text(name).fontWeight(.medium).foregroundStyle(Color.ink).padding(.horizontal, 13).frame(height: 22)
                        .background { if v == value { Capsule().fill(Color.pair(0xFFFFFF, 0x5A6178)).shadow(color: .black.opacity(0.16), radius: 1.5, y: 0.5) } }.contentShape(.capsule)
                }.buttonStyle(.plain).accessibilityAddTraits(v == value ? .isSelected : [])
            }
        }.padding(1).background(Color.pill, in: .capsule).accessibilityElement(children: .contain).accessibilityLabel(title)
    }
}

/// Поиск в панели окна. Свой, а не .searchable: тот всегда уезжает к правому краю, на соседнюю колонку.
struct Find: View {
    @Binding var text: String
    @FocusState private var on: Bool
    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: "magnifyingglass").foregroundStyle(Color.soft)
            TextField("Найти", text: $text).textFieldStyle(.plain).focused($on).onExitCommand { text = ""; on = false }
            if !text.isEmpty { Button("Очистить", systemImage: "xmark.circle.fill") { text = "" }.labelStyle(.iconOnly).buttonStyle(.plain).foregroundStyle(Color.soft) }
        }.padding(.horizontal, 8).frame(width: 150).background { Button("") { on = true }.keyboardShortcut("f").opacity(0).accessibilityHidden(true) }
    }
}

/// Значок и кнопка стоят напротив первых двух строк. У длинного текста они остаются сверху, а не съезжают к середине.
private struct Lead: AlignmentID { static func defaultValue(in d: ViewDimensions) -> CGFloat { d.height / 2 } }
extension VerticalAlignment { static let lead = VerticalAlignment(Lead.self) }

/// Список слева от карточки. Подсветка строк отступает от краёв поровну, а прокрутка идёт у самой линии.
struct Shelf<Inside: View>: View {
    var width: CGFloat = 264
    @ViewBuilder var inside: Inside
    var body: some View {
        ScrollView { VStack(alignment: .leading, spacing: 16) { inside }.padding(.horizontal, 12).padding(.top, 8).padding(.bottom, 24).frame(width: width) }.frame(width: width)
    }
}

/// Строка: значок, название, пояснение и что-то справа.
struct Line<Right: View>: View {
    var icon: String?, hue: Hue?
    let title: String
    var about = "", warn = false
    @ViewBuilder var right: Right

    init(_ title: String, _ about: String = "", icon: String? = nil, hue: Hue? = nil, warn: Bool = false, @ViewBuilder right: () -> Right) {
        self.title = title; self.about = about; self.icon = icon; self.hue = hue; self.warn = warn; self.right = right()
    }

    var body: some View {
        HStack(alignment: .lead, spacing: 10) {
            if let icon { Tile(icon: icon, hue: hue) }
            VStack(alignment: .leading, spacing: 1) {
                Text(ru(title)).lineLimit(2)
                if !about.isEmpty { Text(ru(about)).font(.sub).foregroundStyle(warn ? Color.warn : Color.soft).lineLimit(5) }
            }
            .fixedSize(horizontal: false, vertical: true).alignmentGuide(.lead) { min($0.height, 32) / 2 }
            Spacer(minLength: 8)
            right.fixedSize()
        }
        .frame(minHeight: 26).containerValue(\.inset, icon == nil ? 12 : 48)
    }
}
extension Line where Right == EmptyView {
    init(_ title: String, _ about: String = "", icon: String? = nil, hue: Hue? = nil, warn: Bool = false) {
        self.init(title, about, icon: icon, hue: hue, warn: warn) { EmptyView() }
    }
}

/// Строка с переключателем: он всегда у правого края.
struct Switch: View {
    let title: String
    var about = "", icon: String?, hue: Hue?
    @Binding var on: Bool
    init(_ title: String, _ about: String = "", icon: String? = nil, hue: Hue? = nil, on: Binding<Bool>) { self.title = title; self.about = about; self.icon = icon; self.hue = hue; _on = on }
    var body: some View {
        Line(title, about, icon: icon, hue: hue) { Toggle(title, isOn: $on).toggleStyle(.switch).controlSize(.small).labelsHidden() }
    }
}

/// Главная кнопка на синем: кремовая, как на сайте.
struct CreamButton: ButtonStyle {
    @Environment(\.isEnabled) private var on
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.font(.body.weight(.semibold)).foregroundStyle(Color.night).padding(.horizontal, 16).frame(height: 32)
            .background(Color.cream, in: .capsule).opacity(on ? configuration.isPressed ? 0.8 : 1 : 0.5).contentShape(.capsule)
    }
}

enum When {
    private static func make(_ f: String) -> DateFormatter { let d = DateFormatter(); d.locale = Locale(identifier: "ru_RU"); d.dateFormat = f; return d }
    private static let clock = make("H:mm"), day = make("d MMMM"), week = make("EEEE"), far = make("d MMMM yyyy")

    static func time(_ at: Double) -> String { clock.string(from: Date(timeIntervalSince1970: at)) }
    static func date(_ at: Double) -> String {
        let d = Date(timeIntervalSince1970: at), c = Calendar.current
        if c.isDateInToday(d) { return "сегодня" }
        if c.isDateInTomorrow(d) { return "завтра" }
        if c.isDateInYesterday(d) { return "вчера" }
        let days = c.dateComponents([.day], from: c.startOfDay(for: .now), to: c.startOfDay(for: d)).day ?? 0
        if (2...6).contains(days) { return week.string(from: d) }
        return (c.component(.year, from: d) == c.component(.year, from: .now) ? day : far).string(from: d).replacingOccurrences(of: " ", with: "\u{00A0}")
    }
    static func full(_ at: Double) -> String { "\(date(at)), \(time(at))" }
    static func capital(_ s: String) -> String { s.prefix(1).uppercased() + s.dropFirst() }
}

/// Корзина в строке. Отсюда ничего не вернуть, поэтому переспрашивает.
struct Bin: View {
    let what: String
    let act: () -> Void
    @State private var sure = false
    var body: some View {
        Button("Удалить", systemImage: "trash") { sure = true }.labelStyle(.iconOnly).buttonStyle(.plain).foregroundStyle(Color.soft).help("Удалить")
            .confirmationDialog(what, isPresented: $sure) { Button("Удалить", role: .destructive, action: act); Button("Отмена", role: .cancel) {} } message: { Text("Вернуть не получится.") }
    }
}

/// Пока данных нет или нет связи.
struct Waiting: View {
    @Environment(Model.self) private var model
    var body: some View {
        if let why = model.lost { Nothing(pose: .down, title: "Не могу открыть", text: "Записи на месте, но нет связи с программой. \(why)") { Button("Попробовать снова") { model.reload() }.buttonStyle(.glassProminent) } }
        else { ProgressView().controlSize(.small).frame(maxWidth: .infinity, maxHeight: .infinity) }
    }
}

/// Линия между колонками, во всю высоту окна.
struct Split: View { var body: some View { Rectangle().fill(Color.sep).frame(width: 1).ignoresSafeArea().accessibilityHidden(true) } }

/// Колонка справа. Не системный .inspector: он и окно без конца пересчитывают размеры друг друга, и AppKit роняет приложение.
extension View {
    func beside<Side: View>(_ shown: Bool, width: CGFloat, @ViewBuilder _ side: @escaping () -> Side) -> some View { modifier(Beside(shown: shown, width: width, side: side)) }
}
private struct Beside<Side: View>: ViewModifier {
    let shown: Bool, width: CGFloat
    @ViewBuilder let side: () -> Side
    func body(content: Content) -> some View {
        HStack(spacing: 0) {      // без анимации: на ходу строки списка переносились бы и оставались высокими
            content.frame(minWidth: 0, maxWidth: .infinity)
            if shown { HStack(spacing: 0) { Split(); side().frame(width: width) } }
        }
    }
}

extension View {
    /// Строка карточки, которую можно выбрать.
    func picks<V: Hashable>(_ v: V, _ now: Binding<V?>) -> some View {
        contentShape(Rectangle().inset(by: -7)).onTapGesture { now.wrappedValue = v }.containerValue(\.picked, now.wrappedValue == v).containerValue(\.inset, 48)
            .accessibilityAddTraits(now.wrappedValue == v ? [.isButton, .isSelected] : .isButton).accessibilityAction { now.wrappedValue = v }
    }
    /// Стрелки вверх и вниз ходят по списку.
    func steps<V: Hashable>(_ all: [V], _ now: Binding<V?>) -> some View {
        focusable().focusEffectDisabled().onMoveCommand { way in
            guard way == .up || way == .down, !all.isEmpty else { return }
            let i = now.wrappedValue.flatMap { all.firstIndex(of: $0) }
            now.wrappedValue = all[i.map { min(max($0 + (way == .down ? 1 : -1), 0), all.count - 1) } ?? 0]
        }
    }
}

/// Строка, за которой прячется список.
struct Fold: View {
    let title: String
    var about = "", right = ""
    @Binding var open: Bool
    var body: some View {
        Button { open.toggle() } label: {
            Line(title, about) {
                HStack(spacing: 8) { Text(right).font(.sub); Image(systemName: "chevron.right").font(.system(size: 10, weight: .semibold)).rotationEffect(.degrees(open ? 90 : 0)) }.foregroundStyle(Color.soft)
            }.contentShape(Rectangle().inset(by: -7))
        }.buttonStyle(.plain)
    }
}
