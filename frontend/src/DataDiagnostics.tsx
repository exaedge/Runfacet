import { useEffect, useRef } from "react";
import { dateTime } from "./format";
import type { CompatibilityStatus, Snapshot } from "./types";

const compatibilityLabels: Record<CompatibilityStatus["status"], string> = {
  unchecked: "Not checked",
  supported: "Compatible",
  review_needed: "Unrecognized records found",
  unsupported: "Unsupported",
};

const healthMetrics = [
  ["recent_calls", "Recent API calls"],
  ["compaction", "Compaction"],
  ["descendants_compaction", "Sub-agent compaction"],
] as const;

function savedFormatRecognition(snapshot: Snapshot) {
  const scan = snapshot.saved_compatibility;
  if (snapshot.usage_source === "codex-hook" || snapshot.usage_source === "claude-code" || !scan?.last_scan_at
      || typeof scan.known_envelope_count !== "number" || typeof scan.unknown_envelope_count !== "number") return null;
  return { ...scan, last_scan_at: scan.last_scan_at, recognized: scan.known_envelope_count, unrecognized: scan.unknown_envelope_count };
}

function percent(value: number) {
  return `${(value * 100).toFixed(value > 0.999 ? 3 : 1).replace(/\.0+$/, "")}%`;
}

export function diagnosticNoticeCount(snapshot: Snapshot) {
  return Number((incompleteConversations(snapshot) ?? 0) > 0)
    + Number(snapshot.stats.total_tokens > 0 && snapshot.priced_coverage < 1)
    + Number((savedFormatRecognition(snapshot)?.unrecognized ?? 0) > 0);
}

function incompleteConversations(snapshot: Snapshot) {
  return snapshot.stats.incomplete_conversations
    ?? (snapshot.usage_source === "codex-hook" ? null : snapshot.stats.incomplete_sessions);
}

export function compatibilityImpact(status: CompatibilityStatus) {
  if (status.status === "unsupported" || status.impact === "unsupported") return "No recognized log records were found. Usage totals may not be reliable.";
  if (status.impact === "possible_token_loss") return "Some usage-bearing records could not be analyzed, so token totals may be understated.";
  if (status.status === "review_needed") return "Recognized token records remain included. This check found no confirmed token loss, but some metadata may be unsupported.";
  if (status.status === "supported") return "All inspected records used a recognized log envelope.";
  return "Run a log-format scan to check whether this parser recognizes the current Codex record shapes.";
}

export function DataDiagnostics({ open, snapshot, readOnly = false, checking, updateStatus, onClose, onCheckCompatibility, onCheckForUpdates, onOpenPricing, onViewIncomplete }: {
  open: boolean;
  snapshot: Snapshot;
  readOnly?: boolean;
  checking: boolean;
  updateStatus: string;
  onClose: () => void;
  onCheckCompatibility: () => Promise<void>;
  onCheckForUpdates: () => Promise<void>;
  onOpenPricing: () => void;
  onViewIncomplete: () => void;
}) {
  const panel = useRef<HTMLDialogElement>(null);
  const claude = snapshot.usage_source === "claude-code";
  const sessionLogs = !claude && snapshot.usage_source !== "codex-hook";
  const savedScan = savedFormatRecognition(snapshot);
  const liveScan = snapshot.compatibility;
  const unsavedScan = sessionLogs && liveScan?.last_scan_at && liveScan.last_scan_at !== savedScan?.last_scan_at ? liveScan : null;
  const total = snapshot.total_conversations;
  const incomplete = incompleteConversations(snapshot);
  const needsAttention = incomplete !== null && incomplete > 0;
  const complete = incomplete === null ? null : Math.max(0, total - incomplete);
  const hasTokens = snapshot.stats.total_tokens > 0;
  const inspected = savedScan ? savedScan.recognized + savedScan.unrecognized : 0;
  const formatWarning = (savedScan?.unrecognized ?? 0) > 0;
  const observedMetrics = sessionLogs ? healthMetrics.flatMap(([key, label]) => {
    const counts = snapshot.health_observations?.[key];
    return counts && counts.with_evidence > 0 ? [{ key, label, counts }] : [];
  }) : [];
  const models = snapshot.unpriced_models;

  useEffect(() => { const element = panel.current; if (!element) return; if (open && !element.open) element.show(); if (!open && element.open) element.close(); }, [open]);
  useEffect(() => { const element = panel.current; if (!element) return; const closed = () => onClose(); element.addEventListener("close", closed); return () => element.removeEventListener("close", closed); }, [onClose]);

  return <dialog ref={panel} id="data-diagnostics" className="diagnostics-panel" closedby="any" aria-labelledby="data-diagnostics-title">
    <div className="diagnostics-heading"><div><p className="eyebrow">Local analysis</p><h2 id="data-diagnostics-title">Data diagnostics</h2></div><button className="icon-button" type="button" onClick={() => panel.current?.close()} aria-label="Close data diagnostics">×</button></div>
    <p className="diagnostics-intro">Check usage completeness, pricing coverage, and available diagnostics for the selected data source.</p>

    <section className="diagnostic-card" aria-labelledby="usage-completeness-title">
      <div className="diagnostic-card-heading"><div><p className="eyebrow">Usage data</p><h3 id="usage-completeness-title">Usage completeness</h3></div>{total > 0 && complete !== null && <span className={needsAttention ? "diagnostic-status warning" : "diagnostic-status ok"}>{needsAttention ? "Attention" : sessionLogs ? "Complete" : "Observed"}</span>}</div>
      <p className="diagnostic-value">{total === 0 ? "No conversations in the selected view"
        : complete === null ? `${total.toLocaleString("en-US")} observed conversations`
        : `${complete.toLocaleString("en-US")} / ${total.toLocaleString("en-US")} ${sessionLogs ? "conversations fully analyzed" : "captured conversations analyzed"}`}</p>
      {needsAttention && <p>{incomplete.toLocaleString("en-US")} conversations may have incomplete token totals.</p>}
      {total > 0 && snapshot.usage_source === "codex-hook" && <p>Counts cover records captured by the Codex Hook. Coverage of all Codex activity is unknown.</p>}
      {needsAttention && <button className="link-button" type="button" onClick={onViewIncomplete}>View affected conversations</button>}
    </section>

    <section className="diagnostic-card" aria-labelledby="pricing-coverage-title">
      <div className="diagnostic-card-heading"><div><p className="eyebrow">Estimated cost</p><h3 id="pricing-coverage-title">Pricing coverage</h3></div>{hasTokens && <span className={snapshot.priced_coverage < 1 ? "diagnostic-status warning" : "diagnostic-status ok"}>{snapshot.priced_coverage < 1 ? "Partial" : "Complete"}</span>}</div>
      <p className="diagnostic-value">{hasTokens ? `${Math.round(snapshot.priced_coverage * 100)}% of displayed tokens have a configured price` : "No tokens to price in the selected view"}</p>
      {hasTokens && snapshot.priced_coverage < 1 && <p>Estimated cost excludes tokens without a configured price.</p>}
      {models.length > 0 && <details className="technical-details"><summary>Unpriced models</summary><ul>{models.map((model) => <li key={model}><code>{model}</code></li>)}</ul></details>}
      {!readOnly && !claude && <button className="link-button" type="button" onClick={onOpenPricing}>Open pricing settings</button>}
    </section>

    {savedScan && <section className="diagnostic-card" aria-labelledby="log-format-title">
      <div className="diagnostic-card-heading">
        <div><p className="eyebrow">Saved log scan</p><h3 id="log-format-title">Record recognition</h3></div>
        <span className={formatWarning ? "diagnostic-status warning" : "diagnostic-status ok"}>
          {inspected === 0 ? "No records found" : formatWarning && savedScan.status === "supported" ? compatibilityLabels.review_needed : compatibilityLabels[savedScan.status]}
        </span>
      </div>
      <p className="diagnostic-value">{inspected ? `${percent(savedScan.coverage ?? savedScan.recognized / inspected)} of inspected records recognized` : "0 records inspected"}</p>
      {inspected > 0 && <p>{compatibilityImpact(savedScan)}</p>}
      {formatWarning && <div className="diagnostic-guidance"><p>Check for a Runfacet update. If the issue persists, report the reason counts shown below.</p>{!readOnly && <button className="link-button" type="button" onClick={() => void onCheckForUpdates()}>Check for updates</button>}{updateStatus && <span role="status">{updateStatus}</span>}</div>}
      <details className="technical-details"><summary>Technical details</summary><dl>
        <dt>Inspected records</dt><dd>{inspected.toLocaleString("en-US")}</dd>
        <dt>Recognized records</dt><dd>{savedScan.recognized.toLocaleString("en-US")}</dd>
        <dt>Unrecognized records</dt><dd>{savedScan.unrecognized.toLocaleString("en-US")}</dd>
        {savedScan.scanned_files != null && <><dt>Files checked</dt><dd>{savedScan.scanned_files.toLocaleString("en-US")}</dd></>}
        {savedScan.affected_files != null && <><dt>Affected files</dt><dd>{savedScan.affected_files.toLocaleString("en-US")}</dd></>}
        {savedScan.parser_schema_version && <><dt>Parser schema</dt><dd>{savedScan.parser_schema_version}</dd></>}
        <dt>Last saved scan</dt><dd>{dateTime(savedScan.last_scan_at)}</dd>
      </dl>{savedScan.unknown_reasons && Object.keys(savedScan.unknown_reasons).length > 0 && <><h4>Unrecognized reasons</h4><dl>{Object.entries(savedScan.unknown_reasons).map(([reason, count]) => <div className="diagnostic-reason" key={reason}><dt><code>{reason}</code></dt><dd>{count.toLocaleString("en-US")}</dd></div>)}</dl></>}</details>
    </section>}

    {observedMetrics.length > 0 && <section className="diagnostic-card" aria-labelledby="observation-history-title">
      <h3 id="observation-history-title">Local observation history</h3>
      <p>Counts are for conversations in the selected usage period and filters. Observations cover the last 72 hours of the saved data.</p>
      {observedMetrics.map(({ key, label, counts }) => <div key={key}>
        <h4>{label}</h4>
        <p>Complete {counts.complete.toLocaleString("en-US")} · Partial {counts.partial.toLocaleString("en-US")} · Unknown {counts.unknown.toLocaleString("en-US")}
          {counts.confirmed_zero > 0 && ` · Confirmed zero ${counts.confirmed_zero.toLocaleString("en-US")}`}</p>
      </div>)}
    </section>}

    {sessionLogs && <>
      {!readOnly && <div className="diagnostic-actions"><button className="link-button" type="button" onClick={() => void onCheckCompatibility()} disabled={checking}>{checking ? "Scanning…" : savedScan || unsavedScan ? "Recheck all logs" : "Scan log format"}</button></div>}
      <p role="status">{unsavedScan && `Latest scan: ${(unsavedScan.known_envelope_count ?? 0) + (unsavedScan.unknown_envelope_count ?? 0) === 0 ? "No records found" : compatibilityLabels[unsavedScan.status]}. The result appears in Record recognition after it is saved with a snapshot.`}</p>
    </>}
  </dialog>;
}
