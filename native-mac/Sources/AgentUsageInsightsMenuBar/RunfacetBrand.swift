import AppKit

enum RunfacetBrand {
    static let name = "Runfacet"
    static let tagline = "See where your tokens go."
    static let website: URL? = nil
    static let developerWebsite = URL(string: "https://exaedge.ai/")!

    static let logo = NSImage(size: NSSize(width: 48, height: 48), flipped: true) { _ in
        drawAppIcon()
        return true
    }

    static let menuBarIcon: NSImage = {
        let image = NSImage(size: NSSize(width: 18, height: 18), flipped: true) { _ in
            NSColor.black.setFill()
            NSGraphicsContext.saveGraphicsState()
            let transform = NSAffineTransform()
            transform.translateX(by: -4.92, yBy: -4.64)
            transform.scale(by: 0.58)
            transform.concat()
            drawIconMark()
            NSGraphicsContext.restoreGraphicsState()
            return true
        }
        image.isTemplate = true
        return image
    }()

    static func drawAppIcon() {
        let tile = NSRect(x: 4, y: 4, width: 40, height: 40)
        let outline = NSBezierPath(roundedRect: tile, xRadius: 10, yRadius: 10)
        NSColor(srgbRed: 33 / 255, green: 23 / 255, blue: 49 / 255, alpha: 1).setFill()
        outline.fill()
        NSColor(srgbRed: 170 / 255, green: 146 / 255, blue: 1, alpha: 1).setFill()
        drawIconMark()
    }

    // Match the four shapes in frontend/public/favicon.svg.
    private static func drawIconMark() {
        let bars = [
            NSRect(x: 11, y: 18.5, width: 8, height: 17),
            NSRect(x: 20, y: 11.5, width: 8, height: 24),
            NSRect(x: 29.5, y: 25, width: 7.5, height: 10.5),
        ]
        for bar in bars {
            let radius = bar.width / 2
            NSBezierPath(roundedRect: bar, xRadius: radius, yRadius: radius).fill()
        }
        NSBezierPath(ovalIn: NSRect(x: 29.75, y: 17, width: 7, height: 7)).fill()
    }
}
