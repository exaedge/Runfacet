import type { DataSources, UsageSource } from "./types";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { appearances, readDisplayPreference, saveDisplayPreference, themes } from "./appearance";
import exaedgeLogo from "../../native-mac/assets/exaedge_logo_white.svg?url";
import { checkCompatibility, getDataSources, getSavedSnapshotStatus, getSnapshot, refreshSnapshot, requestUrl } from "./api";
import { isManagedNativeBridge, requestManagedRefresh, requestManagedSchedule, settlesManagedRefresh } from "./nativeBridge";
import { InitialReading } from "./InitialReading";
import { Chart } from "./charts/Chart";
import { DataDiagnostics, diagnosticNoticeCount } from "./DataDiagnostics";
import { allocateModelColors, applyNativePalette, modelColor, modelFromBreakdownLabel, projectColor, snapshotProjectColorMap, type TimelineStyle } from "./charts/adapters/echarts";
import { intervalLabel, overviewIntervals, overviewPeriods, rankedBreakdown } from "./dashboard";
import { queryFromLocation, threadLink } from "./deeplink";
import { currency, dateTime, tokens } from "./format";
import { Activity } from "./Activity";
import { PricingSettings } from "./PricingSettings";
import type { Breakdown, Conversation, ConversationHealth, HealthMetric, Limit, QualityDiagnostic, QualityReason, QueryState, SeriesBreakdown, Snapshot, UsageCharacteristics } from "./types";

type BuildInfo = { version: string; number: string; revision: string | null; channel: "stable" | "internal" | "test"; dirty: boolean };

function AboutBuildInfo() {
  const metadata = document.querySelector<HTMLMetaElement>('meta[name="runfacet-build"]')?.content;
  const info = metadata ? JSON.parse(decodeURIComponent(metadata)) as BuildInfo : undefined;
  return <>
    <div><dt>Version</dt><dd>{info?.version ?? "Unavailable"}</dd></div>
    <div><dt>Build</dt><dd>{info ? [info.number, info.revision, info.dirty ? "Local changes" : null].filter(Boolean).join(" · ") : "Unavailable"}</dd></div>
    {info && info.channel !== "stable" && <div><dt>Channel</dt><dd>{info.channel === "internal" ? "Internal" : "Test"}</dd></div>}
  </>;
}

const defaults: QueryState = { period: "3d", start: "", end: "", metric: "tokens", breakdown: "model", series_breakdown: "total", project: [], model: [], reasoning: [], sort: "total_tokens", direction: "desc", limit: "50" };
export const DEFAULT_REFRESH_MODE = "live" as const;
const savedSnapshotLateAfterMs = 5 * 60_000;
const columns: Array<[keyof Conversation, string]> = [["title", "Conversation"], ["project", "Project"], ["model", "Model"], ["reasoning", "Effort"], ["updated_at", "Updated"], ["total_tokens", "Tokens"], ["estimated_cost", "Cost"]];
const breakdownOptions: Array<[Breakdown, string]> = [["model", "Model"], ["model_reasoning", "Model × Effort"], ["project", "Project"]];
const timelineOptions: Array<[SeriesBreakdown, string]> = [["total", "Total"], ["model", "Model"], ["model_reasoning", "Model × Effort"], ["project", "Project"]];
const timelineStyles = [["stacked-bars", "Stacked bars"], ["line", "Line"]] as const;
const qualityReasonText: Record<QualityReason, string> = {
  legacy_partial: "This source was marked incomplete before detailed diagnostics were available.",
  malformed_record: "One or more source records could not be parsed and were skipped.",
  oversized_record: "One or more source records exceeded the per-record analysis limit and were skipped.",
  record_limit: "Analysis stopped after reaching the maximum number of source records.",
  session_character_limit: "Analysis stopped after reaching the maximum analyzed source size.",
  token_point_limit: "Analysis stopped after reaching the maximum number of token snapshots.",
  token_counter_discontinuity: "The log contained token counters that could not be reconciled with individual requests.",
};

function effortLabel(effort: string) {
  if (effort === "unknown") return "Unknown";
  if (effort === "mixed") return "Mixed";
  return effort;
}

function selectable<T extends string>({ value, onChange, options, label }: { value: T; onChange: (value: T) => void; options: Array<[T, string]>; label: string }) {
  return <label className="select-label"><span>{label}</span><select value={value} onChange={(event) => onChange(event.target.value as T)}>{options.map(([key, text]) => <option key={key} value={key}>{text}</option>)}</select></label>;
}

export function filterVisibleOptions(options: string[], search: string) {
  const normalized = search.trim().toLocaleLowerCase();
  return normalized ? options.filter((option) => option.toLocaleLowerCase().includes(normalized)) : options;
}

export function CheckboxFilter({ label, name, options, selected, open, onOpenChange, onChange }: { label: string; name: string; options: string[]; selected: string[]; open: boolean; onOpenChange: (open: boolean) => void; onChange: (values: string[]) => void }) {
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [search, setSearch] = useState("");
  const showSearch = name !== "reasoning" && options.length > 12;
  const visibleOptions = filterVisibleOptions(options, search);
  const allSelected = options.length > 0 && selected.length === options.length && options.every((option) => selected.includes(option));
  const optionLabel = name === "reasoning" ? effortLabel : (value: string) => value;
  const summary = selected.length === 1 ? optionLabel(selected[0]) : selected.length ? `${selected.length} selected` : "All";
  const toggle = (value: string) => onChange(selected.includes(value) ? selected.filter((item) => item !== value) : [...selected, value]);
  useEffect(() => { if (!open || !showSearch) setSearch(""); }, [open, showSearch]);
  useEffect(() => {
    if (!open) return;
    function dismiss(event: PointerEvent | KeyboardEvent) {
      if (event instanceof KeyboardEvent) {
        if (event.key !== "Escape" || event.isComposing || !root.current?.contains(event.target as Node)) return;
        event.preventDefault();
        trigger.current?.focus();
      } else if (root.current?.contains(event.target as Node)) return;
      onOpenChange(false);
    }
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", dismiss);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("keydown", dismiss);
    };
  }, [open, onOpenChange]);
  const menuId = `${name}-filter-menu`;
  return <div className="checkbox-filter" data-active={selected.length > 0} ref={root}>
    <button className="filter-trigger" type="button" ref={trigger} aria-expanded={open} aria-controls={open ? menuId : undefined} onClick={() => onOpenChange(!open)}>
      <span>{label}</span><strong className="filter-count" title={summary}>{summary}</strong><span aria-hidden="true">{open ? "▴" : "▾"}</span>
    </button>
    {selected.length === 1 && <button className="filter-remove" type="button" aria-label={`Remove ${label} filter ${summary}`} onClick={() => { trigger.current?.focus(); onChange([]); }}>×</button>}
    {open && <div className="filter-menu" id={menuId}>
      {showSearch && <label className="filter-search"><span className="visually-hidden">Search {label}</span><input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder={`Search ${label}`} /></label>}
      <fieldset><legend>{label}</legend>
        {visibleOptions.map((option) => <label key={option}><input type="checkbox" name={name} value={option} checked={selected.includes(option)} onChange={() => toggle(option)} /><span>{optionLabel(option)}</span></label>)}
        {visibleOptions.length === 0 && <p className="filter-empty">No matching options.</p>}
      </fieldset>
      {showSearch && <div className="filter-actions">
        <button className="link-button" type="button" disabled={allSelected} onClick={() => { if (!allSelected) onChange([...options]); }}>{`Select all ${options.length}`}</button>
        <button className="link-button" type="button" disabled={!selected.length} onClick={() => { if (selected.length) onChange([]); }}>Clear selection</button>
      </div>}
    </div>}
  </div>;
}

function QualityIndicator({ row, onOpen }: { row: Conversation; onOpen: (event: React.MouseEvent<HTMLButtonElement>) => void }) {
  if (row.quality !== "partial") return null;
  const tooltipId = `quality-${row.id}`;
  return <span className="quality-indicator-wrap"><button className="quality-indicator" type="button" aria-label="Usage data may be incomplete. Open details." aria-describedby={tooltipId} onClick={onOpen}><span aria-hidden="true">!</span></button><span className="quality-tooltip" role="tooltip" id={tooltipId}>Some usage data may be missing. Open details for the reason.</span></span>;
}

function qualityLimitLabel(diagnostic: QualityDiagnostic) {
  const limit = diagnostic.configured_limit;
  if (limit == null) return "No numeric limit";
  if (diagnostic.reason === "oversized_record" || diagnostic.reason === "session_character_limit") return `${(limit / 1024 / 1024).toLocaleString("en-US")} MiB`;
  if (diagnostic.reason === "record_limit") return `${limit.toLocaleString("en-US")} records`;
  if (diagnostic.reason === "token_point_limit") return `${limit.toLocaleString("en-US")} token snapshots`;
  return limit.toLocaleString("en-US");
}

function workstreamLabel(value?: string | null) {
  if (!value) return "";
  const words = value.replace(/[_-]+/g, " ");
  return `${words.charAt(0).toUpperCase()}${words.slice(1)}`;
}

function conversationLabel(row: Conversation) {
  return row.title;
}

export function costDisplay(amount: number | null, code: string, coverage?: number, partial?: boolean) {
  if (amount === null || coverage === 0) return "Unavailable";
  return `${currency(amount, code)}${partial || (coverage !== undefined && coverage < 1) ? " (partial)" : ""}`;
}
function costCoverageNote(coverage?: number) {
  if (coverage === undefined || coverage >= 1) return "";
  return coverage === 0 ? "No tokens priced; cost unavailable." : `${Math.round(coverage * 100)}% of tokens priced; unpriced usage excluded.`;
}
function providerLabel(provider?: Conversation["model_provider"]) {
  return provider === "openai" ? "OpenAI" : provider === "ollama" ? "Ollama" : "Unknown";
}
function environmentLabel(environment?: Conversation["execution_environment"]) {
  return environment === "local" ? "Local" : environment === "hosted" ? "Hosted" : "Unknown";
}

export interface ConversationGroup { row: Conversation; children: Conversation[]; }

export function preserveSelectedConversation(selected: Conversation | null, next: Snapshot): Conversation | null {
  return selected ? next.conversations.find((row) => row.id === selected.id) ?? selected : null;
}

export function refreshFocusTarget(key: string | null, connected: boolean): string | null {
  return !connected && key ? key : null;
}

function coverageText(metric?: HealthMetric) {
  return metric?.coverage === "complete" ? "Complete" : metric?.coverage === "partial" ? "Partial" : "Unknown";
}

export function healthMedianText(health?: ConversationHealth) {
  if (!health || health.recent_calls.coverage === "unknown") return "Unknown";
  if (health.recent_calls.coverage === "partial") return "Partial";
  return health.recent_calls.median_total_tokens === null
    ? "No calls"
    : tokens(health.recent_calls.median_total_tokens);
}

export function healthTrendText(health?: ConversationHealth) {
  if (!health) return "Unknown";
  if (health.recent_calls.coverage !== "complete") return coverageText(health.recent_calls);
  return ({ up: "Up", down: "Down", flat: "Flat", insufficient_data: "Insufficient data" } as const)[health.recent_calls.trend];
}

export function healthCountText(metric?: HealthMetric) {
  if (!metric || metric.coverage === "unknown") return "Unknown";
  if (metric.coverage === "complete") return String(metric.count ?? 0);
  const known = metric.known_count ?? 0;
  return known > 0 ? `Partial · ${known}+ observed` : "Partial";
}

export function healthListCountText(metric?: HealthMetric) {
  return metric?.coverage === "complete" ? String(metric.count ?? 0) : coverageText(metric);
}

function healthTone(metric?: HealthMetric) {
  return metric?.coverage ?? "unknown";
}

function HealthListCells({ row }: { row: Conversation }) {
  const health = row.health;
  const isSubagent = row.agent_kind === "subagent";
  const ownCount = healthListCountText(health?.compaction);
  const descendants = health?.descendants_compaction;
  return <>
    <td><span className={`health-value health-${healthTone(health?.recent_calls)}`}>{healthMedianText(health)}</span></td>
    <td><span className={`health-value health-${healthTone(health?.recent_calls)}`}>{healthTrendText(health)}</span></td>
    <td><span className="health-counts">{isSubagent ? `SUB ${ownCount}` : `Parent ${ownCount} · SUB ${healthListCountText(descendants)}`}</span></td>
  </>;
}

function HealthDetail({ row }: { row: Conversation }) {
  const health = row.health;
  if (!health) return <section className="health-details"><h3>Conversation Health</h3><p>Unknown · no normalized Health metadata is available.</p></section>;
  const recent = health.recent_calls;
  const ownCompactions = health.compaction;
  const descendantCompactions = health.descendants_compaction;
  const isSubagent = row.agent_kind === "subagent";
  const boundary = recent.crosses_compaction_boundary === true ? "Yes"
    : recent.crosses_compaction_boundary === false ? "No" : "Unknown";
  const reasonList = (metric: HealthMetric) => metric.reasons.length ? metric.reasons.join(", ") : "None reported";
  return <section className="health-details" aria-labelledby="health-details-heading">
    <h3 id="health-details-heading">Conversation Health</h3>
    <dl>
      <dt>Recent-call median</dt><dd>{healthMedianText(health)}</dd>
      <dt>Trend</dt><dd>{healthTrendText(health)}</dd>
      <dt>Sample size</dt><dd>{recent.sample_size}</dd>
      <dt>Latest eligible call</dt><dd>{recent.latest_call_at ? dateTime(recent.latest_call_at) : "Unavailable"}</dd>
      <dt>Recent-call coverage</dt><dd>{coverageText(recent)}</dd>
      <dt>Recent-call reasons</dt><dd>{reasonList(recent)}</dd>
      <dt>{isSubagent ? "SUB compactions" : "Parent compactions"}</dt><dd>{healthCountText(ownCompactions)}</dd>
      <dt>{isSubagent ? "Latest SUB compaction" : "Latest parent compaction"}</dt><dd>{ownCompactions.latest_at ? dateTime(ownCompactions.latest_at) : "Unavailable"}</dd>
      <dt>{isSubagent ? "SUB compaction coverage" : "Parent compaction coverage"}</dt><dd>{coverageText(ownCompactions)}</dd>
      <dt>{isSubagent ? "SUB compaction reasons" : "Parent compaction reasons"}</dt><dd>{reasonList(ownCompactions)}</dd>
      {descendantCompactions && <>
        <dt>SUB compactions</dt><dd>{healthCountText(descendantCompactions)}</dd>
        <dt>Latest SUB compaction</dt><dd>{descendantCompactions.latest_at ? dateTime(descendantCompactions.latest_at) : "Unavailable"}</dd>
        <dt>SUB compaction coverage</dt><dd>{coverageText(descendantCompactions)}</dd>
        <dt>SUB compaction reasons</dt><dd>{reasonList(descendantCompactions)}</dd>
      </>}
      <dt>Window crosses a compaction boundary</dt><dd>{boundary}</dd>
      <dt>History scope</dt><dd>Locally observed history in the last 72 hours; independent of dashboard period and filters.</dd>
      <dt>Collected</dt><dd>{health.collected_at ? dateTime(health.collected_at) : "Unknown"}</dd>
    </dl>
    <p className="health-caveat">Recent-call median and trend use only this {isSubagent ? "SUB's" : "parent's"} own calls. Producer completeness has not been established. Partial and unknown coverage remain visible; observed counts are lower bounds.</p>
    <p className="health-caveat">The latest-five window is not reset at compaction boundaries. {boundary === "Yes" ? "This sample spans a compaction boundary." : boundary === "Unknown" ? "Boundary crossing could not be determined." : "No compaction boundary was observed in this sample."}</p>
  </section>;
}

export function UsageCharacteristicsDetail({ row, period }: { row: Conversation; period: string }) {
  const usage: UsageCharacteristics | undefined = row.usage_characteristics;
  if (!usage) return <section className="usage-details"><h3>Usage characteristics</h3><p>Unknown · this snapshot has no usage-characteristics summary.</p></section>;
  const responses = usage.responses;
  const count = responses.observed_count === null ? "Unknown" : responses.observed_count.toLocaleString("en-US");
  const average = responses.average_input_tokens === null
    ? responses.observed_count === 0 ? "—" : "Unknown"
    : tokens(responses.average_input_tokens);
  const coverage = responses.coverage === "complete" ? "Complete"
    : responses.coverage === "partial" ? "Partial coverage" : "Unknown coverage";
  const callScope = row.agent_kind === "subagent" ? "This SUB's own Health calls"
    : "This conversation owner's Health calls";
  return <section className="usage-details" aria-labelledby="usage-details-heading">
    <h3 id="usage-details-heading">Usage characteristics</h3>
    <p className="muted">Selected period: {period}</p>
    <dl>
      <dt>{usage.aggregate_scope === "inclusive_parent_and_subagents" ? "Input · parent and SUBs" : "Input"}</dt><dd>{tokens(usage.input_tokens)}</dd>
      <dt>Output</dt><dd>{tokens(usage.output_tokens)}</dd>
      <dt>Cached input</dt><dd>{tokens(usage.cached_input_tokens)}</dd>
      <dt>Cache-write input</dt><dd>{tokens(usage.cache_write_tokens)}</dd>
      <dt>Non-cached input</dt><dd>{tokens(usage.non_cached_input_tokens)} <span className="muted">(includes cache-write input)</span></dd>
      <dt>Ordinary input</dt><dd>{tokens(usage.ordinary_input_tokens)} <span className="muted">(excludes cached and cache-write input)</span></dd>
      <dt>Observed responses</dt><dd>{count}{responses.observed_count !== null && responses.coverage !== "complete" ? ` · ${coverage}` : responses.observed_count === 0 ? ` · ${coverage}` : ""}</dd>
      {responses.observed_count === null && responses.known_count > 0 && <><dt>Known lower bound</dt><dd>{responses.known_count.toLocaleString("en-US")}</dd></>}
      <dt>Average input per observed response</dt><dd>{average}</dd>
      <dt>Response coverage</dt><dd>{coverage}</dd>
    </dl>
    <p className="muted">{callScope} are scoped to the selected period. Model and Effort filters do not attribute Health calls per response.</p>
    {usage.aggregate_scope === "inclusive_parent_and_subagents" && <p className="muted">Input and output totals include this parent and its displayed sub-agents; response metrics remain parent-only.</p>}
  </section>;
}

export function groupConversations(rows: Conversation[]): ConversationGroup[] {
  const groups = new Map<string, ConversationGroup>();
  const roots = new Map(rows
    .filter((row) => !row.group_root_thread_id && (row.agent_kind !== "subagent" || row.group_aggregate))
    .map((row) => [row.thread_id ?? row.id, row]));
  const parentOf = (row: Conversation) => {
    const groupRoot = row.group_root_thread_id ?? row.parent_thread_id;
    return row.agent_kind === "subagent" && groupRoot ? roots.get(groupRoot) : undefined;
  };
  for (const row of rows) {
    const parent = parentOf(row);
    if (parent) {
      const key = parent.id;
      const group = groups.get(key) ?? { row: parent, children: [] };
      group.children.push(row);
      groups.set(key, group);
      continue;
    }
    if (!groups.has(row.id)) groups.set(row.id, { row, children: [] });
  }
  return rows.filter((row) => !parentOf(row)).map((row) => groups.get(row.id)!);
}

function parentTaskLabel(row: Conversation) {
  const parent = row.parent_thread_id;
  if (!parent) return "Unavailable";
  return !row.thread_id && parent.startsWith("hook:") ? `Thread ${parent.slice(5, 17)}` : `…${parent.slice(-12)}`;
}

function modelChipStyle(model: string): CSSProperties & Record<"--model-color", string> { return { "--model-color": modelColor(model) }; }
export function shouldRunRefresh(background: boolean, queryPending: boolean) { return !background || !queryPending; }
export function isCurrentQuery(version: number, currentVersion: number) { return version === currentVersion; }
export function reconcileTimelineHidden(previousBreakdown: SeriesBreakdown | null, nextBreakdown: SeriesBreakdown, hidden: Set<string>, availableKeys: string[]): Set<string> {
  if (nextBreakdown === "total" || (previousBreakdown !== null && previousBreakdown !== nextBreakdown)) return hidden.size ? new Set<string>() : hidden;
  const available = new Set(availableKeys);
  const next = new Set([...hidden].filter((key) => available.has(key)));
  return next.size === hidden.size ? hidden : next;
}
export function renderedTimelineBreakdown(snapshot: Pick<Snapshot, "series_breakdown" | "series_variants"> | null, requested: SeriesBreakdown) {
  return snapshot?.series_variants ? requested : snapshot?.series_breakdown ?? requested;
}

const sourceLabels: Record<UsageSource, string> = {
  "session-jsonl": "Session logs",
  "codex-hook": "Codex Hook",
  "claude-code": "Claude Code",
};

export function unassignedLabel(languages: readonly string[]) {
  for (const locale of languages) {
    switch (locale.split("-")[0].toLowerCase()) {
      case "ja": return "所属不明";
      case "vi": return "Chưa xác định";
      case "en": return "Unassigned";
    }
  }
  return "Unassigned";
}

export default function App() {
  const remoteReadOnly = document.querySelector('meta[name="runfacet-remote"]')?.getAttribute("content") === "read-only";
  const initialQuery = queryFromLocation(defaults);
  const [theme, setTheme] = useState(() => readDisplayPreference("theme", themes));
  const [appearance, setAppearance] = useState(() => readDisplayPreference("appearance", appearances));
  const [sidebar, setSidebar] = useState(() => readDisplayPreference("sidebar", ["Open", "Closed"] as const));
  const [notices, setNotices] = useState<{ text?: string; failed?: boolean } | null>(null);
  useLayoutEffect(() => {
    document.documentElement.dataset.theme = theme;
    document.documentElement.dataset.appearance = appearance;
    saveDisplayPreference("theme", theme);
    saveDisplayPreference("appearance", appearance);
  }, [theme, appearance]);
  useEffect(() => saveDisplayPreference("sidebar", sidebar), [sidebar]);
  const [query, setQuery] = useState<QueryState>(initialQuery);
  const [requestedBreakdown, setRequestedBreakdown] = useState(initialQuery.breakdown);
  const [loadedBreakdown, setLoadedBreakdown] = useState(initialQuery.breakdown);
  const [requestedTimeline, setRequestedTimeline] = useState(initialQuery.series_breakdown);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [source, setSource] = useState<UsageSource>();
  const [sourceOptions, setSourceOptions] = useState<DataSources>();
  const selectedSource = source ?? sourceOptions?.default;
  const accounts = snapshot?.claude_accounts;
  const accountLabel = (choice: { id: string; label: string } | undefined) =>
    choice?.id === "unassigned" ? unassignedLabel(globalThis.navigator?.languages ?? []) : choice?.label;
  const claude = (selectedSource ?? snapshot?.usage_source) === "claude-code";
  const codexSources: UsageSource[] = sourceOptions?.available.filter((value) => value !== "claude-code") ?? [];
  const lastCodexSource = useRef<UsageSource | undefined>(undefined);
  const codexSource = codexSources.find((value) => value === lastCodexSource.current)
    ?? codexSources.find((value) => value === sourceOptions?.default) ?? codexSources[0];
  const displayedSource = snapshot?.usage_source;
  const differentSourceShown = selectedSource && displayedSource && selectedSource !== displayedSource;
  const sourceHasNoSnapshot = Boolean(source && source !== displayedSource);
  const currentSource = useRef(source);
  currentSource.current = source;
  const [snapshotLate, setSnapshotLate] = useState(false);
  const [lastCollectionAt, setLastCollectionAt] = useState<string | null>(null);
  const backgroundCollection = snapshot?.background_collection === true && !differentSourceShown;
  useEffect(() => {
    const checkedAt = Date.parse(lastCollectionAt ?? snapshot?.generated_at ?? "");
    const remaining = checkedAt + savedSnapshotLateAfterMs - Date.now();
    setSnapshotLate(Number.isFinite(remaining) && remaining <= 0);
    if (!(remaining > 0)) return;
    const timer = setTimeout(() => setSnapshotLate(true), remaining);
    return () => clearTimeout(timer);
  }, [lastCollectionAt, snapshot?.generated_at]);
  const [queryPending, setQueryPending] = useState(true);
  const [refreshPending, setRefreshPending] = useState(false);
  const [compatibilityPending, setCompatibilityPending] = useState(false);
  const [error, setError] = useState("");
  const [loadedRange, setLoadedRange] = useState<Pick<QueryState, "start" | "end" | "interval_minutes">>({ start: "", end: "" });
  const [updateStatus, setUpdateStatus] = useState("");
  const [interval, setIntervalValue] = useState<"manual" | "live" | "30s" | "1m" | "5m">(remoteReadOnly ? "30s" : DEFAULT_REFRESH_MODE);
  const [nativePaletteRevision, setNativePaletteRevision] = useState(0);
  const nativeBridgeHandler = (window as Window & { webkit?: { messageHandlers?: { usageInsights?: { postMessage: (message: { type: "refresh"; mode: "full" | "active" } | { type: "schedule"; interval: "manual" | "live" | "30s" | "1m" | "5m" }) => void } } } }).webkit?.messageHandlers?.usageInsights;
  const nativeBridge = isManagedNativeBridge(window.location.search, nativeBridgeHandler);
  const [breakdownLimit, setBreakdownLimit] = useState<10 | 30>(10);
  const [selected, setSelected] = useState<Conversation | null>(null);
  const [copied, setCopied] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const [pricingOpen, setPricingOpen] = useState(false);
  const [diagnosticsOpen, setDiagnosticsOpen] = useState(false);
  const [openFilter, setOpenFilter] = useState<string | null>(null);
  const [expandedGroups, setExpandedGroups] = useState<Set<string>>(() => new Set());
  const [timelineStyle, setTimelineStyle] = useState<TimelineStyle>("stacked-bars");
  const [hiddenTimelineSeries, setHiddenTimelineSeries] = useState<Set<string>>(() => new Set());
  const filterBar = useRef<HTMLElement>(null);
  const details = useRef<HTMLDialogElement>(null);
  const detailsOpener = useRef<HTMLButtonElement>(null);
  const moreMenu = useRef<HTMLDivElement>(null);
  const queryVersion = useRef(0);
  const queryPendingRef = useRef(true);
  const preservedScrollY = useRef<number | null>(null);
  const pendingRefreshFocus = useRef<{ element: HTMLElement | null; key: string | null } | null>(null);
  const snapshotId = useRef<string | null>(null);
  const refreshInFlight = useRef(false);
  const liveRefreshCount = useRef(0);
  const previousTimelineBreakdown = useRef<SeriesBreakdown | null>(null);
  const selectedBreakdownGroups = snapshot?.breakdown_variants?.[requestedBreakdown];
  const renderedBreakdown = selectedBreakdownGroups ? requestedBreakdown : loadedBreakdown;
  const breakdownGroups = selectedBreakdownGroups ?? snapshot?.breakdown;
  const timelineBreakdown = renderedTimelineBreakdown(snapshot, requestedTimeline);
  const timelineSnapshot = useMemo(() => snapshot?.series_variants ? {
    ...snapshot,
    series_breakdown: timelineBreakdown,
    series_groups: timelineBreakdown === "total" ? [] : snapshot.series_variants[timelineBreakdown],
  } : snapshot, [snapshot, timelineBreakdown]);
  useMemo(() => snapshot ? allocateModelColors([...snapshot.filter_options.models, ...snapshot.conversations.map((item) => item.model)], snapshot.filter_options.model_last_used_at) : null, [snapshot?.filter_options.models, snapshot?.filter_options.model_last_used_at, snapshot?.conversations, nativePaletteRevision]);
  const timelineGroups = timelineSnapshot && timelineBreakdown !== "total" ? timelineSnapshot.series_groups.slice(0, 10) : [];
  const timelineGroupSignature = timelineGroups.map((group) => group.key).join("\u0001");

  const update = <K extends keyof QueryState>(key: K, value: QueryState[K]) => {
    setQuery((previous) => {
      const next = { ...previous, [key]: value };
      if (key === "limit" || key === "project" || key === "model" || key === "reasoning") delete next.page;
      return next;
    });
  };
  function selectTimeline(value: SeriesBreakdown) {
    setRequestedTimeline(value);
    if (!snapshot?.series_variants) update("series_breakdown", value);
  }
  function selectBreakdown(value: QueryState["breakdown"]) {
    setBreakdownLimit(10);
    setRequestedBreakdown(value);
    if (!snapshot?.breakdown_variants?.[value] && value !== query.breakdown) update("breakdown", value);
  }
  const apply = (next: Snapshot, loadedQuery: QueryState) => {
    if (next.data_sources) setSourceOptions(next.data_sources);
    setLoadedBreakdown(loadedQuery.breakdown);
    setLoadedRange({ start: loadedQuery.start, end: loadedQuery.end, interval_minutes: loadedQuery.interval_minutes });
    setLastCollectionAt(next.collection_checked_at ?? null);
    snapshotId.current = next.snapshot_id;
    preservedScrollY.current = window.scrollY;
    const active = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    pendingRefreshFocus.current = { element: active, key: active?.dataset.refreshFocus ?? null };
    setSelected((current) => preserveSelectedConversation(current, next));
    setSnapshot(next);
    const resolvedPage = next.conversation_page;
    const account = next.claude_accounts?.selected;
    if (account !== loadedQuery.claude_account || (resolvedPage !== undefined && resolvedPage !== (loadedQuery.page ?? 1))) {
      setQuery((current) => current === loadedQuery ? { ...current, page: resolvedPage, claude_account: account } : current);
    }
  };
  const customActive = Boolean(query.start && query.end);
  useLayoutEffect(() => { if (preservedScrollY.current !== null) { window.scrollTo({ top: preservedScrollY.current }); preservedScrollY.current = null; } const pending = pendingRefreshFocus.current; pendingRefreshFocus.current = null; if (!pending) return; const key = refreshFocusTarget(pending.key, Boolean(pending.element?.isConnected)); if (!key) return; const replacement = Array.from(document.querySelectorAll<HTMLElement>("[data-refresh-focus]" )).find((element) => element.dataset.refreshFocus === key); replacement?.focus({ preventScroll: true }); }, [snapshot]);
  useEffect(() => { const search = requestUrl({ ...query, claude_account: undefined, breakdown: requestedBreakdown, series_breakdown: requestedTimeline }).split("?", 2)[1]; const bridge = nativeBridge ? "&nativeBridge=1" : ""; window.history.replaceState(null, "", `${window.location.pathname}?${search}${bridge}`); }, [query, requestedBreakdown, requestedTimeline, nativeBridge]);
  useEffect(() => {
    let active = true;
    const version = ++queryVersion.current;
    queryPendingRef.current = true;
    setQueryPending(true);
    const current = () => active && isCurrentQuery(version, queryVersion.current);
    getSnapshot(query, true, source).then((next) => {
      if (!current()) return;
      apply(next, query);
      setError("");
    }).catch((reason) => {
      if (!current()) return;
      const message = reason instanceof Error ? reason.message : "Snapshot request failed";
      setError(snapshot ? `${message}. Previous snapshot remains visible.` : message);
      if (!sourceOptions && !nativeBridge) {
        void getDataSources().then((options) => { if (current()) setSourceOptions(options); }).catch(() => {});
      }
    }).finally(() => {
      if (current()) {
        queryPendingRef.current = false;
        setQueryPending(false);
      }
    });
    return () => { active = false; };
  }, [query, source]);
  useEffect(() => { if (!moreOpen) return; const close = (event: PointerEvent | KeyboardEvent) => { if (event instanceof KeyboardEvent ? event.key === "Escape" : !moreMenu.current?.contains(event.target as Node)) setMoreOpen(false); }; document.addEventListener("pointerdown", close); document.addEventListener("keydown", close); return () => { document.removeEventListener("pointerdown", close); document.removeEventListener("keydown", close); }; }, [moreOpen]);
  useEffect(() => { setHiddenTimelineSeries((hidden) => reconcileTimelineHidden(previousTimelineBreakdown.current, timelineBreakdown, hidden, timelineGroups.map((group) => group.key))); previousTimelineBreakdown.current = timelineBreakdown; }, [timelineBreakdown, timelineGroupSignature]);
  useEffect(() => { if (interval !== "live") liveRefreshCount.current = 0; }, [interval]);
  useEffect(() => {
    if (nativeBridge || interval === "manual") return;
    const live = interval === "live";
    const milliseconds = live ? 5_000 : interval === "30s" ? 30_000 : interval === "1m" ? 60_000 : 300_000;
    const tick = () => {
      if ((remoteReadOnly || backgroundCollection) && document.visibilityState === "hidden") return;
      const mode = live && ++liveRefreshCount.current % 6 !== 0 ? "active" : "full";
      void runRefresh(mode, true);
    };
    const id = window.setInterval(tick, milliseconds);
    const visible = () => { if (document.visibilityState === "visible") tick(); };
    if (remoteReadOnly || backgroundCollection) document.addEventListener("visibilitychange", visible);
    return () => {
      window.clearInterval(id);
      if (remoteReadOnly || backgroundCollection) document.removeEventListener("visibilitychange", visible);
    };
  }, [interval, query, source, nativeBridge, backgroundCollection, remoteReadOnly]);
  useEffect(() => { if (nativeBridge && nativeBridgeHandler) requestManagedSchedule(nativeBridgeHandler, interval); }, [interval, nativeBridge]);

  useEffect(() => {
    if (!nativeBridge) return;
    const updated = (event: Event) => {
      const settlesManual = settlesManagedRefresh(event);
      void reloadCurrentSnapshot().finally(() => { if (settlesManual) setRefreshPending(false); });
    };
    const failed = (event: Event) => {
      const message = (event as CustomEvent<{ message?: string }>).detail?.message;
      setError(`${message || "Refresh failed"}. Previous snapshot remains visible.`);
      if (settlesManagedRefresh(event)) setRefreshPending(false);
    };
    window.addEventListener("usage-insights-snapshot-updated", updated);
    window.addEventListener("usage-insights-refresh-failed", failed);
    return () => { window.removeEventListener("usage-insights-snapshot-updated", updated); window.removeEventListener("usage-insights-refresh-failed", failed); };
  }, [nativeBridge, query]);
  useEffect(() => {
    if (!nativeBridge) return;
    const receive = (event: Event) => { applyNativePalette((event as CustomEvent<unknown>).detail); setNativePaletteRevision((revision) => revision + 1); };
    window.addEventListener("usage-insights-palette", receive);
    return () => window.removeEventListener("usage-insights-palette", receive);
  }, [nativeBridge]);

  async function runRefresh(mode: "full" | "active" = "full", background = false) {
    if (!background && refreshPending) return;
    if (nativeBridge) {
      if (!background && nativeBridgeHandler) {
        setRefreshPending(true);
        requestManagedRefresh(nativeBridgeHandler, mode);
      }
      return;
    }
    if (refreshInFlight.current || !shouldRunRefresh(background, queryPendingRef.current)) return;
    const version = queryVersion.current;
    refreshInFlight.current = true;
    if (!background) setRefreshPending(true);
    try {
      const status = remoteReadOnly || (background && backgroundCollection)
        ? await getSavedSnapshotStatus(source, query.claude_account)
        : await refreshSnapshot(mode, source);
      if (!isCurrentQuery(version, queryVersion.current)) return;
      if ("collection_checked_at" in status) setLastCollectionAt(status.collection_checked_at ?? null);
      if (status.snapshot_id && status.snapshot_id === snapshotId.current) {
        setError("");
        return;
      }
      const next = await getSnapshot(query, true, source);
      if (isCurrentQuery(version, queryVersion.current)) {
        if (next.snapshot_id !== snapshotId.current) apply(next, query);
        setError("");
      }
    } catch (reason) {
      if (isCurrentQuery(version, queryVersion.current)) {
        const message = reason instanceof Error ? reason.message : "Refresh failed";
        setError(snapshot ? `${message}. Previous snapshot remains visible.` : message);
      }
    } finally {
      refreshInFlight.current = false;
      if (!background) setRefreshPending(false);
    }
  }
  async function reloadCurrentSnapshot() { if (source !== currentSource.current) return; const version = ++queryVersion.current; queryPendingRef.current = true; setQueryPending(true); try { const next = await getSnapshot(query, true, source); if (isCurrentQuery(version, queryVersion.current)) { apply(next, query); setError(""); } } catch (reason) { if (isCurrentQuery(version, queryVersion.current)) { const message = reason instanceof Error ? reason.message : "Snapshot request failed"; setError(`${message}. Previous snapshot remains visible.`); } } finally { if (isCurrentQuery(version, queryVersion.current)) { queryPendingRef.current = false; setQueryPending(false); } } }
  async function runCompatibilityCheck() { if (differentSourceShown || claude) return; setCompatibilityPending(true); try { const version = queryVersion.current; const result = await checkCompatibility(source); if (!isCurrentQuery(version, queryVersion.current)) return; setSnapshot((current) => current ? { ...current, compatibility: result } : current); setError(""); } catch { if (source === currentSource.current) setError("Compatibility check failed. Previous snapshot remains visible."); } finally { setCompatibilityPending(false); } }
  async function checkForUpdates() { try { const response = await fetch("/api/v1/update-check", { method: "POST" }); if (!response.ok) throw new Error(); const result = await response.json() as { status?: string; result?: string }; const status = result.status ?? result.result; setUpdateStatus(status === "available" ? "Update available" : status === "current" ? "Up to date" : "Update check unavailable"); } catch { setUpdateStatus("Update check unavailable"); } }
  async function copyThreadLink(threadId: string) { await navigator.clipboard.writeText(threadLink(threadId)); setCopied(true); window.setTimeout(() => setCopied(false), 1500); }
  function openDetails(row: Conversation, opener: HTMLButtonElement) {
    detailsOpener.current = opener;
    setSelected(row);
    setCopied(false);
    const panel = details.current;
    if (!panel) return;
    if (!panel.open) panel.show();
    window.requestAnimationFrame(() => {
      if (panel.open) panel.querySelector("button")?.focus({ preventScroll: true });
    });
  }
  function restoreDetailsFocus() {
    detailsOpener.current?.focus({ preventScroll: true });
    detailsOpener.current = null;
  }
  function toggleSort(column: keyof Conversation) {
    setQuery((previous) => ({
      ...previous,
      sort: column,
      direction: previous.sort === column && previous.direction === "desc" ? "asc" : "desc",
      page: undefined,
    }));
  }
  function selectFixedPeriod(period: QueryState["period"]) {
    setQuery((previous) => {
      const next = { ...previous, period, start: "", end: "", page: undefined };
      if (next.interval_minutes !== undefined && !overviewIntervals(next).includes(next.interval_minutes)) {
        delete next.interval_minutes;
      }
      return next;
    });
  }

  const explicitFilterCount = query.project.length + query.model.length + query.reasoning.length;
  const effortOrder = ["low", "medium", "high", "xhigh", "max"];
  const effortOptions = [...(snapshot?.filter_options.reasoning ?? [])].sort((left, right) => {
    const rank = (effort: string) => effort === "unknown" ? effortOrder.length + 1 : (effortOrder.indexOf(effort) + 1 || effortOrder.length + 1);
    return rank(left) - rank(right) || left.localeCompare(right);
  });

  const unpriced = claude && (snapshot?.stats.estimated_cost == null || (snapshot.stats.pricing_coverage ?? snapshot.priced_coverage) === 0);
  const conversationGroups = groupConversations(snapshot?.conversations ?? []);
  const conversationPage = snapshot?.conversation_page ?? 1;
  const conversationPages = snapshot?.conversation_pages ?? 1;
  function changeConversationPage(page: number) {
    if (!queryPending && page >= 1 && page <= conversationPages) update("page", page);
  }
  const chartSnapshot = useMemo(() => snapshot && breakdownGroups ? {
    ...snapshot, breakdown: rankedBreakdown(breakdownGroups, query.metric, breakdownLimit),
  } : null, [snapshot, breakdownGroups, query.metric, breakdownLimit]);
  const breakdownCount = breakdownGroups?.length ?? 0;
  const breakdownItems = chartSnapshot?.breakdown ?? [];
  const hiddenBreakdowns = Math.max(0, breakdownCount - breakdownItems.length);
  const projectColorsByKey = timelineSnapshot && timelineBreakdown === "project" ? snapshotProjectColorMap(timelineSnapshot) : null;
  const timelineColors = timelineGroups.map((group) => projectColorsByKey?.get(group.key) ?? (timelineBreakdown === "project" ? projectColor(group.key) : modelColor(timelineBreakdown === "model_reasoning" ? modelFromBreakdownLabel(group.label) : group.label)));
  const timelineLabel = timelineOptions.find(([value]) => value === timelineBreakdown)?.[1] ?? "Total";
  const timelineHiddenForDisplay = previousTimelineBreakdown.current === null || previousTimelineBreakdown.current === timelineBreakdown ? hiddenTimelineSeries : new Set<string>();
  const diagnosticNotices = snapshot ? diagnosticNoticeCount(snapshot) : 0;
  function toggleTimelineSeries(key: string) { setHiddenTimelineSeries((hidden) => { const next = new Set(hidden); if (next.has(key)) next.delete(key); else next.add(key); return next; }); }
  function setTimelineSeriesVisibility(visible: boolean) {
    setHiddenTimelineSeries((hidden) => {
      const next = new Set(hidden);
      for (const { key } of timelineGroups) {
        if (visible) next.delete(key);
        else next.add(key);
      }
      return next;
    });
  }
  function switchAgent(next: UsageSource | undefined, account?: string) {
    if (!next || (next === selectedSource && !account) || !sourceOptions?.available.includes(next)) return;
    if (selectedSource && !claude) lastCodexSource.current = selectedSource;
    // Invalidate outstanding fetches before effects for the next agent run.
    queryVersion.current++;
    queryPendingRef.current = true;
    snapshotId.current = null;
    if (details.current?.open) details.current.close();
    setSelected(null);
    setCopied(false);
    setSnapshot(null);
    setLastCollectionAt(null);
    setSnapshotLate(false);
    setError("");
    setQueryPending(true);
    setMoreOpen(false);
    setDiagnosticsOpen(false);
    setOpenFilter(null);
    setExpandedGroups(new Set());
    setHiddenTimelineSeries(new Set());
    setBreakdownLimit(10);
    const breakdown = requestedBreakdown === "model_reasoning" ? "model" : requestedBreakdown;
    const timeline = requestedTimeline === "model_reasoning" ? "model" : requestedTimeline;
    setRequestedBreakdown(breakdown);
    setRequestedTimeline(timeline);
    setQuery((previous) => ({
      ...previous, claude_account: account, project: [], model: [], reasoning: [], page: undefined,
      metric: "tokens", sort: defaults.sort, direction: defaults.direction,
      breakdown, series_breakdown: timeline,
    }));
    setSource(next === sourceOptions.default ? undefined : next);
  }

  function viewIncompleteConversations() { setDiagnosticsOpen(false); window.requestAnimationFrame(() => { const target = document.querySelector<HTMLButtonElement>(".quality-indicator"); target?.scrollIntoView({ behavior: "smooth", block: "center" }); target?.focus(); }); }

  return <><div className="dashboard-layout" data-sidebar={sidebar}>
    <aside className="dashboard-sidebar">
      <button className="icon-button sidebar-toggle" type="button" aria-controls="dashboard-nav"
        aria-expanded={sidebar === "Open"} aria-label={sidebar === "Open" ? "Hide sidebar" : "Show sidebar"}
        onClick={() => setSidebar(sidebar === "Open" ? "Closed" : "Open")}>
        <span aria-hidden="true">☰</span>
      </button>
      <nav id="dashboard-nav" aria-label="Dashboard" hidden={sidebar === "Closed"}>
        <a href="#overview">Overview</a>
        {!nativeBridge && <a href="#activity-heading">Activity</a>}
        <a href="#conversation-heading">Conversations</a>
        <a href="#display-settings">Settings</a>
        <button type="button" onClick={() => setDiagnosticsOpen(true)} disabled={!snapshot}>Diagnostics</button>
        <a href="#about">About</a>
      </nav>
    </aside>
    <main id="overview" className="shell" aria-busy={queryPending || refreshPending}>
    <header className="sticky-header"><div className="site-header"><div className="brand">
      <img className="service-logo" src="/favicon.svg" width="44" height="44" alt="" />
      <div className="brand-copy">
        <h1>Runfacet</h1>
        {!nativeBridge && sourceOptions?.available.includes("claude-code") && <fieldset className="segmented agent-switch">
          <legend className="visually-hidden">Usage agent</legend>
          <button type="button" aria-pressed={!claude} className={!claude ? "selected" : ""} disabled={!codexSources.length || pricingOpen}
            onClick={() => switchAgent(codexSource)}>Codex</button>
          <button type="button" aria-pressed={claude} className={claude ? "selected" : ""} disabled={pricingOpen}
            onClick={() => switchAgent("claude-code")}>Claude Code</button>
        </fieldset>}
        {claude && snapshot?.claude_accounts && snapshot.claude_accounts.choices.length > 0 &&
          <div className="claude-picker">
          <select className="claude-account"
            title={accountLabel(accounts?.choices.find(choice => choice.id === accounts.selected))} aria-label="Account and workspace" value={snapshot.claude_accounts.selected}
            disabled={pricingOpen}
            onChange={event => switchAgent("claude-code", event.target.value)}>
            {snapshot.claude_accounts.choices.map(choice =>
              <option key={choice.id} value={choice.id}>
                {accountLabel(choice)}{choice.current ? " · Current" : ""}{choice.last_seen ? " · " + dateTime(choice.last_seen) : ""}
              </option>)}
          </select>
          </div>}
        <p className="brand-tagline">See where your tokens go.</p>
        <p className="snapshot-status">{snapshot ? `${displayedSource ? sourceLabels[displayedSource] + " · " : ""}Last saved ${dateTime(snapshot.generated_at)}` : queryPending && !error ? "Reading usage data…" : "Usage data unavailable"}{remoteReadOnly && " · Remote view"}<span role="status">{snapshot && snapshotLate ? " · Updates delayed" : ""}</span></p>
      </div>
    </div>
    <div className="header-actions"><div className="refresh-control">{selectable({ label: "Refresh", value: interval, onChange: setIntervalValue, options: [["manual", "Manual"], ["live", "Live"], ["30s", "30 sec"], ["1m", "1 min"], ["5m", "5 min"]] })}<button className="button refresh-button" onClick={() => void runRefresh("full")} aria-disabled={refreshPending}>{refreshPending ? "Refreshing…" : "Refresh"}</button></div><div className="more-menu" ref={moreMenu}><button className="icon-button" type="button" aria-label="More actions" aria-expanded={moreOpen} onClick={() => setMoreOpen((open) => !open)}>•••</button>{moreOpen && <div className="popover">{!remoteReadOnly && !claude && <button type="button" aria-controls="pricing-settings" onClick={() => { setPricingOpen(true); setMoreOpen(false); }}>Pricing settings</button>}<button type="button" aria-controls="data-diagnostics" onClick={() => { setDiagnosticsOpen(true); setMoreOpen(false); }}><span>Data diagnostics</span>{diagnosticNotices > 0 && <span className="menu-notice" aria-label={`${diagnosticNotices} notices`}>{diagnosticNotices}</span>}</button>{!remoteReadOnly && <button type="button" onClick={() => void checkForUpdates()}>Check for updates</button>}<a href="#about">About Runfacet</a></div>}</div></div></div>
    <div className="toolbar overview-controls" aria-label="Dashboard controls">
      <div className="overview-control-row overview-range-row">
        <div className="overview-period">
          <span className="overview-control-label" aria-hidden="true">Period</span>
          <fieldset className="period-switch"><legend>Period</legend>
            {overviewPeriods.map((period) => (
              <button type="button" className={!customActive && query.period === period ? "pill active" : "pill"} aria-pressed={!customActive && query.period === period} key={period} onClick={() => selectFixedPeriod(period)}>{period}</button>
            ))}
          </fieldset>
        </div>
        <label className="overview-interval">
          <span className="overview-control-label">Interval</span>
          <select value={query.interval_minutes ?? ""} onChange={(event) => update("interval_minutes", Number(event.currentTarget.value) || undefined)}>
            <option value="">Auto</option>
            {overviewIntervals(query).map((minutes) => <option key={minutes} value={minutes}>{minutes < 60 ? `${minutes}m` : `${minutes / 60}h`}</option>)}
          </select>
        </label>
      </div>
      {snapshot && <search className="overview-control-row filters" ref={filterBar} aria-label="Dashboard filters">
        <span className="overview-control-label" aria-hidden="true">Filters</span>
        <CheckboxFilter label="Project" name="project" options={snapshot.filter_options.projects} selected={query.project} open={openFilter === "project"} onOpenChange={(open) => setOpenFilter(open ? "project" : null)} onChange={(value) => update("project", value)} />
        <CheckboxFilter label="Model" name="model" options={snapshot.filter_options.models} selected={query.model} open={openFilter === "model"} onOpenChange={(open) => setOpenFilter(open ? "model" : null)} onChange={(value) => update("model", value)} />
        <CheckboxFilter label="Effort" name="reasoning" options={effortOptions} selected={query.reasoning} open={openFilter === "reasoning"} onOpenChange={(open) => setOpenFilter(open ? "reasoning" : null)} onChange={(value) => update("reasoning", value)} />
        {explicitFilterCount > 0 && <button className="link-button clear-overview-filters" type="button" onClick={() => {
          filterBar.current?.querySelector("button")?.focus();
          setQuery((previous) => ({ ...previous, project: [], model: [], reasoning: [], page: undefined }));
        }}>Clear filters</button>}
      </search>}
      {updateStatus && <p className="update-status" role="status">{updateStatus}</p>}
    </div>
    </header>
    <InitialReading visible={!snapshot && queryPending && !error} />
    {error && <p className="status error" role="alert">{error}</p>}
    {snapshot?.compatibility?.status === "unsupported" && <p className="status diagnostics-alert" role="alert">Some usage data could not be recognized. <button className="link-button" type="button" onClick={() => setDiagnosticsOpen(true)}>View data diagnostics</button></p>}
    {snapshot && <>
      <p className="table-note">{claude ? "Claude Code" : "Codex"} · {claude || (snapshot.usage_source ?? selectedSource) === "session-jsonl" ? "Session logs (unofficial)" : "Codex Hook"}</p>
      {claude && snapshot.claude_coverage && <p className="table-note">
        Reasoning token counts available for {tokens(snapshot.claude_coverage.responses_with_reasoning)} of {tokens(snapshot.claude_coverage.responses)} responses.
      </p>}
      {claude && !!snapshot.claude_rates?.length && <details className="technical-details">
        <summary>Claude API rates · USD per 1M tokens</summary>
        <p>Standard API estimates. Subscription charges may differ.</p>
        <div style={{ overflowX: "auto" }}><table>
          <thead><tr><th>Model</th><th>Input</th><th>Read</th><th>Write 5m</th><th>Write 1h</th><th>Output</th></tr></thead>
          <tbody>{snapshot.claude_rates.map(rate => <tr key={rate.model}>
            <td>{rate.model}</td><td>{rate.input}</td><td>{rate.cached_input}</td>
            <td>{rate.cache_write}</td><td>{rate.cache_write_1h}</td><td>{rate.output}</td>
          </tr>)}</tbody>
        </table></div>
      </details>}
      <section className="stats" aria-label="Usage statistics">{[["Total tokens", tokens(snapshot.stats.total_tokens)], ["Estimated cost", costDisplay(snapshot.stats.estimated_cost, snapshot.currency, unpriced ? 0 : snapshot.stats.pricing_coverage ?? snapshot.priced_coverage, snapshot.stats.cost_partial)], ["Sessions", String(snapshot.stats.sessions)], ["Cached input share", snapshot.stats.cache_hit_rate === null ? "Unavailable" : `${Math.round(snapshot.stats.cache_hit_rate * 100)}%`]].map(([label, amount]) => <article key={label}><p>{label}</p><strong>{amount}</strong>{label === "Estimated cost" && (snapshot.stats.pricing_coverage ?? snapshot.priced_coverage) < 1 && <small className="stats-note">{costCoverageNote(snapshot.stats.pricing_coverage ?? snapshot.priced_coverage)}</small>}</article>)}</section>
      <div className="overview-charts">
        <section className="chart-panel timeline-panel" aria-labelledby="timeline-heading">
          <div className="section-heading">
            <h2 id="timeline-heading">Usage over time</h2>
            <div className="timeline-controls">
              <fieldset className="segmented">
                <legend className="visually-hidden">Chart type</legend>
                {timelineStyles.map(([value, label]) => (
                  <button type="button" aria-pressed={timelineStyle === value} className={timelineStyle === value ? "selected" : ""}
                    key={value} onClick={() => setTimelineStyle(value)}>{label}</button>
                ))}
              </fieldset>
              <fieldset className="segmented dimension-switch"><legend className="visually-hidden">Timeline view</legend>{timelineOptions.map(([value, label]) => <button type="button" aria-pressed={requestedTimeline === value} className={requestedTimeline === value ? "selected" : ""} key={value} onClick={() => selectTimeline(value)}>{label}</button>)}</fieldset>
              <fieldset className="segmented"><legend className="visually-hidden">Metric</legend>{(["tokens", "cost"] as const).map((metric) => <button type="button" disabled={unpriced && metric === "cost"} aria-pressed={query.metric === metric} className={query.metric === metric ? "selected" : ""} key={metric} onClick={() => update("metric", metric)}>{metric === "tokens" ? "Tokens" : "Cost"}</button>)}</fieldset>
            </div>
          </div>
          {timelineBreakdown !== "total" && (
            <fieldset className="timeline-legend" aria-label={`${timelineLabel} series visibility`}>
              <legend className="visually-hidden">Show or hide {timelineLabel} series</legend>
              {timelineGroups.length > 0 && (
                <div className="timeline-legend-actions">
                  <button className="link-button" type="button" onClick={() => setTimelineSeriesVisibility(true)}>Select all</button>
                  <button className="link-button" type="button" onClick={() => setTimelineSeriesVisibility(false)}>Clear selection</button>
                </div>
              )}
              {timelineGroups.map((group, index) => {
                const hidden = timelineHiddenForDisplay.has(group.key);
                return (
                  <button className={hidden ? "timeline-legend-item hidden" : "timeline-legend-item"} type="button" key={group.key} aria-label={`${hidden ? "Show" : "Hide"} ${group.label}`} aria-pressed={!hidden} title={`${hidden ? "Show" : "Hide"} ${group.label}`} style={{ "--timeline-series-color": timelineColors[index] } as CSSProperties & Record<"--timeline-series-color", string>} onClick={() => toggleTimelineSeries(group.key)}>
                    <span className="timeline-legend-swatch" aria-hidden="true" /><span className="timeline-legend-label">{group.label}</span>
                  </button>
                );
              })}
            </fieldset>
          )}
          {timelineSnapshot && <Chart kind="total" snapshot={timelineSnapshot} metric={query.metric} seriesBreakdown={timelineBreakdown} hiddenSeriesKeys={timelineHiddenForDisplay} timelineStyle={timelineStyle} />}
          <p className="chart-summary">{timelineBreakdown === "total" ? "Total" : `Top ${timelineGroups.length} ${timelineLabel} series`} · {snapshot.series.length} buckets · Applied interval: {intervalLabel(snapshot.series_interval_minutes)}{loadedRange.start && loadedRange.end ? `${loadedRange.interval_minutes === undefined ? " (Auto)" : ""} · ${dateTime(loadedRange.start)} – ${dateTime(loadedRange.end)}` : ""}. {query.metric === "tokens" ? "Tokens" : `Estimated ${snapshot.currency} cost`} shown by time. {query.metric === "cost" && costCoverageNote(snapshot.stats.pricing_coverage ?? snapshot.priced_coverage)}</p>
        </section>
        <section className="chart-panel breakdown-panel" aria-labelledby="breakdown-heading">
          <div className="section-heading">
            <h2 id="breakdown-heading">Breakdown</h2>
            <fieldset className="segmented dimension-switch"><legend className="visually-hidden">Breakdown dimension</legend>{breakdownOptions.map(([value, label]) => <button type="button" aria-pressed={requestedBreakdown === value} className={requestedBreakdown === value ? "selected" : ""} key={value} onClick={() => selectBreakdown(value)}>{label}</button>)}</fieldset>
          </div>
          {chartSnapshot && <Chart kind="breakdown" snapshot={chartSnapshot} metric={query.metric} breakdown={renderedBreakdown} />}
          <div className="breakdown-footer">
            <p className="chart-summary">Showing top {breakdownItems.length} of {breakdownCount}, ranked by {query.metric}. {hiddenBreakdowns > 0 && `${hiddenBreakdowns} more available in Conversations.`} {query.metric === "cost" && costCoverageNote(snapshot.stats.pricing_coverage ?? snapshot.priced_coverage)}</p>
            {breakdownCount > 10 && <button className="link-button" type="button" onClick={() => setBreakdownLimit((limit) => limit === 10 ? 30 : 10)}>{breakdownLimit === 10 ? "Expand to top 30" : "Show top 10"}</button>}
          </div>
        </section>
      </div>
      {!nativeBridge && <Activity key={snapshot.claude_accounts?.selected ?? snapshot.usage_source ?? source} source={snapshot.usage_source ?? source} query={{...query, claude_account: snapshot.claude_accounts?.selected}} snapshotId={snapshot.snapshot_id} />}
      <section className="table-section" aria-labelledby="conversation-heading">
        <div className="section-heading">
          <div><h2 id="conversation-heading">Conversations <span className="muted">({snapshot.total_conversations})</span></h2><p className="table-note">Parent totals are inclusive; Stats are not re-counted when sub-agents are expanded. Health uses locally observed history across periods and filters.</p></div>
          <div className="conversation-controls">
            {selectable({ label: "Rows", value: query.limit, onChange: (value: Limit) => update("limit", value), options: [["25", "25"], ["50", "50"], ["100", "100"]] })}
            <nav className="conversation-pagination" aria-label="Conversation pages">
              <button className="link-button" type="button" aria-disabled={queryPending || conversationPage === 1} onClick={() => changeConversationPage(conversationPage - 1)}>Previous</button>
              <span className="muted" role="status">Page {conversationPage} of {conversationPages}</span>
              <button className="link-button" type="button" aria-disabled={queryPending || conversationPage === conversationPages} onClick={() => changeConversationPage(conversationPage + 1)}>Next</button>
            </nav>
          </div>
        </div>
        <div className="table-wrap" role="region" aria-label="Conversation usage table" tabIndex={0}><table>
          <caption className="visually-hidden">Conversation usage and locally observed Health</caption>
          <thead><tr>{columns.map(([key, label]) => <th key={key} scope="col"><button className="sort" onClick={() => toggleSort(key)} aria-label={`Sort by ${label}`}>{label} <span aria-hidden="true">{query.sort === key ? query.direction === "asc" ? "↑" : "↓" : "↕"}</span></button></th>)}<th scope="col">Recent median</th><th scope="col">Trend</th><th scope="col">Compactions</th></tr></thead>
          <tbody>{conversationGroups.flatMap(({ row, children }) => {
            const expanded = expandedGroups.has(row.id);
            const toggleGroup = () => setExpandedGroups((current) => { const next = new Set(current); if (next.has(row.id)) next.delete(row.id); else next.add(row.id); return next; });
            const renderRow = (item: Conversation, sub = false, childIndex = -1) => <tr className={sub ? "subagent-row" : undefined} id={childIndex === 0 ? `subagents-${row.id}` : undefined} key={item.id}>
              <td><span className="conversation-cell">{item.is_side_chat === true
                ? <span className="subagent-badge" title="Side chat">SIDE</span>
                : sub && <span className="subagent-badge" title="Internal sub-agent">SUB</span>}{!sub && children.length > 0 && <button className="subagent-toggle" type="button" aria-expanded={expanded} aria-controls={`subagents-${row.id}`} aria-label={`${expanded ? "Hide" : "Show"} ${children.length} sub-agents`} onClick={toggleGroup}><span aria-hidden="true">{expanded ? "▾" : "▸"}</span><span>{children.length} SUB</span></button>}<button className="conversation-link" data-refresh-focus={`conversation-${item.id}`} onClick={(event) => openDetails(item, event.currentTarget)}>{conversationLabel(item)}</button><QualityIndicator row={item} onOpen={(event) => openDetails(item, event.currentTarget)} /></span></td>
              <td><span className="cell-text" title={item.project.length > 100 ? `${item.project.slice(0, 99)}…` : item.project}>{item.project}</span></td>
              <td><span className="model-chip" style={modelChipStyle(item.model)}>{item.model}</span></td><td>{effortLabel(item.reasoning)}</td><td>{dateTime(item.updated_at)}</td><td>{tokens(item.total_tokens)}</td><td>{costDisplay(item.estimated_cost, snapshot.currency, unpriced ? 0 : item.pricing_coverage, item.cost_partial)}</td>
              <HealthListCells row={item} />
            </tr>;
            return [renderRow(row), ...(expanded ? children.map((child, index) => renderRow(child, true, index)) : [])];
          })}</tbody>
        </table></div>
      </section>
    </>}
    <dialog className="detail-panel" ref={details} closedby="any" aria-labelledby="detail-title" onClose={restoreDetailsFocus} onKeyDown={(event) => {
      if (event.key === "Escape") { event.preventDefault(); details.current?.close(); }
    }}>{selected && <><div className="dialog-heading"><h2 id="detail-title">{conversationLabel(selected)}</h2><button className="icon-button" onClick={() => details.current?.close()} aria-label="Close conversation details">×</button></div><dl>{selected.group_aggregate && <><dt>Type</dt><dd>Task group</dd><dt>Included sub-agents</dt><dd>{selected.group_child_count}</dd><dt>Parent-only tokens</dt><dd>{tokens(selected.own_total_tokens ?? 0)}</dd><dt>Parent-only estimated cost</dt><dd>{costDisplay(selected.own_estimated_cost ?? null, snapshot?.currency ?? "USD", unpriced ? 0 : selected.own_pricing_coverage, selected.own_cost_partial)}</dd></>}{selected.agent_kind === "subagent" && <><dt>Type</dt><dd><span className="subagent-badge">SUB</span> Internal sub-agent</dd><dt>Nickname</dt><dd>{selected.agent_nickname || "Unavailable"}</dd><dt>Workstream</dt><dd>{workstreamLabel(selected.agent_workstream) || "Unavailable"}</dd><dt>Parent task</dt><dd>{parentTaskLabel(selected)}</dd><dt>Depth</dt><dd>{selected.agent_depth ?? "Unavailable"}</dd></>}<dt>Project</dt><dd>{selected.project}</dd><dt>Model</dt><dd><span className="model-chip" style={modelChipStyle(selected.model)}>{selected.model}</span></dd><dt>Model provider</dt><dd>{providerLabel(selected.model_provider)}</dd>{!claude && <><dt>Execution environment</dt><dd>{environmentLabel(selected.execution_environment)}</dd></>}<dt>Effort</dt><dd>{effortLabel(selected.reasoning)}</dd>{!claude && selected.hook_effort_coverage && <><dt>Effort coverage</dt><dd>{tokens(selected.hook_effort_coverage.known_count)} of {tokens(selected.hook_effort_coverage.observed_count)} requests</dd></>}<dt>{selected.group_aggregate ? "Group total tokens" : "Total tokens"}</dt><dd>{tokens(selected.total_tokens)}</dd><dt>{selected.group_aggregate ? "Group estimated cost" : "Estimated cost"}</dt><dd>{costDisplay(selected.estimated_cost, snapshot?.currency ?? "USD", unpriced ? 0 : selected.pricing_coverage, selected.cost_partial)}</dd>{!unpriced && selected.pricing_coverage !== undefined && <><dt>Cost coverage</dt><dd>{costCoverageNote(selected.pricing_coverage) || "All tokens priced."}</dd></>}</dl>{!claude && <><UsageCharacteristicsDetail row={selected} period={query.period} /><HealthDetail row={selected} /><p className="muted">Model provider alone, including OpenAI, does not establish whether execution was local or hosted.</p></>}{selected.quality === "partial" && <section className="quality-details" aria-labelledby="quality-details-heading"><h3 id="quality-details-heading">Data completeness</h3><p><strong>Incomplete.</strong> Totals may be lower than actual because part of this source could not be analyzed.</p><ul>{(selected.quality_reasons?.length ? selected.quality_reasons : ["legacy_partial" as const]).map((reason) => <li key={reason}>{qualityReasonText[reason]}</li>)}</ul><details className="technical-details"><summary>Technical details</summary>{selected.quality_diagnostics?.length ? selected.quality_diagnostics.map((diagnostic) => <dl className="diagnostic" key={diagnostic.reason}><dt>Reason code</dt><dd><code>{diagnostic.reason}</code></dd><dt>Applied limit</dt><dd>{qualityLimitLabel(diagnostic)}</dd><dt>Occurrences</dt><dd>{diagnostic.occurrence_count.toLocaleString("en-US")}</dd><dt>Source</dt><dd>{diagnostic.provenance.file ?? "Unavailable"}{diagnostic.provenance.line ? `, line ${diagnostic.provenance.line.toLocaleString("en-US")}` : ""}</dd><dt>Observed at</dt><dd>{diagnostic.provenance.timestamp ?? "Unavailable"}</dd></dl>) : <p className="muted">Detailed diagnostics are unavailable for this older snapshot.</p>}</details></section>}{!claude && <div className="dialog-actions"><button className="button" onClick={() => selected.thread_id && void copyThreadLink(selected.thread_id)} disabled={!selected.thread_id}>{selected.thread_id ? "Copy thread link" : "Thread link unavailable"}</button>{copied && <span role="status">Copied</span>}</div>}</>}<form method="dialog"><button className="link-button">Close</button></form></dialog>
    <section id="display-settings" className="chart-panel display-settings" aria-labelledby="display-settings-heading">
      <h2 id="display-settings-heading">Settings</h2>
      <div className="display-options">
        {selectable({ label: "Theme", value: theme, onChange: setTheme, options: themes.map((value) => [value, value]) })}
        {selectable({ label: "Appearance", value: appearance, onChange: setAppearance, options: appearances.map((value) => [value, value]) })}
      </div>
      {!claude && <>
        <div className="display-options">
          <label>Data source
            <select value={selectedSource ?? ""} aria-describedby="data-source-status"
              disabled={!sourceOptions || codexSources.length < 2 || nativeBridge || pricingOpen || compatibilityPending}
              onChange={(event) => {
                const next = event.currentTarget.value as UsageSource;
                if (!sourceOptions || !codexSources.includes(next)) return;
                details.current?.close();
                setQuery((previous) => ({ ...previous, claude_account: undefined, page: undefined }));
                setSource(next === sourceOptions.default ? undefined : next);
              }}>
              {!selectedSource && <option value="">Unavailable</option>}
              {(Object.keys(sourceLabels) as UsageSource[]).filter((value) => value !== "claude-code").map((value) =>
                <option key={value} value={value} disabled={!sourceOptions?.available.includes(value)}>{sourceLabels[value]}{value === "session-jsonl" && " (unofficial)"}</option>)}
            </select>
          </label>
        </div>
        <p id="data-source-status" className="muted" role="status">
          {differentSourceShown
            ? `Showing ${sourceLabels[displayedSource]}. ${queryPending ? "Switching data source…" : "Selected source is unavailable."}`
            : nativeBridge ? "The host app manages the data source."
            : sourceOptions && codexSources.length === 1 ? "Only one local Codex source is configured."
            : displayedSource ? `Showing ${sourceLabels[displayedSource]}.` : "Waiting for usage data."}
        </p>
        {remoteReadOnly ? <p className="muted">Collection and pricing settings are managed on the Mac.</p> : <button type="button" className="button" disabled={Boolean(differentSourceShown) || sourceHasNoSnapshot} onClick={() => setPricingOpen(true)}>Pricing settings</button>}
      </>}
    </section>
    <footer id="about" className="notices" aria-labelledby="about-heading">
      <h2 id="about-heading">About</h2>
      <div className="about-brand">
        <img src="/favicon.svg" width="44" height="44" alt="" />
        <div><h3>Runfacet</h3><p>See where your tokens go.</p></div>
      </div>
      <dl className="about-info">
        <AboutBuildInfo />
        <div><dt>Data &amp; Privacy</dt><dd>Usage snapshots contain normalized metadata.</dd></div>
        {!claude && <div><dt>Codex Hook</dt><dd>Runfacet usually excludes Auto-review tokens from Hook totals. Codex may count them in its own usage totals.</dd></div>}
        <div><dt>Developer</dt><dd><a href="https://exaedge.ai/" rel="noreferrer"><img src={exaedgeLogo} alt="ExaEdge" /></a></dd></div>
      </dl>
      <details onToggle={(event) => {
        if (!event.currentTarget.open || notices) return;
        setNotices({});
        void import("../../THIRD_PARTY_NOTICES.md?raw").then(
          ({ default: text }) => setNotices({ text }),
          () => setNotices({ failed: true }),
        );
      }}><summary>Third-party notices</summary>
        <div className="notices-content" tabIndex={0} role="region" aria-label="Third-party notices">
          {notices?.text ? <pre>{notices.text}</pre> : <p role="status">{notices?.failed ? "Unable to load notices here." : "Loading notices…"}</p>}
        </div>
        <p><a href="/third-party-notices.html">Open the notices page</a></p>
      </details>
    </footer>
  </main></div>{snapshot && <DataDiagnostics readOnly={remoteReadOnly} open={diagnosticsOpen} snapshot={snapshot} checking={compatibilityPending} updateStatus={updateStatus} onClose={() => setDiagnosticsOpen(false)} onCheckCompatibility={runCompatibilityCheck} onCheckForUpdates={checkForUpdates} onOpenPricing={() => { setDiagnosticsOpen(false); if (!differentSourceShown && !sourceHasNoSnapshot) setPricingOpen(true); }} onViewIncomplete={viewIncompleteConversations} />}<PricingSettings key={source ?? "default"} open={pricingOpen} source={source} onClose={() => setPricingOpen(false)} onApplied={reloadCurrentSnapshot} /></>;
}
