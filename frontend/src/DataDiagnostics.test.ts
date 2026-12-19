import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { DataDiagnostics, diagnosticNoticeCount } from "./DataDiagnostics";
import { fixture } from "./fixture";
import type { Snapshot } from "./types";

function renderHookDiagnostics(total: number, incomplete: number, tokens: number) {
  const snapshot: Snapshot = {
    ...fixture,
    usage_source: "codex-hook",
    total_conversations: total,
    priced_coverage: 1,
    unpriced_models: [],
    stats: { ...fixture.stats, sessions: 1, incomplete_sessions: 0, incomplete_conversations: incomplete, total_tokens: tokens },
  };
  const markup = renderToStaticMarkup(createElement(DataDiagnostics, {
    snapshot, open: true, checking: false, updateStatus: "",
    onClose() {}, async onCheckCompatibility() {}, async onCheckForUpdates() {},
    onOpenPricing() {}, onViewIncomplete() {},
  }));
  return { markup, notices: diagnosticNoticeCount(snapshot) };
}

it("reports captured conversations rather than Hook sessions", () => {
  const { markup, notices } = renderHookDiagnostics(9, 1, 900);
  expect(markup).toContain("8 / 9 captured conversations analyzed");
  expect(markup).toContain("Coverage of all Codex activity is unknown.");
  expect(markup).toContain("View affected conversations");
  expect(notices).toBe(1);
});

it("shows empty usage and pricing states without a success percentage", () => {
  const { markup, notices } = renderHookDiagnostics(0, 0, 0);
  expect(markup).toContain("No conversations in the selected view");
  expect(markup).toContain("No tokens to price in the selected view");
  expect(markup).not.toContain("100%");
  expect(notices).toBe(0);
});
