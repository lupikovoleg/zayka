// Вырезает портреты из фона: swift app/cutout.swift ПАПКА_С_PNG app/Resources. Запускать, только когда поменялись картинки.
import CoreImage
import Foundation
import ImageIO
import UniformTypeIdentifiers
import Vision

let from = URL(fileURLWithPath: CommandLine.arguments[1]), to = URL(fileURLWithPath: CommandLine.arguments[2]), side = 1000.0
let context = CIContext()

func cut(_ name: String, mask given: CIImage?) throws -> CIImage {
    let image = CIImage(contentsOf: from.appending(path: "\(name).png"))!
    var mask = given
    if mask == nil {
        let ask = VNGenerateForegroundInstanceMaskRequest(), handler = VNImageRequestHandler(ciImage: image)
        try handler.perform([ask])
        let got = ask.results!.first!
        mask = CIImage(cvPixelBuffer: try got.generateScaledMaskForImage(forInstances: got.allInstances, from: handler))
    }
    let out = image.applyingFilter("CIBlendWithMask", parameters: ["inputBackgroundImageKey": CIImage.empty(), "inputMaskImage": mask!].filter { $0.key != "inputBackgroundImageKey" })
    let small = out.transformed(by: .init(scaleX: side / image.extent.width, y: side / image.extent.height))
    let file = CGImageDestinationCreateWithURL(to.appending(path: "\(name).heic") as CFURL, UTType.heic.identifier as CFString, 1, nil)!
    CGImageDestinationAddImage(file, context.createCGImage(small, from: CGRect(x: 0, y: 0, width: side, height: side), format: .RGBA8, colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!)!,
                               [kCGImageDestinationLossyCompressionQuality: 0.85] as CFDictionary)
    CGImageDestinationFinalize(file)
    return mask!
}
let base = try cut("base", mask: nil)
_ = try cut("blink", mask: base)        // у пары одна маска: иначе при моргании дрожал бы контур
for name in ["side", "down", "listen", "think", "happy"] { _ = try cut(name, mask: nil) }
