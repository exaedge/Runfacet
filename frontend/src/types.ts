export type UsageSource = "session-jsonl" | "codex-hook" | "claude-code";
export interface DataSources { default: UsageSource; available: UsageSource[]; }
export type Metric = "tokens" | "cost";
export type Period = "30m" | "1h" | "3h" | "12h" | "24h" | "3d" | "7d" | "30d" | "90d";
export type Breakdown = "model" | "model_reasoning" | "project";
export type SeriesBreakdown = "total" | Breakdown;
export type Limit = "25" | "50" | "100";
export type Direction = "asc" | "desc";
export type QualityReason = "legacy_partial" | "malformed_record" | "oversized_record" | "record_limit" | "session_character_limit" | "token_point_limit" | "token_counter_discontinuity";

export interface QualityDiagnostic {
  reason: QualityReason;
  configured_limit: number | null;
  occurrence_count: number;
  provenance: { file?: string; line?: number; timestamp?: string };
}
export type HealthCoverage = "complete" | "partial" | "unknown";
export interface HealthMetric {
  coverage: HealthCoverage;
  reasons: string[];
  count?: number | null;
  known_count?: number;
  latest_at?: string | null;
}
export interface ConversationHealth {
  version: number;
  collected_at: string | null;
  history_scope: "locally_observed_history";
  recent_calls: HealthMetric & {
    sample_size: number;
    median_total_tokens: number | null;
    trend: "up" | "down" | "flat" | "insufficient_data";
    latest_call_at: string | null;
    crosses_compaction_boundary: boolean | null;
  };
  compaction: HealthMetric & { latest_at: string | null };
  descendants_compaction?: HealthMetric & { latest_at: string | null };
}
export interface UsageCharacteristics {
  scope: "owner_selected_period";
  aggregate_scope: "conversation" | "inclusive_parent_and_subagents";
  input_tokens: number;
  output_tokens: number;
  cached_input_tokens: number;
  cache_write_tokens: number;
  non_cached_input_tokens: number;
  ordinary_input_tokens: number;
  responses: {
    scope: "owner_selected_period";
    observed_count: number | null;
    known_count: number;
    average_input_tokens: number | null;
    coverage: HealthCoverage;
    reasons: string[];
    model_reasoning_attribution: "unavailable";
  };
}
export interface CompatibilityStatus {
  status: "unchecked" | "supported" | "review_needed" | "unsupported";
  known_envelope_count?: number;
  unknown_envelope_count?: number;
  scanned_files?: number;
  last_scan_at?: string | null;
  coverage?: number;
  unknown_reasons?: Record<string, number>;
  affected_files?: number;
  impact?: "none_confirmed" | "possible_token_loss" | "unsupported";
  parser_schema_version?: string;
}

export interface HealthObservationCounts {
  complete: number;
  partial: number;
  unknown: number;
  with_evidence: number;
  confirmed_zero: number;
}

export interface Conversation {
  id: string; thread_id: string | null; title: string; project: string; model: string; reasoning: string;
  model_provider?: "openai" | "ollama" | "unknown"; execution_environment?: "local" | "hosted" | "unknown";
  updated_at: string; input_tokens: number; cached_input_tokens: number; cache_write_tokens: number;
  output_tokens: number; reasoning_tokens: number; total_tokens: number; estimated_cost: number | null;
  priced_tokens?: number; pricing_coverage?: number; cost_partial?: boolean;
  quality: "complete" | "partial"; quality_reasons: QualityReason[]; quality_diagnostics?: QualityDiagnostic[];
  agent_kind?: "primary" | "subagent"; agent_nickname?: string | null; agent_workstream?: string | null;
  parent_thread_id?: string | null; agent_depth?: number | null; is_side_chat?: boolean;
  group_aggregate?: boolean; group_child_count?: number; group_root_thread_id?: string | null;
  own_total_tokens?: number; own_estimated_cost?: number | null;
  own_priced_tokens?: number; own_pricing_coverage?: number; own_cost_partial?: boolean;
  group_quality_diagnostics_scope?: "parent_only";
  health?: ConversationHealth;
  usage_characteristics?: UsageCharacteristics;
  hook_effort_coverage?: { known_count: number; observed_count: number };
}
export interface Snapshot {
  usage_source?: UsageSource;
  data_sources?: DataSources;
  claude_accounts?: { selected: string; choices: Array<{ id: string; label: string; current: boolean; last_seen: string | null }> };
  claude_rates?: Array<{ model: string; input: number; cached_input: number; cache_write: number; cache_write_1h: number; output: number }>;
  claude_coverage?: { responses: number; responses_with_reasoning: number };
  background_collection?: boolean;
  collection_checked_at?: string | null;
  snapshot_id: string; generated_at: string; source_status: string; currency: string; priced_coverage: number;
  unpriced_models: string[];
  pricing?: PricingMetadata;
  compatibility?: CompatibilityStatus;
  saved_compatibility?: CompatibilityStatus;
  health_observations?: Record<"recent_calls" | "compaction" | "descendants_compaction", HealthObservationCounts>;
  series_interval_minutes: number;
  series: Array<{ bucket: string; tokens: number; cost: number; priced_tokens?: number; pricing_coverage?: number; cost_partial?: boolean }>;
  series_breakdown: SeriesBreakdown;
  series_groups: Array<{ key: string; label: string; tokens: number; cost: number; priced_tokens?: number; pricing_coverage?: number; cost_partial?: boolean; points: Array<{ bucket: string; tokens: number; cost: number; priced_tokens?: number; pricing_coverage?: number; cost_partial?: boolean }> }>;
  series_variants?: Record<Breakdown, Snapshot["series_groups"]>;
  breakdown: Array<{ key: string; label: string; tokens: number; cost: number; priced_tokens?: number; pricing_coverage?: number; cost_partial?: boolean }>;
  breakdown_variants?: Record<Breakdown, Snapshot["breakdown"]>;
  stats: { sessions: number; total_tokens: number; today_tokens: number; estimated_cost: number | null; priced_tokens?: number; pricing_coverage?: number; cost_partial?: boolean; cache_hit_rate: number | null; incomplete_sessions: number; incomplete_conversations?: number };
  filter_options: { projects: string[]; models: string[]; model_last_used_at?: Record<string, string | null>; reasoning: string[] };
  conversations: Conversation[]; total_conversations: number; total_groups?: number; findings: string[];
  conversation_page?: number; conversation_pages?: number;
}
export interface QueryState { claude_account?: string; period: Period; start: string; end: string; interval_minutes?: number; metric: Metric; breakdown: Breakdown; series_breakdown: SeriesBreakdown; project: string[]; model: string[]; reasoning: string[]; sort: keyof Conversation; direction: Direction; limit: Limit; page?: number; }

export interface ModelRate { input: number; cached_input: number; cache_write: number; output: number; }
export interface PricingProfile { schema_version: number; profile_version: string; currency: string; effective_from: string; model_rates: Record<string, ModelRate>; }
export interface PricingMetadata { source: "bundled" | "local-profile"; provenance: string; schema_version: number; profile_version: string; currency: string; effective_from: string; priced_models: number; }
export interface PricingProfileResponse { pricing: PricingMetadata; profile: PricingProfile; snapshot_id?: string; }
