import { useEffect, useRef, useState, type CSSProperties } from "react";
import { dateTime, tokens } from "./format";
import type { QueryState, UsageSource } from "./types";

type Resolution = "1h" | "30m" | "15m";
type Cell = { bucket: string; start: string; end: string; tokens: number | null; reasoning_tokens: number | null; partial: boolean };
type Grid = { minutes: number; current_bucket: string; thresholds: number[]; reasoning_thresholds: number[]; cells: Cell[] };
type ClaudeTelemetry = { requests: number; priced: number; estimated_usd: number | null; compactions: number; effort: Record<string, number> };
type Projection = { claude_otel?: ClaudeTelemetry; grids: Record<Resolution, Grid>; generated_at: string };
type Point = { time: string; remaining: number; segment: number };
type LimitWindow = { bucket: string; slot: string; minutes: number | null; remaining: number; reset_at: string | null; start_at: string; end_at: string; points: Point[]; plan_changes: string[] };
type Limits = { available: boolean; updated_at: string | null; last_attempt_at: string | null; stale: boolean; windows: LimitWindow[]; credit_balance: string | null };

function range(cell: Cell) {
  return dateTime(cell.start) + " – " + new Date(cell.end).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
}

function Heatmap({ projection }: { projection: Projection }) {
  const [resolution, setResolution] = useState<Resolution>("1h");
  const [metric, setMetric] = useState<"tokens" | "reasoning_tokens">("tokens");
  const [selected, setSelected] = useState<string>();
  const heatScroll = useRef<HTMLDivElement>(null);
  const grid = projection.grids[resolution];
  const thresholds = metric === "tokens" ? grid.thresholds : grid.reasoning_thresholds;
  const columns = 1440 / grid.minutes;
  const selection = grid.cells.find(cell => cell.bucket === selected);
  const peak = grid.cells.reduce<Cell | undefined>((best, cell) => cell[metric] != null && cell[metric] > (best?.[metric] ?? 0) ? cell : best, undefined);
  function selectPeak(cell: Cell) {
    setSelected(cell.bucket);
    const scroll = heatScroll.current;
    const button = scroll?.querySelector<HTMLButtonElement>(`[data-bucket="${cell.bucket}"]`);
    if (scroll && button) {
      const cellBounds = button.getBoundingClientRect();
      const scrollBounds = scroll.getBoundingClientRect();
      if (cellBounds.left < scrollBounds.left || cellBounds.right > scrollBounds.right) {
        scroll.scrollLeft += cellBounds.left - scrollBounds.left - scroll.clientWidth / 2;
      }
    }
  }
  const heatLevel = (value: number | null) => value === null ? "unknown" : value === 0 ? "0" : String(1 + thresholds.filter(threshold => value >= threshold).length);
  return <div className="activity-heatmap">
    <div className="section-heading activity-controls">
      <h3>Token activity · Last 72h</h3>
      <fieldset className="segmented"><legend className="visually-hidden">Heatmap resolution</legend>{(["1h", "30m", "15m"] as const).map(value =>
        <button key={value} className={resolution === value ? "selected" : ""} aria-pressed={resolution === value} type="button" onClick={() => { setResolution(value); setSelected(undefined); }}>{value}</button>)}</fieldset>
      <fieldset className="segmented"><legend className="visually-hidden">Heatmap metric</legend>{(["tokens", "reasoning_tokens"] as const).map(value =>
        <button key={value} className={metric === value ? "selected" : ""} aria-pressed={metric === value} type="button" onClick={() => setMetric(value)}>{value === "tokens" ? "Tokens" : "Reasoning"}</button>)}</fieldset>
    </div>
    <div className="activity-heat-scroll" ref={heatScroll} role="region" aria-label="72-hour activity heatmap" tabIndex={0}>
      <div className={`activity-heat-grid resolution-${resolution}`} style={{ "--activity-columns": columns } as CSSProperties}>
        {[0, 1, 2].map(row => <div className="activity-heat-row" key={row}>
          <span className="activity-row-date">{new Date(grid.cells[row * columns].start).toLocaleDateString("en-US", { month: "short", day: "numeric" })}</span>
          {grid.cells.slice(row * columns, (row + 1) * columns).map(cell => <button key={cell.bucket} type="button" className="activity-cell"
            data-bucket={cell.bucket} data-level={heatLevel(cell[metric])} data-current={cell.bucket === grid.current_bucket || undefined}
            aria-label={`${range(cell)}, ${cell[metric] == null ? "Unavailable" : tokens(cell[metric]) + (cell.partial ? " observed" : "")}`}
            title={`${range(cell)} · ${cell[metric] == null ? "Unavailable" : tokens(cell[metric])}`}
            aria-pressed={cell.bucket === selected} disabled={cell.bucket > grid.current_bucket}
            onClick={() => setSelected(cell.bucket)} />)}
        </div>)}
      </div>
    </div>
    <div className="activity-heat-footer">
      <span className="activity-legend">Less {["0", "1", "2", "3", "4"].map(level => <i key={level} data-level={level} />)} More <i data-level="unknown" /> Unavailable</span>
      {peak && <button type="button" className="link-button" onClick={() => selectPeak(peak)}>Peak · {range(peak)} · {tokens(peak[metric]!)}</button>}
    </div>
    {selection && <p className="activity-selection" role="status">{range(selection)} · {selection[metric] == null ? "Unavailable" : tokens(selection[metric]) + (selection.partial ? " observed tokens" : " tokens")}</p>}
  </div>;
}

function History({ window }: { window: LimitWindow }) {
  const start = Date.parse(window.start_at), end = Date.parse(window.end_at);
  const x = (time: string) => 30 + 317 * (Date.parse(time) - start) / (end - start);
  const y = (remaining: number) => 10 + 96 * (1 - remaining / 100);
  const tick = (fraction: number) => {
    const date = new Date(start + (end - start) * fraction);
    return window.minutes === 10080 ? date.toLocaleDateString("en-US", { month: "short", day: "numeric" }) : date.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
  };
  return <div className="activity-history">
    <h4>Remaining over time</h4>
    {window.points.length === 0 ? <p className="muted">No history in this period.</p> :
      <svg viewBox="0 0 360 132" role="img" aria-label={`Remaining over time, ${window.points.length} observations`}>
        {[100, 50, 0].map(value => <g key={value}><line className="activity-axis" x1="30" x2="347" y1={y(value)} y2={y(value)} /><text x="25" y={y(value) + 3} textAnchor="end">{value}%</text></g>)}
        {[0, 0.5, 1].map(fraction => <text key={fraction} x={30 + 317 * fraction} y="124" textAnchor={fraction === 0 ? "start" : fraction === 1 ? "end" : "middle"}>{tick(fraction)}</text>)}
        {window.plan_changes.map(time => <line key={time} className="activity-plan-marker" x1={x(time)} x2={x(time)} y1="10" y2="106"><title>Plan change detected {dateTime(time)}</title></line>)}
        {window.points.slice(1).map((point, index) => {
          const previous = window.points[index];
          return <line key={`line-${point.time}`} className={previous.segment === point.segment ? "activity-history-line" : "activity-history-line missing"} x1={x(previous.time)} y1={y(previous.remaining)} x2={x(point.time)} y2={y(point.remaining)} />;
        })}
        {window.points.map(point => <circle key={point.time} className="activity-history-point" cx={x(point.time)} cy={y(point.remaining)} r="1.3"><title>{dateTime(point.time)} · {Math.round(point.remaining)}% remaining</title></circle>)}
      </svg>}
    {window.plan_changes.length > 0 && <p className="muted activity-chart-note">Plan change · {dateTime(window.plan_changes[window.plan_changes.length - 1])}</p>}
  </div>;
}

function UsageLimits({ limits, claude }: { limits: Limits; claude: boolean }) {
  if (claude && !limits.available) return <p className="muted">No current reading. Claude Code reports these limits on Pro, Max and Ultra after an API response. Team and Enterprise may omit them.</p>;
  if (!limits.available) return <p className="muted">Saved usage-limit history is unavailable. The Mac usage-limit collector must have recorded a reading.</p>;
  return <>
    <p className="activity-chart-note muted">{limits.updated_at && `Last reading ${dateTime(limits.updated_at)}`}{limits.stale && " · Reading delayed"}{!claude && ` · Credit balance ${limits.credit_balance ?? "unavailable in saved history"}`}</p>
    <div className="activity-limit-grid">{limits.windows.map(window => {
      const title = window.minutes === 300 ? "5h limit" : window.minutes === 10080 ? "Weekly limit" : window.minutes ? `${window.minutes / 60}h limit` : `${window.slot} limit`;
      const remaining = Math.round(window.remaining);
      return <article className="activity-limit-card" key={`${window.bucket}-${window.slot}-${window.minutes}`}>
        <h3>{window.bucket !== "codex" && `${window.bucket} · `}{title}</h3>
        <div className="activity-donut-row">
          <div className="activity-donut" role="img" aria-label={`${remaining}% remaining`} style={{ "--activity-remaining": `${window.remaining}%` } as CSSProperties}><div><strong>{remaining}%</strong><span>remaining</span></div></div>
          <div className="activity-limit-detail"><span>{100 - remaining}% used</span><strong>{remaining}% remaining</strong>{window.reset_at && <span className="muted">Resets {dateTime(window.reset_at)}</span>}</div>
        </div>
        <History window={window} />
      </article>;
    })}{[300, 10080].filter(minutes => !limits.windows.some(window => window.minutes === minutes)).map(minutes =>
      <article className="activity-limit-card" key={minutes}><h3>{minutes === 300 ? "5h limit" : "Weekly limit"}</h3><p className="muted">Unavailable in the last saved reading.</p></article>
    )}</div>
  </>;
}

function ClaudeTelemetrySummary({ data }: { data: ClaudeTelemetry }) {
  const effort = Object.entries(data.effort).map(([level, count]) => level + " × " + count);
  return <section>
    <h3 className="activity-limits-title">OpenTelemetry · Last 72h · All projects</h3>
    <p className="muted">Observed events only. Reported separately from Session logs.</p>
    <dl>
      <dt>API requests</dt><dd>{String(data.requests)}</dd>
      <dt>Estimated cost (USD)</dt><dd>{data.estimated_usd === null ? "Unavailable" : "$" + data.estimated_usd.toFixed(4)} · {data.priced} of {data.requests} requests priced</dd>
      <dt>Effort</dt><dd>{effort.join(" · ") || "Unavailable"}</dd>
      <dt>Successful compactions</dt><dd>{data.compactions} observed</dd>
    </dl>
  </section>;
}

export function Activity({ source, query, snapshotId }: { source?: UsageSource; query: QueryState; snapshotId: string }) {
  const section = useRef<HTMLElement>(null);
  const [visible, setVisible] = useState(false);
  const [projection, setProjection] = useState<Projection>();
  const [limits, setLimits] = useState<Limits>();
  const [heatError, setHeatError] = useState(false);
  const [limitError, setLimitError] = useState(false);
  const [revision, refresh] = useState(0);
  const params = new URLSearchParams(source ? { usage_source: source } : {});
  for (const key of ["project", "model", "reasoning"] as const) query[key].forEach(value => params.append(key, value));
  if (source === "claude-code" && query.claude_account) params.set("claude_account", query.claude_account);
  const scope = params.toString();

  useEffect(() => {
    if (!section.current || typeof IntersectionObserver === "undefined") { setVisible(true); return; }
    const observer = new IntersectionObserver(entries => setVisible(entries.some(entry => entry.isIntersecting)), { rootMargin: "250px" });
    observer.observe(section.current);
    return () => observer.disconnect();
  }, []);

  const loadedScope = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (!visible) return;
    const controller = new AbortController();
    if (loadedScope.current !== scope) setProjection(undefined);
    setHeatError(false);
    fetch(`/api/v1/activity?${scope}`, { signal: controller.signal, cache: "no-store" })
      .then(response => { if (!response.ok) throw new Error(); return response.json() as Promise<Projection>; })
      .then(value => { if (!controller.signal.aborted) { loadedScope.current = scope; setProjection(value); } })
      .catch(() => { if (!controller.signal.aborted) setHeatError(true); });
    return () => controller.abort();
  }, [scope, snapshotId, visible, revision]);

  useEffect(() => {
    if (!visible) return;
    let controller: AbortController | undefined;
    async function read() {
      if (document.visibilityState === "hidden") return;
      controller?.abort();
      const request = new AbortController();
      controller = request;
      try {
        const response = await fetch(source === "claude-code" ? "/api/v1/usage-limits?usage_source=claude-code" + (query.claude_account ? "&claude_account=" + encodeURIComponent(query.claude_account) : "") : "/api/v1/usage-limits", { cache: "no-store", signal: request.signal });
        if (!response.ok) throw new Error();
        const result = await response.json() as Limits;
        if (!request.signal.aborted) { setLimits(result); setLimitError(false); }
      } catch { if (!request.signal.aborted) setLimitError(true); }
    }
    void read();
    const timer = window.setInterval(read, 60000);
    document.addEventListener("visibilitychange", read);
    return () => { controller?.abort(); window.clearInterval(timer); document.removeEventListener("visibilitychange", read); };
  }, [visible, revision, source]);

  return <section className="activity-section chart-panel" ref={section} aria-labelledby="activity-heading">
    <div className="section-heading"><h2 id="activity-heading">Activity</h2><button className="link-button" type="button" onClick={() => refresh(value => value + 1)}>Refresh Activity</button></div>
    {projection ? <Heatmap projection={projection} /> : <p className="muted">{heatError ? "Saved token activity is unavailable." : "Loading token activity…"}</p>}
    {heatError && projection && <p className="muted" role="status">Activity update unavailable. Showing the last saved view.</p>}
    <h3 className="activity-limits-title">{source === "claude-code" ? "Usage limits · Status line" : "Usage limits"}</h3>
    {limits ? <UsageLimits limits={limits} claude={source === "claude-code"} /> : <p className="muted">{limitError ? "Saved usage limits are unavailable." : "Loading usage limits…"}</p>}
    {source === "claude-code" && projection?.claude_otel && <ClaudeTelemetrySummary data={projection.claude_otel} />}
    {limitError && limits && <p className="muted" role="status">Usage-limit update unavailable. Showing the last saved reading.</p>}
  </section>;
}
