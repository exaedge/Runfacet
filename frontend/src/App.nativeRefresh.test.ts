import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactElement, ReactNode } from "react";
import { fixture } from "./fixture";
import type { Snapshot } from "./types";

// Exercise App's actual controls, effects, API URLs and native event subscription
// without adding a DOM dependency. This hook driver does not render child DOM,
// so real focus/scroll/layout acceptance remains a browser check.
const hooks = vi.hoisted(() => {
  type Slot = { value?: any; deps?: unknown[]; cleanup?: () => void };
  const slots: Slot[] = [];
  let cursor = 0;
  let pending: Array<() => void> = [];
  const changed = (a?: unknown[], b?: unknown[]) => !a || !b || a.length !== b.length || a.some((value, index) => !Object.is(value, b[index]));
  const effect = (run: () => void | (() => void), deps?: unknown[]) => {
    const slot = slots[cursor++] ??= {};
    if (changed(slot.deps, deps)) {
      slot.deps = deps;
      pending.push(() => { slot.cleanup?.(); slot.cleanup = run() || undefined; });
    }
  };
  return {
    begin() { cursor = 0; },
    commit() { const work = pending; pending = []; work.forEach((run) => run()); },
    reset() { slots.forEach((slot) => slot.cleanup?.()); slots.length = 0; pending = []; cursor = 0; },
    useState(initial: any) {
      const index = cursor++;
      const slot = slots[index] ??= { value: typeof initial === "function" ? initial() : initial };
      return [slot.value, (next: any) => { slot.value = typeof next === "function" ? next(slot.value) : next; }];
    },
    useRef(initial: any) { return (slots[cursor++] ??= { value: { current: initial } }).value; },
    useMemo(run: () => unknown, deps?: unknown[]) {
      const slot = slots[cursor++] ??= {};
      if (changed(slot.deps, deps)) { slot.deps = deps; slot.value = run(); }
      return slot.value;
    },
    useEffect: effect,
    useLayoutEffect: effect,
  };
});
vi.mock("react", async (importOriginal) => ({ ...await importOriginal<typeof import("react")>(), ...hooks }));
import App, { unassignedLabel } from "./App";

it("localizes unassigned by preferred supported language", () => {
  expect(unassignedLabel(["de", "ja-JP"])).toBe("所属不明");
  expect(unassignedLabel(["vi-VN"])).toBe("Chưa xác định");
  expect(unassignedLabel(["en-US", "vi"])).toBe("Unassigned");
  expect(unassignedLabel([])).toBe("Unassigned");
});

type Node = ReactElement<Record<string, any>>;
function nodes(tree: ReactNode): Node[] {
  if (Array.isArray(tree)) return tree.flatMap(nodes);
  if (!tree || typeof tree !== "object" || !("props" in tree)) return [];
  const node = tree as Node;
  return [node, ...nodes(node.props.children)];
}
function text(tree: ReactNode): string {
  if (Array.isArray(tree)) return tree.map(text).join("");
  if (typeof tree === "string" || typeof tree === "number") return String(tree);
  return tree && typeof tree === "object" && "props" in tree ? text((tree as Node).props.children) : "";
}
function snapshot(tree: ReactNode) { return nodes(tree).find((node) => node.props.kind === "total")!.props.snapshot as Snapshot; }

describe("Full refresh controls and managed native notifications", () => {
  let tree: ReactNode;
  let target: EventTarget;
  let requests: Array<{ url: string; resolve: (value: Response) => void; reject: (reason: Error) => void }>;
  let timer: ReturnType<typeof vi.fn>;
  let postMessage: ReturnType<typeof vi.fn>;
  async function render() {
    // Drain fetch/json/effect promise continuations, rendering the same App
    // instance so dependency cleanup and stale subscriptions are observable.
    for (let i = 0; i < 12; i++) { hooks.begin(); tree = App(); hooks.commit(); await Promise.resolve(); }
  }
  async function respond(index: number, id: string, metadata: Partial<Snapshot> = {}) {
    requests[index].resolve(new Response(JSON.stringify({ ...fixture, snapshot_id: id, ...metadata })));
    await render();
  }
  async function period(value: string) {
    nodes(tree).find((node) => node.type === "button" && text(node.props.children) === value)!.props.onClick();
    await render();
  }
  function notify() { target.dispatchEvent(new Event("usage-insights-snapshot-updated")); }

  beforeEach(() => {
    requests = [];
    target = new EventTarget();
    timer = vi.fn();
    postMessage = vi.fn();
    const location = { pathname: "/", search: "?nativeBridge=1" };
    vi.stubGlobal("window", {
      location, scrollY: 180, scrollTo: vi.fn(), setInterval: timer, clearInterval: vi.fn(),
      history: { replaceState: (_state: unknown, _title: string, url: string) => { location.search = url.slice(url.indexOf("?")); } },
      webkit: { messageHandlers: { usageInsights: { postMessage } } },
      localStorage: { getItem: () => null, setItem: vi.fn() },
      addEventListener: target.addEventListener.bind(target), removeEventListener: target.removeEventListener.bind(target),
    });
    vi.stubGlobal("document", { documentElement: { dataset: {} }, activeElement: null, querySelector: () => null, querySelectorAll: () => [], visibilityState: "visible",
      addEventListener: target.addEventListener.bind(target), removeEventListener: target.removeEventListener.bind(target) });
    vi.stubGlobal("HTMLElement", class {});
    vi.stubGlobal("fetch", vi.fn((url: string) => new Promise<Response>((resolve, reject) => requests.push({ url, resolve, reject }))));
  });
  afterEach(() => { hooks.reset(); vi.unstubAllGlobals(); });

  it("changes theme and appearance independently without reloading the displayed usage", async () => {
    await render(); await respond(0, "initial");
    await period("3h"); await respond(1, "three-hours");
    nodes(tree).find((node) => node.type === "select" && node.props.value === "Facet")!.props.onChange({ target: { value: "Ledger" } });
    await render();
    expect(document.documentElement.dataset).toMatchObject({ theme: "Ledger", appearance: "System" });
    nodes(tree).find((node) => node.type === "select" && node.props.value === "System")!.props.onChange({ target: { value: "Dark" } });
    await render();
    expect(document.documentElement.dataset).toMatchObject({ theme: "Ledger", appearance: "Dark" });
    expect(window.localStorage.setItem).toHaveBeenCalledWith("runfacet.theme", "Ledger");
    expect(window.localStorage.setItem).toHaveBeenCalledWith("runfacet.appearance", "Dark");
    expect(snapshot(tree).snapshot_id).toBe("three-hours");
    expect(window.location.search).toContain("period=3h");
    expect(requests).toHaveLength(2);
  });

  it("keeps workspace selection through period changes and clears it when leaving Claude", async () => {
    window.location.search = "?period=3d";
    const data_sources: Snapshot["data_sources"] = {
      default: "codex-hook", available: ["codex-hook", "claude-code"],
    };
    const choices = ["a-1", "a-2", "unassigned"].map(id => ({ id, label: id, current: id === "a-1", last_seen: null }));
    const account = (selected: string) => ({ usage_source: "claude-code" as const, data_sources,
      claude_accounts: { selected, choices } });
    const agent = (label: string) => nodes(tree).find(node => node.type === "button" && text(node) === label)!;
    const select = () => nodes(tree).find(node => node.props.className === "claude-account")!;
    const params = () => new URL(requests.at(-1)!.url, "http://synthetic.invalid").searchParams;
    await render();
    await respond(0, "hook", { usage_source: "codex-hook", data_sources });
    agent("Claude Code").props.onClick();
    await render();
    await respond(1, "first", account("a-1"));
    expect(select().props.value).toBe("a-1");
    select().props.onChange({ target: { value: "a-2" } });
    await render();
    expect(params().get("claude_account")).toBe("a-2");
    expect(nodes(tree).some(node => node.props.kind === "total")).toBe(false);
    await respond(requests.length - 1, "second", account("a-2"));
    expect(select().props.value).toBe("a-2");
    await period("1h");
    expect(params().get("claude_account")).toBe("a-2");
    await respond(requests.length - 1, "short", account("a-2"));
    select().props.onChange({ target: { value: "unassigned" } });
    await render();
    expect(params().get("claude_account")).toBe("unassigned");
    await respond(requests.length - 1, "unknown", account("unassigned"));
    agent("Codex").props.onClick();
    await render();
    expect(params().has("claude_account")).toBe(false);
    expect(select()).toBeUndefined();
  });

  it("switches agents without leaking filters, previous snapshots or late responses", async () => {
    window.location.search = "?period=3h&model=synthetic&project=example&reasoning=high&metric=cost";
    const data_sources: Snapshot["data_sources"] = {
      default: "codex-hook", available: ["session-jsonl", "codex-hook", "claude-code"],
    };
    const agent = (label: string) => nodes(tree).find((node) => node.type === "button" && text(node) === label)!;
    const params = (index: number) => new URL(requests[index].url, "http://synthetic.invalid").searchParams;
    await render();
    await respond(0, "hook", { usage_source: "codex-hook", data_sources });
    expect(agent("Codex").props["aria-pressed"]).toBe(true);
    await period("1h");
    agent("Claude Code").props.onClick();
    await render();
    expect(Object.fromEntries(params(2))).toMatchObject({ period: "1h", usage_source: "claude-code", metric: "tokens" });
    for (const key of ["project", "model", "reasoning", "page"]) expect(params(2).has(key)).toBe(false);
    expect(nodes(tree).some((node) => node.props.kind === "total")).toBe(false);
    await respond(2, "claude", {
      usage_source: "claude-code", data_sources, priced_coverage: 0,
      stats: { ...fixture.stats, pricing_coverage: 0, estimated_cost: null },
      claude_coverage: { responses: 11, responses_with_reasoning: 8 },
    });
    await respond(1, "late-hook", { usage_source: "codex-hook", data_sources });
    expect(snapshot(tree).snapshot_id).toBe("claude");
    expect(text(tree)).toContain("8 of 11 responses");
    expect(text(tree)).toContain("Session logs (unofficial)");
    expect(text(tree)).toContain("Recent median");
    expect(text(tree)).not.toContain("Pricing settings");
    expect(agent("Cost").props.disabled).toBe(true);
    expect(text(tree)).toContain("Estimated costUnavailable");
    agent("Codex").props.onClick();
    await render();
    expect(params(3).has("usage_source")).toBe(false);
    expect(params(3).get("period")).toBe("1h");
    requests[3].reject(new Error("Synthetic failure"));
    await render();
    expect(text(tree)).toContain("Synthetic failure");
    expect(text(tree)).not.toContain("8 of 11 responses");
    expect(nodes(tree).some((node) => node.props.kind === "total")).toBe(false);
  });

  it("requests the chosen source for the same 3h view and identifies a previous snapshot on failure", async () => {
    const model = fixture.filter_options.models[0];
    window.location.search = `?period=3h&model=${encodeURIComponent(model)}`;
    const data_sources = { default: "session-jsonl", available: ["session-jsonl", "codex-hook"] } as const;
    const sources = { ...data_sources, available: [...data_sources.available] };
    await render();
    await respond(0, "legacy-three-hours", { usage_source: "session-jsonl", data_sources: sources });
    const source = () => nodes(tree).find((node) => node.type === "select" && node.props["aria-describedby"] === "data-source-status")!;
    expect(source().props.disabled).toBe(false);
    source().props.onChange({ currentTarget: { value: "codex-hook" } });
    await render();
    const params = (index: number) => new URL(requests[index].url, "http://synthetic.invalid").searchParams;
    expect(Object.fromEntries(params(1))).toMatchObject({ period: "3h", model, usage_source: "codex-hook" });
    expect(window.location.search).not.toContain("usage_source");
    requests[1].reject(new Error("Synthetic capture unavailable"));
    await render();
    expect(snapshot(tree).snapshot_id).toBe("legacy-three-hours");
    expect(text(tree)).toContain("Showing Session logs. Selected source is unavailable.");

    source().props.onChange({ currentTarget: { value: "session-jsonl" } });
    await render();
    expect(Object.fromEntries(params(2))).toMatchObject({ period: "3h", model });
    expect(params(2).has("usage_source")).toBe(false);
    await respond(2, "back-to-legacy", { usage_source: "session-jsonl", data_sources: sources });
    source().props.onChange({ currentTarget: { value: "codex-hook" } });
    await render();
    expect(Object.fromEntries(params(3))).toMatchObject({ period: "3h", model, usage_source: "codex-hook" });
    await respond(3, "hook-three-hours", { usage_source: "codex-hook", data_sources: sources });
    expect(snapshot(tree).snapshot_id).toBe("hook-three-hours");
    expect(text(tree)).toContain("Showing Codex Hook.");
  });

  it("observes an independent collector without asking it to scan or re-reading unchanged data", async () => {
    window.location.search = "?period=3h";
    await render();
    await respond(0, "baseline", { background_collection: true, collection_checked_at: new Date(Date.now() - 600_000).toISOString() });
    expect(text(tree)).toContain("Last saved");
    expect(text(tree)).toContain("Updates delayed");
    const tick = () => timer.mock.calls.at(-1)![0]();
    tick();
    await render();
    expect(requests[1].url).toBe("/api/v1/snapshot-status");
    requests[1].resolve(new Response(JSON.stringify({ snapshot_id: "baseline", collection_checked_at: new Date().toISOString() })));
    await render();
    expect(requests).toHaveLength(2);
    expect(text(tree)).not.toContain("Updates delayed");

    tick();
    await render();
    requests[2].resolve(new Response(JSON.stringify({ snapshot_id: "new-saved" })));
    await render();
    expect(requests[3].url).toContain("/api/v1/snapshot?period=3h");
    await respond(3, "new-saved", { background_collection: true });
    expect(snapshot(tree).snapshot_id).toBe("new-saved");
    expect(requests.every(({ url }) => !url.startsWith("/api/v1/refresh"))).toBe(true);
  });

  it("uses changed period, filters, sorting and limit on every native notification", async () => {
    await render(); await respond(0, "initial");
    await period("3h"); await respond(1, "three-hours");
    const project = nodes(tree).find((node) => node.props.name === "project")!;
    project.props.onChange([fixture.filter_options.projects[0]]);
    nodes(tree).find((node) => node.type === "select" && node.props.value === "50")!.props.onChange({ target: { value: "25" } });
    nodes(tree).find((node) => node.props["aria-label"] === "Sort by Updated")!.props.onClick();
    await render(); await respond(2, "filtered");
    notify(); await render();
    const url = new URL(requests[3].url, "http://synthetic.invalid");
    expect(Object.fromEntries(url.searchParams)).toMatchObject({ period: "3h", project: fixture.filter_options.projects[0], sort: "updated_at", direction: "desc", limit: "25" });
    await respond(3, "native-current");
    expect(snapshot(tree).snapshot_id).toBe("native-current");
    expect(window.location.search).toContain("period=3h");
    expect(timer).not.toHaveBeenCalled();
  });

  it("discards a delayed native response after the user selects a newer query", async () => {
    await render(); await respond(0, "initial");
    notify(); await render();
    await period("3h"); await respond(2, "new-query");
    await respond(1, "late-old-query");
    expect(snapshot(tree).snapshot_id).toBe("new-query");
    expect(nodes(tree).find((node) => node.type === "main")!.props["aria-busy"]).toBe(false);
  });

  it("keeps loaded content, selection and query when the current native reload fails", async () => {
    await render(); await respond(0, "initial");
    await period("3h"); await respond(1, "loaded-three-hours");
    nodes(tree).find((node) => node.props["data-refresh-focus"] === `conversation-${fixture.conversations[0].id}`)!.props.onClick({ currentTarget: { focus: vi.fn() } });
    await render();
    notify(); await render();
    requests[2].reject(new Error("synthetic unavailable")); await render();
    expect(snapshot(tree).snapshot_id).toBe("loaded-three-hours");
    expect(text(tree)).toContain("synthetic unavailable. Previous snapshot remains visible.");
    expect(nodes(tree).find((node) => node.type === "h2" && node.props.id === "detail-title")).toBeDefined();
    expect(window.location.search).toContain("period=3h");
    expect(nodes(tree).find((node) => node.type === "main")!.props["aria-busy"]).toBe(false);
  });

  it.each([false, true])("keeps the refresh control focusable and prevents repeat activation while pending (native=%s)", async (native) => {
    if (!native) window.location.search = "";
    await render(); await respond(0, "initial");
    const refresh = () => nodes(tree).find((node) => node.props.className === "button refresh-button")!;
    refresh().props.onClick(); await render();
    expect(refresh().props.disabled).not.toBe(true);
    expect(refresh().props["aria-disabled"]).toBe(true);
    refresh().props.onClick(); await render();
    if (native) {
      expect(postMessage.mock.calls.filter(([message]) => message.type === "refresh")).toEqual([[{ type: "refresh", mode: "full" }]]);
      notify(); await render(); await respond(1, "refreshed");
    } else {
      expect(requests).toHaveLength(2); // initial snapshot + one refresh
      requests[1].resolve(new Response(JSON.stringify({ snapshot_id: "refreshed" })));
      await render(); await respond(2, "refreshed");
    }
    expect(refresh().props["aria-disabled"]).toBe(false);
    expect(snapshot(tree).snapshot_id).toBe("refreshed");
  });

  it.each([false, true])("re-enables refresh after failure without replacing loaded state (native=%s)", async (native) => {
    if (!native) window.location.search = "";
    await render(); await respond(0, "initial");
    const refresh = () => nodes(tree).find((node) => node.props.className === "button refresh-button")!;
    refresh().props.onClick(); await render();
    if (native) target.dispatchEvent(Object.assign(new Event("usage-insights-refresh-failed"), { detail: { message: "synthetic unavailable" } }));
    else requests[1].reject(new Error("synthetic unavailable"));
    await render();
    expect(refresh().props["aria-disabled"]).toBe(false);
    expect(snapshot(tree).snapshot_id).toBe("initial");
    expect(text(tree)).toContain("synthetic unavailable. Previous snapshot remains visible.");
  });

});
