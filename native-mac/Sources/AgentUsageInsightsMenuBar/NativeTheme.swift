import AppKit
import SwiftUI

enum NativeTheme {
    static let controlHeight: CGFloat = 36
    static let compactControlHeight: CGFloat = 28
}

enum RunfacetTheme: String, CaseIterable {
    case facet = "Facet", ledger = "Ledger", signal = "Signal", atlas = "Atlas", studio = "Studio"

    func palette(dark: Bool) -> RunfacetPalette {
        switch self {
        case .facet:
            dark
                ? RunfacetPalette(content: 0x171423, window: 0x211c31, soft: 0x312844, text: 0xf2edff, muted: 0xc7bbdf, border: 0x4a3e60, link: 0xc7afff, accent: 0x7046c8, radius: 18, spacing: 24, dark: true)
                : RunfacetPalette(content: 0xf3f2fa, window: 0xfdfdfe, soft: 0xe9e2fb, text: 0x211d35, muted: 0x534e69, border: 0xd9d3e8, link: 0x4b32ad, accent: 0x5736b6, radius: 18, spacing: 24)
        case .ledger:
            dark
                ? RunfacetPalette(content: 0x201a15, window: 0x2d241b, soft: 0x403124, text: 0xf8eede, muted: 0xd6c4ad, border: 0x605041, link: 0xeec297, accent: 0x8c542d, radius: 8, spacing: 26, dark: true)
                : RunfacetPalette(content: 0xf5efe5, window: 0xfffaf1, soft: 0xefe2cb, text: 0x302417, muted: 0x635446, border: 0xd9cab4, link: 0x704426, accent: 0x794827, radius: 8, spacing: 26)
        case .signal:
            dark
                ? RunfacetPalette(content: 0x111923, window: 0x192432, soft: 0x27394d, text: 0xeff6ff, muted: 0xb8cbe1, border: 0x465b73, link: 0xa9cdff, accent: 0x2162ac, radius: 5, spacing: 20, dark: true)
                : RunfacetPalette(content: 0xeaf0f6, window: 0xf8fbff, soft: 0xdce8f5, text: 0x141f30, muted: 0x485c73, border: 0xc9d7e6, link: 0x174f9d, accent: 0x1555a5, radius: 5, spacing: 20)
        case .atlas:
            dark
                ? RunfacetPalette(content: 0x101f1c, window: 0x182d29, soft: 0x254139, text: 0xeaf7f2, muted: 0xb3d2c8, border: 0x3c6157, link: 0x8ee0c7, accent: 0x156f5b, radius: 12, spacing: 22, dark: true)
                : RunfacetPalette(content: 0xeaf3ef, window: 0xf9fdfa, soft: 0xd9ebe4, text: 0x142e27, muted: 0x425e55, border: 0xc2dad1, link: 0x1c5c4c, accent: 0x136553, radius: 12, spacing: 22)
        case .studio:
            dark
                ? RunfacetPalette(content: 0x221823, window: 0x311f33, soft: 0x48304a, text: 0xfbedf7, muted: 0xdfbfda, border: 0x674867, link: 0xf0b3e3, accent: 0x964583, radius: 22, spacing: 28, dark: true)
                : RunfacetPalette(content: 0xf6eef4, window: 0xfffaff, soft: 0xf2deeb, text: 0x362439, muted: 0x695468, border: 0xe5cfe1, link: 0x753d70, accent: 0x843e7a, radius: 22, spacing: 28)
        }
    }

    var headingDesign: Font.Design { self == .ledger ? .serif : .default }
}

enum RunfacetAppearance: String, CaseIterable {
    case system = "System", light = "Light", dark = "Dark"

    var colorScheme: ColorScheme? {
        switch self {
        case .system: nil
        case .light: .light
        case .dark: .dark
        }
    }
}

struct RunfacetDisplay: DynamicProperty {
    @AppStorage("runfacet.full.theme") var theme = RunfacetTheme.facet
    @AppStorage("runfacet.full.appearance") var appearance = RunfacetAppearance.system
    @Environment(\.colorScheme) private var inheritedScheme

    var palette: RunfacetPalette {
        theme.palette(dark: (appearance.colorScheme ?? inheritedScheme) == .dark)
    }

    @MainActor
    func applyAppearance(to window: NSWindow) {
        // Clear the window override when System is selected so AppKit resumes appearance inheritance.
        let name = appearance.colorScheme.map { $0 == .dark ? NSAppearance.Name.darkAqua : .aqua }
        if window.appearance?.name != name {
            window.appearance = name.flatMap { NSAppearance(named: $0) }
        }
    }
}

struct RunfacetPalette {
    let content: Color
    let window: Color
    let soft: Color
    let text: Color
    let muted: Color
    let border: Color
    let link: Color
    let accent: Color
    let radius: CGFloat
    let spacing: CGFloat
    let dark: Bool

    init(content: UInt32, window: UInt32, soft: UInt32, text: UInt32, muted: UInt32,
         border: UInt32, link: UInt32, accent: UInt32, radius: CGFloat, spacing: CGFloat, dark: Bool = false) {
        self.content = Self.color(content)
        self.window = Self.color(window)
        self.soft = Self.color(soft)
        self.text = Self.color(text)
        self.muted = Self.color(muted)
        self.border = Self.color(border)
        self.link = Self.color(link)
        self.accent = Self.color(accent)
        self.radius = radius
        self.spacing = spacing
        self.dark = dark
    }

    private static func color(_ value: UInt32) -> Color {
        Color(red: Double(value >> 16) / 255, green: Double((value >> 8) & 255) / 255, blue: Double(value & 255) / 255)
    }

    static let compact = RunfacetPalette(content: 0x171b22, window: 0x131313, soft: 0x232833,
                                       text: 0xe5e2e1, muted: 0xc2c6d8, border: 0x2b313b,
                                       link: 0x8fb3ff, accent: 0x0066ff, radius: 14, spacing: 24, dark: true)
}

private struct RunfacetPaletteKey: EnvironmentKey {
    static let defaultValue = RunfacetPalette.compact
}

extension EnvironmentValues {
    var runfacetPalette: RunfacetPalette {
        get { self[RunfacetPaletteKey.self] }
        set { self[RunfacetPaletteKey.self] = newValue }
    }
}

struct RunfacetGroupBoxStyle: GroupBoxStyle {
    @Environment(\.runfacetPalette) private var palette

    func makeBody(configuration: Configuration) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            configuration.label.font(.headline)
            configuration.content
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(palette.window, in: RoundedRectangle(cornerRadius: palette.radius))
        .overlay {
            RoundedRectangle(cornerRadius: palette.radius).strokeBorder(palette.border)
                .allowsHitTesting(false)
        }
    }
}

struct NativeChoiceMenu: View {
    @Environment(\.runfacetPalette) private var palette
    let title: String
    @Binding var selection: String
    let options: [(String, String)]
    var compact = false
    var showsTitle = false
    var disabledOptions: Set<String> = []
    @Environment(\.isFocused) private var focused

    private var selectedLabel: String {
        options.first { $0.0 == selection }?.1 ?? selection
    }

    var body: some View {
        Menu {
            ForEach(options, id: \.0) { option in
                Button { selection = option.0 } label: {
                    if selection == option.0 { Label(option.1, systemImage: "checkmark") }
                    else { Text(option.1) }
                }
                .disabled(disabledOptions.contains(option.0))
            }
        } label: {
            HStack(spacing: 6) {
                if showsTitle { Text(title).foregroundStyle(palette.muted) }
                Text(selectedLabel).lineLimit(1)
                Spacer(minLength: 0)
                Image(systemName: "chevron.down").font(.system(size: 10, weight: .semibold))
                    .accessibilityHidden(true)
            }
            .font(.system(size: 13))
            .foregroundStyle(palette.text)
            .padding(.horizontal, compact ? 8 : 12)
            .frame(maxWidth: .infinity, minHeight: compact ? NativeTheme.compactControlHeight : NativeTheme.controlHeight)
            .background(palette.content, in: RoundedRectangle(cornerRadius: palette.radius / 2))
            .overlay(RoundedRectangle(cornerRadius: palette.radius / 2).stroke(focused ? palette.link : palette.border, lineWidth: focused ? 2 : 1))
            .contentShape(.interaction, Rectangle())
        }.menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden)
            .accessibilityLabel(title).accessibilityValue(selectedLabel)
    }
}

struct NativeActionButtonStyle: ButtonStyle {
    @Environment(\.runfacetPalette) private var palette
    var primary = false
    var compact = false
    @Environment(\.isEnabled) private var enabled
    @Environment(\.isFocused) private var focused

    func makeBody(configuration: Configuration) -> some View {
        let size = compact ? NativeTheme.compactControlHeight : NativeTheme.controlHeight
        return configuration.label.font(.system(size: 13, weight: .semibold))
            .foregroundStyle(enabled ? (primary ? Color.white : palette.text) : palette.muted)
            .padding(.horizontal, compact ? 9 : 0)
            .frame(minWidth: size, maxWidth: compact ? nil : .infinity, minHeight: size)
            .background((primary ? palette.accent : palette.soft).opacity(configuration.isPressed ? 0.75 : enabled ? 1 : 0.5), in: RoundedRectangle(cornerRadius: palette.radius / 2))
            .overlay(RoundedRectangle(cornerRadius: palette.radius / 2).stroke(focused ? palette.link : palette.border, lineWidth: focused ? 2 : 1))
            .contentShape(.interaction, Rectangle())
    }
}

struct NativeSearchField: View {
    @Environment(\.runfacetPalette) private var palette
    let placeholder: String
    @Binding var text: String
    @FocusState private var focused: Bool

    var body: some View {
        TextField(placeholder, text: $text)
            .textFieldStyle(.plain)
            .font(.system(size: 13))
            .padding(.horizontal, 9)
            .frame(minHeight: NativeTheme.compactControlHeight)
            .background(palette.content, in: RoundedRectangle(cornerRadius: palette.radius / 2))
            .overlay(RoundedRectangle(cornerRadius: palette.radius / 2).stroke(focused ? palette.link : palette.border, lineWidth: focused ? 2 : 1))
            .focused($focused)
    }
}
