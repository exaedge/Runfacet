import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { escapeHtml, intervalLabel, overviewIntervals, rankedBreakdown, tooltipLabel } from "./dashboard";
import { costDisplay, filterVisibleOptions, groupConversations, healthCountText, healthListCountText, healthMedianText, healthTrendText, isCurrentQuery, preserveSelectedConversation, reconcileTimelineHidden, refreshFocusTarget, renderedTimelineBreakdown, shouldRunRefresh, UsageCharacteristicsDetail } from "./App";
import type { ConversationHealth, Snapshot } from "./types";
import { compatibilityImpact, DataDiagnostics, diagnosticNoticeCount } from "./DataDiagnostics";
import { fixture } from "./fixture";

describe("breakdown ranking", () => {
  const items = Array.from({ length: 35 }, (_, index) => ({ key: `m-${index}`, label: `m-${index}`, tokens: index, cost: 35 - index }));
  it("limits token rankings to the requested top N", () => {
    const ranked = rankedBreakdown(items, "tokens", 30);
    expect(ranked).toHaveLength(30);
    expect(ranked[0].tokens).toBe(34);
  });
  it("ranks independently for cost", () => expect(rankedBreakdown(items, "cost", 10)[0].cost).toBe(35));
});

describe("series interval labels", () => {
  it("formats minute, hour, and day intervals", () => {
    expect(intervalLabel(10)).toBe("10-minute");
    expect(intervalLabel(180)).toBe("3-hour");
    expect(intervalLabel(4320)).toBe("3-day");
  });
});

describe("overview interval choices", () => {
  it("offers a one-minute interval only where it fits within sixty rolling buckets", () => {
    expect(overviewIntervals({ period: "30m", start: "", end: "" })[0]).toBe(1);
    expect(overviewIntervals({ period: "1h", start: "", end: "" })[0]).toBe(1);
    expect(overviewIntervals({ period: "3h", start: "", end: "" })[0]).toBe(5);
  });

  it("keeps the inclusive bucket count for links with explicit dates", () => {
    expect(overviewIntervals({ period: "1h", start: "2026-12-15T05:00:00Z", end: "2026-12-15T06:00:00Z" })[0]).toBe(5);
  });
});

describe("chart tooltip labels", () => {
  it("caps labels at 100 characters with an ellipsis", () => {
    const label = tooltipLabel("x".repeat(120));
    expect(label).toHaveLength(100);
    expect(label.endsWith("…")).toBe(true);
  });
  it("escapes text before returning HTML to the chart tooltip", () => {
    expect(escapeHtml('<project name="x">')).toBe("&lt;project name=&quot;x&quot;&gt;");
  });
});

describe("cost display", () => {
  it("distinguishes unavailable, partial, and fully priced amounts", () => {
    expect(costDisplay(0, "USD", 0)).toBe("Unavailable");
    expect(costDisplay(null, "USD", 0)).toBe("Unavailable");
    expect(costDisplay(1.5, "USD", .5, true)).toBe("$1.50 (partial)");
    expect(costDisplay(0, "USD", 1, false)).toBe("$0.00");
  });
});

describe("conversation grouping", () => {
  it("keeps source option order while filtering", () => {
    expect(filterVisibleOptions(["Zulu", "Alpha", "Beta"], "a")).toEqual(["Alpha", "Beta"]);
  });
  it("groups returned sub-agents under their parent without changing totals and leaves orphans visible", () => {
    const parent = { ...fixture.conversations[0], id: "parent", thread_id: "parent-thread", total_tokens: 500, agent_kind: "primary" as const };
    const child = { ...fixture.conversations[1], id: "child", thread_id: "child-thread", parent_thread_id: "parent-thread", agent_kind: "subagent" as const, total_tokens: 200 };
    const orphan = { ...fixture.conversations[2], id: "orphan", thread_id: "orphan-thread", parent_thread_id: "missing-parent", agent_kind: "subagent" as const };
    const groups = groupConversations([parent, child, orphan]);
    expect(groups).toHaveLength(2);
    expect(groups[0]).toMatchObject({ row: { id: "parent", total_tokens: 500 }, children: [{ id: "child", total_tokens: 200 }] });
    expect(groups[1].row.id).toBe("orphan");
  });
  it("uses opaque Hook row IDs for the displayed group without a Codex thread link", () => {
    const parent = { ...fixture.conversations[0], id: "hook:parent", thread_id: null, agent_kind: "subagent" as const, group_aggregate: true, parent_thread_id: "hook:outside" };
    const nested = { ...fixture.conversations[1], id: "hook:nested", thread_id: null, agent_kind: "subagent" as const, group_root_thread_id: "hook:parent", parent_thread_id: "hook:intermediate" };
    expect(groupConversations([parent, nested])).toEqual([{ row: parent, children: [nested] }]);
    expect(groupConversations([nested])).toEqual([{ row: nested, children: [] }]);
  });
});

describe("conversation health display", () => {
  const health: ConversationHealth = {
    version: 1, collected_at: "2030-01-01T00:00:00Z", history_scope: "locally_observed_history",
    recent_calls: { sample_size: 2, median_total_tokens: null, trend: "insufficient_data", latest_call_at: null, coverage: "partial", reasons: ["source_set_incomplete"], crosses_compaction_boundary: null },
    compaction: { count: null, known_count: 2, latest_at: null, coverage: "partial", reasons: ["producer_coverage_unknown"] },
    descendants_compaction: { count: null, known_count: 1, latest_at: null, coverage: "partial", reasons: ["descendant_coverage_incomplete"] },
  };
  it("does not present partial lower bounds as complete counts or medians", () => {
    expect(healthCountText(health.compaction)).toBe("Partial · 2+ observed");
    expect(healthListCountText(health.compaction)).toBe("Partial");
    expect(healthMedianText(health)).toBe("Partial");
    expect(healthTrendText(health)).toBe("Partial");
  });
  it("shows zero only when the source set is complete", () => {
    expect(healthCountText({ count: 0, known_count: 0, coverage: "complete", latest_at: null, reasons: [] })).toBe("0");
    expect(healthCountText(undefined)).toBe("Unknown");
  });
  it("rebinds a selected conversation to the refreshed snapshot by stable row ID", () => {
    const selected = fixture.conversations[0];
    const refreshed = { ...fixture, conversations: [{ ...selected, total_tokens: selected.total_tokens + 1 }] };
    expect(preserveSelectedConversation(selected, refreshed)).toBe(refreshed.conversations[0]);
  });
  it("restores focus only when a refreshed DOM removed the focused row control", () => {
    expect(refreshFocusTarget("conversation-row-1", false)).toBe("conversation-row-1");
    expect(refreshFocusTarget("conversation-row-1", true)).toBeNull();
    expect(refreshFocusTarget(null, false)).toBeNull();
  });
});

describe("usage characteristics detail", () => {
  it("shows selected-period aggregate scope, observed responses, and attribution limits", () => {
    const row = {
      ...fixture.conversations[0],
      group_aggregate: true,
      usage_characteristics: {
        scope: "owner_selected_period" as const,
        aggregate_scope: "inclusive_parent_and_subagents" as const,
        input_tokens: 120,
        output_tokens: 30,
        cached_input_tokens: 20,
        cache_write_tokens: 5,
        non_cached_input_tokens: 100,
        ordinary_input_tokens: 95,
        responses: {
          scope: "owner_selected_period" as const,
          observed_count: 2,
          known_count: 2,
          average_input_tokens: 15,
          coverage: "complete" as const,
          reasons: [],
          model_reasoning_attribution: "unavailable" as const,
        },
      },
    };
    const markup = renderToStaticMarkup(createElement(UsageCharacteristicsDetail, { row, period: "7d" }));
    expect(markup).toContain("Selected period: 7d");
    expect(markup).toContain("Input · parent and SUBs");
    expect(markup).toContain("Average input per observed response");
    expect(markup).toContain("Model and Effort filters do not attribute Health calls per response.");
    expect(markup).toContain("response metrics remain parent-only.");
  });

  it("keeps absent legacy characteristics Unknown", () => {
    const markup = renderToStaticMarkup(createElement(UsageCharacteristicsDetail, {
      row: fixture.conversations[0], period: "30d",
    }));
    expect(markup).toContain("Unknown · this snapshot has no usage-characteristics summary.");
  });

  it("shows Unknown for response count and average when Health lineage is absent", () => {
    const row = {
      ...fixture.conversations[0],
      usage_characteristics: {
        scope: "owner_selected_period" as const,
        aggregate_scope: "conversation" as const,
        input_tokens: 0,
        output_tokens: 0,
        cached_input_tokens: 0,
        cache_write_tokens: 0,
        non_cached_input_tokens: 0,
        ordinary_input_tokens: 0,
        responses: {
          scope: "owner_selected_period" as const,
          observed_count: null,
          known_count: 0,
          average_input_tokens: null,
          coverage: "unknown" as const,
          reasons: ["canonical_owner_unknown"],
          model_reasoning_attribution: "unavailable" as const,
        },
      },
    };
    const markup = renderToStaticMarkup(createElement(UsageCharacteristicsDetail, { row, period: "30d" }));
    expect(markup).toContain("<dt>Observed responses</dt><dd>Unknown</dd>");
    expect(markup).toContain("<dt>Average input per observed response</dt><dd>Unknown</dd>");
  });
});

describe("refresh/query coordination", () => {
  it("does not begin a background refresh while the current query fetch is pending", () => {
    expect(shouldRunRefresh(true, true)).toBe(false);
    expect(shouldRunRefresh(true, false)).toBe(true);
    expect(shouldRunRefresh(false, true)).toBe(true);
  });
  it("keeps a query response current when a background refresh does not create a query generation", () => {
    const queryVersion = 7;
    expect(isCurrentQuery(queryVersion, queryVersion)).toBe(true);
    expect(isCurrentQuery(queryVersion, queryVersion + 1)).toBe(false);
  });
});

describe("timeline visibility", () => {
  it("retains hidden series through refreshes and prunes only unavailable keys", () => {
    const hidden = new Set(["astra", "removed"]);
    expect(reconcileTimelineHidden("model", "model", hidden, ["astra", "sol"])).toEqual(new Set(["astra"]));
  });
  it("resets hidden series when the timeline dimension changes", () => {
    expect(reconcileTimelineHidden("model", "project", new Set(["astra"]), ["Cedar"])).toEqual(new Set());
  });
  it("uses the received snapshot dimension while a requested query is pending", () => {
    expect(renderedTimelineBreakdown({ series_breakdown: "total" }, "model")).toBe("total");
    expect(renderedTimelineBreakdown(null, "project")).toBe("project");
  });
});

describe("data diagnostics", () => {
  const scan = {
    status: "review_needed" as const,
    last_scan_at: "2026-12-12T01:00:00Z",
    known_envelope_count: 8,
    unknown_envelope_count: 2,
  };
  const observed = { complete: 1, partial: 0, unknown: 18, with_evidence: 1, confirmed_zero: 1 };
  const unobserved = { complete: 0, partial: 1, unknown: 18, with_evidence: 0, confirmed_zero: 0 };
  const evidence = {
    saved_compatibility: scan,
    health_observations: { recent_calls: unobserved, compaction: observed, descendants_compaction: unobserved },
  };

  function renderDiagnostics(snapshot: Snapshot) {
    return renderToStaticMarkup(createElement(DataDiagnostics, {
      snapshot, open: true, checking: false, updateStatus: "",
      onClose() {}, async onCheckCompatibility() {}, async onCheckForUpdates() {}, onOpenPricing() {}, onViewIncomplete() {},
    }));
  }

  it("counts independent usage, pricing, and compatibility notices", () => {
    const snapshot = { ...fixture, priced_coverage: .95, stats: { ...fixture.stats, incomplete_sessions: 1 }, saved_compatibility: scan };
    expect(diagnosticNoticeCount(snapshot)).toBe(3);
  });
  it("hides format and observation diagnostics for Hook even if evidence was attached", () => {
    const snapshot = { ...fixture, ...evidence, usage_source: "codex-hook" as const };
    const markup = renderDiagnostics(snapshot);
    expect(markup).toContain("Pricing coverage");
    expect(markup).not.toContain("Record recognition");
    expect(markup).not.toContain("Local observation history");
    expect(markup).not.toContain("Scan log format");
    expect(diagnosticNoticeCount(snapshot)).toBe(diagnosticNoticeCount({ ...snapshot, saved_compatibility: undefined }));
  });
  it("shows only metrics with evidence and distinguishes a confirmed zero", () => {
    const markup = renderDiagnostics({ ...fixture, ...evidence, usage_source: "session-jsonl" });
    expect(markup).toContain("Record recognition");
    expect(markup).toContain("Unrecognized records found");
    expect(markup).toContain("Local observation history");
    expect(markup).toContain("Confirmed zero 1");
    expect(markup).not.toContain("Recent API calls");
    expect(markup).not.toContain("Sub-agent compaction");
  });
  it("uses saved scan evidence separately from the immediate manual scan result", () => {
    const snapshot = {
      ...fixture, usage_source: "session-jsonl" as const,
      compatibility: scan,
      saved_compatibility: { ...scan, unknown_envelope_count: undefined },
      health_observations: { recent_calls: unobserved, compaction: unobserved, descendants_compaction: unobserved },
    };
    const markup = renderDiagnostics(snapshot);
    expect(markup).not.toContain('id="log-format-title"');
    expect(markup).not.toContain("Local observation history");
    expect(markup).toContain("Latest scan: Unrecognized records found.");
    expect(renderDiagnostics({ ...snapshot, compatibility: undefined })).toContain("Scan log format");
    expect(renderDiagnostics({ ...snapshot, saved_compatibility: { ...scan, known_envelope_count: 0, unknown_envelope_count: 0 } })).toContain("0 records inspected");
    expect(diagnosticNoticeCount(snapshot)).toBe(diagnosticNoticeCount(fixture));
  });
  it("explains that an unrecognized record does not prove token loss", () => {
    expect(compatibilityImpact({ status: "review_needed", impact: "none_confirmed" })).toContain("no confirmed token loss");
  });
  it("raises the consequence when usage-bearing records may be missing", () => {
    expect(compatibilityImpact({ status: "review_needed", impact: "possible_token_loss" })).toContain("token totals may be understated");
  });
});
