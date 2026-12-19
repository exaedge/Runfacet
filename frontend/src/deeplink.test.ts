import { describe, expect, it } from "vitest";
import { requestUrl } from "./api";
import { queryFromLocation, threadLink } from "./deeplink";
import type { QueryState } from "./types";
const defaults: QueryState = { period: "3d", start: "", end: "", metric: "tokens", breakdown: "model", series_breakdown: "total", project: [], model: [], reasoning: [], sort: "total_tokens", direction: "desc", limit: "50" };
describe("query validation", () => { it("keeps defaults for invalid enum and unnormalized filter values", () => { const parsed = queryFromLocation(defaults, "?period=forever&metric=money&sort=drop_table&project=%3Cscript%3E&limit=999"); expect(parsed).toEqual(defaults); }); });
describe("query parsing", () => { it("keeps supported normalized repeated values", () => { expect(queryFromLocation(defaults, "?period=3d&model=gpt-6-astra&model=gpt-5.6-sol&limit=100")).toMatchObject({ period: "3d", model: ["gpt-6-astra", "gpt-5.6-sol"], limit: "100" }); }); });
it("opens legacy All conversation links with 100 rows and keeps the other selections", () => {
  expect(queryFromLocation(defaults, "?period=3h&project=Atlas&sort=updated_at&limit=all"))
    .toMatchObject({ limit: "100", period: "3h", project: ["Atlas"], sort: "updated_at" });
});
it("keeps the conversation page in the request and bookmark", () => {
  const query = queryFromLocation(defaults, "?limit=25&page=3&project=Atlas");
  expect(query).toMatchObject({ limit: "25", page: 3, project: ["Atlas"] });
  const url = new URL(requestUrl(query), "http://localhost");
  expect(queryFromLocation(defaults, url.search)).toEqual(query);
});
it.each(["0", "-1", "2.5", "1e2", "9007199254740992"])("ignores invalid page %s", (page) => {
  expect(queryFromLocation(defaults, `?page=${page}`).page).toBeUndefined();
});
describe("breakdown parsing", () => { it("accepts the model and reasoning pair", () => { expect(queryFromLocation(defaults, "?breakdown=model_reasoning").breakdown).toBe("model_reasoning"); }); });
describe("timeline view parsing", () => {
  it("persists a supported top-chart dimension independently", () => {
    expect(queryFromLocation(defaults, "?series_breakdown=project&breakdown=model")).toMatchObject({ series_breakdown: "project", breakdown: "model" });
  });
  it("keeps the total default for an invalid timeline dimension", () => {
    expect(queryFromLocation(defaults, "?series_breakdown=all_projects").series_breakdown).toBe("total");
  });
});
describe("recent periods", () => { it("accepts bounded hour and day ranges", () => { expect(queryFromLocation(defaults, "?period=3h").period).toBe("3h"); expect(queryFromLocation(defaults, "?period=12h").period).toBe("12h"); expect(queryFromLocation(defaults, "?period=24h").period).toBe("24h"); expect(queryFromLocation(defaults, "?period=3d").period).toBe("3d"); }); });
describe("overview interval links", () => {
  it.each(["30m", "1h"])("restores one-minute aggregation for %s", (period) => {
    expect(queryFromLocation(defaults, `?period=${period}&interval_minutes=1&project=Atlas`))
      .toMatchObject({ period, interval_minutes: 1, project: ["Atlas"] });
  });
  it("falls back to automatic aggregation when the interval exceeds sixty buckets", () => {
    expect(queryFromLocation(defaults, "?period=3h&interval_minutes=1").interval_minutes).toBeUndefined();
  });
  it("keeps valid manual aggregation for a legacy link with explicit dates", () => {
    const start = new Date(Date.now() - 30 * 60_000).toISOString();
    const end = new Date(Date.now() - 60_000).toISOString();
    const search = new URLSearchParams({ start, end, interval_minutes: "1" });
    expect(queryFromLocation(defaults, `?${search}`)).toMatchObject({ start, end, interval_minutes: 1 });
  });
});
describe("custom period", () => { it("restores a complete timezone-aware range only", () => { expect(queryFromLocation(defaults, `?start=${encodeURIComponent(new Date(Date.now()-3600_000).toISOString())}&end=${encodeURIComponent(new Date(Date.now()-60_000).toISOString())}`)).toMatchObject({ start: expect.any(String), end: expect.any(String) }); expect(queryFromLocation(defaults, "?start=2026-09-10T00%3A00%3A00Z").start).toBe(""); }); });
describe("thread deep link", () => { it("uses the Codex task URI", () => { expect(threadLink("019f5598-bc16-7841-85b3-66f7760588dd")).toBe("codex://threads/019f5598-bc16-7841-85b3-66f7760588dd"); }); });
describe("thread deep link validation", () => { it("rejects values that could alter the URI", () => { expect(() => threadLink("valid/../../other")).toThrow("Invalid thread ID"); }); });
