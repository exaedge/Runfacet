import SwiftUI

struct NativePricingUpdateControls: View {
    @ObservedObject var updater: NativePricingUpdater
    let region: Locale
    @Environment(\.locale) private var locale
    @Environment(\.runfacetPalette) private var palette
    @State private var restoreToken: String?
    @State private var confirmingRestore = false
    private var language: FullLanguage { .preferred(in: [locale.identifier]) }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if let status = updater.status, let version = status.profile_version {
                LabeledContent(language.text("Active pricing catalog"), value: version)
                if let date = status.applied_at, let applied = fullParseDate(date) {
                    LabeledContent(language.text("Applied"), value: applied.formatted(.dateTime.locale(region)))
                }
            }
            if let checked = updater.lastChecked {
                LabeledContent(language.text("Last checked"), value: checked.formatted(.dateTime.locale(region)))
            }
            Toggle(language.text("Check automatically every 24 hours"), isOn: Binding(
                get: { updater.automaticEnabled }, set: { updater.setAutomatic($0) }))
                .disabled(!updater.distributionAvailable)
            language.localized("Only the pricing catalog is downloaded. Usage data stays on this Mac.")
                .font(.caption).foregroundStyle(palette.muted)
            HStack(spacing: 12) {
                Button(language.text("Check for updates")) { updater.check() }
                    .buttonStyle(NativeActionButtonStyle(compact: true))
                    .disabled(updater.busy)
                if let status = updater.status, let previous = status.previous_version {
                    Button(language.text("Restore previous catalog")) {
                        restoreToken = status.restore_token
                        confirmingRestore = true
                    }.buttonStyle(NativeActionButtonStyle(compact: true))
                        .disabled(updater.busy || status.can_restore != true)
                    Text(previous).font(.caption).foregroundStyle(palette.muted)
                }
                if updater.busy { ProgressView().controlSize(.small) }
            }
            if let notice = updater.notice {
                Text(language.text(notice)).font(.callout).foregroundStyle(updater.error ? .orange : palette.muted)
            }
            if let review = updater.review, let version = review.version {
                Divider()
                LabeledContent(language.text("Available catalog"), value: version)
                if let date = review.checked_at { LabeledContent(language.text("Catalog review date"), value: date) }
                if let changes = review.changes, !changes.isEmpty { changeTable(changes) }
                language.localized("Applying the catalog recalculates estimated costs for existing usage. Token counts are unchanged.")
                    .font(.caption).foregroundStyle(palette.muted)
                HStack {
                    Button(language.text("Apply catalog")) { updater.apply() }
                        .buttonStyle(NativeActionButtonStyle(compact: true)).disabled(updater.busy)
                    Button(language.text("Cancel")) { updater.cancelReview() }.disabled(updater.busy)
                }
            }
        }
        .onAppear { updater.loadStatus() }
        .confirmationDialog(language.text("Restore previous catalog?"), isPresented: $confirmingRestore, titleVisibility: .visible) {
            Button(language.text("Restore previous catalog")) {
                if let restoreToken { updater.restore(token: restoreToken) }
                restoreToken = nil
            }
            Button(language.text("Cancel"), role: .cancel) { restoreToken = nil }
        } message: {
            language.localized("Estimated costs will be recalculated using the previous local pricing catalog.")
        }
    }

    private func changeTable(_ changes: [ManagedPricingReply.Change]) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            language.localized("USD per 1 million tokens").font(.caption).foregroundStyle(palette.muted)
            Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 6) {
                GridRow {
                    language.localized("Model").fontWeight(.medium)
                    language.localized("Rate").fontWeight(.medium)
                    language.localized("Current rate").fontWeight(.medium)
                    language.localized("Catalog rate").fontWeight(.medium)
                }
                Divider().gridCellUnsizedAxes(.horizontal)
                ForEach(changes) { change in
                    let before = change.before?.entries ?? []
                    let after = change.after.entries
                    let indices = after.indices.filter { index in before.isEmpty || before[index].1 != after[index].1 }
                    ForEach(indices, id: \.self) { index in
                        GridRow {
                            if index == indices.first {
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(change.model)
                                    if change.preserved { language.localized("Personal rate kept").font(.caption).foregroundStyle(palette.muted) }
                                }
                            } else { Color.clear.frame(width: 1, height: 1) }
                            Text(language.text(after[index].0))
                            Text(before.isEmpty ? "—" : amount(before[index].1)).monospacedDigit()
                            Text(amount(after[index].1)).monospacedDigit()
                                .foregroundStyle(change.preserved ? palette.muted : palette.text)
                        }
                    }
                }
            }.font(.callout).textSelection(.enabled)
        }
    }

    private func amount(_ value: Double) -> String {
        value.formatted(.number.precision(.fractionLength(0...8)).locale(region))
    }
}
