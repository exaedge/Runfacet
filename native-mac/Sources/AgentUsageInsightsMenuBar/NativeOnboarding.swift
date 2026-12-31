import AppKit
import SwiftUI

struct ManagedHookLocation {
    let root: URL
    let codexHome: URL
    let telemetryLog: URL?
    var capture: URL { root.appendingPathComponent("hook.sqlite3") }
    var projection: URL { root.appendingPathComponent("projection.json") }

    static func bundled(externalConfig: URL?) -> Self? {
        let bundle = Bundle.main
        guard bundle.object(forInfoDictionaryKey: "AUIManagedHook") as? Bool == true, externalConfig == nil else { return nil }
        if bundle.object(forInfoDictionaryKey: "AUIManagedHookTest") as? Bool == true {
            let fixture = bundle.bundleURL.deletingLastPathComponent().appendingPathComponent("onboarding-fixture")
            return Self(root: fixture.appendingPathComponent("data"), codexHome: fixture.appendingPathComponent("codex"), telemetryLog: nil)
        }
        return local()
    }

    // Also used by the installed dashboard for pricing only. No hook registration.
    static func local() -> Self? {
        let manager = FileManager.default
        guard let support = manager.urls(for: .applicationSupportDirectory, in: .userDomainMask).first else { return nil }
        let environment = ProcessInfo.processInfo.environment
        let home = manager.homeDirectoryForCurrentUser
        let codex = environment["CODEX_HOME"].flatMap { $0.hasPrefix("/") ? URL(fileURLWithPath: $0) : nil }
            ?? home.appendingPathComponent(".codex")
        let telemetry = environment["AGENT_USAGE_CODEX_OTEL_LOG"].flatMap { $0.hasPrefix("/") ? URL(fileURLWithPath: $0) : nil }
        return Self(root: support.appendingPathComponent("Runfacet/Managed Codex"), codexHome: codex, telemetryLog: telemetry)
    }
}

struct ManagedHookReply: Decodable {
    struct FirstRecord: Decodable {
        let tokens: Int
        let model: String
        let time: String
    }
    let state: String
    let error: String?
    let config: String?
    let first: FirstRecord?
    let hasUsage: Bool?
    let cleared: Bool?
}

struct NativeOnboardingCard: View {
    @ObservedObject var coordinator: UsageCoordinator
    let onHelp: () -> Void
    let onConversations: () -> Void
    let hasSnapshot: Bool
    @State private var confirming = false
    @State private var showRecovery = false
    @State private var showingSample = false

    var body: some View {
        content.onChange(of: hasSnapshot ? coordinator.managedFirst?.time : nil) { time in
            if time != nil, #available(macOS 14, *) {
                AccessibilityNotification.Announcement("First usage recorded").post()
            }
        }
    }

    @ViewBuilder private var content: some View {
        if let location = coordinator.managedHook {
            if let first = coordinator.managedFirst, hasSnapshot {
                GroupBox {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("First usage recorded").font(.headline).accessibilityAddTraits(.isHeader)
                        Text("\(first.tokens.formatted()) tokens · \(first.model) · \(fullLocalDateTime(first.time, region: .autoupdatingCurrent, includeZone: true))")
                        Button("View conversations", action: onConversations)
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
            } else if !hasSnapshot || coordinator.managedIssue != nil
                        || ["disconnected", "waiting", "setup"].contains(coordinator.managedState) {
                GroupBox {
                    VStack(alignment: .leading, spacing: 8) {
                        if showingSample {
                            Text("Sample data").font(.headline).accessibilityAddTraits(.isHeader)
                            LabeledContent("Total tokens", value: "1,200")
                            LabeledContent("Input tokens", value: "1,000")
                            LabeledContent("Output tokens", value: "200")
                            Button("Back to setup") { showingSample = false }
                        } else if coordinator.managedState == "codex-missing" && coordinator.managedIssue == nil {
                            Text("Set up Codex first").font(.headline).accessibilityAddTraits(.isHeader)
                            Text("Open Codex and complete its initial setup. Then return to Runfacet and check again.")
                            Button("Check again") { coordinator.runManagedHook("refresh") }
                            Button("Explore sample data") { showingSample = true }
                        } else if coordinator.managedState == "waiting" && coordinator.managedIssue == nil {
                            Text("Waiting for your first usage record").font(.headline).accessibilityAddTraits(.isHeader)
                            Text("In Codex, go to Settings → Hooks and trust Record Runfacet usage. Send a message in a local Codex chat, then return here.")
                            DisclosureGroup("Check Codex hook", isExpanded: $showRecovery) {
                                Text("If the hook is missing, reopen Codex and review Settings → Hooks. In Codex CLI, use /hooks. Runfacet updates this view when usage arrives.")
                                Button("Check connection") { coordinator.runManagedHook("connect") }.disabled(coordinator.managedBusy)
                            }
                        } else if let issue = coordinator.managedIssue {
                            Text(hasSnapshot ? "Couldn’t refresh usage" : "Couldn’t add the Runfacet hook").font(.headline)
                            Text(issue)
                            Button(hasSnapshot ? "Check connection" : "Try again") {
                                if hasSnapshot { coordinator.runManagedHook("refresh") }
                                else { confirming = true }
                            }
                        } else if coordinator.managedState == "disconnected" && hasSnapshot {
                            Text("Codex disconnected. Saved usage and settings were kept.").font(.headline)
                            Button("Connect Codex") { confirming = true }
                        } else if coordinator.managedState == "empty" || coordinator.managedState == "disconnected" || coordinator.managedState == "removed" {
                            Text("No saved usage").font(.headline)
                            Text("If the hook remains connected, new Codex activity will appear here. To reconnect, add the recording hook and review it in Codex.")
                            Button("Connect Codex") { confirming = true }
                        } else if coordinator.managedState == "setup" {
                            Text("Connect Codex").font(.headline).accessibilityAddTraits(.isHeader)
                            Text("Record usage from local Codex chats and see it in Runfacet.")
                            Button("Connect Codex") { confirming = true }.keyboardShortcut(.defaultAction)
                            Button("Explore sample data") { showingSample = true }
                        } else {
                            ProgressView("Checking saved usage…").controlSize(.small)
                        }
                        if !hasSnapshot && !showingSample { Button("View manual setup", action: onHelp) }
                    }.frame(maxWidth: .infinity, alignment: .leading).disabled(coordinator.managedBusy)
                }
                .sheet(isPresented: $confirming) {
                    VStack(alignment: .leading, spacing: 14) {
                        Text("Connect Codex").font(.title2.bold()).accessibilityAddTraits(.isHeader)
                        Text("Runfacet adds a PostModelRequest hook named Record Runfacet usage. Review and trust it in Codex after adding it. The hook saves token counts, models, and timestamps on this Mac.")
                        Text(location.capture.path).font(.caption).textSelection(.enabled)
                        Text("Recording starts with new requests after you trust the hook. Other hooks and Codex session logs are kept.")
                        HStack {
                            Button("Cancel") { confirming = false }.keyboardShortcut(.cancelAction)
                            Spacer()
                            Button("Add Runfacet hook") {
                                confirming = false
                                coordinator.runManagedHook("connect")
                            }.keyboardShortcut(.defaultAction)
                        }
                    }.padding(24).frame(width: 500)
                }
            }
        }
    }
}

struct NativeDataPrivacy: View {
    enum Operation: String, Identifiable {
        case disconnect, delete, uninstall
        var id: Self { self }
        var title: String {
            switch self {
            case .disconnect: "Disconnect Codex"
            case .delete: "Delete Saved Usage"
            case .uninstall: "Prepare to Uninstall"
            }
        }
        var explanation: String {
            switch self {
            case .disconnect: "Remove the Runfacet-owned recording hook. Usage and settings stay on this Mac. Manually registered or edited hooks need review in Codex."
            case .delete: "Delete Runfacet’s managed capture, saved usage, and matching metadata. Settings, session logs, and external data stay on this Mac. A connected hook can record new usage."
            case .uninstall: "Disconnect the Runfacet-owned hook before quitting. Keep or remove the app’s managed usage and settings, then move Runfacet to the Trash in Finder."
            }
        }
    }

    @ObservedObject var coordinator: UsageCoordinator
    let showHelp: () -> Void
    @State private var operation: Operation?
    @State private var keepData = true

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Data & Privacy").font(.headline)
            if let location = coordinator.managedHook {
                HStack {
                    ForEach([Operation.disconnect, .delete, .uninstall]) { action in
                        Button(action.title + "…") { keepData = true; operation = action }
                    }
                }.disabled(coordinator.managedBusy)
                if let issue = coordinator.managedIssue {
                    Text(issue).foregroundStyle(.orange).textSelection(.enabled)
                    Button("Review manual setup", action: showHelp)
                } else if coordinator.managedState == "uninstall-ready" {
                    Text("Ready to uninstall. Quit Runfacet, then move the app to the Trash in Finder.")
                } else if let notice = coordinator.managedNotice { Text(notice) }
                if FileManager.default.fileExists(atPath: location.root.path) {
                    Button("Show Data Folder") { NSWorkspace.shared.open(location.root) }
                }
            } else {
                Text("This build reads an existing configuration. Review your manual Hook and storage setup in Codex.")
                Button("Runfacet Help", action: showHelp)
            }
        }.frame(maxWidth: .infinity, alignment: .leading)
        .sheet(item: $operation) { action in
            VStack(alignment: .leading, spacing: 14) {
                Text(action.title).font(.title2.bold()).accessibilityAddTraits(.isHeader)
                Text(action.explanation)
                if action == .uninstall { Toggle("Keep saved usage and settings", isOn: $keepData) }
                HStack {
                    Button("Cancel") { operation = nil }.keyboardShortcut(.cancelAction)
                    Spacer()
                    Button(action.title, role: action == .delete || !keepData ? .destructive : nil) {
                        operation = nil
                        coordinator.runManagedHook(action == .uninstall && !keepData ? "uninstall-delete" : action.rawValue)
                    }
                }
            }.padding(24).frame(width: 500)
        }
    }
}

enum NativeAboutSection: String, CaseIterable, Identifiable {
    case about, faq, releaseNotes
    var id: Self { self }
    var title: String {
        switch self {
        case .about: "About"
        case .faq: "FAQ"
        case .releaseNotes: "Release Notes"
        }
    }
}

struct NativeAboutTabs: View {
    @Binding var selection: NativeAboutSection
    let language: FullLanguage
    private let sections: [NativeAboutSection] = [.about, .releaseNotes]
    @Environment(\.runfacetPalette) private var palette
    @Environment(\.displayScale) private var displayScale
    @FocusState private var focusedSection: NativeAboutSection?
    @State private var hoveredSection: NativeAboutSection?

    var body: some View {
        HStack(spacing: 24) {
            ForEach(sections) { section in
                let selected = section == selection
                Button {
                    selection = section
                } label: {
                    Text(language.text(section.title))
                        .font(.system(size: 14, weight: selected ? .semibold : .medium))
                        .foregroundStyle(selected || hoveredSection == section ? palette.link : palette.muted)
                        .padding(.horizontal, 10)
                        .frame(height: 30)
                        .contentShape(Rectangle())
                        .overlay(alignment: .bottom) {
                            if selected {
                                palette.link.frame(height: 2).allowsHitTesting(false)
                            }
                        }
                        .overlay {
                            if focusedSection == section {
                                RoundedRectangle(cornerRadius: 4)
                                    .strokeBorder(palette.link, lineWidth: 1)
                                    .padding(2)
                                    .allowsHitTesting(false)
                            }
                        }
                }
                .buttonStyle(.plain)
                .focusable()
                .focused($focusedSection, equals: section)
                .onMoveCommand { direction in move(direction, from: section) }
                .onHover { hovering in
                    if hovering { hoveredSection = section }
                    else if hoveredSection == section { hoveredSection = nil }
                }
                .accessibilityAddTraits(selected ? .isSelected : [])
            }
        }
        .frame(maxWidth: NativeHelpView.readingWidth, alignment: .leading)
        .background(alignment: .bottom) {
            palette.border.frame(height: 1 / displayScale).accessibilityHidden(true)
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(language.text("About sections"))
    }

    private func move(_ direction: MoveCommandDirection, from section: NativeAboutSection) {
        guard direction == .left || direction == .right,
              let current = sections.firstIndex(of: section) else { return }
        let next = current + (direction == .left ? -1 : 1)
        guard sections.indices.contains(next) else { return }
        selection = sections[next]
        focusedSection = sections[next]
    }
}

struct NativeHelpView: View {
    let section: NativeAboutSection
    let language: FullLanguage
    @Environment(\.runfacetPalette) private var palette
    static let readingWidth: CGFloat = 660

    static let faq: [(String, [(String, String)])] = [
        ("Getting started", [
            ("How do I get started?",
             "In Runfacet, open Settings → Data source and expand Codex Hook setup. Add the recorder to your Codex user hooks.json, then trust Record Runfacet usage in Codex Desktop under Settings → Hooks. In Codex CLI, use /hooks. Complete a request in a local Codex chat, then check Runfacet’s Overview."),
            ("Where do I see my usage?",
             "Use the menu-bar icon for a quick look. Choose Open Full View to explore Overview, Activity, and Conversations."),
            ("Why am I not seeing any usage?",
             "Check that Codex trusts Record Runfacet usage, send one message in a local chat, and return to Runfacet. Try a wider period or check the last successful refresh. If the hook is missing, reopen Codex and check its Hooks settings."),
            ("How often does Runfacet refresh and record usage limits?",
             "Compact refreshes once a minute by default. Right-click Refresh to change the interval. To record your Codex usage limits every 15 minutes, open Activity → Codex Usage Limits and choose Enable 15-minute history."),
            ("Does closing the window stop recording?",
             "Closing Full View leaves the recorder configured in Codex. While the recorder remains installed and trusted, Codex can run it on future requests."),
        ]),
        ("Data sources", [
            ("What are Codex Hook and Session logs?",
             "Codex Hook records new requests after you register and trust the recorder. If configured, Session logs can show earlier usage still present in local Codex logs. Runfacet’s Session logs reader is unofficial and relies on Codex’s internal log format. A Codex update can make records incomplete or unreadable. Use data from Session logs at your own risk."),
            ("How does Runfacet use OpenTelemetry for Effort?",
             "Runfacet can use local OpenTelemetry metadata from Codex to show the reasoning effort (Effort) for matching Codex Hook records. The hook supplies usage counts. If Runfacet cannot match a single effort value to a record, it shows Unknown. To use OTLP, configure a Codex exporter to send logs to a local receiver."),
            ("What do SIDE and SUB mean in Conversations?",
             "When you select Session logs, SIDE marks a side chat and SUB marks a child agent. A child groups under its parent when both are in the current view. If the parent is outside that view or the relationship is unavailable, the child can appear on its own. Overall Stats count each conversation's tokens and estimated cost once. Codex Hook lists conversations individually."),
        ]),
        ("Reading usage", [
            ("What is the difference between Tokens and Reasoning tokens?",
             "Tokens is the sum of input and output tokens. Reasoning tokens are the portion of output tokens the model used for internal reasoning. They are already included in the total. For example, with 800 input tokens and 200 output tokens including 150 reasoning tokens, Tokens shows 1,000 and Reasoning tokens shows 150."),
            ("Why is my total different from Codex?",
             "Compare the same time range first. Codex may include Auto-review tokens that Runfacet usually excludes from Hook totals."),
            ("Is the estimated cost my bill?",
             "It estimates API-equivalent cost for tokens with known prices. Pricing coverage shows the priced share. Subscription and invoice amounts are separate."),
        ]),
        ("Data and app management", [
            ("Where is usage stored?",
             "Runfacet stores its usage data on this Mac. For a manually configured Codex Hook, the recorder command in your Codex user hooks.json specifies the path to the SQLite capture. Codex keeps its own session logs separately."),
            ("Does Runfacet store my chats or transmit my usage?",
             "Usage storage contains metadata such as counts, models, and times. It excludes prompts, responses, and tool output. Usage refresh reads local data."),
            ("How long does the Hook database retain data?",
             "It retains up to 72 hours and 50,000 attempts. New writes remove older entries. If the window reaches the limit, new attempts cannot be added until there is room. The file can retain its previous size."),
            ("How do I stop recording and keep usage?",
             "If Data & Privacy offers Disconnect Codex, use it to remove the Runfacet-managed hook. For a manual setup, remove only the Runfacet recorder entry from your Codex user hooks.json. In either case, existing usage stays on this Mac. To stop usage-limit history, choose Stop recording in Activity → Codex Usage Limits."),
            ("How do I delete saved usage?",
             "If Data & Privacy offers Delete Saved Usage, it deletes Runfacet’s managed usage. For a manual setup, first stop the recorder, then check the capture path in your Hook configuration before deleting any files. Codex chats and session logs are stored separately."),
            ("How do I check my version or update?",
             "Open Runfacet → About Runfacet for the version and build. Quit Runfacet before replacing it with an installer from your distribution channel."),
            ("How do I uninstall Runfacet?",
             "If Data & Privacy offers Prepare to Uninstall, use it to disconnect the managed hook and choose whether to keep its usage and settings. For a manual setup, remove the Runfacet recorder entry from your Codex user hooks.json. If usage-limit recording is enabled, stop it from Activity → Codex Usage Limits. Then quit Runfacet and move the app to the Trash."),
        ]),
    ]

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                Text(language.text(section.title)).font(.title2.bold()).accessibilityAddTraits(.isHeader)
                if section == .faq {
                    ForEach(Self.faq, id: \.0) { title, entries in
                        VStack(alignment: .leading, spacing: 14) {
                            Text(language.text(title)).font(.title3.weight(.semibold)).accessibilityAddTraits(.isHeader)
                            ForEach(entries, id: \.0) { question, answer in
                                VStack(alignment: .leading, spacing: 5) {
                                    Text(language.text(question)).font(.headline).accessibilityAddTraits(.isHeader)
                                    Text(language.text(answer)).foregroundStyle(palette.muted)
                                }
                            }
                        }
                    }
                } else {
                    releaseNotes
                }
            }
            .frame(maxWidth: Self.readingWidth, alignment: .leading)
            .padding(.trailing, nativeScrollbarInset)
            .padding(.vertical, 8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .textSelection(.enabled)
        }
    }

    @ViewBuilder private var releaseNotes: some View {
        if let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String,
           let build = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String {
            Text("Installed version \(version) (Build \(build))").foregroundStyle(palette.muted)
        }
        VStack(alignment: .leading, spacing: 6) {
            Text("0.3.6").font(.headline).accessibilityAddTraits(.isHeader)
            Text("Claude Code (preview) reads usage from local session logs.")
                .foregroundStyle(palette.muted)
            Text("Check for pricing updates and review changes before applying them.")
                .foregroundStyle(palette.muted)
        }
        if let url = Self.releaseNotesURL {
            Link("Open distribution page", destination: url)
                .tint(palette.link).textSelection(.disabled).pointingHandOnHover()
        }
    }

    static var releaseNotesURL: URL? {
        guard let configured = Bundle.main.object(forInfoDictionaryKey: "RunfacetReleaseNotesURL") as? String,
              let url = URL(string: configured), url.scheme == "https", url.host != nil,
              url.user == nil, url.password == nil else { return nil }
        return url
    }
}
