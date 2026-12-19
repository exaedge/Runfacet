import type { Metric, QueryState, Snapshot } from "./types";

export const overviewPeriods = ["30m", "1h", "3h", "12h", "24h", "3d"] as const;
const periodMinutes = { "30m": 30, "1h": 60, "3h": 180, "12h": 720, "24h": 1440, "3d": 4320, "7d": 10080, "30d": 43200, "90d": 129600 };
const intervals = [1, 5, 10, 15, 30, 60, 120, 180, 360, 720, 1080, 1440, 2880, 4320];

export function overviewIntervals({ period, start, end }: Pick<QueryState, "period" | "start" | "end">) {
  if (start && end) {
    return intervals.filter((minutes) => {
      const width = minutes * 60_000;
      return Math.floor(Date.parse(end) / width) - Math.floor(Date.parse(start) / width) + 1 <= 60;
    });
  }
  return intervals.filter((minutes) => periodMinutes[period] <= minutes * 60);
}

export function rankedBreakdown(items: Snapshot["breakdown"], metric: Metric, limit: number) {
  return [...items]
    .sort((left, right) => right[metric] - left[metric] || left.label.localeCompare(right.label))
    .slice(0, limit);
}

export function intervalLabel(minutes: number): string {
  if (minutes < 60) return `${minutes}-minute`;
  if (minutes < 1440) return `${minutes / 60}-hour`;
  return `${minutes / 1440}-day`;
}

export function tooltipLabel(text: string, maximum = 100): string {
  return text.length > maximum ? `${text.slice(0, maximum - 1)}…` : text;
}

export function escapeHtml(text: string): string {
  return text.replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;",
  })[character] ?? character);
}
