import type { Snapshot } from "./types";

export const fixture: Snapshot = {
  series_interval_minutes: 1440,
  snapshot_id: "synthetic-demo", generated_at: "2026-09-12T00:00:00Z", source_status: "synthetic", currency: "USD", priced_coverage: .96, unpriced_models: ["synthetic-unpriced-model"],
  series: [{ bucket: "2026-09-06", tokens: 882000, cost: 4.18 }, { bucket: "2026-09-07", tokens: 1243000, cost: 6.91 }, { bucket: "2026-09-08", tokens: 970000, cost: 5.44 }, { bucket: "2026-09-09", tokens: 1530000, cost: 8.11 }, { bucket: "2026-09-10", tokens: 1176000, cost: 6.22 }, { bucket: "2026-09-11", tokens: 1612000, cost: 8.79 }, { bucket: "2026-09-12", tokens: 1044000, cost: 5.72 }],
  series_breakdown: "total",
  series_groups: [],
  breakdown: [{ key: "gpt-6-astra", label: "gpt-6-astra", tokens: 3530000, cost: 20.16 }, { key: "gpt-5.6-sol", label: "gpt-5.6-sol", tokens: 2814000, cost: 14.69 }, { key: "gpt-5.6-terra", label: "gpt-5.6-terra", tokens: 2113000, cost: 10.52 }],
  stats: { sessions: 42, total_tokens: 8457000, today_tokens: 1044000, estimated_cost: 45.37, cache_hit_rate: .71, incomplete_sessions: 1 },
  filter_options: { projects: ["Atlas", "Cedar", "Harbor"], models: ["gpt-6-astra", "gpt-5.6-sol", "gpt-5.6-terra"], reasoning: ["medium", "high", "xhigh"] },
  conversations: [{ id: "alpha-101", thread_id: "thread-101", title: "Usage dashboard UI", project: "Atlas", model: "gpt-6-astra", reasoning: "high", updated_at: "2026-09-12T08:40:00Z", input_tokens: 209000, cached_input_tokens: 135000, cache_write_tokens: 11000, output_tokens: 52000, reasoning_tokens: 38000, total_tokens: 310000, estimated_cost: 1.72, quality: "complete", quality_reasons: [] }, { id: "alpha-102", thread_id: "thread-102", title: "Snapshot adapter", project: "Atlas", model: "gpt-5.6-sol", reasoning: "medium", updated_at: "2026-09-12T07:15:00Z", input_tokens: 124000, cached_input_tokens: 92000, cache_write_tokens: 7000, output_tokens: 34000, reasoning_tokens: 19000, total_tokens: 184000, estimated_cost: .86, quality: "complete", quality_reasons: [] }, { id: "alpha-103", thread_id: null, title: "Chart accessibility review", project: "Cedar", model: "gpt-5.6-terra", reasoning: "xhigh", updated_at: "2026-09-11T18:05:00Z", input_tokens: 75000, cached_input_tokens: 41000, cache_write_tokens: 4000, output_tokens: 29000, reasoning_tokens: 31000, total_tokens: 139000, estimated_cost: .64, quality: "partial", quality_reasons: ["oversized_record"] }], total_conversations: 3, findings: ["Synthetic fixture is active until the local API is available."]
};
