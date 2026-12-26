import SwiftUI

/// Время в такой же капсуле, как и остальные кнопки: набрать цифрами или подвинуть стрелками.
struct Hour: View {
    @Binding var at: Date
    @State private var text = ""
    @FocusState private var on: Bool
    var body: some View {
        TextField("Время", text: $text).textFieldStyle(.plain).multilineTextAlignment(.center).monospacedDigit().fontWeight(.medium).focused($on)
            .frame(width: 44).padding(.horizontal, 6).frame(height: 24).background(Color.pill, in: .capsule)
            .overlay { if on { Capsule().strokeBorder(Color.brand, lineWidth: 1.5) } }
            .onAppear(perform: show).onChange(of: at) { if !on { show() } }.onChange(of: on) { if !on { read() } }
            .onSubmit(read).onKeyPress(.upArrow) { move(5) }.onKeyPress(.downArrow) { move(-5) }
            .help("Стрелки вверх и вниз двигают на 5 минут")
    }
    private func show() { text = at.formatted(.dateTime.hour(.twoDigits(amPM: .omitted)).minute(.twoDigits).locale(Locale(identifier: "ru_RU"))) }
    private func read() {
        let d = text.split { !$0.isNumber }.map(String.init), one = d.first ?? ""
        let h = d.count > 1 ? Int(one) : one.count > 2 ? Int(one.dropLast(2)) : Int(one), m = d.count > 1 ? Int(d[1]) : one.count > 2 ? Int(one.suffix(2)) : 0
        if let h, let m, (0..<24).contains(h), (0..<60).contains(m), let new = Calendar.current.date(bySettingHour: h, minute: m, second: 0, of: at) { at = new }
        show()
    }
    private func move(_ by: Int) -> KeyPress.Result {
        read()
        let all = Calendar.current.component(.hour, from: at) * 60 + Calendar.current.component(.minute, from: at), t = (all + by + 1440) % 1440
        if let new = Calendar.current.date(bySettingHour: t / 60, minute: t % 60, second: 0, of: at) { at = new }
        show(); return .handled
    }
}

/// День и время: день выбирают в календаре, время набирают. Системный выбор даты на Mac остался в старом виде.
struct DayTime: View {
    @Binding var at: Date
    @State private var open = false
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Button { open.toggle() } label: { HStack(spacing: 6) { Image(systemName: "calendar").foregroundStyle(Color.brand); Text(When.capital(When.date(at.timeIntervalSince1970))) } }
                    .buttonStyle(Soft()).popover(isPresented: $open, arrowEdge: .bottom) { Month(at: $at) { open = false } }
                Hour(at: $at)
            }
            if at < .now { Text("Это время уже прошло").font(.sub).foregroundStyle(Color.warn) }
        }
    }
}

struct Month: View {
    @Binding var at: Date
    let done: () -> Void
    @State private var shown: Date
    private static let cal: Calendar = { var c = Calendar(identifier: .gregorian); c.locale = Locale(identifier: "ru_RU"); c.firstWeekday = 2; return c }()
    private static let ru = Locale(identifier: "ru_RU")

    init(at: Binding<Date>, done: @escaping () -> Void) {
        _at = at; self.done = done
        _shown = State(initialValue: Month.cal.dateInterval(of: .month, for: max(at.wrappedValue, .now))!.start)
    }

    var body: some View {
        let cal = Month.cal, today = cal.startOfDay(for: .now)
        let skip = (cal.component(.weekday, from: shown) + 5) % 7, count = cal.range(of: .day, in: .month, for: shown)!.count
        VStack(spacing: 10) {
            HStack(spacing: 4) {
                Text(When.capital(shown.formatted(.dateTime.month(.wide).year().locale(Month.ru)))).font(.headline)
                Spacer()
                turn("Прошлый месяц", "chevron.left", -1).disabled(shown <= today)
                turn("Следующий месяц", "chevron.right", 1)
            }.padding(.horizontal, 6)
            LazyVGrid(columns: Array(repeating: GridItem(.fixed(32), spacing: 2), count: 7), spacing: 2) {
                ForEach(["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"], id: \.self) { Text($0).font(.system(size: 11, weight: .medium)).foregroundStyle(Color.soft).frame(height: 20).accessibilityHidden(true) }
                ForEach(0..<skip, id: \.self) { i in Color.clear.frame(height: 32).id("пусто\(i)") }
                ForEach(1...count, id: \.self) { d in
                    let day = cal.date(byAdding: .day, value: d - 1, to: shown)!, on = cal.isDate(day, inSameDayAs: at), now = day == today
                    Button { pick(day) } label: {
                        Text("\(d)").monospacedDigit().fontWeight(on || now ? .semibold : .regular).foregroundStyle(on ? .white : now ? Color.brand : Color.ink)
                            .frame(width: 32, height: 32).background(on ? Color.deep : .clear, in: .circle).contentShape(.circle)
                    }.buttonStyle(.plain).disabled(day < today).opacity(day < today ? 0.35 : 1)
                        .accessibilityLabel(day.formatted(.dateTime.day().month(.wide).year().weekday(.wide).locale(Month.ru))).accessibilityAddTraits(on ? .isSelected : [])
                }
            }
        }.padding(12).frame(width: 262)
    }

    private func turn(_ name: String, _ icon: String, _ by: Int) -> some View {
        Button(name, systemImage: icon) { shown = Month.cal.date(byAdding: .month, value: by, to: shown)! }.labelStyle(.iconOnly).buttonStyle(.borderless).frame(width: 26, height: 26)
    }
    private func pick(_ day: Date) {
        let t = Month.cal.dateComponents([.hour, .minute], from: at)
        at = Month.cal.date(bySettingHour: t.hour ?? 9, minute: t.minute ?? 0, second: 0, of: day) ?? day
        done()
    }
}
