import { AriaComponent, GridComponent, LegendComponent, TooltipComponent } from "echarts/components";
import { BarChart, LineChart } from "echarts/charts";
import { CanvasRenderer } from "echarts/renderers";
import * as echarts from "echarts/core";
import type { EChartsType } from "echarts/core";
import { escapeHtml, tooltipLabel } from "../../../dashboard";
import type { Breakdown, Metric, SeriesBreakdown, Snapshot } from "../../../types";

echarts.use([AriaComponent, GridComponent, LegendComponent, TooltipComponent, BarChart, LineChart, CanvasRenderer]);
function chartAxes(chart: EChartsType) {
  const node = chart.getDom?.();
  const style = node ? getComputedStyle(node) : null;
  const labelColor = style?.getPropertyValue("--muted").trim() || "#687386";
  const gridColor = style?.getPropertyValue("--line").trim() || "#d6deea";
  return {
    axisLabel: { color: labelColor },
    axisLine: { lineStyle: { color: gridColor } },
    splitLine: { lineStyle: { color: gridColor } },
  };
}
const UNKNOWN_MODEL_COLOR = "#64748b";
const MODEL_COLOR_PALETTE = ["#7657e8", "#0f8a78", "#b45309", "#be3c6d", "#2563b8", "#6d5f31", "#7c3aed"];
const MODEL_COLOR_STORAGE_KEY = "aui.model-colors.v1";
const modelColorAssignments = new Map<string, string>();
const nativeProjectColorAssignments = new Map<string, string>();
function normalizedModel(model: string) { return model.trim().toLowerCase(); }
function storedModelColors(): Map<string, string> {
  try {
    const stored = JSON.parse(window.localStorage.getItem(MODEL_COLOR_STORAGE_KEY) ?? "{}") as Record<string, unknown>;
    for (const [model, color] of Object.entries(stored)) {
      if (typeof color === "string" && MODEL_COLOR_PALETTE.includes(color)) modelColorAssignments.set(normalizedModel(model), color);
    }
  } catch { /* Storage can be unavailable in private or restricted contexts. */ }
  return modelColorAssignments;
}
export function allocateModelColorMap(models: string[], lastUsedAt: Record<string, string | null> = {}, existing: ReadonlyMap<string, string> = new Map()) {
  const assignments = new Map([...existing].filter(([, color]) => MODEL_COLOR_PALETTE.includes(color)));
  const recency = (model: string): [number, string] => {
    const raw = lastUsedAt[model] ?? lastUsedAt[model.toLowerCase()] ?? null;
    const time = raw ? Date.parse(raw) : Number.NaN;
    return [Number.isFinite(time) ? time : Number.NEGATIVE_INFINITY, model];
  };
  const compareRecency = (left: [number, string], right: [number, string]) => left[0] - right[0] || (left[1] < right[1] ? -1 : left[1] > right[1] ? 1 : 0);
  const newModels = [...new Set(models.map(normalizedModel).filter((model) => model && model !== "unknown" && !assignments.has(model)))];
  newModels.sort((left, right) => compareRecency(recency(right), recency(left)));
  for (const model of newModels) {
    const used = new Set(assignments.values());
    const unused = MODEL_COLOR_PALETTE.find((color) => !used.has(color));
    if (unused) { assignments.set(model, unused); continue; }
    const groupRecency = new Map(MODEL_COLOR_PALETTE.map((color) => [color, [Number.NEGATIVE_INFINITY, ""]] as [string, [number, string]]));
    for (const [assignedModel, color] of assignments) {
      const current = groupRecency.get(color)!;
      const latestMember = compareRecency(recency(assignedModel), current) > 0 ? recency(assignedModel) : current;
      groupRecency.set(color, latestMember);
    }
    const leastRecentColor = MODEL_COLOR_PALETTE.reduce((best, color) => compareRecency(groupRecency.get(color)!, groupRecency.get(best)!) < 0 ? color : best, MODEL_COLOR_PALETTE[0]);
    assignments.set(model, leastRecentColor);
  }
  return assignments;
}
export function allocateModelColors(models: string[], lastUsedAt: Record<string, string | null> = {}) {
  const assignments = allocateModelColorMap(models, lastUsedAt, storedModelColors());
  modelColorAssignments.clear();
  for (const [model, color] of assignments) modelColorAssignments.set(model, color);
  try { if (typeof window !== "undefined") window.localStorage.setItem(MODEL_COLOR_STORAGE_KEY, JSON.stringify(Object.fromEntries(assignments))); } catch { /* In-memory assignments remain stable for this page session. */ }
  return new Map(assignments);
}
function stableModelHash(model: string) {
  let hash = 0x811c9dc5;
  for (const character of model) {
    hash ^= character.codePointAt(0)!;
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return hash;
}
export function modelColor(model: string) {
  const normalized = normalizedModel(model);
  if (!normalized || normalized === "unknown") return UNKNOWN_MODEL_COLOR;
  const known = modelColorAssignments.get(normalized);
  if (known) return known;
  const color = MODEL_COLOR_PALETTE[stableModelHash(normalized) % MODEL_COLOR_PALETTE.length];
  modelColorAssignments.set(normalized, color);
  return color;
}
export function modelFromBreakdownLabel(label: string) { return label.split(" · ", 1)[0] || "unknown"; }
const PROJECT_COLORS = ["#0f8a78", "#2563b8", "#b45309", "#be3c6d", "#7657e8", "#3f7c2f", "#b2385c", "#087e8b", "#8a5b16", "#5b5bd6"];
const OVERFLOW_PROJECT_COLOR = "#64748b";
export function projectColor(project: string) {
  let hash = 0;
  for (const character of project) hash = (hash * 31 + character.codePointAt(0)!) >>> 0;
  return PROJECT_COLORS[hash % PROJECT_COLORS.length];
}
export function projectColors(projects: string[]) {
  const assigned = new Map<string, string>();
  const used = new Set<number>();
  for (const project of projects) {
    if (assigned.has(project)) continue;
    if (used.size === PROJECT_COLORS.length) {
      assigned.set(project, OVERFLOW_PROJECT_COLOR);
      continue;
    }
    let index = PROJECT_COLORS.indexOf(projectColor(project));
    while (used.has(index)) index = (index + 1) % PROJECT_COLORS.length;
    used.add(index);
    assigned.set(project, PROJECT_COLORS[index]);
  }
  return projects.map((project) => assigned.get(project) ?? projectColor(project));
}
export function projectColorMap(projects: string[]) {
  if (projects.every((project) => nativeProjectColorAssignments.has(project))) return new Map(projects.map((project) => [project, nativeProjectColorAssignments.get(project)!]));
  const colors = projectColors(projects);
  return new Map(projects.map((project, index) => [project, colors[index]]));
}
export function applyNativePalette(value: unknown) {
  if (!value || typeof value !== "object") return;
  const palette = value as { model?: unknown; project?: unknown };
  if (palette.model && typeof palette.model === "object" && !Array.isArray(palette.model)) {
    const valid = Object.fromEntries(Object.entries(palette.model).filter((entry): entry is [string, string] => typeof entry[1] === "string" && MODEL_COLOR_PALETTE.includes(entry[1])));
    modelColorAssignments.clear();
    for (const [model, color] of Object.entries(valid)) modelColorAssignments.set(normalizedModel(model), color);
    try { window.localStorage.setItem(MODEL_COLOR_STORAGE_KEY, JSON.stringify(valid)); } catch { /* In-memory assignments remain stable for this page session. */ }
  }
  if (palette.project && typeof palette.project === "object" && !Array.isArray(palette.project)) {
    nativeProjectColorAssignments.clear();
    for (const [project, color] of Object.entries(palette.project)) if (typeof color === "string") nativeProjectColorAssignments.set(project, color);
  }
}
export function snapshotProjectColorMap(snapshot: Snapshot) {
  // The visible top projects must claim the ten categorical colors before
  // off-screen filter options. Both charts and the custom legend use this order.
  const projectSeries = snapshot.series_variants?.project ?? (snapshot.series_breakdown === "project" ? snapshot.series_groups : []);
  const visibleSeries = projectSeries.map((group) => group.key);
  const projects = snapshot.breakdown_variants?.project ?? snapshot.breakdown;
  return projectColorMap([...visibleSeries, ...projects.map((item) => item.key), ...snapshot.filter_options.projects]);
}
function chartAnimation() {
  const reducedMotion = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  return reducedMotion ? { animation: false } as const : { animation: true, animationDuration: 200, animationDurationUpdate: 200, animationEasing: "cubicOut", animationEasingUpdate: "cubicOut" } as const;
}
export const formatChartValue = (metric: Metric, amount: number, currency = "USD") => metric === "cost"
  ? new Intl.NumberFormat("en-US", { style: "currency", currency, maximumFractionDigits: 2 }).format(amount)
  : new Intl.NumberFormat("en-US", { notation: "compact" }).format(amount);
type CostCoverage = { tokens: number; pricing_coverage?: number; cost_partial?: boolean };
export function formatChartCost(amount: number, currency: string, coverage?: CostCoverage) {
  if (coverage?.pricing_coverage === 0 && coverage.tokens > 0) return "Unavailable";
  return `${formatChartValue("cost", amount, currency)}${coverage?.cost_partial || (coverage?.pricing_coverage !== undefined && coverage.pricing_coverage < 1) ? " (partial)" : ""}`;
}
function chartPointValue(point: { tokens: number; cost: number; pricing_coverage?: number }, metric: Metric) {
  return metric === "cost" && point.pricing_coverage === 0 && point.tokens > 0 ? null : point[metric];
}
function bucketDate(bucket: string) { return new Date(bucket.includes("T") ? bucket : `${bucket}T00:00:00Z`); }
function dateKey(value: Date, timeZone?: string) {
  return new Intl.DateTimeFormat("en-CA", { year: "numeric", month: "2-digit", day: "2-digit", ...(timeZone ? { timeZone } : {}) }).format(value);
}
export function chartBucketLabels(buckets: string[], timeZone?: string) {
  const date = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", ...(timeZone ? { timeZone } : {}) });
  const time = new Intl.DateTimeFormat("en-US", { hour: "2-digit", minute: "2-digit", hourCycle: "h23", ...(timeZone ? { timeZone } : {}) });
  let previous = "";
  return buckets.map((bucket, index) => {
    if (!bucket.includes("T")) return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" }).format(bucketDate(bucket));
    const value = bucketDate(bucket); const current = dateKey(value, timeZone);
    const label = index === 0 || current !== previous ? `${date.format(value)}\n${time.format(value)}` : time.format(value);
    previous = current;
    return label;
  });
}
function fullBucketLabel(bucket: string) {
  const options: Intl.DateTimeFormatOptions = bucket.includes("T")
    ? { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }
    : { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" };
  return new Intl.DateTimeFormat("en-US", options).format(bucketDate(bucket));
}

export function createChart(node: HTMLDivElement): EChartsType { return echarts.init(node, undefined, { renderer: "canvas" }); }
function timelineAxes(chart: EChartsType, buckets: string[], metric: Metric, currency: string) {
  const axes = chartAxes(chart);
  const labels = chartBucketLabels(buckets);
  const timeLabels = labels.map((label) => label.split("\n").at(-1) ?? label);
  const dateLabels = labels.map((label) => label.includes("\n") ? label.split("\n", 1)[0] : "");
  const stride = Math.max(1, Math.ceil(buckets.length / 16));
  return {
    xAxis: [{ type: "category", data: buckets, axisLabel: { ...axes.axisLabel, hideOverlap: true, interval: (index: number) => index === 0 || index === buckets.length - 1 || index % stride === 0, formatter: (_value: string, index: number) => timeLabels[index] ?? "" }, axisLine: axes.axisLine }, { type: "category", data: buckets, position: "bottom", offset: 22, axisLine: { show: false }, axisTick: { show: false }, axisLabel: { ...axes.axisLabel, hideOverlap: true, fontWeight: 700, interval: (index: number) => Boolean(dateLabels[index]), formatter: (_value: string, index: number) => dateLabels[index] ?? "" } }],
    yAxis: { type: "value", ...axes, axisLabel: { ...axes.axisLabel, formatter: (value: number) => formatChartValue(metric, value, currency) } },
  };
}

type TimelineTooltipItem = { dataIndex?: number; seriesIndex?: number; marker?: string; value?: number | null; seriesName?: string };
function timelineTooltip(buckets: string[], metric: Metric, currency: string, grouped: boolean, pointFor: (seriesIndex: number, bucket: string) => CostCoverage | undefined) {
  return (params: unknown) => {
    const items = (Array.isArray(params) ? params : [params]) as TimelineTooltipItem[];
    const index = Number(items[0]?.dataIndex ?? 0);
    const values = items.filter((item) => item.value !== undefined).sort((left, right) => Number(right.value ?? 0) - Number(left.value ?? 0));
    const rows = values.map((item) => {
      const point = pointFor(item.seriesIndex ?? 0, buckets[index] ?? "");
      const value = metric === "cost" ? formatChartCost(Number(item.value ?? 0), currency, point) : formatChartValue(metric, Number(item.value ?? 0), currency);
      return `${item.marker ?? ""}${grouped ? `${escapeHtml(tooltipLabel(item.seriesName ?? "Unknown"))}: ` : ""}${escapeHtml(value)}`;
    });
    return `${escapeHtml(fullBucketLabel(buckets[index] ?? ""))}<br/>${rows.join("<br/>")}`;
  };
}
function seriesColor(breakdown: Exclude<SeriesBreakdown, "total">, label: string) {
  return breakdown === "project" ? projectColor(label) : modelColor(breakdown === "model_reasoning" ? modelFromBreakdownLabel(label) : label);
}
export function topTimelineGroups(snapshot: Snapshot) { return snapshot.series_groups.slice(0, 10); }
export function breakdownLayout(chartWidth: number) {
  // Keep the plotting edge fixed when the selected dimension changes while
  // retaining the Project label space needed for long, escaped tooltips.
  const left = Math.min(340, Math.round(chartWidth * .44), Math.max(210, Math.round(chartWidth * .3)));
  return { left, labelWidth: left - 20 };
}
export type TimelineStyle = "stacked-bars" | "line";

function timelineSeriesStyle(style: TimelineStyle, color: string, total: boolean) {
  if (style === "stacked-bars") {
    return { type: "bar" as const, stack: "usage", barMaxWidth: 36, itemStyle: { color } };
  }
  return {
    type: "line" as const, smooth: true, symbol: "circle", symbolSize: total ? undefined : 5,
    lineStyle: { width: total ? 3 : 2, color }, itemStyle: { color },
    areaStyle: total ? { color, opacity: .15 } : undefined,
  };
}

export function renderTimeline(chart: EChartsType, snapshot: Snapshot, metric: Metric, breakdown: SeriesBreakdown, hiddenSeriesKeys?: ReadonlySet<string>, style: TimelineStyle = "stacked-bars") {
  const buckets = snapshot.series.map((item) => item.bucket);
  if (breakdown === "total") {
    const node = chart.getDom?.();
    const accent = node ? getComputedStyle(node).getPropertyValue("--accent").trim() : "";
    const color = accent || "#7657e8";
    chart.setOption({
      ...chartAnimation(), aria: { enabled: true, description: `Total ${metric} over time.` }, grid: { left: 50, right: 22, top: 30, bottom: 62 },
      tooltip: { trigger: "axis", confine: true, formatter: timelineTooltip(buckets, metric, snapshot.currency, false, (_seriesIndex, bucket) => snapshot.series.find((item) => item.bucket === bucket)) }, ...timelineAxes(chart, buckets, metric, snapshot.currency),
      series: [{ ...timelineSeriesStyle(style, color, true), name: "Total", data: snapshot.series.map((item) => chartPointValue(item, metric)) }],
    }, { notMerge: true });
    return;
  }
  const allGroups = topTimelineGroups(snapshot);
  const projectColorsByKey = breakdown === "project" ? snapshotProjectColorMap(snapshot) : null;
  const colors = allGroups.map((group) => projectColorsByKey?.get(group.key) ?? seriesColor(breakdown, group.label));
  const groups = allGroups.filter((group) => !hiddenSeriesKeys?.has(group.key));
  chart.setOption({
    ...chartAnimation(),
    aria: { enabled: true, description: `Top ${groups.length} visible ${breakdown.replace("_", " ")} ${metric} series over time. Series visibility is controlled by the buttons above the chart.` },
    legend: { show: false },
    grid: { left: 50, right: 22, top: 30, bottom: 62 },
    tooltip: { trigger: "axis", confine: true, formatter: timelineTooltip(buckets, metric, snapshot.currency, true, (seriesIndex, bucket) => groups[seriesIndex]?.points.find((point) => point.bucket === bucket)) },
    ...timelineAxes(chart, buckets, metric, snapshot.currency),
    series: groups.map((group) => {
      const values = new Map(group.points.map((point) => [point.bucket, chartPointValue(point, metric)]));
      const color = colors[allGroups.indexOf(group)];
      return { ...timelineSeriesStyle(style, color, false), name: group.label, data: buckets.map((bucket) => values.has(bucket) ? values.get(bucket) : 0) };
    }),
  }, { notMerge: true });
}
export function renderBreakdown(chart: EChartsType, snapshot: Snapshot, metric: Metric, breakdown: Breakdown) {
  const axes = chartAxes(chart);
  const { left, labelWidth } = breakdownLayout(chart.getWidth());
  const projectColorsByKey = breakdown === "project" ? snapshotProjectColorMap(snapshot) : null;
  const formatter = (params: unknown) => {
    const candidate = Array.isArray(params) ? params[0] : params;
    const item = candidate as { name?: string; value?: number | null; dataIndex?: number } | undefined;
    const point = snapshot.breakdown[item?.dataIndex ?? -1];
    const value = metric === "cost" ? formatChartCost(Number(item?.value ?? 0), snapshot.currency, point) : formatChartValue(metric, Number(item?.value ?? 0), snapshot.currency);
    return `${escapeHtml(tooltipLabel(String(item?.name ?? point?.label ?? "")))}<br/>${escapeHtml(value)}`;
  };
  chart.setOption({
    ...chartAnimation(),
    aria: { enabled: true, description: `${metric} by selected breakdown.` },
    grid: { left, right: 30, top: 12, bottom: 35 },
    tooltip: { trigger: "axis", confine: true, axisPointer: { type: "shadow" }, formatter },
    xAxis: { type: "value", ...axes, axisLabel: { ...axes.axisLabel, formatter: (v: number) => formatChartValue(metric, v, snapshot.currency) } },
    yAxis: { type: "category", inverse: true, data: snapshot.breakdown.map((item) => item.label), axisLabel: { ...axes.axisLabel, width: labelWidth - 16, overflow: "truncate", ellipsis: "…" }, axisLine: axes.axisLine },
    series: [{ type: "bar", data: snapshot.breakdown.map((item) => ({ value: chartPointValue(item, metric), itemStyle: { color: projectColorsByKey?.get(item.key) ?? (breakdown === "project" ? projectColor(item.key) : modelColor(breakdown === "model_reasoning" ? modelFromBreakdownLabel(item.label) : item.label)), borderRadius: [0, 5, 5, 0] } })) }],
  }, { notMerge: true });
}
