import { describe, expect, it, vi } from "vitest";
import type { EChartsType } from "echarts/core";
import { allocateModelColorMap, breakdownLayout, chartBucketLabels, formatChartCost, formatChartValue, modelColor, modelFromBreakdownLabel, projectColor, projectColorMap, projectColors, renderBreakdown, renderTimeline, snapshotProjectColorMap, topTimelineGroups } from ".";
import { fixture } from "../../../fixture";

describe("chart value formatting", () => {
  it("uses the active pricing profile currency", () => {
    expect(formatChartValue("cost", 1234, "JPY")).toContain("¥");
    expect(formatChartValue("cost", 12.5, "USD")).toContain("$");
  });

  it("keeps compact token formatting independent of currency", () => {
    expect(formatChartValue("tokens", 1200, "JPY")).toBe("1.2K");
  });
  it("labels zero-coverage cost as unavailable and partial cost explicitly", () => {
    expect(formatChartCost(0, "USD", { tokens: 100, pricing_coverage: 0 })).toBe("Unavailable");
    expect(formatChartCost(2, "USD", { tokens: 100, pricing_coverage: .5, cost_partial: true })).toBe("$2.00 (partial)");
    expect(formatChartCost(0, "USD", { tokens: 0, pricing_coverage: 1 })).toBe("$0.00");
  });
});

describe("chart bucket labels", () => {
  it("adds a date on the first point and every local date transition", () => {
    expect(chartBucketLabels([
      "2026-09-12T23:30:00Z", "2026-09-13T00:00:00Z", "2026-09-13T00:30:00Z",
    ], "UTC")).toEqual(["Sep 12\n23:30", "Sep 13\n00:00", "00:30"]);
  });

  it("keeps date-only buckets as compact dates", () => {
    expect(chartBucketLabels(["2026-09-12", "2026-09-13"], "UTC")).toEqual(["Sep 12", "Sep 13"]);
  });
});

describe("model colors", () => {
  it("uses a stable color for a model and its model-reasoning label", () => {
    expect(modelColor("gpt-6-astra")).toBe(modelColor(modelFromBreakdownLabel("gpt-6-astra · high")));
  });
  it("keeps model assignments inside the existing finite palette", () => {
    const palette = ["#7657e8", "#0f8a78", "#b45309", "#be3c6d", "#2563b8", "#6d5f31", "#7c3aed"];
    expect(palette).toContain(modelColor("gpt-6-astra"));
  });
  it("normalizes case and surrounding whitespace without changing a name's palette assignment", () => {
    expect(modelColor("  Nova-Model ")).toBe(modelColor("nova-model"));
    expect(modelColor("NOVA-MODEL")).toBe(modelColor("nova-model"));
    expect(modelColor("nova-model")).not.toBe("#64748b");
  });
  it("uses unused colors before sharing and keeps newly assigned colors on later snapshots", () => {
    const palette = ["#7657e8", "#0f8a78", "#b45309", "#be3c6d", "#2563b8", "#6d5f31", "#7c3aed"];
    const names = ["gpt-6-luna", "gpt-6.1-sol"];
    const first = allocateModelColorMap(names, {});
    expect(first.get("gpt-6-luna")).not.toBe(first.get("gpt-6.1-sol"));
    expect(names.map((name) => first.get(name)).every((color) => palette.includes(color!))).toBe(true);
    expect(allocateModelColorMap(["gpt-6.1-sol", "gpt-6-luna"], {}, first)).toEqual(first);
  });
  it("shares with the least-recent color group after exhausting the palette", () => {
    const palette = ["#7657e8", "#0f8a78", "#b45309", "#be3c6d", "#2563b8", "#6d5f31", "#7c3aed"];
    const models = ["model-0", "model-1", "model-2", "model-3", "model-4", "model-5", "model-6"];
    const timestamps = Object.fromEntries(models.map((name, index) => [name, `2026-10-${String(index + 10).padStart(2, "0")}T00:00:00Z`]));
    const initial = allocateModelColorMap(models, timestamps);
    const afterFirstOverflow = allocateModelColorMap([...models, "new-model-a"], { ...timestamps, "new-model-a": "2026-10-01T00:00:00Z" }, initial);
    expect(afterFirstOverflow.get("new-model-a")).toBe(initial.get("model-0"));
    const afterSecondOverflow = allocateModelColorMap([...models, "new-model-a", "new-model-b"], {
      ...timestamps,
      "new-model-a": "2026-10-17T00:00:00Z",
      "new-model-b": "2026-10-02T00:00:00Z",
    }, afterFirstOverflow);
    expect(afterSecondOverflow.get("new-model-b")).toBe(initial.get("model-1"));
    expect(afterSecondOverflow.get("new-model-b")).not.toBe(initial.get("model-0"));
  });
  it("uses neutral only for blank names and the normalized unknown placeholder", () => {
    expect(modelColor("")).toBe("#64748b");
    expect(modelColor("   ")).toBe("#64748b");
    expect(modelColor("unknown")).toBe("#64748b");
    expect(modelColor(" UNKNOWN ")).toBe("#64748b");
    expect(modelColor("unknown-model")).not.toBe("#64748b");
  });
  it("treats object prototype property names as valid unknown models", () => {
    for (const name of ["constructor", "toString", "__proto__"]) {
      expect(["#7657e8", "#0f8a78", "#b45309", "#be3c6d", "#2563b8", "#6d5f31", "#7c3aed"]).toContain(modelColor(name));
    }
  });
  it("uses matching unknown-model colors in Model and Model × Reasoning charts", () => {
    const models = ["unknown-model-zeta", "unknown-model-alpha"];
    const snapshot = {
      ...fixture,
      series: [{ bucket: "2026-10-13", tokens: 20, cost: 1 }],
      series_groups: models.map((name) => ({ key: name, label: name, tokens: 10, cost: .5, points: [{ bucket: "2026-10-13", tokens: 10, cost: .5 }] })),
      breakdown: models.map((name) => ({ key: name, label: name, tokens: 10, cost: .5 })),
    };
    const options: unknown[] = [];
    const chart = { getWidth: () => 1000, setOption: vi.fn((option: unknown) => options.push(option)) } as unknown as EChartsType;
    renderTimeline(chart, snapshot, "tokens", "model");
    const modelTimeline = options.at(-1) as { series: Array<{ itemStyle: { color: string } }> };
    renderBreakdown(chart, snapshot, "tokens", "model");
    const modelBars = options.at(-1) as { series: Array<{ data: Array<{ itemStyle: { color: string } }> }> };
    expect(modelTimeline.series.map((item) => item.itemStyle.color)).toEqual(modelBars.series[0].data.map((item) => item.itemStyle.color));

    const reasoningSnapshot = {
      ...snapshot,
      series_groups: models.map((name) => ({ key: `${name} · high`, label: `${name} · high`, tokens: 10, cost: .5, points: [{ bucket: "2026-10-13", tokens: 10, cost: .5 }] })),
      breakdown: models.map((name) => ({ key: `${name} · high`, label: `${name} · high`, tokens: 10, cost: .5 })),
    };
    renderTimeline(chart, reasoningSnapshot, "tokens", "model_reasoning");
    const reasoningTimeline = options.at(-1) as { series: Array<{ itemStyle: { color: string } }> };
    renderBreakdown(chart, reasoningSnapshot, "tokens", "model_reasoning");
    const reasoningBars = options.at(-1) as { series: Array<{ data: Array<{ itemStyle: { color: string } }> }> };
    expect(reasoningTimeline.series.map((item) => item.itemStyle.color)).toEqual(reasoningBars.series[0].data.map((item) => item.itemStyle.color));
    expect(reasoningTimeline.series.map((item) => item.itemStyle.color)).toEqual(models.map((name) => modelColor(name)));
  });
});

describe("timeline series", () => {
  it("stacks only visible ranked series and switches back to the same line data", () => {
    const series = [{ bucket: "2026-09-12", tokens: 78, cost: 1 }];
    const series_groups = Array.from({ length: 11 }, (_, index) => ({
      key: String(index), label: `Project ${index}`, tokens: 12 - index, cost: 0,
      points: [{ ...series[0], tokens: 12 - index, cost: 0 }],
    }));
    const snapshot = { ...fixture, series, series_groups };
    const setOption = vi.fn<(option: { series: Array<{ type: string; name: string; stack?: string; data: number[] }> }) => void>();
    const chart = { getWidth: () => 1000, setOption } as unknown as EChartsType;
    const hidden = new Set(["1"]);

    renderTimeline(chart, snapshot, "tokens", "project", hidden);
    const bars = setOption.mock.calls.at(-1)![0].series;
    expect(bars.map(({ name }) => name)).toEqual(series_groups.slice(0, 10).filter(({ key }) => !hidden.has(key)).map(({ label }) => label));
    expect(bars.every(({ type, stack }) => type === "bar" && stack === "usage")).toBe(true);
    renderTimeline(chart, snapshot, "tokens", "project", hidden, "line");
    const lines = setOption.mock.calls.at(-1)![0].series;
    expect(lines.map(({ name, data }) => ({ name, data }))).toEqual(bars.map(({ name, data }) => ({ name, data })));
    expect(lines.every(({ type, stack }) => type === "line" && stack === undefined)).toBe(true);
    renderTimeline(chart, snapshot, "tokens", "total");
    expect(setOption.mock.calls.at(-1)![0].series).toMatchObject([{ name: "Total", type: "bar", data: [78] }]);
    renderTimeline(chart, snapshot, "tokens", "project", new Set(series_groups.map(({ key }) => key)));
    expect(setOption.mock.calls.at(-1)![0].series).toEqual([]);
  });

  it("uses a stable project color across renders", () => {
    expect(projectColor("Cedar")).toBe(projectColor("Cedar"));
    expect(projectColor("Cedar")).not.toBeUndefined();
  });
  it("assigns distinct colors to the visible projects", () => {
    expect(new Set(projectColors(Array.from({ length: 10 }, (_, index) => `project-${index}`)))).toHaveLength(10);
  });
  it("assigns colors to more projects than the palette without stalling", () => {
    const projects = Array.from({ length: 30 }, (_, index) => `project-${String(index).padStart(2, "0")}`);
    const colors = projectColors(projects);
    expect(new Set(colors.slice(0, 10))).toHaveLength(10);
    expect(new Set(colors.slice(10))).toEqual(new Set(["#64748b"]));
  });
  it("reserves the ten colors for visible ranked projects before off-screen filter options", () => {
    const visible = Array.from({ length: 10 }, (_, index) => `visible-${index}`);
    const offScreen = Array.from({ length: 30 }, (_, index) => `aaa-off-screen-${index}`);
    const snapshot = {
      ...fixture,
      series_breakdown: "project" as const,
      series_groups: visible.map((key) => ({ key, label: key, tokens: 10, cost: 1, points: [] })),
      breakdown: visible.map((key) => ({ key, label: key, tokens: 10, cost: 1 })),
      filter_options: { ...fixture.filter_options, projects: [...offScreen, ...visible] },
    };
    const colors = snapshotProjectColorMap(snapshot);
    expect(new Set(visible.map((key) => colors.get(key)))).toHaveLength(10);
    expect(new Set(offScreen.map((key) => colors.get(key)))).toEqual(new Set(["#64748b"]));
    const options: unknown[] = [];
    const chart = { getWidth: () => 1000, setOption: vi.fn((option: unknown) => options.push(option)) } as unknown as EChartsType;
    renderTimeline(chart, snapshot, "tokens", "project");
    const lines = options.at(-1) as { series: Array<{ itemStyle: { color: string } }> };
    expect(lines.series.map((item) => item.itemStyle.color)).toEqual(visible.map((key) => colors.get(key)));
    renderBreakdown(chart, snapshot, "tokens", "project");
    const bars = options.at(-1) as { series: Array<{ data: Array<{ itemStyle: { color: string } }> }> };
    expect(bars.series[0].data.map((item) => item.itemStyle.color)).toEqual(visible.map((key) => colors.get(key)));
  });
  it("uses matching Project colors in timeline and breakdown across metric and row limits", () => {
    const projects = Array.from({ length: 30 }, (_, index) => `project-${index}`);
    const breakdown = projects.map((key, index) => ({ key, label: key, tokens: 30 - index, cost: index + 1 }));
    const series_groups = projects.slice(0, 10).map((key, index) => ({ key, label: key, tokens: 30 - index, cost: index + 1, points: [] }));
    const snapshot = { ...fixture, filter_options: { ...fixture.filter_options, projects }, breakdown, series_groups };
    const options: unknown[] = [];
    const chart = { getWidth: () => 1000, setOption: vi.fn((option: unknown) => options.push(option)) } as unknown as EChartsType;
    const colors = projectColorMap(projects);
    for (const metric of ["tokens", "cost"] as const) {
      renderTimeline(chart, snapshot, metric, "project");
      const timeline = options.at(-1) as { series: Array<{ itemStyle: { color: string } }> };
      expect(timeline.series.map((item) => item.itemStyle.color)).toEqual(projects.slice(0, 10).map((key) => colors.get(key)));
      for (const limit of [10, 30]) {
        renderBreakdown(chart, { ...snapshot, breakdown: breakdown.slice(0, limit) }, metric, "project");
        const bars = options.at(-1) as { series: Array<{ data: Array<{ itemStyle: { color: string } }> }> };
        expect(bars.series[0].data.map((item) => item.itemStyle.color)).toEqual(projects.slice(0, limit).map((key) => colors.get(key)));
      }
    }
  });
  it("keeps the server-ranked groups and caps the rendered timeline at ten", () => {
    const groups = Array.from({ length: 12 }, (_, index) => ({ key: `project-${index}`, label: `Project ${index}`, tokens: 120 - index, cost: 12 - index, points: [] }));
    expect(topTimelineGroups({ ...fixture, series_groups: groups })).toEqual(groups.slice(0, 10));
  });
});

describe("breakdown layout", () => {
  it("reserves space for both labels and bars at narrow and wide chart widths", () => {
    expect(breakdownLayout(320)).toEqual({ left: 141, labelWidth: 121 });
    expect(breakdownLayout(440)).toEqual({ left: 194, labelWidth: 174 });
    expect(breakdownLayout(900)).toEqual({ left: 270, labelWidth: 250 });
    expect(breakdownLayout(1600)).toEqual({ left: 340, labelWidth: 320 });
  });
});

describe("cost chart coverage", () => {
  it("does not plot a zero-coverage bucket as zero cost and labels the partial tooltip", () => {
    const options: unknown[] = [];
    const chart = { getWidth: () => 1000, setOption: vi.fn((option: unknown) => options.push(option)) } as unknown as EChartsType;
    const snapshot = { ...fixture, series: [
      { bucket: "2026-09-12", tokens: 100, cost: 0, pricing_coverage: 0 },
      { bucket: "2026-09-13", tokens: 200, cost: 2, pricing_coverage: .5, cost_partial: true },
    ] };
    for (const style of ["stacked-bars", "line"] as const) {
      renderTimeline(chart, snapshot, "cost", "total", undefined, style);
      const option = options.at(-1) as { series: Array<{ data: Array<number | null> }>; tooltip: { formatter: (items: unknown) => string } };
      expect(option.series[0].data).toEqual([null, 2]);
      expect(option.tooltip.formatter([{ dataIndex: 0, value: null, seriesIndex: 0 }])).toContain("Unavailable");
      expect(option.tooltip.formatter([{ dataIndex: 1, value: 2, seriesIndex: 0 }])).toContain("$2.00 (partial)");
    }
  });
  it("preserves an explicit unpriced grouped point while zero-filling only missing buckets", () => {
    const options: unknown[] = [];
    const chart = { getWidth: () => 1000, setOption: vi.fn((option: unknown) => options.push(option)) } as unknown as EChartsType;
    const snapshot = { ...fixture,
      series: [{ bucket: "2026-09-12", tokens: 100, cost: 0 }, { bucket: "2026-09-13", tokens: 50, cost: 0 }],
      series_groups: [{ key: "project-1", label: "project-1", tokens: 100, cost: 0, points: [{ bucket: "2026-09-12", tokens: 100, cost: 0, pricing_coverage: 0 }] }],
    };
    renderTimeline(chart, snapshot, "cost", "project");
    const option = options.at(-1) as { series: Array<{ data: Array<number | null> }>; tooltip: { formatter: (items: unknown) => string } };
    expect(option.series[0].data).toEqual([null, 0]);
    expect(option.tooltip.formatter([{ dataIndex: 0, value: null, seriesIndex: 0, seriesName: "project-1" }])).toContain("Unavailable");
  });
  it("does not plot a zero-coverage breakdown row as zero cost", () => {
    const options: unknown[] = [];
    const chart = { getWidth: () => 1000, setOption: vi.fn((option: unknown) => options.push(option)) } as unknown as EChartsType;
    renderBreakdown(chart, { ...fixture, breakdown: [
      { key: "unpriced", label: "unpriced", tokens: 100, cost: 0, pricing_coverage: 0 },
      { key: "mixed", label: "mixed", tokens: 100, cost: 1, pricing_coverage: .5, cost_partial: true },
    ] }, "cost", "model");
    const option = options.at(-1) as { series: Array<{ data: Array<{ value: number | null }> }>; tooltip: { formatter: (items: unknown) => string } };
    expect(option.series[0].data.map((item) => item.value)).toEqual([null, 1]);
    expect(option.tooltip.formatter({ dataIndex: 0, name: "unpriced", value: null })).toContain("Unavailable");
    expect(option.tooltip.formatter({ dataIndex: 1, name: "mixed", value: 1 })).toContain("$1.00 (partial)");
  });
});
