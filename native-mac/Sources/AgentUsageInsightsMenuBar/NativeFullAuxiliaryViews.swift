import AppKit
import SwiftUI

let nativeScrollbarInset: CGFloat = 16

extension View {
    func pointingHandOnHover() -> some View {
        onHover { inside in
            (inside ? NSCursor.pointingHand : NSCursor.arrow).set()
        }
    }
}

func nativeOrderedEfforts(_ values: [String]) -> [String] {
    let order = ["low", "medium", "high", "xhigh", "max"]
    func rank(_ value: String) -> Int {
        if value == "unknown" { return order.count + 1 }
        return order.firstIndex(of: value) ?? order.count
    }
    return values.sorted { (rank($0), $0) < (rank($1), $1) }
}

struct NativeFilterPicker: View {
    let name: String
    let values: [String]
    let selected: [String]
    let update: ([String]) -> Void
    @State private var showing = false
    @State private var search = ""
    @FocusState private var triggerFocused: Bool
    @Environment(\.locale) private var locale
    @Environment(\.runfacetPalette) private var palette

    var body: some View {
        let language = FullLanguage.preferred(in: [locale.identifier])
        let summary = selected.first.flatMap { selected.count == 1 ? $0 : nil }
        HStack(spacing: 0) {
            Button { showing.toggle() } label: {
                HStack(spacing: 5) {
                    Text(language.text(name))
                    if let summary {
                        Text(name == "Effort" ? language.text(summary) : summary)
                            .lineLimit(1).truncationMode(.tail).frame(maxWidth: 84).foregroundStyle(palette.link)
                    } else if selected.isEmpty {
                        Text(language.text("All")).foregroundStyle(palette.muted)
                    } else {
                        Text(String(format: language.text("%@ selected"), String(selected.count)))
                            .foregroundStyle(palette.link)
                    }
                    Image(systemName: showing ? "chevron.up" : "chevron.down")
                        .font(.system(size: 9, weight: .semibold)).accessibilityHidden(true)
                }
                .padding(.horizontal, 7).frame(minHeight: NativeTheme.compactControlHeight)
                .contentShape(Rectangle())
                .overlay {
                    if triggerFocused {
                        RoundedRectangle(cornerRadius: palette.radius / 2).strokeBorder(palette.link, lineWidth: 2)
                    }
                }
            }
            .buttonStyle(.plain)
            .focused($triggerFocused)
            .popover(isPresented: $showing, arrowEdge: .bottom) {
                NativeFilterOptions(name: name, values: values, selected: selected, search: $search, update: update)
                    .onExitCommand {
                        showing = false
                        triggerFocused = true
                    }
            }
            if let summary {
                Rectangle().fill(palette.border).frame(width: 1, height: 14).accessibilityHidden(true)
                Button {
                    triggerFocused = true
                    update([])
                } label: {
                    Image(systemName: "xmark").font(.system(size: 9, weight: .semibold))
                        .frame(width: 25, height: NativeTheme.compactControlHeight).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(Text(String(format: language.text("Remove %@ filter"), language.text(name))))
                .accessibilityHint(Text(name == "Effort" ? language.text(summary) : summary))
            }
        }
        .font(.system(size: 13))
        .background(palette.content, in: RoundedRectangle(cornerRadius: palette.radius / 2))
        .overlay(RoundedRectangle(cornerRadius: palette.radius / 2)
            .strokeBorder(selected.isEmpty ? palette.border : palette.link).allowsHitTesting(false))
        .onChange(of: showing) { if !$0 { search = "" } }
    }
}

// Shared with the isolated UI harness so tests exercise the popover's real controls.
struct NativeFilterOptions: View {
    let name: String
    let values: [String]
    let selected: [String]
    @Binding var search: String
    let update: ([String]) -> Void
    @Environment(\.locale) private var locale
    @Environment(\.runfacetPalette) private var palette

    var body: some View {
        let language = FullLanguage.preferred(in: [locale.identifier])
        let longList = values.count > 12
        let visible = fullVisibleFilterOptions(values, search: longList ? search : "")
        let allSelected = Set(selected) == Set(values)
        VStack(alignment: .leading, spacing: 6) {
            if longList { NativeSearchField(placeholder: language.text("Search options"), text: $search) }
            if visible.isEmpty {
                Text(language.text("No matching options.")).foregroundStyle(palette.muted)
            } else if visible.count > 8 {
                ScrollView { optionRows(visible, language: language) }
                    .frame(height: 216)
            } else {
                optionRows(visible, language: language)
            }
            if longList {
                Divider()
                HStack {
                    Button(language.text("Select all")) { update(values) }.disabled(allSelected)
                        .help(String(format: language.text("Select all %@ options"), String(values.count)))
                    Button(language.text("Clear selection")) { update([]) }.disabled(selected.isEmpty)
                    Spacer(minLength: 0)
                }
                .buttonStyle(.borderless).foregroundStyle(palette.link).font(.callout)
            }
        }
        .padding(8)
        .frame(width: name == "Effort" && !longList ? 156 : 264, alignment: .leading)
        .background(palette.window)
        .environment(\.colorScheme, palette.dark ? .dark : .light)
        .foregroundStyle(palette.text)
        .tint(palette.link)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(language.text(name))
    }

    private func optionRows(_ visible: [String], language: FullLanguage) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            ForEach(visible, id: \.self) { value in
                Toggle(isOn: Binding(get: { selected.contains(value) }, set: { checked in
                    update(checked ? selected + [value] : selected.filter { $0 != value })
                })) {
                    Text(name == "Effort" ? language.text(value) : value)
                        .lineLimit(2).frame(maxWidth: .infinity, alignment: .leading)
                }
                .toggleStyle(.checkbox).padding(.horizontal, 5).frame(minHeight: 24)
                .background(selected.contains(value) ? palette.soft : .clear,
                            in: RoundedRectangle(cornerRadius: palette.radius / 2))
            }
        }
    }
}

struct NativeDiagnosticsView: View {
    @Environment(\.locale) private var locale
    private var language: FullLanguage { .preferred(in: [locale.identifier]) }

    let value: FullSnapshot
    let viewIncomplete: () -> Void
    let openPricing: () -> Void

    private var incompleteConversations: Int? {
        value.stats.incomplete_conversations ?? (value.dataSource == .sessionLogs ? value.stats.incomplete_sessions : nil)
    }

    private var observedHealthMetrics: [String] {
        guard value.dataSource == .sessionLogs, let health = value.diagnostics?.health else { return [] }
        return ["recent_calls", "compaction", "descendants_compaction"].filter { (health[$0]?.with_evidence ?? 0) > 0 }
    }

    var body: some View {
        ScrollView {
            VStack(alignment:.leading,spacing:20) {
                language.localized("Data diagnostics").font(.title2.bold())
                language.localized("No source content is inspected here.").foregroundStyle(.secondary)
                GroupBox(language.text("Usage completeness · selected period and filters")) {
                    VStack(alignment:.leading,spacing:8) {
                        if value.total_conversations == 0 {
                            language.localized("No conversations in the selected view")
                        } else if let incomplete = incompleteConversations {
                            let complete = max(0, value.total_conversations - incomplete)
                            if value.dataSource == .sessionLogs {
                                language.localized("\(complete) / \(value.total_conversations) conversations fully analyzed")
                            } else {
                                language.localized("\(complete) / \(value.total_conversations) captured conversations analyzed")
                            }
                        } else {
                            language.localized("\(value.total_conversations) observed conversations")
                        }
                        if value.dataSource != .sessionLogs && value.total_conversations > 0 {
                            language.localized("Counts cover records captured by the Codex Hook. Coverage of all Codex activity is unknown.").foregroundStyle(.secondary)
                        }
                        if (incompleteConversations ?? 0) > 0 {
                            language.localized("Some conversations may have incomplete token totals.")
                            Button(language.text("View affected task groups")) { viewIncomplete() }
                                .buttonStyle(NativeActionButtonStyle(compact: true))
                                .textSelection(.disabled)
                        }
                        if let diagnostics=value.diagnostics, !diagnostics.reasons.isEmpty {
                            language.localized("Reason counts use own conversations, without double-counting inclusive parent totals.").font(.caption).foregroundStyle(.secondary)
                            ForEach(diagnostics.reasons) { reason in
                                language.localized("\(reason.reason) · \(reason.conversations) conversations · \(reason.occurrence_count) recorded occurrences · limits \(reason.configured_limits.map { $0.formatted() }.joined(separator:", "))").font(.callout)
                            }
                        }
                    }.frame(maxWidth:.infinity,alignment:.leading).padding(6)
                }
                GroupBox(language.text("Pricing coverage · not a log-read percentage")) {
                    VStack(alignment:.leading,spacing:8) {
                        if value.stats.total_tokens > 0 {
                            language.localized("\(Int(value.priced_coverage*100))% of selected tokens have configured prices")
                            if value.priced_coverage < 1 {
                                language.localized("Estimated cost excludes tokens without a configured price.")
                            }
                            if let diagnostics=value.diagnostics {
                                if !diagnostics.unpriced_models.isEmpty {
                                    language.localized("Unpriced models: \(diagnostics.unpriced_models.joined(separator: ", "))")
                                }
                                if diagnostics.unpriced_models_truncated { language.localized("Partial display: unpriced model list truncated to 256.").foregroundStyle(.orange) }
                            }
                            ProgressView(value: min(1, max(0, value.priced_coverage)))
                                .accessibilityLabel(language.text("Pricing coverage"))
                        } else {
                            language.localized("No tokens to price in the selected view")
                        }
                        Button(language.text("View configured pricing")) { openPricing() }
                            .buttonStyle(NativeActionButtonStyle(compact: true))
                            .textSelection(.disabled)
                    }.frame(maxWidth:.infinity,alignment:.leading).padding(6)
                }
                if let format = value.savedFormatRecognition {
                    formatRecognition(format)
                }
                let observedMetrics = observedHealthMetrics
                if !observedMetrics.isEmpty {
                    GroupBox(language.text("Health · locally observed history")) {
                        VStack(alignment: .leading, spacing: 8) {
                            language.localized("Coverage uses saved observations for conversations in the selected period and filters.").font(.caption)
                            ForEach(observedMetrics, id: \.self) { name in
                                if let counts = value.diagnostics?.health[name] {
                                    language.localized("\(name): Complete \(counts.complete) · Partial \(counts.partial) · Unknown \(counts.unknown)")
                                    if let zero = counts.confirmed_zero, zero > 0 {
                                        language.localized("Confirmed 0 events in \(zero) of these conversations.")
                                            .font(.caption).foregroundStyle(.secondary)
                                    }
                                }
                            }
                        }.frame(maxWidth: .infinity, alignment: .leading).padding(6)
                    }
                }
            }.textSelection(.enabled).padding(.vertical,6).padding(.trailing, nativeScrollbarInset)
        }
    }

    private func formatRecognition(_ format: FullCompatibility) -> some View {
        GroupBox(language.text("Format recognition · saved snapshot evidence")) {
            VStack(alignment: .leading, spacing: 8) {
                if (format.unknown_envelope_count ?? 0) > 0 {
                    Label {
                        language.localized("The saved scan found unrecognized record formats.")
                    } icon: {
                        Image(systemName: "exclamationmark.triangle")
                    }
                    .foregroundStyle(.orange)
                }
                if let status = format.status {
                    language.localized("Status: \(status)")
                }
                language.localized("Recognized: \(count(format.known_envelope_count)) · unrecognized: \(count(format.unknown_envelope_count)) · affected files: \(count(format.affected_files))")
                if let coverage = format.coverage, let impact = format.impact {
                    let percentage = "\(Int(coverage * 100))%"
                    language.localized("Coverage: \(percentage) · impact: \(impact)")
                }
                if let scanTime = format.last_scan_at {
                    if let schema = format.parser_schema_version {
                        language.localized("Last saved scan: \(scanTime) · parser schema: \(schema)")
                    } else {
                        language.localized("Last saved scan: \(scanTime)")
                    }
                }
                ForEach((format.unknown_reasons ?? [:]).keys.sorted(), id: \.self) { reason in
                    language.localized("\(reason): \(format.unknown_reasons?[reason] ?? 0)")
                }
                language.localized("Live in-memory compatibility state and a new source scan are unavailable in this read-only view. An unchecked record is not evidence of compatibility.").font(.caption).foregroundStyle(.secondary)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(6)
        }
    }

    private func count(_ value: Int?) -> String { value.map(String.init) ?? "Unknown" }
}

struct NativePricingReadOnlyView: View {
    @Environment(\.runfacetPalette) private var palette
    @Environment(\.locale) private var locale
    private var language: FullLanguage { .preferred(in: [locale.identifier]) }

    let profile: FullPricingProfile?
    let region: Locale
    let showsWebEditingGuidance: Bool
    var updater: NativePricingUpdater? = nil
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    language.localized("Pricing").font(.headline)
                    if let profile {
                        if updater == nil {
                            language.localized("Configured rates · \(profile.currency) · Read only in Native Full")
                                .foregroundStyle(palette.muted)
                        } else { Text(profile.currency).foregroundStyle(palette.muted) }
                    } else {
                        language.localized("Configured profile unavailable.").foregroundStyle(palette.muted)
                    }
                }.textSelection(.enabled)
                Spacer(minLength: 8)
                if showsWebEditingGuidance {
                    Link(destination: fullWebPricingURL) {
                        Label(language.text("Open Web pricing"), systemImage: "arrow.up.right")
                    }.buttonStyle(NativeActionButtonStyle(compact: true)).pointingHandOnHover()
                }
            }
            if let updater { NativePricingUpdateControls(updater: updater, region: region) }
            if let profile {
                DisclosureGroup(language.text("Rate details")) {
                    rateDetails(profile).padding(.top, 8)
                }
            }
        }
    }

    private func rateDetails(_ profile: FullPricingProfile) -> some View {
        VStack(alignment: .leading, spacing: 8) {
                language.localized("Version \(profile.profile_version) · effective \(profile.effective_from) · \(profile.currency)").textSelection(.enabled)
                language.localized("Source: \(profile.source) · \(profile.provenance)").foregroundStyle(.secondary)
                if updater == nil {
                    language.localized("Values are from the configured canonical profile at the last successful read. Matching bundled values does not establish official retrieval, price history or restoration support.").font(.caption).foregroundStyle(.secondary)
                }
                language.localized("Rates per 1 million tokens · profile schema \(profile.schema_version)").font(.headline)
                Table(profile.model_rates) {
                    TableColumn(language.text("Model"),value:\.model).width(min:180,ideal:260)
                    TableColumn(language.text("Input")) { Text($0.input.formatted(.number.locale(region))) }
                    TableColumn(language.text("Cached input")) { Text($0.cached_input.formatted(.number.locale(region))) }
                    TableColumn(language.text("Cache write")) { Text($0.cache_write.formatted(.number.locale(region))) }
                    TableColumn(language.text("Output")) { Text($0.output.formatted(.number.locale(region))).padding(.trailing, nativeScrollbarInset) }
                }.frame(height: 240)
                if updater == nil {
                    language.localized("Native price history/restore: \(profile.history_status). Save, import, export and reset are not available in this read-only preview.").font(.caption).foregroundStyle(.secondary)
                }
        }
    }
}

struct NativeTimelineLegend: View {
    @Environment(\.locale) private var locale
    private var language: FullLanguage { .preferred(in: [locale.identifier]) }

    let groups: [FullGroup]
    @Binding var hiddenSeries: Set<String>
    let color: (FullGroup) -> Color
    @State private var expanded = false
    private let spacing: CGFloat = 12
    private let disclosureWidth: CGFloat = 36

    var body: some View {
        Group {
            if expanded {
                HStack(alignment: .top, spacing: spacing) {
                    NativeLegendRows(spacing: spacing) {
                        ForEach(groups) { seriesButton($0) }
                    }
                    disclosure
                }
            } else {
                GeometryReader { geometry in
                    let count = visibleCount(geometry.size.width)
                    HStack(spacing: spacing) {
                        HStack(spacing: spacing) {
                            ForEach(groups.prefix(count)) { seriesButton($0) }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        if count < groups.count { disclosure }
                    }
                }.frame(height: NativeTheme.compactControlHeight)
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(language.text("Timeline series visibility"))
    }

    private func visibleCount(_ availableWidth: CGFloat) -> Int {
        let widths = groups.map(width)
        if widths.reduce(0, +) + spacing * CGFloat(groups.count - 1) <= availableWidth { return groups.count }
        var used = disclosureWidth
        return widths.prefix { itemWidth in
            used += itemWidth + spacing
            return used <= availableWidth
        }.count
    }

    private func width(_ group: FullGroup) -> CGFloat {
        let attributes: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: 13)]
        return min(226, ceil((group.label as NSString).size(withAttributes: attributes).width) + 38)
    }

    private func seriesButton(_ group: FullGroup) -> some View {
        let isVisible = !hiddenSeries.contains(group.key)
        let seriesColor = color(group)
        return Button {
            if hiddenSeries.contains(group.key) { hiddenSeries.remove(group.key) }
            else { hiddenSeries.insert(group.key) }
        } label: {
            HStack(spacing: 6) {
                Circle()
                    .fill(isVisible ? seriesColor : .clear)
                    .overlay(Circle().strokeBorder(seriesColor, lineWidth: 1))
                    .frame(width: 10, height: 10)
                    .accessibilityHidden(true)
                Text(group.label).lineLimit(1).truncationMode(.middle)
            }
            .padding(.horizontal, 11)
            .frame(width: width(group), height: NativeTheme.compactControlHeight, alignment: .leading)
        }
        .buttonStyle(NativeTimelineSeriesButtonStyle(seriesColor: seriesColor, isVisible: isVisible))
        .accessibilityLabel(group.label)
        .accessibilityAddTraits(isVisible ? .isSelected : [])
        .help(group.label)
    }

    private var disclosure: some View {
        let title = expanded ? "Show fewer series" : "Show all series"
        return Button { expanded.toggle() } label: {
            Image(systemName: expanded ? "chevron.up" : "chevron.down")
        }
        .buttonStyle(NativeActionButtonStyle(compact: true))
        .frame(width: disclosureWidth)
        .accessibilityLabel(title)
        .help(title)
    }
}

private struct NativeTimelineSeriesButtonStyle: ButtonStyle {
    @Environment(\.runfacetPalette) private var palette
    @Environment(\.isFocused) private var focused
    let seriesColor: Color
    let isVisible: Bool

    func makeBody(configuration: Configuration) -> some View {
        let shape = RoundedRectangle(cornerRadius: palette.radius / 2)
        let tint = configuration.isPressed ? 0.22 : isVisible ? 0.12 : 0
        return configuration.label.font(.system(size: 13))
            .foregroundStyle(isVisible ? palette.text : palette.muted)
            .background {
                shape.fill(palette.window)
                    .overlay(shape.fill(seriesColor.opacity(tint)))
            }
            .overlay {
                shape.strokeBorder(palette.border, lineWidth: 1)
                    .overlay(shape.strokeBorder(focused ? palette.link : seriesColor.opacity(isVisible ? 0.68 : 0.28),
                                                lineWidth: focused ? 2 : 1))
            }
            .contentShape(.interaction, shape)
    }
}

private struct NativeLegendRows: Layout {
    let spacing: CGFloat

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width ?? subviews.reduce(0) { $0 + $1.sizeThatFits(.unspecified).width + spacing }
        let rows = positions(width: width, subviews: subviews)
        return CGSize(width: width, height: rows.last.map { $0.y + NativeTheme.compactControlHeight } ?? 0)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for (subview, position) in zip(subviews, positions(width: bounds.width, subviews: subviews)) {
            subview.place(at: CGPoint(x: bounds.minX + position.x, y: bounds.minY + position.y), proposal: .unspecified)
        }
    }

    private func positions(width: CGFloat, subviews: Subviews) -> [CGPoint] {
        var x: CGFloat = 0
        var y: CGFloat = 0
        return subviews.map { subview in
            let size = subview.sizeThatFits(.unspecified)
            if x > 0, x + size.width > width {
                x = 0
                y += NativeTheme.compactControlHeight + 4
            }
            let point = CGPoint(x: x, y: y)
            x += size.width + spacing
            return point
        }
    }
}

struct NativeAboutView: View {
    @Environment(\.runfacetPalette) private var palette
    @Environment(\.locale) private var locale
    private var language: FullLanguage { .preferred(in: [locale.identifier]) }
    var noticesDirectory = Bundle.main.bundleURL.appendingPathComponent("Contents/Resources")
    var openFAQ: (() -> Void)? = nil

    private let notices = [
        (title: "Native helper", path: "THIRD_PARTY_NOTICES.md"),
        (title: "Product", path: "ProductThirdPartyNotices.md"),
        (title: "Python licenses", path: "SyntheticHelper/python/lib/python3.13/LICENSE.txt"),
    ]
    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            GroupBox {
                HStack(alignment: .center, spacing: 12) {
                    Image(nsImage: RunfacetBrand.logo).resizable().scaledToFit()
                        .frame(width: 48, height: 48).accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 4) {
                        Text(RunfacetBrand.name).font(.title2.bold()).accessibilityAddTraits(.isHeader)
                        Text(verbatim: language.text(RunfacetBrand.tagline)).foregroundStyle(palette.muted)
                    }.textSelection(.enabled)
                    Spacer()
                    if let openFAQ {
                        Button(action: openFAQ) {
                            Label(language.text("FAQ"), systemImage: "questionmark.circle")
                        }
                        .buttonStyle(NativeActionButtonStyle(compact: true))
                    }
                }.frame(maxWidth: .infinity, alignment: .leading)
            }
            GroupBox {
                Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 0) {
                    infoRow("Version") { buildValue("CFBundleShortVersionString") }
                    Divider()
                    infoRow("Build") { buildIdentity }
                    if let channel = buildChannel {
                        Divider()
                        infoRow("Channel") { language.localized(channel) }
                    }
                    Divider()
                    infoRow("Overview") {
                        language.localized("Explore token usage and estimated cost across projects, models, and conversations.")
                    }
                    Divider()
                    infoRow("Data & Privacy") {
                        language.localized("The app uses local snapshots of normalized usage metadata. Prompts, responses, and tool output are excluded from snapshots.")
                    }
                    Divider()
                    infoRow("Codex Hook") {
                        language.localized("Runfacet usually excludes Auto-review tokens from Hook totals. Codex may count them in its own usage totals.")
                    }
                    Divider()
                    infoRow("Runtime") {
                        language.localized("Bundled CPython 3.13.11 runs the local usage helper. A separate Python installation is unnecessary.")
                    }
                    Divider()
                    infoRow("Developer") {
                        Link(destination: RunfacetBrand.developerWebsite) {
                            HStack(alignment: .center, spacing: 7) {
                                if let logo = NSImage(contentsOf: noticesDirectory.appendingPathComponent("exaedge_logo_white.svg")) {
                                    Image(nsImage: logo).resizable().scaledToFit()
                                        .frame(maxWidth: 112, maxHeight: 19)
                                        .padding(.horizontal, 7).padding(.vertical, 4)
                                        .background(Color(red: 0.13, green: 0.09, blue: 0.19),
                                                    in: RoundedRectangle(cornerRadius: 5))
                                        .accessibilityHidden(true)
                                } else { language.localized("ExaEdge") }
                                Image(systemName: "arrow.up.right").accessibilityHidden(true)
                            }.contentShape(Rectangle())
                        }.accessibilityLabel(language.text("ExaEdge website")).textSelection(.disabled).pointingHandOnHover()
                    }
                }.frame(maxWidth: .infinity, alignment: .leading)
            }.layoutPriority(1)
            Divider()
            VStack(alignment: .leading, spacing: 10) {
                language.localized("Third-party notices").font(.headline).accessibilityAddTraits(.isHeader).textSelection(.enabled)
                NativeNoticeReader(document: noticeDocument, label: language.text("Third-party notices"),
                                   linkColor: NSColor(palette.link))
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background(palette.window)
                    .clipShape(RoundedRectangle(cornerRadius: palette.radius))
            }
        }
    }
    private func buildValue(_ key: String) -> Text {
        guard let value = Bundle.main.object(forInfoDictionaryKey: key) as? String else {
            return language.localized("Unavailable")
        }
        return Text(verbatim: value)
    }

    private var buildIdentity: Text {
        var value = buildValue("CFBundleVersion")
        if let revision = Bundle.main.object(forInfoDictionaryKey: "RunfacetBuildRevision") as? String, !revision.isEmpty {
            value = Text("\(value) · \(Text(verbatim: revision))")
        }
        return value
    }

    private var buildChannel: LocalizedStringKey? {
        switch Bundle.main.object(forInfoDictionaryKey: "RunfacetBuildChannel") as? String {
        case "internal": "Internal"
        case "test": "Test"
        default: nil
        }
    }

    private func infoRow<Content: View>(_ title: String, @ViewBuilder content: () -> Content) -> some View {
        GridRow(alignment: .center) {
            language.localized(LocalizedStringKey(title)).font(.callout.weight(.semibold))
                .frame(minWidth: 118, alignment: .leading).padding(.vertical, 7)
            content().font(.callout).foregroundStyle(palette.muted)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, 7)
        }.textSelection(.enabled)
    }

    private var noticeDocument: NSAttributedString {
        let document = NSMutableAttributedString()
        let color = NSColor(palette.text)
        let headingStyle = NSMutableParagraphStyle()
        headingStyle.paragraphSpacing = 8
        let headingAttributes: [NSAttributedString.Key: Any] = [
            .font: NSFont.systemFont(ofSize: 12, weight: .semibold),
            .foregroundColor: color,
            .paragraphStyle: headingStyle,
        ]
        for (index, notice) in notices.enumerated() {
            if index > 0 {
                document.append(NSAttributedString(string: "\n\n"))
            }
            document.append(NSAttributedString(string: language.text(notice.title) + "\n", attributes: headingAttributes))
            document.append(NativeNoticeDocument.render(noticeText(notice.path), color: color,
                                                       markdown: notice.path.hasSuffix(".md")))
        }
        return document
    }

    private func noticeText(_ path: String) -> String {
        let file=noticesDirectory.appendingPathComponent(path)
        guard let data=try? Data(contentsOf:file),data.count<=256*1024,let text=String(data:data,encoding:.utf8) else { return "Bundled notice unavailable." }
        return text
    }
}

enum NativeNoticeDocument {
    private static let inline = #/\[([^\]\n]+)\]\((https://[^)\s]+)\)|`([^`\n]+)`/#
    private static let heading = #/^(#{1,6}) +/#

    static func render(_ source: String, color: NSColor, markdown: Bool) -> NSAttributedString {
        let literal: [NSAttributedString.Key: Any] = [
            .font: NSFont.monospacedSystemFont(ofSize: 13, weight: .regular),
            .foregroundColor: color,
        ]
        guard markdown else { return NSAttributedString(string: source, attributes: literal) }

        let document = NSMutableAttributedString()
        let text = source as NSString
        var offset = 0
        var inLicense = false
        while offset < text.length {
            var end = 0
            var contentEnd = 0
            text.getLineStart(nil, end: &end, contentsEnd: &contentEnd, for: NSRange(location: offset, length: 0))
            let line = text.substring(with: NSRange(location: offset, length: contentEnd - offset))
            let original = text.substring(with: NSRange(location: offset, length: end - offset))
            let lineEnding = text.substring(with: NSRange(location: contentEnd, length: end - contentEnd))
            offset = end
            // The packaged generator wraps license bodies in a text fence. Keep their exact text.
            if line == (inLicense ? "```" : "```text") {
                inLicense.toggle()
            } else if inLicense {
                document.append(NSAttributedString(string: original, attributes: literal))
            } else {
                var content = line[...]
                var font = NSFont.systemFont(ofSize: 13)
                if let marker = line.firstMatch(of: heading) {
                    content = line[marker.range.upperBound...]
                    font = NSFont.systemFont(ofSize: marker.1.count == 1 ? 16 : 14, weight: .semibold)
                }
                let attributes: [NSAttributedString.Key: Any] = [.font: font, .foregroundColor: color]
                var start = content.startIndex
                for match in content.matches(of: inline) {
                    document.append(NSAttributedString(string: String(content[start..<match.range.lowerBound]), attributes: attributes))
                    if let label = match.1, let target = match.2 {
                        var link = attributes
                        if let url = URL(string: String(target)), url.host != nil, url.user == nil, url.password == nil {
                            link[.link] = url
                        }
                        document.append(NSAttributedString(string: String(label), attributes: link))
                    } else if let code = match.3 {
                        document.append(NSAttributedString(string: String(code), attributes: literal))
                    }
                    start = match.range.upperBound
                }
                document.append(NSAttributedString(string: String(content[start...]) + lineEnding, attributes: attributes))
            }
        }
        return document
    }
}

private struct NativeNoticeReader: NSViewRepresentable {
    let document: NSAttributedString
    let label: String
    let linkColor: NSColor

    func makeNSView(context: Context) -> NSScrollView {
        let scrollView = NSTextView.scrollableTextView()
        scrollView.drawsBackground = false
        scrollView.setAccessibilityLabel(label)
        if let textView = scrollView.documentView as? NSTextView {
            textView.drawsBackground = false
            textView.isEditable = false
            textView.isSelectable = true
            textView.textContainerInset = NSSize(width: 12, height: 12)
        }
        return scrollView
    }

    func updateNSView(_ scrollView: NSScrollView, context: Context) {
        scrollView.setAccessibilityLabel(label)
        guard let textView = scrollView.documentView as? NSTextView,
              let storage = textView.textStorage else { return }
        textView.linkTextAttributes = [.foregroundColor: linkColor,
                                       .underlineStyle: NSUnderlineStyle.single.rawValue]
        if !storage.isEqual(to: document) { storage.setAttributedString(document) }
    }
}
