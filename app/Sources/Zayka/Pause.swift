import Foundation

/// Понимает, что человек договорил: слова кончились и стало тихо. Чистый счёт без микрофона, поэтому проверяется отдельно.
struct Pause {
    enum Verdict: Equatable { case go, ending(Double), end, quiet, nothing }
    static let hint = 1.5, end = 3.0, noisy = 5.0, silent = 8.0, never = 15.0     // секунды
    private let began: Double
    private var words: Double?, loud: Double, floor: Float = 0.02

    init(_ t: Double) { began = t; loud = t }
    /// Громкость 0…1. Порог идёт за фоном: вентилятор и музыка не считаются речью.
    mutating func level(_ l: Float, _ t: Double) {
        if l > max(0.06, floor * 2.5) { loud = t }
        floor = l < floor ? l : floor + (l - floor) * 0.01
    }
    mutating func text(_ t: Double) { words = t }
    func verdict(_ t: Double) -> Verdict {
        guard let words else { return t - began > Pause.never ? .nothing : t - began > Pause.silent ? .quiet : .go }
        if t - words > Pause.noisy { return .end }
        let still = t - max(words, loud)
        return still >= Pause.end ? .end : still >= Pause.hint ? .ending((Pause.end - still) / (Pause.end - Pause.hint)) : .go
    }
}
