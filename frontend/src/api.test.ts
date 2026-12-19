import { afterEach, describe, expect, it, vi } from "vitest";
import { checkCompatibility, getPricingProfile, getSnapshotOrFixture, refreshSnapshot, requestUrl, resetPricingProfile, savePricingProfile } from "./api";
import { fixture } from "./fixture";
import type { QueryState } from "./types";

const query: QueryState = { period: "7d", start: "", end: "", metric: "tokens", breakdown: "model", series_breakdown: "total", project: [], model: [], reasoning: [], sort: "total_tokens", direction: "desc", limit: "50" };
afterEach(() => vi.unstubAllGlobals());
describe("snapshot fallback", () => {
  it("uses synthetic data only when an ordinary snapshot request fails", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("offline")));
    await expect(getSnapshotOrFixture(query)).resolves.toEqual({ snapshot: fixture, fallback: true });
  });
  it("does not replace invalid-query failures with synthetic data", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 422 }));
    await expect(getSnapshotOrFixture(query)).rejects.toThrow("Snapshot request failed (422)");
  });
});
describe("snapshot URL", () => {
  it("serializes multi-select filters as repeated parameters", () => {
    const url = requestUrl({ ...query, project: ["Project Alpha", "Project Beta"], reasoning: ["high", "xhigh"] });
    expect(url).toContain("project=Project+Alpha&project=Project+Beta");
    expect(url).toContain("reasoning=high&reasoning=xhigh");
  });
  it("serializes a custom UTC range only when present", () => {
    const url = requestUrl({ ...query, start: "2026-09-10T00:00:00.000Z", end: "2026-09-12T00:00:00.000Z" });
    expect(url).toContain("start=2026-09-10T00%3A00%3A00.000Z");
    expect(url).toContain("end=2026-09-12T00%3A00%3A00.000Z");
    expect(requestUrl(query)).not.toContain("start=");
  });
  it("persists the timeline view independently from the lower breakdown", () => {
    const url = requestUrl({ ...query, series_breakdown: "model_reasoning", breakdown: "project" });
    expect(url).toContain("series_breakdown=model_reasoning");
    expect(url).toContain("breakdown=project");
  });
});
describe("compatibility API", () => {
  it("runs only through an explicit POST", async () => {
    const payload = { status: "supported" as const, known_envelope_count: 12, unknown_envelope_count: 0 };
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => payload }));
    await expect(checkCompatibility()).resolves.toEqual(payload);
    expect(fetch).toHaveBeenCalledWith("/api/v1/compatibility-check", { method: "POST" });
  });
});
describe("refresh API", () => {
  it("uses the bounded active refresh mode when requested", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ snapshot_id: "snapshot-2" }) }));
    await expect(refreshSnapshot("active")).resolves.toEqual({ snapshot_id: "snapshot-2" });
    expect(fetch).toHaveBeenCalledWith("/api/v1/refresh?mode=active", { method: "POST" });
  });
});
describe("pricing profile API", () => {
  const profile = { schema_version: 1, profile_version: "team-budget-2026-10", currency: "JPY", effective_from: "2026-10-01", model_rates: { "gpt-5.6-sol": { input: 8, cached_input: .8, cache_write: 10, output: 40 } } };
  const response = { pricing: { source: "local-profile" as const, provenance: "local-user-managed", schema_version: 1, profile_version: profile.profile_version, currency: "JPY", effective_from: "2026-10-01", priced_models: 1 }, profile, snapshot_id: "snapshot-2" };
  it("loads the active editable profile", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => response }));
    await expect(getPricingProfile()).resolves.toEqual(response);
    expect(fetch).toHaveBeenCalledWith("/api/v1/pricing-profile");
  });
  it("sends complete JSON documents and resets through the local endpoint", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => response }); vi.stubGlobal("fetch", fetchMock);
    await savePricingProfile(profile); await resetPricingProfile();
    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/v1/pricing-profile", expect.objectContaining({ method: "PUT", body: JSON.stringify(profile) }));
    expect(fetchMock).toHaveBeenNthCalledWith(2, "/api/v1/pricing-profile", { method: "DELETE" });
  });
  it("retains the server validation message", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 422, json: async () => ({ detail: "invalid pricing profile: currency" }) }));
    await expect(savePricingProfile(profile)).rejects.toThrow("invalid pricing profile: currency");
  });
});
