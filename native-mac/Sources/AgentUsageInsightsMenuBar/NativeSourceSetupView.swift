import SwiftUI

struct NativeSourceSetupView: View {
    @ObservedObject var owner: NativeCollectionOwner
    @State private var removal: NativeSourceRemovalConfirmation?
    var body: some View {
        Form {
            Text("Collect usage from sources you explicitly choose. Source files remain read-only.")
            Button("Choose sessions folder", action: owner.chooseSessions)
            Button("Remove sessions access") { removal = owner.removalRequest(.sessions) }
                .disabled(owner.selection.sessions == nil)
            Text(owner.canCollect ? "Sessions folder selected" : "Sessions folder required")
                .foregroundStyle(.secondary)
            Button("Add metadata JSON", action: owner.addMetadata)
            Button("Remove all metadata access") { removal = owner.removalRequest(.metadata) }
                .disabled(owner.selection.metadata.isEmpty)
            Text("Optional metadata files: \(owner.selection.metadata.count)")
                .foregroundStyle(.secondary)
            Button("Import pricing profile", action: owner.importPricing)
            Button("Remove pricing import access") { removal = owner.removalRequest(.pricing) }
                .disabled(owner.selection.pricing == nil)
            Text(owner.selection.pricing == nil ? "Uses bundled pricing until a profile is imported." : "Pricing profile selected for a separate app-owned copy.")
                .foregroundStyle(.secondary)
            HStack {
                Button(owner.isCollecting ? "Queue refresh" : "Start collection", action: owner.startCollection)
                    .disabled(!owner.canCollect)
                if owner.isCollecting { Button("Cancel", action: owner.cancel) }
            }
            Text(owner.status).accessibilityLabel("Collection status: " + owner.status)
            Text("A sessions grant does not include Desktop or sibling metadata. Missing enrichment is Unknown; JSON-only metadata support remains Partial.")
                .font(.caption).foregroundStyle(.secondary)
        }
        .padding()
        .frame(minWidth: 440, idealWidth: 520)
        .confirmationDialog(removal?.title ?? "Remove source access?", isPresented: Binding(
            get: { removal != nil }, set: { if !$0 { removal = nil } }
        ), titleVisibility: .visible, presenting: removal) { confirmation in
            Button("Remove access", role: .destructive) {
                owner.confirmRemoval(confirmation)
                removal = nil
            }
            Button("Cancel", role: .cancel) { removal = nil }
        } message: { confirmation in
            Text(confirmation.message)
        }
    }
}
