// Вторая иконка, с девушкой: swift icon.swift Resources/base.heic Resources/girl.png. Первая, с зайчиком, лежит в Zayka.icon
import AppKit
let side = 1024.0, a = CommandLine.arguments
let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 1024, pixelsHigh: 1024, bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
let tile = NSRect(x: 100, y: 100, width: 824, height: 824), shape = NSBezierPath(roundedRect: tile, xRadius: 186, yRadius: 186)
shape.addClip()
NSGradient(starting: NSColor(srgbRed: 0.33, green: 0.42, blue: 0.68, alpha: 1), ending: NSColor(srgbRed: 0.55, green: 0.63, blue: 0.85, alpha: 1))!.draw(in: tile, angle: 60)
NSImage(contentsOfFile: a[1])!.draw(in: NSRect(x: 512 - 560 - 24, y: 100 - 230, width: 1120, height: 1120))
let small = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 512, pixelsHigh: 512, bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: small); NSGraphicsContext.current!.imageInterpolation = .high
rep.draw(in: NSRect(x: 0, y: 0, width: 512, height: 512))
try! small.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: a[2]))
