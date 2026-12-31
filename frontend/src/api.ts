import { fixture } from "./fixture";
import type { CompatibilityStatus, DataSources, PricingProfile, PricingProfileResponse, QueryState, Snapshot, UsageSource } from "./types";

export function requestUrl(query: QueryState) {
  const { project, model, reasoning, ...single } = query;
  const params = new URLSearchParams(Object.entries(single).filter(([, value]) => value).map(([key, value]) => [key, String(value)]));
  ([['project', project], ['model', model], ['reasoning', reasoning]] as const).forEach(([key, values]) => values.forEach((value) => params.append(key, value)));
  return `/api/v1/snapshot?${params}`;
}
function sourceUrl(path: string, source?: UsageSource) {
  if (!source) return path;
  return path + (path.includes("?") ? "&" : "?") + new URLSearchParams({ usage_source: source }).toString();
}

export async function getDataSources(): Promise<DataSources> {
  const response = await fetch("/api/v1/data-sources");
  if (!response.ok) throw new Error("Data sources unavailable");
  return response.json() as Promise<DataSources>;
}

export class SnapshotHttpError extends Error {
  constructor(public readonly status: number) { super(`Snapshot request failed (${status})`); }
}
export async function getSnapshot(query: QueryState, includeChartVariants = false, source?: UsageSource): Promise<Snapshot> {
  const response = await fetch(sourceUrl(requestUrl(query) + (includeChartVariants ? "&include_series_variants=true&include_breakdown_variants=true" : ""), source));
  if (!response.ok) throw new SnapshotHttpError(response.status);
  return response.json() as Promise<Snapshot>;
}
export async function getSavedSnapshotStatus(source?: UsageSource, account?: string): Promise<{ snapshot_id: string | null; collection_checked_at?: string | null }> {
  const response = await fetch(sourceUrl("/api/v1/snapshot-status", source) + (account ? "&claude_account=" + encodeURIComponent(account) : ""), { cache: "no-store" });
  if (!response.ok) throw new Error(`Saved snapshot unavailable (${response.status})`);
  return response.json();
}
export async function getSnapshotOrFixture(query: QueryState): Promise<{ snapshot: Snapshot; fallback: boolean }> {
  try { return { snapshot: await getSnapshot(query), fallback: false }; } catch (reason) { if (reason instanceof SnapshotHttpError && reason.status < 500) throw reason; return { snapshot: fixture, fallback: true }; }
}
export async function refreshSnapshot(mode: "full" | "active" = "full", source?: UsageSource): Promise<{ snapshot_id?: string }> { const response = await fetch(sourceUrl(`/api/v1/refresh?mode=${mode}`, source), { method: "POST" }); if (!response.ok) throw new Error(`Refresh failed (${response.status})`); return response.json() as Promise<{ snapshot_id?: string }>; }
export async function checkCompatibility(source?: UsageSource): Promise<CompatibilityStatus> { const response = await fetch(sourceUrl("/api/v1/compatibility-check", source), { method: "POST" }); if (!response.ok) throw new Error(`Compatibility check failed (${response.status})`); return response.json() as Promise<CompatibilityStatus>; }
async function pricingRequest(path: string, init?: RequestInit): Promise<PricingProfileResponse> {
  const response = await (init ? fetch(path, init) : fetch(path));
  if (!response.ok) {
    let message = `Pricing settings request failed (${response.status})`;
    try { const body = await response.json() as { detail?: string }; if (body.detail) message = body.detail; } catch { /* Preserve the status message. */ }
    throw new Error(message);
  }
  return response.json() as Promise<PricingProfileResponse>;
}
export function getPricingProfile(source?: UsageSource) { return pricingRequest(sourceUrl("/api/v1/pricing-profile", source)); }
export function savePricingProfile(profile: PricingProfile, source?: UsageSource) { return pricingRequest(sourceUrl("/api/v1/pricing-profile", source), { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(profile) }); }
export function resetPricingProfile(source?: UsageSource) { return pricingRequest(sourceUrl("/api/v1/pricing-profile", source), { method: "DELETE" }); }
