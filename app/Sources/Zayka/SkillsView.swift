import SwiftUI

struct SkillsView: View {
    @Environment(Model.self) private var model
    private static let looks = ["memory": ("text.book.closed", "Помню о тебе главное и твои правила"), "history": ("clock.arrow.circlepath", "Нахожу, что вы обсуждали в Claude Code и Codex"),
                                "scout": ("eye", "Замечаю забытое и предлагаю помочь"), "images": ("photo", "Рисую по просьбе через Codex")]
    var body: some View {
        Page {
            Box("Умею", note: model.skills.later ? "Изменения подействуют, как только закончу текущие дела." : "") {
                ForEach(model.skills.skills.filter { Self.looks[$0.name] != nil }) { s in
                    let look = Self.looks[s.name]!
                    Switch(s.title, s.can || s.on ? look.1 : look.1 + ". Нужен вход в Codex", icon: look.0, on: bind(s)).disabled(!s.can && !s.on).help(s.about)
                }
            }
            if !model.skills.learned.isEmpty {
                Box(model.she("Научилась сама", "Научился сам")) { ForEach(model.skills.learned) { s in Switch(s.title, s.about, icon: "sparkle", on: bind(s)) } }
            }
            Box("Чего-то не хватает?", note: "Умение меняет то, как я работаю всегда. То, что нужно по времени, живёт в «Делах».") {
                HStack(spacing: 12) {
                    Face(size: 36, pose: .happy)
                    VStack(alignment: .leading, spacing: 2) { Text("Научить новому"); Text(ru("Попроси словами: «научись следить за посылками». Напишу, проверю и покажу, а включишь ты.")).font(.sub).foregroundStyle(Color.soft) }
                    Spacer(minLength: 8)
                    Button("Написать") { model.openChat() }
                }
            }
        }.navigationTitle("Умения")
    }
    private func bind(_ s: Skill) -> Binding<Bool> { .init(get: { s.on }, set: { model.act("skill", ["name": s.name, "on": $0]) }) }
}
