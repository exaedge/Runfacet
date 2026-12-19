import { useEffect, useRef, useState } from "react";
import { createChart, renderBreakdown, renderTimeline, type TimelineStyle } from "./adapters/echarts";
import { saveDisplayPreference } from "../appearance";
import type { Breakdown, Metric, SeriesBreakdown, Snapshot } from "../types";

const minHeight = 240;
const maxHeight = 1100;
const clampHeight = (height: number) => Math.round(Math.min(maxHeight, Math.max(minHeight, height)));

function storedHeight() {
  try {
    const raw = window.localStorage.getItem("runfacet.timeline-height");
    const number = Number(raw);
    return raw !== null && Number.isFinite(number) && number > 0 ? clampHeight(number) : undefined;
  } catch {
    return undefined;
  }
}

export function Chart({ kind, snapshot, metric, breakdown = "model", seriesBreakdown = "total", hiddenSeriesKeys, timelineStyle = "stacked-bars" }: { kind: "total" | "breakdown"; snapshot: Snapshot; metric: Metric; breakdown?: Breakdown; seriesBreakdown?: SeriesBreakdown; hiddenSeriesKeys?: ReadonlySet<string>; timelineStyle?: TimelineStyle }) {
  const element = useRef<HTMLDivElement>(null);
  const [height, setHeight] = useState(storedHeight);
  const drag = useRef<{ pointer: number; top: number; height: number } | null>(null);
  const chart = useRef<ReturnType<typeof createChart> | null>(null);
  const render = useRef<() => void>(() => undefined);
  render.current = () => { if (!chart.current) return; kind === "total" ? renderTimeline(chart.current, snapshot, metric, seriesBreakdown, hiddenSeriesKeys, timelineStyle) : renderBreakdown(chart.current, snapshot, metric, breakdown); };
  useEffect(() => {
    if (!element.current) return;
    chart.current = createChart(element.current);
    const observer = new ResizeObserver(() => {
      chart.current?.resize();
    });
    observer.observe(element.current);
    const colorScheme = window.matchMedia("(prefers-color-scheme: dark)");
    const redraw = () => render.current();
    colorScheme.addEventListener("change", redraw);
    const appearance = new MutationObserver(redraw);
    appearance.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "data-appearance"] });
    return () => {
      colorScheme.removeEventListener("change", redraw);
      appearance.disconnect();
      observer.disconnect();
      chart.current?.dispose();
      chart.current = null;
    };
  }, []);
  useEffect(() => { render.current(); }, [kind, snapshot, metric, breakdown, seriesBreakdown, hiddenSeriesKeys, timelineStyle]);
  const blockSize = kind === "breakdown" ? `${Math.max(288, snapshot.breakdown.length * 28 + 54)}px` : height;
  const chartLabel = kind === "total" ? (seriesBreakdown === "total" ? "Total usage over time chart" : `Top ${seriesBreakdown.replace("_", " ")} usage over time chart`) : "Usage breakdown chart";
  function applyHeight(proposed: number, save: boolean) {
    const next = clampHeight(proposed);
    setHeight(next);
    if (save) saveDisplayPreference("timeline-height", String(next));
  }
  return <>
    <div id={kind === "total" ? "usage-timeline-chart" : undefined} className="chart" style={{ blockSize }} ref={element} role="img" aria-label={chartLabel} />
    {kind === "total" && <div className="chart-height-handle" role="separator" tabIndex={0}
      aria-label="Resize Usage over time chart" aria-orientation="horizontal" aria-controls="usage-timeline-chart"
      aria-valuemin={minHeight} aria-valuemax={maxHeight} aria-valuenow={height ?? 320}
      onPointerDown={(event) => {
        if (event.button !== 0 || !event.isPrimary || !element.current) return;
        event.currentTarget.setPointerCapture(event.pointerId);
        drag.current = { pointer: event.pointerId, top: event.clientY, height: element.current.offsetHeight };
      }}
      onPointerMove={(event) => {
        const start = drag.current;
        if (start?.pointer === event.pointerId) applyHeight(start.height + event.clientY - start.top, false);
      }}
      onPointerUp={(event) => {
        const start = drag.current;
        if (start?.pointer !== event.pointerId) return;
        drag.current = null;
        applyHeight(start.height + event.clientY - start.top, true);
      }}
      onLostPointerCapture={() => {
        if (drag.current) setHeight(storedHeight());
        drag.current = null;
      }}
      onKeyDown={(event) => {
        const delta = event.key === "ArrowDown" ? 24 : event.key === "ArrowUp" ? -24 : 0;
        if (!delta) return;
        event.preventDefault();
        applyHeight((element.current?.offsetHeight ?? 320) + delta, true);
      }} />}
  </>;
}
