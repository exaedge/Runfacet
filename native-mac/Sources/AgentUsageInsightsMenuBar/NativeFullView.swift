import SwiftUI
import Charts
import AppKit

private struct ConversationRowBackground: NSViewRepresentable {
    var alternate: Bool

    func makeNSView(context: Context) -> RowBackgroundView { RowBackgroundView() }

    func updateNSView(_ view: RowBackgroundView, context: Context) {
        view.color = NSColor.alternatingContentBackgroundColors[alternate ? 1 : 0]
        view.applyColor()
    }

    final class RowBackgroundView: NSView {
        var color: NSColor = .controlBackgroundColor

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            applyColor()
        }

        func applyColor() {
            // Paint the real row so the table's empty area stays solid.
            var ancestor = superview
            while let view = ancestor {
                if let row = view as? NSTableRowView {
                    row.backgroundColor = color
                    return
                }
                ancestor = view.superview
            }
        }
    }
}

func fullTimelineGridLineTarget(forHeight height: CGFloat) -> Int {
    min(16, max(4, Int(height / 64)))
}

func fullTokenAxisLabel(_ value: Double) -> String {
    fullTokenAxisLabel(value, region: Locale(identifier: "en_US"))
}

func fullTokenAxisLabel(_ value: Double, region: Locale) -> String {
    // Automatic ticks can be close together. Retain their precision in compact notation.
    let (scaled, suffix) = fullTokenScale(value)
    return scaled.formatted(.number.precision(.significantDigits(1...17)).locale(region)) + suffix
}

func fullTokenScale(_ value: Double) -> (Double, String) {
    for (unit, suffix) in [(1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")] where abs(value) >= unit {
        return (value / unit, suffix)
    }
    return (value, "")
}

private enum FullDates {
    static let utc: ISO8601DateFormatter = ISO8601DateFormatter()
    static let day = Date.FormatStyle().month(.abbreviated).day().locale(Locale(identifier: "en_US"))
}

enum FullClock: String {
    case twentyFourHour, twelveHour

    func locale(for region: Locale) -> Locale {
        var components = Locale.Components(locale: region)
        components.hourCycle = self == .twentyFourHour ? .zeroToTwentyThree : .oneToTwelve
        return Locale(components: components)
    }

    func format(_ date: Date, in timeZone: TimeZone, region: Locale, includeDate: Bool) -> String {
        date.formatted(Date.FormatStyle(date: includeDate ? .abbreviated : .omitted,
                                        time: .shortened, locale: locale(for: region), timeZone: timeZone))
    }
}

enum FullRegionalFormat: String {
    case system, us, japan, vietnam

    var locale: Locale {
        switch self {
        case .system: return .autoupdatingCurrent
        case .us: return Locale(identifier: "en_US")
        case .japan: return Locale(identifier: "ja_JP")
        case .vietnam: return Locale(identifier: "vi_VN")
        }
    }
}

enum FullTimeZone: String {
    case local, utc, tokyo, hoChiMinh

    var timeZone: TimeZone {
        switch self {
        case .local: return .autoupdatingCurrent
        case .utc: return .gmt
        case .tokyo: return TimeZone(identifier: "Asia/Tokyo") ?? .gmt
        case .hoChiMinh: return TimeZone(identifier: "Asia/Ho_Chi_Minh") ?? .gmt
        }
    }

    var label: String {
        switch self {
        case .local: return "System local"
        case .utc: return "UTC"
        case .tokyo: return "Tokyo (JST)"
        case .hoChiMinh: return "Ho Chi Minh City (ICT)"
        }
    }
}

enum FullLanguage: String {
    case system, en, ja, vi

    static func preferred(in preferredLanguages: [String]) -> Self {
        for identifier in preferredLanguages {
            if let code = Locale(identifier: identifier).language.languageCode?.identifier,
               let supported = Self(rawValue: code), supported != .system {
                return supported
            }
        }
        return .en
    }

    private var resolved: Self { self == .system ? Self.preferred(in: Locale.preferredLanguages) : self }
    var locale: Locale { Locale(identifier: resolved.rawValue) }

    private static let translations: [Self: Bundle] = Dictionary(uniqueKeysWithValues: [Self.en, .ja, .vi].compactMap { language in
        guard let url = Bundle.main.url(forResource: language.rawValue, withExtension: "lproj"),
              let bundle = Bundle(url: url) else { return nil }
        return (language, bundle)
    })

    func text(_ key: String) -> String {
        Self.translations[resolved]?.localizedString(forKey: key, value: key, table: nil) ?? key
    }

    func accountLabel(_ choice: ClaudeAccounts.Choice) -> String {
        choice.id == "unassigned" ? text("Unassigned") : choice.label
    }

    func localized(_ key: LocalizedStringKey) -> Text {
        Text(key, bundle: Self.translations[resolved])
    }
}

func fullLocalDateTime(_ value: String, clock: FullClock = .twentyFourHour,
                       timeZone: TimeZone = .autoupdatingCurrent, region: Locale = Locale(identifier: "en_US"),
                       includeZone: Bool = false) -> String {
    guard let date = fullParseDate(value) else { return "Unavailable" }
    let local = clock.format(date, in: timeZone, region: region, includeDate: true)
    let zone: String
    switch timeZone.identifier {
    case "Asia/Tokyo", "Japan": zone = "JST"
    case "Asia/Ho_Chi_Minh", "Asia/Saigon": zone = "ICT"
    case "GMT", "UTC": zone = "UTC"
    default: zone = timeZone.abbreviation(for: date) ?? timeZone.identifier
    }
    return includeZone ? "\(local) \(zone)" : local
}

func fullBucketLabel(_ minutes: Int) -> String {
    guard minutes >= 60 else { return "\(minutes)m" }
    let remainder = minutes % 60
    return remainder == 0 ? "\(minutes / 60)h" : "\(minutes / 60)h \(remainder)m"
}

func fullUTCTime(_ value: String) -> String {
    guard let date = fullParseDate(value) else { return "Unavailable" }
    return FullDates.utc.string(from: date).dropLast().replacingOccurrences(of: "T", with: " ")
}

func fullParseDate(_ value: String) -> Date? {
    FullDates.utc.date(from: value) ?? ISO8601DateFormatter.withFractionalFull.date(from: value)
}

func fullTimelineAxisLabels(_ points: [FullPoint], calendar: Calendar = .autoupdatingCurrent,
                            clock: FullClock = .twentyFourHour, region: Locale = Locale(identifier: "en_US")) -> [Date: String] {
    let stride = max(1, (points.count + 15) / 16)
    var utcDay = FullDates.day
    utcDay.timeZone = .gmt
    utcDay.locale = region
    var labels: [Date: String] = [:]
    var previousDay: Date?
    for (index, point) in points.enumerated() {
        let date = point.date
        guard date != .distantPast else { continue }
        let hasTime = point.bucket.contains("T")
        let day = calendar.startOfDay(for: date)
        let firstOfDay = day != previousDay
        previousDay = day
        guard index % stride == 0 || index == points.count - 1 || (hasTime && firstOfDay) else { continue }
        var label = hasTime ? clock.format(date, in: calendar.timeZone, region: region, includeDate: false) : date.formatted(utcDay)
        if hasTime && firstOfDay {
            var localDay = utcDay
            localDay.timeZone = calendar.timeZone
            label += "\n" + date.formatted(localDay)
        }
        labels[date] = label
    }
    return labels
}

func fullSidebarWidth(_ desired: Double, windowWidth: CGFloat) -> CGFloat {
    let minimum: CGFloat = 156
    let maximum = windowWidth > 0 ? min(320, max(minimum, windowWidth - 815)) : 320
    return min(maximum, max(minimum, desired))
}

struct NativeFullView: View {
    @ObservedObject var model: NativeFullModel
    @ObservedObject var coordinator: UsageCoordinator
    var switchToCompact: (() -> Void)? = nil
    var toggleFullScreen: (() -> Void)? = nil
    var titlebarInset: CGFloat = 0
    private var display = RunfacetDisplay()
    @AppStorage("runfacet.full.timeline-height") private var savedTimelineHeight = 320.0
    @State private var timelineDrag: CGFloat = 0
    private var palette: RunfacetPalette { display.palette }

    @State private var hookSetupExpanded = false
    @State private var drawerOpen = false
    @State private var collapsedConversationGroups: Set<String> = []
    @State private var activitySelection: [FullActivityResolution: String] = [:]
    @StateObject private var usageLimits = NativeCodexUsageLimitsModel()
    @State private var windowWidth: CGFloat = 0
    @State private var choosingClaudeAccount = false
    @GestureState private var sidebarDrag: CGFloat = 0
    @AppStorage("runfacet.full.sidebar-width") private var savedSidebarWidth = 180.0
    @AppStorage("runfacet.full.sidebar-hidden") private var sidebarHidden = false
    @AppStorage("runfacet.full.clock") private var clock = FullClock.twentyFourHour
    @AppStorage("runfacet.full.region") private var region = FullRegionalFormat.system
    @AppStorage("runfacet.full.time-zone") private var timeZone = FullTimeZone.local
    @AppStorage("runfacet.full.language") private var language = FullLanguage.system
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @FocusState private var conversationTableFocused: Bool
    @FocusState private var focusedNavigation: String?
    @State private var hoveredNavigation: String?

    var body: some View {
        HStack(spacing: 0) {
            sidebarPane
            Divider()
            VStack(alignment: .leading, spacing: 12) {
                if !["About", "FAQ"].contains(model.destination) {
                    header
                    if model.destination == "Overview" {
                        overviewControls
                    }
                    Divider()
                }
                if model.destination == "Tasks", let reason = model.allUnavailable {
                    HStack {
                        Text(language.text(reason)).foregroundStyle(.orange)
                        Button(language.text("Return to paged view")) { model.change { $0.rows_mode = .paged } }
                            .buttonStyle(NativeActionButtonStyle(compact: true))
                    }.font(.callout)
                }
                if model.destination == "Overview", coordinator.managedHook != nil, !model.isClaude {
                    NativeOnboardingCard(coordinator: coordinator, onHelp: { model.showAbout(.faq) },
                                         onConversations: { model.destination = "Tasks" }, hasSnapshot: model.snapshot != nil)
                }
                if model.destination == "About" {
                    VStack(alignment: .leading, spacing: 12) {
                        NativeAboutTabs(selection: $model.aboutSection, language: language)
                        switch model.aboutSection {
                        case .about: NativeAboutView(openFAQ: { model.showAbout(.faq) })
                        case .faq, .releaseNotes:
                            NativeHelpView(section: model.aboutSection, language: language)
                                .id(model.aboutSection)
                        }
                    }
                }
                else if model.destination == "FAQ" {
                    NativeHelpView(section: .faq, language: language)
                }
                else if model.destination == "Activity" {
                    NativeFullActivityView(model: model, resolution: $model.activityResolution, selection: $activitySelection,
                                           usageLimits: usageLimits,
                                           clock: clock, timeZone: timeZone.timeZone, region: region.locale, language: language)
                }
                else if model.destination == "Settings" {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 18) {
                            if !model.isClaude {
                                GroupBox { dataSourceSettings }
                                GroupBox { NativeDataPrivacy(coordinator: coordinator, showHelp: { model.showAbout(.faq) }) }
                            }
                            GroupBox { displaySettings }
                            if !model.isClaude {
                                GroupBox { startupViewSettings }
                            }
                            GroupBox {
                                NativePricingReadOnlyView(profile: model.snapshot?.pricing_profile, region: region.locale,
                                                          showsWebEditingGuidance: !model.isClaude && !coordinator.isCollectionMode && coordinator.managedHook == nil,
                                                          updater: model.isClaude || (coordinator.managedHook != nil && model.dataSource != .sessionLogs) ? coordinator.pricingUpdater : nil)
                            }
                        }.padding(.trailing, nativeScrollbarInset)
                    }
                }
                else if model.destination == "Overview", coordinator.managedHook != nil, !model.isClaude, model.snapshot == nil { Spacer() }
                else if let value = model.snapshot {
                    let breakdown = value.breakdownDimension(preferred: model.query.breakdown)
                    let truncated = value.breakdownTruncated(for: breakdown)
                    if (model.destination == "Overview" || model.destination == "Tasks") &&
                        (value.paging.children_omitted > 0 || value.paging.inventories_truncated || truncated) {
                        language.localized("Partial display · \(value.paging.children_omitted) SUB rows omitted · inventories \(language.text(value.paging.inventories_truncated ? "truncated to 256 each" : "available")) · breakdown \(language.text(truncated ? "truncated to 256" : "available"))")
                            .font(.caption).foregroundStyle(.orange)
                    }
                    switch model.destination {
                    case "Tasks": tasks(value)
                    case "Diagnostics" where model.isClaude:
                        claudeDiagnostics(value)
                    case "Diagnostics": NativeDiagnosticsView(value:value,viewIncomplete:{ model.viewIncomplete() },openPricing:{ model.destination="Settings" })
                    default: overview(value)
                    }
                } else {
                    Spacer()
                    if model.pending || coordinator.refreshing { ProgressView(language.text("Reading usage data…")) }
                    language.localized(LocalizedStringKey(!model.isClaude && coordinator.isCollectionMode ? "No snapshot yet. Choose Sources in Compact, then Refresh." : "Saved snapshot unavailable. Refresh to try again."))
                        .foregroundStyle(palette.muted)
                    Spacer()
                }
                if !model.isClaude && coordinator.isCollectionMode && ["Settings", "Diagnostics", "About"].contains(model.destination) {
                    Divider()
                    language.localized("Selected sources remain read-only · Partial metadata coverage · Manage sources in Compact")
                        .font(.caption).foregroundStyle(palette.muted).textSelection(.enabled)
                }
            }.padding(palette.spacing)
                .padding(.top, max(0, titlebarInset + 6 - palette.spacing))
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                .overlay(alignment: .top) {
                    if titlebarInset > 0 {
                        NativeTitlebarDragRegion()
                            .frame(height: titlebarInset + 6)
                            .accessibilityHidden(true)
                    }
                }
                .overlay(alignment: .top) {
                    if let status = model.viewActionStatus {
                        Text(language.text(status)).font(.callout.weight(.semibold))
                            .padding(.horizontal, 16).padding(.vertical, 9)
                            .background(palette.soft, in: Capsule())
                            .padding(.top, 8)
                            .allowsHitTesting(false)
                    }
                }
        }
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.26), value: sidebarHidden)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { windowWidth = $0 }
        .environment(\.locale, language.locale)
        .environment(\.runfacetPalette, palette)
        .foregroundStyle(palette.text).tint(palette.link).background(palette.content)
        .background(NativeWindowAttachment(hidesWindowControls: sidebarHidden, attach: display.applyAppearance))
        .groupBoxStyle(RunfacetGroupBoxStyle()).onAppear {
            model.open()
        }.onDisappear { model.close() }
        .onChange(of: model.isClaude) { _ in
            drawerOpen = false
            collapsedConversationGroups.removeAll()
            activitySelection.removeAll()
        }
        .onChange(of: model.query.selected_id) { if $0 == nil { drawerOpen = false } }
        .task(id: model.viewActionStatus) {
            guard let status = model.viewActionStatus else { return }
            if #available(macOS 14, *) { AccessibilityNotification.Announcement(language.text(status)).post() }
            do { try await Task.sleep(for: .seconds(3)) } catch { return }
            model.dismissViewActionStatus()
        }
    }

    @ViewBuilder private func claudeRates(_ value: FullSnapshot) -> some View {
        if let rates = value.claude_rates {
            DisclosureGroup("Claude API rates · USD per 1M tokens") {
                VStack(alignment: .leading) {
                    Text("Standard API estimates. Subscription charges may differ.")
                    Grid(alignment: .leading, horizontalSpacing: 16) {
                        GridRow {
                            Text("Model")
                            Text("Input")
                            Text("Read")
                            Text("Write 5m")
                            Text("Write 1h")
                            Text("Output")
                        }.bold()
                        ForEach(rates, id: \.model) { rate in
                            GridRow {
                                Text(rate.model)
                                Text(rate.input, format: .number)
                                Text(rate.cached_input, format: .number)
                                Text(rate.cache_write, format: .number)
                                Text(rate.cache_write_1h, format: .number)
                                Text(rate.output, format: .number)
                            }
                        }
                    }.monospacedDigit()
                }.font(.caption).textSelection(.enabled)
            }
        }
    }

    private func claudeDiagnostics(_ value: FullSnapshot) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Claude Code · Session logs (unofficial)").font(.headline)
            if let counts = value.claude_coverage {
                Text("Responses with reasoning metadata: \(counts.responses_with_reasoning) / \(counts.responses)")
            }
            claudeRates(value)
            Spacer()
        }.textSelection(.enabled)
    }

    private var dataSourceSettings: some View {
        let source = model.dataSource
        let canSwitch = model.canSwitchDataSource && !coordinator.isCollectionMode
        return VStack(alignment: .leading, spacing: 8) {
            language.localized("Data source").font(.headline).textSelection(.enabled)
            NativeChoiceMenu(title: language.text("Data source"),
                             selection: Binding(get: { source?.rawValue ?? "" }, set: { value in
                guard canSwitch, let choice = FullUsageSource(rawValue: value) else { return }
                Task { await model.switchDataSource(choice) }
            }), options: source == nil ? [("", language.text("Unavailable"))]
                 : [FullUsageSource.sessionLogs, .codexHook].map { ($0.rawValue, language.text($0.label)) }, compact: true)
                .frame(maxWidth: 255)
                .disabled(!canSwitch)
            language.localized("Set up and trust the Hook in Codex to start recording usage.")
                .font(.callout).foregroundStyle(palette.muted).textSelection(.enabled)
            DisclosureGroup(isExpanded: $hookSetupExpanded) {
                VStack(alignment: .leading, spacing: 6) {
                    language.localized("1. Add the Runfacet PostModelRequest recorder to your user hooks.json. Use the configuration example in the Runfacet README.")
                    language.localized("2. In Codex Desktop, open Settings → Hooks and trust Record Runfacet usage. In Codex CLI, use /hooks.")
                    language.localized("3. Complete a request in a local Codex chat. With Codex Hook selected in Runfacet, check Overview → 3h for new usage.")
                }
                .font(.callout)
                .foregroundStyle(palette.muted)
                .textSelection(.enabled)
                .padding(.top, 6)
            } label: {
                language.localized("Codex Hook setup").font(.callout.weight(.medium))
            }
            language.localized("Use Session logs to measure usage at your own risk.")
                .font(.caption).foregroundStyle(palette.muted).textSelection(.enabled)
            if model.sourceSwitchPending {
                language.localized("Switching data source…").font(.callout).textSelection(.enabled)
            } else if model.sourceSwitchError {
                language.localized("Could not open the selected data source.").font(.callout)
                    .foregroundStyle(.orange).textSelection(.enabled)
            } else if coordinator.isCollectionMode {
                language.localized("Sources manages the data source.").font(.callout).textSelection(.enabled)
            } else if source != nil && !canSwitch {
                language.localized("Only one local data source is configured.").font(.callout).textSelection(.enabled)
            }
        }.padding(.bottom, 6)
    }

    private var displaySettings: some View {
        VStack(alignment: .leading, spacing: 8) {
            language.localized("Display").font(.headline).textSelection(.enabled)
            settingsRow("Theme") {
                displayChoice("Theme", display.$theme, RunfacetTheme.allCases.map { ($0, $0.rawValue) })
            }
            Divider()
            settingsRow("Appearance") {
                displayChoice("Appearance", display.$appearance, RunfacetAppearance.allCases.map { ($0, $0.rawValue) })
            }
            Divider()
            settingsRow("Language") {
                displayChoice("Language", $language, [(.system, "System"), (.en, "English"), (.ja, "日本語"), (.vi, "Tiếng Việt")])
            }
            Divider()
            settingsRow("Regional format") {
                displayChoice("Regional format", $region, [(.system, "System"), (.us, "United States"), (.japan, "Japan"), (.vietnam, "Vietnam")])
            }
            Divider()
            settingsRow("Time format") {
                Picker(language.text("Time format"), selection: $clock) {
                    language.localized("24-hour").tag(FullClock.twentyFourHour)
                    language.localized("AM/PM").tag(FullClock.twelveHour)
                }.pickerStyle(.segmented).labelsHidden().frame(maxWidth: 255)
                    .accessibilityLabel(language.text("Time format"))
            }
            Divider()
            settingsRow("Time zone") {
                displayChoice("Time zone", $timeZone, [FullTimeZone.local, .utc, .tokyo, .hoChiMinh].map { ($0, $0.label) })
            }
        }
    }

    private func settingsRow<Control: View>(_ title: String, @ViewBuilder control: () -> Control) -> some View {
        HStack(spacing: 12) {
            language.localized(LocalizedStringKey(title)).textSelection(.enabled)
            Spacer(minLength: 8)
            control()
        }
    }

    private var startupViewSettings: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                language.localized("Startup view").font(.headline)
                if let view = model.startupView {
                    let interval = view.destination == .activity ? view.activityResolution.rawValue : view.period.rawValue
                    Text("\(language.text(view.destination.rawValue)) · \(interval)")
                } else {
                    language.localized("Overview · 3h · Project")
                }
            }.textSelection(.enabled)
            Spacer(minLength: 8)
            Button(language.text("Reset startup view")) { model.resetStartupView() }
                .buttonStyle(NativeActionButtonStyle(compact: true))
                .disabled(model.startupView == nil)
        }
    }

    private func displayChoice<Value: RawRepresentable>(_ title: String, _ value: Binding<Value>,
                                                         _ options: [(Value, String)]) -> some View where Value.RawValue == String {
        NativeChoiceMenu(title: language.text(title), selection: Binding(get: { value.wrappedValue.rawValue }, set: {
            if let choice = Value(rawValue: $0) { value.wrappedValue = choice }
        }), options: options.map { ($0.0.rawValue, language.text($0.1)) }, compact: true)
            .frame(maxWidth: 255)
    }

    private func localDateTime(_ value: String, includeZone: Bool = false) -> String {
        let formatted = fullLocalDateTime(value, clock: clock, timeZone: timeZone.timeZone, region: region.locale, includeZone: includeZone)
        return formatted == "Unavailable" ? language.text(formatted) : formatted
    }

    private func displayNumber(_ value: Double) -> String {
        let (scaled, suffix) = fullTokenScale(value)
        return scaled.formatted(.number.precision(.fractionLength(suffix.isEmpty ? 0 : 1)).locale(region.locale)) + suffix
    }

    private var sidebarWidth: CGFloat {
        fullSidebarWidth(savedSidebarWidth, windowWidth: windowWidth)
    }

    private var sidebarPane: some View {
        let toggleTitle = language.text(sidebarHidden ? "Show sidebar" : "Hide sidebar")
        let width = fullSidebarWidth(sidebarWidth + sidebarDrag, windowWidth: windowWidth)
        let toggleTop = sidebarHidden
            ? titlebarInset + 8
            : max(8, (titlebarInset - NativeTheme.compactControlHeight) / 2)
        return HStack(spacing: 0) {
            sidebar.frame(width: sidebarHidden ? 52 : width)
            .frame(width: sidebarHidden ? 52 : width - 10, alignment: .leading)
            .frame(maxHeight: .infinity, alignment: .topLeading)
            .clipped()
            .overlay(alignment: .top) {
                if titlebarInset > 0 {
                    NativeTitlebarDragRegion()
                        .frame(height: titlebarInset + 8)
                        .accessibilityHidden(true)
                }
            }
            .overlay(alignment: .topTrailing) {
                Button {
                    sidebarHidden.toggle()
                } label: {
                    Image(systemName: "sidebar.left")
                        .frame(minWidth: sidebarHidden ? 22 : nil)
                }
                .buttonStyle(NativeActionButtonStyle(compact: true))
                .help(toggleTitle)
                .accessibilityLabel(toggleTitle)
                .padding(.top, toggleTop)
                .padding(.trailing, sidebarHidden ? 6 : 2)
            }
            sidebarResizeHandle(width: width)
                .frame(width: sidebarHidden ? 0 : 10)
                .clipped()
                .opacity(sidebarHidden ? 0 : 1)
                .allowsHitTesting(!sidebarHidden)
                .accessibilityHidden(sidebarHidden)
        }
        .background(palette.window)
    }

    private func sidebarResizeHandle(width: CGFloat) -> some View {
        let title = language.text("Resize sidebar")
        return RoundedRectangle(cornerRadius: 1.5)
            .fill(palette.muted.opacity(0.55))
            .frame(width: 3, height: 24)
            .frame(width: 10)
            .frame(maxHeight: .infinity)
            .contentShape(Rectangle())
            .onHover { hovering in
                if hovering { NSCursor.resizeLeftRight.set() }
                else { NSCursor.arrow.set() }
            }
            .gesture(DragGesture(coordinateSpace: .global)
                .updating($sidebarDrag) { value, offset, _ in offset = value.translation.width }
                .onEnded { value in resizeSidebar(by: value.translation.width) })
            .help(title)
            .accessibilityLabel(title)
            .accessibilityValue(Int(width.rounded()).formatted(.number.locale(region.locale)))
            .accessibilityAdjustableAction { direction in
                switch direction {
                case .increment: resizeSidebar(by: 16)
                case .decrement: resizeSidebar(by: -16)
                @unknown default: break
                }
            }
    }

    private func resizeSidebar(by delta: CGFloat) {
        let width = fullSidebarWidth(sidebarWidth + delta, windowWidth: windowWidth)
        if width != sidebarWidth { savedSidebarWidth = width }
    }

    private var sidebar: some View {
        VStack(alignment: .leading, spacing: sidebarHidden ? 6 : 8) {
            if !sidebarHidden {
                VStack(alignment: .leading, spacing: 6) {
                    if let website = RunfacetBrand.website {
                        Link(destination: website) { sidebarLogo }.buttonStyle(.plain).pointingHandOnHover()
                    }
                    else { sidebarLogo }
                    Text(verbatim: language.text(RunfacetBrand.tagline)).font(.caption).foregroundStyle(palette.muted).textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.bottom, 24)
                .padding(.horizontal, 12)
                .transition(.opacity)
            }
            navigation("Overview", icon: "house", destination: "Overview", shortcut: "1")
            navigation("Conversations", icon: "bubble.left", destination: "Tasks", shortcut: "3")
            navigation("Activity", icon: "square.grid.3x3", destination: "Activity", shortcut: "2")
            Divider()
                .frame(width: sidebarHidden ? 24 : nil)
                .frame(maxWidth: .infinity)
                .padding(.horizontal, sidebarHidden ? 0 : 12)
                .accessibilityHidden(true)
            navigation("FAQ", icon: "questionmark.circle", destination: "FAQ")
            navigation("Settings", icon: "gearshape", destination: "Settings")
            navigation("Diagnostics", icon: "waveform.path.ecg", destination: "Diagnostics")
            Spacer()
            navigation("About", icon: "info.circle", destination: "About")
        }
        .padding(.horizontal, sidebarHidden ? 6 : 12)
        .padding(.top, sidebarHidden ? titlebarInset + 46 : max(28, titlebarInset + 16))
        .padding(.bottom, sidebarHidden ? 12 : 28)
    }

    private var sidebarLogo: some View {
        HStack(spacing: 7) {
            Image(nsImage: RunfacetBrand.logo)
                .resizable().scaledToFit().frame(width: 26, height: 26)
                .accessibilityHidden(true)
            Text(RunfacetBrand.name).font(.system(size: 18, weight: .semibold))
                .accessibilityAddTraits(.isHeader)
        }
    }

    private func navigation(_ title: String, icon: String, destination: String, shortcut: KeyEquivalent? = nil) -> some View {
        let name = language.text(title)
        let selected = model.destination == destination
        let shape = RoundedRectangle(cornerRadius: palette.radius / 2)
        return Button {
            if destination == "About" { model.showAbout() }
            else if destination == "FAQ" { model.showAbout(.faq) }
            else { model.destination = destination }
        } label: {
            HStack(spacing: 0) {
                Image(systemName: icon)
                    .font(.system(size: sidebarHidden ? 17 : 14, weight: .medium))
                    .frame(width: sidebarHidden ? 40 : 20)
                Text(name)
                    .font(.system(size: 14, weight: .medium))
                    .lineLimit(1)
                    .minimumScaleFactor(0.85)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.leading, 6)
                    .frame(width: sidebarHidden ? 0 : nil, alignment: .leading)
                    .clipped()
                    .opacity(sidebarHidden ? 0 : 1)
            }
            .padding(.horizontal, sidebarHidden ? 0 : 12)
            .frame(height: sidebarHidden ? 40 : 41)
            .foregroundStyle(selected ? palette.link : palette.text)
            .background(selected ? palette.soft : hoveredNavigation == destination ? palette.soft.opacity(0.55) : .clear,
                        in: shape)
            .overlay {
                if focusedNavigation == destination {
                    shape.strokeBorder(palette.link, lineWidth: 1.5).allowsHitTesting(false)
                }
            }
            .contentShape(.interaction, Rectangle())
        }
        .buttonStyle(.plain)
        .keyboardShortcut(shortcut.map { KeyboardShortcut($0) })
        .focused($focusedNavigation, equals: destination)
        .onHover { hovering in
            if hovering { hoveredNavigation = destination }
            else if hoveredNavigation == destination { hoveredNavigation = nil }
        }
        .help(name)
        .accessibilityLabel(name)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    @ViewBuilder private var accountRows: some View {
        if let accounts = model.claudeAccounts {
            VStack(spacing: 4) {
                ForEach(accounts.choices) { choice in
                    Button {
                        choosingClaudeAccount = false
                        model.selectClaude(true, account: choice.id)
                    } label: {
                        HStack(spacing: 8) {
                            Image(systemName: "checkmark").foregroundStyle(palette.link)
                                .opacity(choice.id == accounts.selected ? 1 : 0)
                            VStack(alignment: .leading, spacing: 3) {
                                Text(language.accountLabel(choice)).font(.callout.weight(.semibold))
                                    .foregroundStyle(palette.text).fixedSize(horizontal: false, vertical: true)
                                Text([choice.current ? "Current" : nil, choice.last_seen.map { String($0.prefix(10)) }]
                                    .compactMap { $0 }.joined(separator: " · "))
                                    .font(.caption).foregroundStyle(palette.muted)
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .padding(8)
                        .background(choice.id == accounts.selected ? palette.link.opacity(0.15) : palette.soft,
                                    in: RoundedRectangle(cornerRadius: 6))
                        .contentShape(Rectangle())
                    }.buttonStyle(.plain)
                }
            }
        }
    }

    private var agentSwitch: some View {
        HStack(spacing: 0) {
            agentButton("Codex", claude: false)
            agentButton("Claude Code", claude: true)
            if model.isClaude, let accounts = model.claudeAccounts,
               !accounts.choices.isEmpty,
               let selected = accounts.choices.first(where: { $0.id == accounts.selected }) {
                Button { choosingClaudeAccount.toggle() } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "person.crop.circle")
                        VStack(alignment: .leading, spacing: 0) {
                            let parts = language.accountLabel(selected).components(separatedBy: " · ")
                            Text(parts[0]).lineLimit(1).truncationMode(.middle)
                            if parts.count > 1 {
                                Text(parts.dropFirst().joined(separator: " · "))
                                    .font(.caption).foregroundStyle(palette.muted).lineLimit(1).truncationMode(.middle)
                            }
                        }
                        Image(systemName: "chevron.down").font(.caption2)
                    }
                    .font(.callout.weight(.semibold))
                    .padding(.horizontal, 8)
                    .frame(maxWidth: windowWidth < 1200 ? 194 : 260, minHeight: 32)
                    .foregroundStyle(palette.text)
                    .background(palette.link.opacity(0.12), in: RoundedRectangle(cornerRadius: 6))
                    .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(palette.link.opacity(0.4)))
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .padding(.leading, 5)
                .popover(isPresented: $choosingClaudeAccount, arrowEdge: .bottom) {
                    ViewThatFits(in: .vertical) {
                        accountRows
                        ScrollView { accountRows }
                    }
                    .frame(width: 360)
                    .frame(maxHeight: 360)
                    .padding(8).background(palette.content)
                }
                .help(language.accountLabel(selected))
                .accessibilityValue(selected.label)
                .accessibilityLabel("Account and workspace")
            }
        }
        .padding(3)
        .background(palette.soft, in: RoundedRectangle(cornerRadius: 9))
        .disabled(model.sourceSwitchPending)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("usage-agent")

    }

    private func agentButton(_ title: String, claude: Bool) -> some View {
        let selected = model.isClaude == claude
        let lavender = Color(red: 0.84, green: 0.74, blue: 1)
        let ink = Color(red: 0.12, green: 0.08, blue: 0.19)
        return Button { model.selectClaude(claude) } label: {
            Text(verbatim: title)
                .font(.system(size: 14, weight: selected ? .bold : .medium))
                .foregroundStyle(selected ? ink : palette.text)
                .frame(width: claude ? 116 : 90, height: NativeTheme.controlHeight - 6)
                .background(selected ? lavender : Color.clear, in: RoundedRectangle(cornerRadius: 7))
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .top) {
                HStack(spacing: 14) {
                    Text(language.text(model.destination == "Tasks" ? "Conversations" : model.destination)).font(.system(size: 27, weight: .semibold, design: display.theme.headingDesign))
                        .fixedSize(horizontal: true, vertical: false)
                        .accessibilityAddTraits(.isHeader).textSelection(.enabled)
                    agentSwitch
                    if model.isClaude || model.dataSource == .sessionLogs {
                        ViewThatFits(in: .horizontal) {
                            Text("Session logs (unofficial)").fixedSize()
                            Text("Session logs\n(unofficial)").fixedSize()
                            Image(systemName: "info.circle").help("Session logs (unofficial)")
                        }
                        .font(.caption).foregroundStyle(palette.muted)
                        .accessibilityLabel("Session logs (unofficial)")
                    }
                    if model.destination == "Activity" {
                        if model.activityPending { ProgressView().controlSize(.small) }
                    } else if model.destination != "Settings" &&
                                (coordinator.managedHook == nil || model.snapshot != nil) {
                        HStack(spacing: 7) {
                            Circle().fill(model.status == "Current" ? Color.green : Color.orange).frame(width: 7, height: 7).accessibilityHidden(true)
                            Text(language.text(model.status))
                            if model.pending {
                                ProgressView().controlSize(.small)
                                if model.snapshot != nil {
                                    language.localized("Keeping loaded result").foregroundStyle(palette.muted)
                                }
                            }
                        }.font(.callout)
                    }
                }
                Spacer(minLength: 12)
                if model.destination == "Overview", !model.isClaude {
                    NativeStartupViewButton(language: language, save: model.saveStartupView)
                }
                if model.destination != "Settings" {
                    Button { model.refresh() } label: {
                        Image(systemName: "arrow.clockwise")
                    }.buttonStyle(NativeActionButtonStyle()).frame(width: NativeTheme.controlHeight)
                        .disabled(model.destination == "Activity" ? model.activityPending : model.pending)
                        .keyboardShortcut("r", modifiers: .command)
                        .accessibilityLabel(language.text("Refresh Native Full")).help(language.text("Refresh"))
                }
                if let toggleFullScreen {
                    Button(action: toggleFullScreen) {
                        Image(systemName: "arrow.up.left.and.arrow.down.right")
                    }.buttonStyle(NativeActionButtonStyle()).frame(width: NativeTheme.controlHeight)
                        .keyboardShortcut("f", modifiers: [.control, .command])
                        .accessibilityLabel(language.text("Toggle Full Screen")).help(language.text("Toggle Full Screen"))
                }
                if let switchToCompact {
                    Button(action: switchToCompact) {
                        Image(systemName: "menubar.rectangle")
                    }.buttonStyle(NativeActionButtonStyle()).frame(width: NativeTheme.controlHeight)
                        .accessibilityLabel(language.text("Switch to Compact")).help(language.text("Switch to Compact"))
                }
            }
            if model.destination == "Activity" {
                if let value = model.displayedActivity {
                    HStack(spacing: 8) {
                        if let checkedAt = fullParseDate(value.collection_checked_at ?? value.generated_at),
                           Date().timeIntervalSince(checkedAt) > 300 {
                            language.localized("Stale").foregroundStyle(.orange)
                        }
                        language.localized("Updated \(localDateTime(value.generated_at, includeZone: true))")
                            .foregroundStyle(palette.muted)
                    }.font(.caption).monospacedDigit().textSelection(.enabled)
                }
            } else if model.destination != "Settings", let value = model.snapshot {
                HStack(spacing: 12) {
                    if model.destination == "Overview" {
                        let breakdown = value.breakdownDimension(preferred: model.query.breakdown)
                        language.localized("\(value.effective_query.start == nil ? value.comparison.period.rawValue : language.text("Custom")) · \(dimensionLabel(breakdown.rawValue)) · \(value.effective_query.metric.rawValue)")
                    } else if model.destination == "Tasks" {
                        let query = value.effective_query
                        let scopes = query.project.count + query.model.count + query.reasoning.count
                        language.localized("\(query.start == nil ? query.period.rawValue : language.text("Custom")) · \(scopes) filters from Overview")
                    }
                    Spacer()
                    language.localized("Updated \(localDateTime(value.generated_at, includeZone: true))").monospacedDigit().textSelection(.enabled)
                }.font(.caption).foregroundStyle(palette.muted)
            }
            if model.destination == "Overview" { overviewActions }
        }
    }

    private var overviewActions: some View {
        HStack(spacing: 12) {
                if !model.isClaude {
                    NativeChoiceMenu(title: language.text("Refresh"), selection: Binding(
                        get: { coordinator.refreshInterval }, set: { coordinator.setHelperRefreshInterval($0) }
                    ), options: [("live", language.text("Live")), ("manual", language.text("Manual")), ("30s", "30s"), ("1m", "1m"), ("5m", "5m")],
                                     compact: true, showsTitle: true).frame(width: 132)
                }
                Spacer()
                if !model.isClaude {
                    Button(language.text("Copy view link")) { model.copyViewLink { text in NSPasteboard.general.clearContents(); return NSPasteboard.general.setString(text, forType: .string) } }
                }
        }.buttonStyle(NativeActionButtonStyle(compact: true))
    }

    private func selectPeriod(_ period: CompactPeriod) {
        model.change {
            $0.period = period
            $0.start = nil
            $0.end = nil
            if let interval = $0.interval_minutes, !period.acceptsOverviewInterval(interval) {
                $0.interval_minutes = nil
            }
        }
    }

    private var periodControls: some View {
        HStack(spacing: 6) {
            overviewControlLabel("Period")
            ForEach(CompactPeriod.overviewCases, id: \.self) { period in
                let selected = model.query.start == nil && model.query.period == period
                Button(language.text(period.rawValue)) { selectPeriod(period) }
                    .buttonStyle(NativeActionButtonStyle(primary: selected, compact: true))
                    .accessibilityAddTraits(selected ? .isSelected : [])
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(language.text("Period"))
    }

    private var intervalControls: some View {
        let intervals = NativeCustomPeriod.intervals.filter { minutes in
            if let start = model.query.start.flatMap(fullParseDate),
               let end = model.query.end.flatMap(fullParseDate) {
                return !NativeCustomPeriod(start: start, end: end).exceedsBucketLimit(minutes: minutes)
            }
            return model.query.period.acceptsOverviewInterval(minutes)
        }
        return HStack(spacing: 6) {
            overviewControlLabel("Interval")
            NativeChoiceMenu(title: language.text("Interval"), selection: Binding(
                get: { model.query.interval_minutes.map(String.init) ?? "" },
                set: { value in model.change { $0.interval_minutes = Int(value) } }
            ), options: [("", language.text("Auto"))] + intervals.map { (String($0), fullBucketLabel($0)) },
                             compact: true)
                .frame(width: 92)
        }
    }

    private var overviewControls: some View {
        VStack(alignment: .leading, spacing: 6) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 24) { periodControls; intervalControls }
                    .fixedSize(horizontal: true, vertical: false)
                VStack(alignment: .leading, spacing: 6) { periodControls; intervalControls }
            }

            if let options = model.snapshot?.filter_options {
                HStack(spacing: 6) {
                    overviewControlLabel("Filters")
                    NativeFilterPicker(name: "Project", values: options.projects, selected: model.query.project) { values in
                        model.change { $0.project = values }
                    }
                    NativeFilterPicker(name: "Model", values: options.models, selected: model.query.model) { values in
                        model.change { $0.model = values }
                    }
                    NativeFilterPicker(name: "Effort", values: nativeOrderedEfforts(options.reasoning), selected: model.query.reasoning) { values in
                        model.change { $0.reasoning = values }
                    }
                    if !model.query.project.isEmpty || !model.query.model.isEmpty || !model.query.reasoning.isEmpty || !model.query.search.isEmpty {
                        Button(language.text("Clear filters")) {
                            model.change { $0.project = []; $0.model = []; $0.reasoning = []; $0.search = "" }
                        }
                        .buttonStyle(.borderless).foregroundStyle(palette.link).font(.callout)
                    }
                }
                .accessibilityElement(children: .contain)
                .accessibilityLabel(language.text("Filters"))
            }
        }
    }

    private func overviewControlLabel(_ title: String) -> some View {
        Text(language.text(title)).font(.caption.weight(.semibold)).foregroundStyle(palette.muted)
            .frame(width: 64, alignment: .leading)
            .accessibilityHidden(true)
    }

    private func overview(_ snapshot: FullSnapshot) -> some View {
        let value = snapshot.displayingTimeline(model.query.series_breakdown)
        let breakdown = snapshot.breakdownDimension(preferred: model.query.breakdown)
        let groups = snapshot.breakdownGroups(for: breakdown)
        let maximumTokens = groups.map(\.tokens).max() ?? 0
        let chartHeight = clampedTimelineHeight(savedTimelineHeight + timelineDrag)
        return ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                HStack(alignment: .top, spacing: 36) {
                    primaryStat("Tokens", displayNumber(value.stats.total_tokens))
                        .help(value.stats.total_tokens.formatted(.number.locale(region.locale)) + " " + language.text("tokens"))
                        .accessibilityElement(children: .ignore)
                        .accessibilityLabel(language.text("Tokens"))
                        .accessibilityValue(value.stats.total_tokens.formatted(.number.locale(region.locale)))
                    Rectangle().fill(palette.border).frame(width: 1, height: 64).accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 8) {
                        primaryStat("Estimated cost", money(value.stats.estimated_cost, currency: value.currency, coverage: value.stats.pricing_coverage ?? value.priced_coverage))
                        Text(coverage(value.stats.pricing_coverage ?? value.priced_coverage, partial: value.stats.cost_partial))
                            .font(.caption).foregroundStyle(palette.link).textSelection(.enabled)
                    }
                    Spacer(minLength: 0)
                }.padding(.vertical, 4)
                if model.isClaude { claudeRates(value) }
                HStack {
                    language.localized("Usage over time").font(.headline).textSelection(.enabled)
                    Spacer(minLength: 12)
                    NativeChoiceMenu(title: language.text("Metric"), selection: Binding(
                        get: { model.query.metric.rawValue }, set: { if let metric = FullMetric(rawValue: $0) { model.query.metric = metric } }
                    ), options: FullMetric.allCases.map { ($0.rawValue, language.text($0.rawValue.capitalized)) },
                                     compact: true, showsTitle: true).frame(width: 132)
                    dimensionButtons("Usage over time dimension", [.project, .model, .model_reasoning, .total],
                                     selected: model.query.series_breakdown, choose: model.selectTimeline)
                }
                HStack {
                    let computedInterval = fullBucketLabel(value.series_interval_minutes)
                    let usesAuto = value.effective_query.start != nil && value.effective_query.interval_minutes == nil
                    let interval = usesAuto ? "\(computedInterval) (\(language.text("Auto")))" : computedInterval
                    let range = usesAuto || value.effective_query.start != nil
                        ? "\(localDateTime(value.comparison.start)) – \(localDateTime(value.comparison.end, includeZone: true))"
                        : "\(fullUTCTime(value.comparison.start)) – \(fullUTCTime(value.comparison.end)) UTC"
                    Text("\(value.series.count) \(language.text("Buckets")) · \(language.text("Applied interval")) \(interval) · \(range)")
                        .font(.caption).foregroundStyle(palette.muted).textSelection(.enabled)
                    Spacer(minLength: 12)
                    HStack(spacing: 4) {
                        ForEach(NativeTimelineStyle.allCases, id: \.self) { style in
                            Button(language.text(style.rawValue)) {
                                model.timelineStyle = style
                            }
                            .buttonStyle(NativeActionButtonStyle(primary: model.timelineStyle == style, compact: true))
                            .accessibilityAddTraits(model.timelineStyle == style ? .isSelected : [])
                        }
                    }
                    .accessibilityElement(children: .contain)
                    .accessibilityLabel(language.text("Chart type"))
                    .fixedSize()
                }
                VStack(alignment: .leading, spacing: 4) {
                    timeline(value, height: chartHeight)
                    NativeTimelineTimeCaption(text: String(format: language.text("Time (%@; UTC bounds above)"),
                                                           language.text(timeZone.label)))
                        .fixedSize()
                }.frame(height: chartHeight)
                timelineResizeHandle
                if !value.series_groups.isEmpty {
                    HStack(alignment: .top, spacing: 16) {
                        HStack {
                            Button(language.text("Select all")) { model.hiddenSeries.subtract(value.series_groups.map(\.key)) }
                            Button(language.text("Clear selection")) { model.hiddenSeries.formUnion(value.series_groups.map(\.key)) }
                        }.buttonStyle(NativeActionButtonStyle(compact: true)).fixedSize()
                        NativeTimelineLegend(groups: value.series_groups, hiddenSeries: $model.hiddenSeries) {
                            coordinator.fullColor(for: $0, snapshot: value)
                        }
                    }
                }
                language.localized("The chart shows known costs. Pricing coverage and missing values are tracked separately from usage completeness.").font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                Divider().padding(.vertical, 4)
                GroupBox {
                    VStack(alignment: .leading, spacing: 10) {
                        language.localized("Usage by \(dimensionLabel(breakdown.rawValue))").font(.headline).textSelection(.enabled)
                        dimensionButtons("Breakdown dimension", [.project, .model, .model_reasoning],
                                         selected: model.query.breakdown, choose: model.selectBreakdown)
                        ForEach(groups) { group in
                            breakdownRow(group, maximumTokens: maximumTokens, snapshot: value, dimension: breakdown)
                        }
                        if groups.isEmpty { language.localized("No usage recorded for this period.").foregroundStyle(palette.muted) }
                    }.frame(maxWidth: .infinity, alignment: .topLeading)
                }
                GroupBox {
                    VStack(alignment: .leading, spacing: 8) {
                        language.localized("Recent conversations").font(.headline).textSelection(.enabled)
                        ForEach(Array(value.tasks.filter { $0.group_root_thread_id == nil }.sorted { $0.updated_at > $1.updated_at }.prefix(5))) { row in
                            Button {
                                model.destination = "Tasks"
                                showConversationDrawer(row.id)
                            } label: {
                                VStack(alignment: .leading, spacing: 5) {
                                    HStack { Text(row.label).lineLimit(1); Spacer(); Text(displayNumber(row.total_tokens)).monospacedDigit().help(row.total_tokens.formatted(.number.locale(region.locale)) + " " + language.text("tokens")) }
                                    HStack {
                                        Text(row.project + " · " + row.model).lineLimit(1)
                                        Spacer(minLength: 4)
                                        Text(money(row.estimated_cost, currency: value.currency, coverage: row.pricing_coverage)).monospacedDigit()
                                    }.font(.caption).foregroundStyle(palette.muted)
                                }.contentShape(Rectangle())
                            }.buttonStyle(.plain).accessibilityLabel("Show details for " + row.label)
                        }
                        language.localized("From the current conversation result").font(.caption).foregroundStyle(palette.muted)
                    }.frame(maxWidth: .infinity, alignment: .topLeading)
                }
                Divider()
                HStack(spacing: 32) {
                    stat("Sessions", String(value.stats.sessions))
                    stat("Cached input share", value.stats.cache_hit_rate.map { "\(Int(($0 * 100).rounded()))%" } ?? "Unknown")
                }
                language.localized("Pricing: \(coverage(value.stats.pricing_coverage ?? value.priced_coverage, partial: value.stats.cost_partial)) · \(value.stats.incomplete_sessions) incomplete sessions · Format: \(value.compatibility?.status ?? "unchecked")")
                    .font(.callout).foregroundStyle(.secondary)
                language.localized("Cached input share = cached input / input tokens.").font(.caption).foregroundStyle(.secondary).textSelection(.enabled)

            }.padding(.vertical, 6).padding(.trailing, nativeScrollbarInset)
        }
    }
    private func clampedTimelineHeight(_ height: CGFloat) -> CGFloat {
        min(1100, max(240, height))
    }

    private var timelineResizeHandle: some View {
        let title = language.text("Resize Usage over time chart")
        return Capsule().fill(palette.muted).frame(width: 36, height: 4)
            .frame(maxWidth: .infinity, minHeight: 24)
            .overlay {
                NativeTimelineResizeHandle(onDrag: { timelineDrag = $0 }, onEnd: { offset in
                    savedTimelineHeight = clampedTimelineHeight(savedTimelineHeight + offset)
                    timelineDrag = 0
                })
            }
            .focusable()
            .onMoveCommand { direction in
                switch direction {
                case .up: savedTimelineHeight = clampedTimelineHeight(savedTimelineHeight - 24)
                case .down: savedTimelineHeight = clampedTimelineHeight(savedTimelineHeight + 24)
                default: break
                }
            }
            .accessibilityLabel(title)
            .accessibilityValue("\(Int(clampedTimelineHeight(savedTimelineHeight)))")
            .accessibilityAdjustableAction { direction in
                switch direction {
                case .increment: savedTimelineHeight = clampedTimelineHeight(savedTimelineHeight + 24)
                case .decrement: savedTimelineHeight = clampedTimelineHeight(savedTimelineHeight - 24)
                @unknown default: break
                }
            }
            .help(title)
    }

    private func breakdownRow(_ group: FullGroup, maximumTokens: Double, snapshot: FullSnapshot, dimension: CompactDimension) -> some View {
        let color = coordinator.fullColor(for: group, snapshot: snapshot, dimension: FullSeries(rawValue: dimension.rawValue))
        let fraction = maximumTokens > 0 ? min(1, max(0, group.tokens / maximumTokens)) : 0
        return HStack(alignment: .top, spacing: 10) {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 8) {
                    Circle().fill(color).frame(width: 9, height: 9).accessibilityHidden(true)
                    Text(group.label).lineLimit(1).help(group.label).textSelection(.enabled)
                }
                Text(money(group.cost, currency: snapshot.currency, coverage: group.pricing_coverage) + " · " + coverage(group.pricing_coverage, partial: group.cost_partial))
                    .font(.caption).foregroundStyle(palette.muted).textSelection(.enabled)
            }
            .padding(6).frame(maxWidth: .infinity, alignment: .leading)
            .background {
                GeometryReader { geometry in
                    RoundedRectangle(cornerRadius: 5).fill(color.opacity(0.18))
                        .frame(width: geometry.size.width * fraction)
                }.allowsHitTesting(false).accessibilityHidden(true)
            }
            Text(displayNumber(group.tokens)).monospacedDigit().padding(.top, 6)
                .frame(width: 68, alignment: .trailing).help(group.tokens.formatted(.number.locale(region.locale)) + " " + language.text("tokens")).textSelection(.enabled)
        }
    }
    private func dimensionButtons<Dimension: RawRepresentable & Hashable>(
        _ name: String, _ options: [Dimension], selected: Dimension, choose: @escaping (Dimension) -> Void
    ) -> some View where Dimension.RawValue == String {
        HStack(spacing: 4) {
            ForEach(options, id: \.self) { option in
                Button { choose(option) } label: {
                    Text(dimensionLabel(option.rawValue)).fixedSize()
                }.buttonStyle(NativeActionButtonStyle(primary: selected == option, compact: true))
                    .accessibilityAddTraits(selected == option ? .isSelected : [])
            }
        }.accessibilityElement(children: .contain).accessibilityLabel(language.text(name))
    }
    private func dimensionLabel(_ raw: String) -> String {
        language.text(raw == "model_reasoning" ? "Model × Effort" : raw.capitalized)
    }

    private var displayCalendar: Calendar {
        var calendar = Calendar.autoupdatingCurrent
        calendar.timeZone = timeZone.timeZone
        return calendar
    }

    private func timeline(_ value: FullSnapshot, height: CGFloat) -> some View {
        let labels = fullTimelineAxisLabels(value.series, calendar: displayCalendar, clock: clock, region: region.locale)
        let metric = value.effective_query.metric
        let series = value.series_breakdown == .total
            ? [NativeTimelineSeries(key: "total", label: language.text("Total"), color: palette.link, values: value.series, metric: metric)]
            : value.series_groups.filter { !model.hiddenSeries.contains($0.key) }.map { group in
                NativeTimelineSeries(key: group.key, label: group.label, color: coordinator.fullColor(for: group, snapshot: value),
                                     values: group.points ?? [], metric: metric)
            }
        let isStacked = model.timelineStyle == .stackedBars
        let bars = isStacked ? NativeTimelineBar.stacked(series) : []
        let barHalfWidth = isStacked ? Double(max(1, value.series_interval_minutes)) * 60 * 0.4 : 0
        let barsByDate = Dictionary(grouping: bars, by: \.point.date)
        let hoverIndex = NativeTimelineHoverIndex(isStacked ? [] : series)
        return Chart {
            if isStacked {
                ForEach(bars) { bar in
                    RectangleMark(
                        xStart: .value("Start", bar.point.date.addingTimeInterval(-barHalfWidth)),
                        xEnd: .value("End", bar.point.date.addingTimeInterval(barHalfWidth)),
                        yStart: .value("Base", bar.bottom), yEnd: .value(metric.rawValue, bar.top)
                    ).foregroundStyle(bar.series.color)
                }
            } else {
                ForEach(series) { line in
                    ForEach(line.points) { point in
                        LineMark(x: .value("Time", point.date), y: .value(metric.rawValue, point.amount),
                                 series: .value("Segment", line.id + ":" + String(point.segment)))
                            .foregroundStyle(line.color)
                    }
                }
            }
        }.accessibilityLabel(language.text("Usage timeline"))
            .accessibilityValue("\(language.text(model.timelineStyle.rawValue)), \(value.series.count) time buckets, \(metric.rawValue), \(value.series_breakdown.rawValue)")
            .chartOverlay { proxy in
                GeometryReader { geometry in
                    let frame: Anchor<CGRect>? = {
                        if #available(macOS 14.0, *) { return proxy.plotFrame }
                        return proxy.plotAreaFrame
                    }()
                    if let frame {
                        let plot = geometry[frame]
                        NativeTimelineHoverOverlay(proxy: proxy, index: hoverIndex, barsByDate: barsByDate,
                            barHalfWidth: barHalfWidth, plotSize: plot.size,
                            metric: metric, currency: value.currency, clock: clock, timeZone: timeZone.timeZone,
                            region: region.locale, language: language)
                            .frame(width: plot.width, height: plot.height)
                            .position(x: plot.midX, y: plot.midY)
                    }
                }
            }
            .chartYAxisLabel(language.text(metric.rawValue.capitalized))
            .chartXAxis {
                AxisMarks(values: labels.keys.sorted()) { tick in
                    AxisGridLine()
                    AxisTick()
                    if let date = tick.as(Date.self), let label = labels[date] {
                        AxisValueLabel(collisionResolution: .greedy) { Text(label).monospacedDigit() }
                    }
                }
            }
            .chartYAxis {
                AxisMarks(values: .automatic(desiredCount: fullTimelineGridLineTarget(forHeight: height))) { tick in
                    AxisGridLine()
                    AxisTick()
                    if metric == .tokens, let amount = tick.as(Double.self) {
                        AxisValueLabel { Text(fullTokenAxisLabel(amount, region: region.locale)) }
                    } else {
                        AxisValueLabel()
                    }
                }
            }
    }
    private func tasks(_ value: FullSnapshot) -> some View {
        let visibleConversations = model.displayedTasks.filter { row in
            row.group_root_thread_id.map { !collapsedConversationGroups.contains($0) } ?? true
        }
        let hasRecentMedian = value.diagnostics?.recent_call_median_available
            ?? model.displayedTasks.contains { $0.health?.recent_calls?.median_total_tokens != nil }
        return VStack(alignment: .leading, spacing: 8) {
            HStack {
                NativeSearchField(placeholder: language.text("Search displayed task metadata"), text: Binding(
                    get: { model.query.search }, set: { text in model.change { $0.search = text } }
                ))
                NativeChoiceMenu(title: language.text("Rows"), selection: Binding(
                    get: { String(model.query.rows_mode == .all ? 100 : model.query.page_size) },
                    set: { choice in
                        guard let size = Int(choice) else { return }
                        model.change { query in
                            query.rows_mode = .paged
                            query.page_size = size
                        }
                    }
                ), options: [("25", "25"), ("50", "50"), ("100", "100")],
                                 compact: true, showsTitle: true).frame(width: 102)
            }
            Toggle(language.text("Incomplete task groups only (context SUBs retained)"),isOn:Binding(get:{ model.query.task_quality == .partial },set:{ partial in model.change { $0.task_quality = partial ? .partial : .all } })).toggleStyle(.checkbox).font(.caption)
            if value.dataSource == .codexHook {
                language.localized("Hook usage shows thread names and turn effort where available.")
                    .font(.caption).foregroundStyle(palette.muted).textSelection(.enabled)
            }
            conversationTable(visibleConversations, currency: value.currency, hasRecentMedian: hasRecentMedian)
                .frame(minWidth: 440).accessibilityLabel(language.text("Conversation table"))
                .focused($conversationTableFocused)
                .contextMenu(forSelectionType: String.self) { items in
                    if let id = items.first, items.count == 1 {
                        Button(language.text("Show conversation details")) { showConversationDrawer(id) }
                    }
                } primaryAction: { items in
                    if let id = items.first, items.count == 1 { showConversationDrawer(id) }
                }
                .overlay(alignment: .trailing) {
                    if drawerOpen, model.query.selected_id != nil {
                        conversationDrawer(currency: value.currency)
                            .transition(.move(edge: .trailing).combined(with: .opacity))
                    }
                }
                .clipped()
                .animation(reduceMotion ? nil : .easeInOut(duration: 0.18), value: drawerOpen)
                .onExitCommand { if drawerOpen { closeConversationDrawer() } }
            HStack {
                if value.effective_query.rows_mode == .all { language.localized("All \(value.paging.matching_groups) matching groups · one collection · current SUB expansion") }
                else {
                Button(language.text("Previous")) { model.query.page = max(0, model.query.page - 1) }
                    .buttonStyle(NativeActionButtonStyle(compact: true))
                    .disabled(model.query.rows_mode == .all || model.query.page == 0)
                Button(language.text("Next")) { model.query.page += 1 }
                    .buttonStyle(NativeActionButtonStyle(compact: true))
                    .disabled(model.query.rows_mode == .all || (value.paging.page+1)*value.paging.page_size>=value.paging.matching_groups)
                language.localized("Page \(value.paging.page + 1) · \(value.paging.matching_groups) matching groups · \(value.total_conversations) filtered conversations")
                }
                Spacer(); language.localized("Search affects task groups only; Overview totals retain the selected filters.").font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
            }
        }
    }

    private func conversationTable(_ rows: [FullTask], currency: String, hasRecentMedian: Bool) -> some View {
        let selection = Binding(get: { model.query.selected_id }, set: { model.query.selected_id = $0 })
        let alternatingRows = Set(stride(from: 1, to: rows.count, by: 2).map { rows[$0].id })
        return Group {
            if hasRecentMedian {
                Table(rows, selection: selection, sortOrder: conversationSort) {
                    conversationColumns(currency: currency, alternatingRows: alternatingRows)
                    TableColumn(language.text("Recent median")) { row in
                        conversationCell(row.id) {
                            Text(number(row.health?.recent_calls?.median_total_tokens)).padding(.trailing, nativeScrollbarInset)
                        }
                    }.width(95 + nativeScrollbarInset)
                }
            } else {
                Table(rows, selection: selection, sortOrder: conversationSort) {
                    conversationColumns(currency: currency, alternatingRows: alternatingRows)
                }
            }
        }
        .tableStyle(.inset(alternatesRowBackgrounds: false))
    }

    @TableColumnBuilder<FullTask, FullTaskSort>
    private func conversationColumns(currency: String, alternatingRows: Set<String>) -> some TableColumnContent<FullTask, FullTaskSort> {
        TableColumn(language.text("Conversation"), sortUsing: FullTaskSort(.title)) { row in
            HStack {
                if (row.group_child_count ?? 0) > 0 {
                    let thread = row.thread_id ?? row.id
                    let expanded = !collapsedConversationGroups.contains(thread)
                    Button {
                        if expanded { collapsedConversationGroups.insert(thread) }
                        else { collapsedConversationGroups.remove(thread) }
                    } label: {
                        Image(systemName: expanded ? "chevron.down" : "chevron.right")
                    }.buttonStyle(.plain)
                        .accessibilityLabel(fullDisclosureLabel(row, expanded: expanded))
                        .accessibilityValue(language.text(expanded ? "Expanded" : "Collapsed"))
                }
                conversationCell(row.id) {
                    HStack {
                        Text(row.conversationLabel).lineLimit(1)
                        if row.quality == "partial" { Image(systemName: "exclamationmark.triangle").foregroundStyle(.orange) }
                    }
                }
            }
            .padding(.leading, row.group_root_thread_id == nil ? 0 : 20)
            .background { ConversationRowBackground(alternate: alternatingRows.contains(row.id)).allowsHitTesting(false) }
        }.width(min: 138, ideal: 160)
        TableColumn(language.text("Project"), sortUsing: FullTaskSort(.project)) { row in
            conversationCell(row.id) { Text(row.project) }
        }.width(min: 65, ideal: 74)
        TableColumn(language.text("Model"), sortUsing: FullTaskSort(.model)) { row in
            conversationCell(row.id) { Text(row.model) }
        }.width(min: 66, ideal: 80)
        TableColumn(language.text("Effort"), sortUsing: FullTaskSort(.reasoning)) { row in
            conversationCell(row.id) { Text(effortLabel(row.reasoning)) }
        }.width(62)
        TableColumn(language.text("Updated"), sortUsing: FullTaskSort(.updated_at)) { row in
            conversationCell(row.id) { Text(localDateTime(row.updated_at)) }
        }.width(145)
        TableColumn(language.text("Tokens"), sortUsing: FullTaskSort(.total_tokens)) { row in
            conversationCell(row.id) {
                Text(displayNumber(row.total_tokens))
                    .help(row.total_tokens.formatted(.number.locale(region.locale)) + " " + language.text("tokens"))
            }
        }.width(60)
        TableColumn(language.text("Cost"), sortUsing: FullTaskSort(.estimated_cost)) { row in
            conversationCell(row.id) {
                Text(money(row.estimated_cost, currency: currency, coverage: row.pricing_coverage))
                    .padding(.trailing, nativeScrollbarInset)
            }
        }.width(67 + nativeScrollbarInset)
    }

    private func conversationCell<Content: View>(_ id: String, @ViewBuilder content: () -> Content) -> some View {
        Button {
            if drawerOpen && model.query.selected_id == id {
                closeConversationDrawer()
            } else {
                showConversationDrawer(id)
            }
        } label: {
            content().frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
        }.buttonStyle(.plain).focusable(false)
    }

    private var conversationSort: Binding<[FullTaskSort]> {
        Binding(get: {
            [FullTaskSort(model.query.sort, order: model.query.direction == "asc" ? .forward : .reverse)]
        }, set: { order in
            guard let sort = order.first else { return }
            let direction = sort.order == .forward ? "asc" : "desc"
            guard sort.field != model.query.sort || direction != model.query.direction else { return }
            model.change { $0.sort = sort.field; $0.direction = direction }
        })
    }

    private func showConversationDrawer(_ id: String) {
        model.query.selected_id = id
        drawerOpen = true
        conversationTableFocused = true
    }

    private func closeConversationDrawer() {
        drawerOpen = false
        conversationTableFocused = true
    }
    private func conversationDrawer(currency: String) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                language.localized("Conversation details").font(.headline).accessibilityAddTraits(.isHeader).textSelection(.enabled)
                Spacer()
                Button(action: closeConversationDrawer) {
                    Image(systemName: "xmark")
                }.buttonStyle(NativeActionButtonStyle(compact: true))
                    .accessibilityLabel(language.text("Close conversation details")).help(language.text("Close conversation details"))
                    .keyboardShortcut(.escape, modifiers: [])
            }.padding(12)
            Divider()
            ScrollView {
                Group {
                    if let row = model.selected {
                        if model.isClaude {
                            VStack(alignment: .leading, spacing: 8) {
                                Text(row.label).font(.headline).textSelection(.enabled)
                                entry("Project", row.project)
                                entry("Model", row.model)
                                entry("Effort", effortLabel(row.reasoning))
                                entry("Input / Output", number(row.input_tokens) + " / " + number(row.output_tokens))
                                entry("Cached / Cache write", number(row.cached_input_tokens) + " / " + number(row.cache_write_tokens))
                                entry("Tokens", displayNumber(row.total_tokens))
                                entry("Cost", money(row.estimated_cost, currency: currency, coverage: row.pricing_coverage))
                                conversationHealth(row.health)
                            }
                        }
                        else if model.dataSource == .codexHook { hookDetail(row, currency: currency) }
                        else { detail(row, currency: currency) }
                    }
                    else if model.pending { ProgressView(language.text("Reading conversation details…")).padding() }
                    else { language.localized("Conversation details unavailable.").foregroundStyle(.secondary).padding() }
                }.frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.trailing, nativeScrollbarInset)
            }
        }.frame(width: 370).frame(maxHeight: .infinity, alignment: .topLeading)
            .background(palette.content)
            .overlay(alignment: .leading) {
                Rectangle().fill(palette.border).frame(width: 1)
                    .allowsHitTesting(false).accessibilityHidden(true)
            }
            .shadow(color: .black.opacity(0.35), radius: 12, x: -4)
    }
    private func effortLabel(_ effort: String) -> String {
        switch effort {
        case "unknown": language.text("Unknown")
        case "mixed": language.text("Mixed")
        default: effort
        }
    }

    private func hookDetail(_ row: FullTask, currency: String) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(row.label).font(.headline).textSelection(.enabled)
            NativeThreadIdentityView(rowID: row.id, source: .codexHook, recordedID: nil, language: language)
                .id(row.id)
            language.localized("Usage captured by Codex Hook in the selected period.")
                .font(.caption).foregroundStyle(palette.muted).textSelection(.enabled)
            if row.group_aggregate == true {
                entry("Type", language.text("Task group"))
                entry("Included sub-agents", (row.group_child_count ?? 0).formatted(.number.locale(region.locale)))
            }
            if let parent = row.parent_thread_id, parent.hasPrefix("hook:") {
                entry("Parent task", "Thread \(parent.dropFirst(5).prefix(12))")
            }
            entry("Project", row.project)
            entry("Model", row.model)
            entry("Effort", effortLabel(row.reasoning))
            if let coverage = row.hook_effort_coverage {
                let known = coverage.known_count.formatted(.number.locale(region.locale))
                let observed = coverage.observed_count.formatted(.number.locale(region.locale))
                entry("Effort coverage", String(format: language.text("%@ of %@ requests"), known, observed))
            }
            entry("Updated", localDateTime(row.updated_at, includeZone: true))
            entry("Tokens", row.total_tokens.formatted(.number.locale(region.locale)))
            entry("Input / Output", number(row.input_tokens) + " / " + number(row.output_tokens))
            entry("Cached / Cache write", number(row.cached_input_tokens) + " / " + number(row.cache_write_tokens))
            if let input = row.input_tokens, input > 0, let cached = row.cached_input_tokens {
                entry("Cached input share", (cached / input).formatted(.percent.precision(.fractionLength(0...1)).locale(region.locale)))
            }
            if let telemetry = row.hook_turn_telemetry {
                if let interrupted = telemetry.interrupted_turns, let observed = telemetry.turns_with_status {
                    let interruptedText = interrupted.formatted(.number.locale(region.locale))
                    let observedText = observed.formatted(.number.locale(region.locale))
                    entry("Interrupted turns (observed)", "\(interruptedText) / \(observedText)")
                }
                if let counts = telemetry.turns_by_speed {
                    let speeds = [("standard", "Standard"), ("fast", "Fast"), ("ultrafast", "Ultrafast")]
                    let text = speeds.compactMap { key, label in
                        counts[key].map { language.text(label) + " " + $0.formatted(.number.locale(region.locale)) }
                    }.joined(separator: " · ")
                    if !text.isEmpty { entry("Reported turn speed", text) }
                }
            }
            entry("Cost", money(row.estimated_cost, currency: currency, coverage: row.pricing_coverage))
            entry("Pricing", coverage(row.pricing_coverage, partial: row.cost_partial))
            if row.group_aggregate == true {
                entry("Parent-only tokens", number(row.own_total_tokens))
                entry("Own cost", money(row.own_estimated_cost, currency: currency, coverage: row.own_pricing_coverage))
            }
        }.padding().frame(maxWidth: .infinity, alignment: .leading)
    }
    private func detail(_ row: FullTask, currency: String) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(row.label).font(.headline).textSelection(.enabled)
            NativeThreadIdentityView(rowID: row.id, source: .sessionLogs, recordedID: row.thread_id, language: language)
                .id(row.id)
            Button(language.text(model.copiedThreadID == row.thread_id && row.thread_id != nil ? "Copied" : "Copy thread link")) {
                model.copySelected { text in NSPasteboard.general.clearContents();return NSPasteboard.general.setString(text,forType:.string) }
            }.buttonStyle(NativeActionButtonStyle(compact: true))
                .disabled(model.selectedThreadLink == nil).accessibilityLabel("Copy thread link for " + row.label)
            if model.copyFailed { language.localized("Copy failed. Try again.").font(.caption).foregroundStyle(.orange) }
            if model.selectedThreadLink == nil { language.localized("Thread link unavailable: no safe recorded thread ID.").font(.caption).foregroundStyle(.secondary) }
            entry("Project", row.project); entry("Model / Effort", row.model + " / " + row.reasoning)
            entry("Provider", row.model_provider ?? "unknown"); entry("Execution evidence", row.execution_environment ?? "unknown")
            language.localized("Provider alone does not establish execution location.").font(.caption).foregroundStyle(.secondary)
            entry("Type", row.group_aggregate == true ? "Task group" : row.agent_kind ?? "unknown")
            entry("Nickname / Workstream", (row.agent_nickname ?? "Unknown") + " / " + (row.agent_workstream ?? "Unknown"))
            entry("Parent / Depth", (row.parent_thread_id ?? "Unknown") + " / " + (row.agent_depth.map(String.init) ?? "Unknown"))
            entry("Updated", localDateTime(row.updated_at, includeZone: true)); entry("Inclusive tokens", row.total_tokens.formatted(.number.locale(region.locale))); entry("Own tokens", (row.own_total_tokens ?? row.total_tokens).formatted(.number.locale(region.locale)))
            entry("Cost", money(row.estimated_cost,currency:currency,coverage:row.pricing_coverage)); entry("Pricing", coverage(row.pricing_coverage,partial:row.cost_partial))
            if row.group_aggregate == true { entry("Own cost", money(row.own_estimated_cost,currency:currency,coverage:row.own_pricing_coverage)); entry("Own pricing", coverage(row.own_pricing_coverage,partial:row.own_cost_partial)) }
            entry("Usage completeness", row.quality); entry("Reasons", row.quality_reasons.isEmpty ? "None recorded" : row.quality_reasons.joined(separator:", "))
            if let characteristics = row.usage_characteristics {
                Divider(); language.localized("Usage characteristics · selected period").font(.headline).textSelection(.enabled)
                entry("Scope", characteristics.aggregate_scope ?? "Unknown")
                entry("Input / Output", number(characteristics.input_tokens) + " / " + number(characteristics.output_tokens))
                entry("Cached / Cache write", number(characteristics.cached_input_tokens) + " / " + number(characteristics.cache_write_tokens))
                entry("Non-cached / Ordinary input", number(characteristics.non_cached_input_tokens) + " / " + number(characteristics.ordinary_input_tokens))
                if let input = characteristics.input_tokens, input > 0, let cached = characteristics.cached_input_tokens {
                    entry("Cached input share", (cached / input).formatted(.percent.precision(.fractionLength(0...1)).locale(region.locale)))
                }
                let responses = characteristics.responses
                if let observed = responses?.observed_count { entry("Observed responses", observed.formatted(.number.locale(region.locale))) }
                if let known = responses?.known_count, known != responses?.observed_count {
                    entry("Known response lower bound", known.formatted(.number.locale(region.locale)))
                }
                entry("Average input", number(responses?.average_input_tokens)); entry("Response coverage", responses?.coverage ?? "unknown")
                entry("Response reasons", responses?.reasons?.joined(separator:", ") ?? "Unknown")
                entry("Model/Effort attribution", responses?.model_reasoning_attribution ?? "unavailable")
            } else { entry("Usage characteristics", "Unknown") }
            conversationHealth(row.health)
            if let diagnostics = row.quality_diagnostics { ForEach(Array(diagnostics.enumerated()),id: \.offset) { _, d in entry(d.reason ?? "Unknown reason", "count \(d.occurrence_count.map(String.init) ?? "Unknown") · limit \(number(d.configured_limit))") } }
            language.localized("Source paths and provenance files are intentionally absent.").font(.caption).foregroundStyle(.secondary)
        }.padding().frame(maxWidth:.infinity,alignment:.leading)
    }
    @ViewBuilder private func conversationHealth(_ health: FullHealth?) -> some View {
        let calls = health?.recent_calls
        let trend = calls?.trend.flatMap { ["up", "down", "flat"].contains($0) ? $0.capitalized : nil }
        let compactions = health?.compaction?.count
        let descendantCompactions = health?.descendants_compaction?.count
        if trend != nil || calls?.median_total_tokens != nil || compactions != nil || descendantCompactions != nil {
            Divider()
            language.localized("Health · last 72 hours").font(.headline).textSelection(.enabled)
            if let median = calls?.median_total_tokens { entry("Recent call median", number(median)) }
            if let trend { entry("Recent call trend", trend) }
            if let compactions { entry("Compactions", compactions.formatted(.number.locale(region.locale))) }
            if let descendantCompactions { entry("Descendant compactions", descendantCompactions.formatted(.number.locale(region.locale))) }
            language.localized("Recent calls use the recorded owner’s history. Health is independent of the selected usage period.")
                .font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
        }
    }
    private func primaryStat(_ label: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(value).font(.system(size: 36, weight: .semibold)).monospacedDigit().lineLimit(1).minimumScaleFactor(0.8)
            Text(language.text(label)).font(.callout).foregroundStyle(palette.muted)
        }.textSelection(.enabled)
    }
    private func stat(_ label: String,_ value: String) -> some View { VStack(alignment:.leading) { Text(value).font(.title2.monospacedDigit()); Text(language.text(label)).font(.caption).foregroundStyle(.secondary) } }
    private func entry(_ label: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(language.text(label)).font(.caption).foregroundStyle(.secondary)
            Text(value.isEmpty ? language.text("None recorded") : value)
        }.textSelection(.enabled)
    }
    private func number(_ value: Double?) -> String { value.map(displayNumber) ?? language.text("Unknown") }
    private func money(_ value: Double?, currency: String, coverage: Double?) -> String { guard let value, (coverage ?? 0)>0 else { return language.text("Unavailable") }; return value.formatted(.currency(code:currency).locale(region.locale)) }
    private func coverage(_ value: Double?, partial: Bool?) -> String {
        guard let value else { return language.text("Unknown") }
        if value <= 0 { return language.text("Unavailable · no priced tokens") }
        let status = language.text(value < 1 || partial == true ? "Partial" : "Complete")
        return String(format: language.text("%@ · %@ priced"), status,
                      value.formatted(.percent.precision(.fractionLength(0)).locale(region.locale)))
    }
}

struct NativeStartupViewButton: View {
    let language: FullLanguage
    var compact = false
    let save: () -> Void

    var body: some View {
        Button(action: save) { Image(systemName: "bookmark") }
            .buttonStyle(NativeActionButtonStyle(compact: compact))
            .frame(width: compact ? NativeTheme.compactControlHeight : NativeTheme.controlHeight)
            .help(language.text("Save as startup view"))
            .accessibilityLabel(language.text("Save as startup view"))
            .accessibilityIdentifier("save-startup-view")
    }
}
