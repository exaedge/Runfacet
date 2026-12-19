import AppKit

@main
struct RenderRunfacetIcon {
    static func main() throws {
        guard CommandLine.arguments.count == 2 else {
            throw CocoaError(.fileWriteInvalidFileName)
        }
        let directory = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
        for points in [16, 32, 128, 256, 512] {
            for scale in [1, 2] {
                let pixels = points * scale
                let image = NSImage(size: NSSize(width: pixels, height: pixels), flipped: true) { _ in
                    NSGraphicsContext.saveGraphicsState()
                    let transform = NSAffineTransform()
                    transform.scale(by: CGFloat(pixels) / 48)
                    transform.concat()
                    RunfacetBrand.drawAppIcon()
                    NSGraphicsContext.restoreGraphicsState()
                    return true
                }
                guard let tiff = image.tiffRepresentation,
                      let bitmap = NSBitmapImageRep(data: tiff),
                      bitmap.pixelsWide == pixels, bitmap.pixelsHigh == pixels,
                      let png = bitmap.representation(using: .png, properties: [:]) else {
                    throw CocoaError(.fileWriteUnknown)
                }
                let suffix = scale == 2 ? "@2x" : ""
                try png.write(to: directory.appendingPathComponent("icon_\(points)x\(points)\(suffix).png"))
            }
        }
    }
}
