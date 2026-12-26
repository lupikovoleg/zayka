#if DEBUG
import AppKit
import SwiftUI

/// Съёмочная площадка для проверки вёрстки: окно на цветном фоне и в активном виде, но чужое окно при этом остаётся активным.
@MainActor
enum Stage {
    static var back: NSWindow?
    static func set() {
        let yes: @convention(block) (AnyObject) -> Bool = { _ in true }
        for name in ["_hasActiveAppearance", "_hasKeyAppearance", "_hasMainAppearance", "hasKeyAppearance", "hasMainAppearance", "isMainWindow", "isKeyWindow", "_hasActiveControls"] {
            if let m = class_getInstanceMethod(NSWindow.self, Selector(name)) { method_setImplementation(m, imp_implementationWithBlock(yes)) }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.3) {
            guard let w = NSApp.windows.first(where: { $0.canBecomeMain }), let s = NSScreen.screens.first else { return }
            let r = w.frame.insetBy(dx: -44, dy: -40).intersection(s.visibleFrame)
            let b = NSWindow(contentRect: r, styleMask: .borderless, backing: .buffered, defer: false)
            b.contentView = NSHostingView(rootView: LinearGradient(colors: [Color(0xA9BAE8), Color(0x6F87C6), Color(0xE8CDBB)], startPoint: .topTrailing, endPoint: .bottomLeading))
            b.level = .floating; w.level = .floating; b.ignoresMouseEvents = true
            b.orderFrontRegardless(); w.orderFrontRegardless(); w.display(); back = b
            print("STAGE \(Int(r.minX)),\(Int(s.frame.height - r.maxY)),\(Int(r.width)),\(Int(r.height))"); fflush(stdout)
        }
    }
}
#endif
