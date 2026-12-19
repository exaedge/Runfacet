import type { QueryState } from "./types";
import { overviewIntervals, overviewPeriods } from "./dashboard";

const keys = ["period", "metric", "breakdown", "series_breakdown", "sort", "direction", "limit"] as const;
const filterKeys = ["project", "model", "reasoning"] as const;
const allowed = {
  period: new Set<string>(overviewPeriods), metric: new Set(["tokens", "cost"]), breakdown: new Set(["model", "model_reasoning", "project"]), series_breakdown: new Set(["total", "model", "model_reasoning", "project"]),
  sort: new Set(["id", "thread_id", "title", "project", "model", "reasoning", "updated_at", "input_tokens", "cached_input_tokens", "cache_write_tokens", "output_tokens", "reasoning_tokens", "total_tokens", "estimated_cost", "quality"]),
  direction: new Set(["asc", "desc"]), limit: new Set(["25", "50", "100"]),
};
const normalizedValue = /^[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,127}$/;
const threadIdValue = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/;
const isoInstant = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})$/;
export function threadLink(threadId: string): string { if (!threadIdValue.test(threadId)) throw new Error("Invalid thread ID"); return `codex://threads/${threadId}`; }
export function queryFromLocation(defaults: QueryState, search = window.location.search): QueryState {
  const params = new URLSearchParams(search); const next = { ...defaults, project: [...defaults.project], model: [...defaults.model], reasoning: [...defaults.reasoning] };
  keys.forEach((key) => { const value = params.get(key); if (value && allowed[key as keyof typeof allowed].has(value)) (next as unknown as Record<string, string>)[key] = value; });
  if (params.get("limit") === "all") next.limit = "100";
  const rawPage = params.get("page");
  if (rawPage && /^[1-9][0-9]*$/.test(rawPage) && Number.isSafeInteger(Number(rawPage))) {
    next.page = Number(rawPage);
  }
  const start = params.get("start"); const end = params.get("end");
  if (start && end && Number.isFinite(Date.parse(start)) && Number.isFinite(Date.parse(end)) && Date.parse(start) >= Date.now() - 72 * 3600_000 && Date.parse(start) < Date.parse(end) && Date.parse(end) <= Date.now() && start.length <= 40 && end.length <= 40 && isoInstant.test(start) && isoInstant.test(end)) { next.start = start; next.end = end; }
  const rawInterval = params.get("interval_minutes");
  const interval = rawInterval === null ? next.interval_minutes : Number(rawInterval);
  if (interval !== undefined && overviewIntervals(next).includes(interval)) next.interval_minutes = interval;
  else delete next.interval_minutes;
  filterKeys.forEach((key) => { next[key] = [...new Set(params.getAll(key).filter((value) => normalizedValue.test(value)))]; });
  return next;
}
