# Runfacet API reference

[日本語](API_CONTRACT.ja.md)

Dashboard API endpoints use `/api/v1`. The optional local OpenTelemetry receiver uses `/v1/logs`. Snapshot data is immutable and all dashboard sections in a response share one `snapshot_id`.

## `GET /api/v1/health`

Returns application, database, and adapter status without reading source content.

## `GET /api/v1/readiness`

Checks the dashboard assets and the configured database without refreshing source logs. Returns `{"status":"ready"}` or HTTP 503 if unavailable.

## `GET /api/v1/data-sources`

Returns `default` and `available`, the configured usage-source identifiers. Snapshot, snapshot-status, refresh, compatibility-check, and pricing-profile endpoints accept `usage_source=codex-hook` or `usage_source=session-jsonl` when that source is configured. Omitting it selects the default. An unconfigured source returns HTTP 409.

## `GET /api/v1/snapshot-status`

Returns the saved `snapshot_id`, `generated_at`, and `collection_checked_at` (all null if there is no saved snapshot; `collection_checked_at` is also null when periodic collection is disabled or no collection has been recorded). Returns HTTP 503 if the saved database cannot be read.

## `POST /v1/logs`

Available when local Hook telemetry reception is enabled. Accepts uncompressed OTLP JSON from a local exporter. See [Usage sources and telemetry](USAGE_SOURCES.md) for setup and scope.

## `GET /api/v1/snapshot`

Query parameters:

- `period`: the normal application entry point supports `30m`, `1h`, `3h`,
  `12h`, `24h`, and `3d` (rolling 72 hours), default `3d`. Automatic intervals
  are 1 minute for the two short periods, then 5 minutes, 15 minutes, 30 minutes
  and 2 hours respectively. Unsupported periods return
  422. An explicitly constructed `create_app(recent_only=False, usage_source="session-jsonl")` supports
  `7d`/`30d`/`90d`, default `90d`, for compatibility. There is no unbounded
  all-time request.
- `metric`: `tokens`, `cost`; default `tokens`.
- `series_breakdown`: `total`, `model`, `model_reasoning`, `project`; default
  `total`. This controls only the top time-series chart and is independent of
  the lower `breakdown` chart. Non-total views return at most 10 series ranked
  by the selected `metric`; the Total series is not included with them.
- `include_series_variants`: optional boolean, default `false`. Set to `true`
  to switch the top chart between dimensions using the same response.
- `breakdown`: `model`, `model_reasoning`, `project`; default `model`.
  `model_reasoning` groups each model and reasoning-effort pair; reasoning is
  not exposed as a standalone chart dimension.
- `include_breakdown_variants`: optional boolean, default `false`. Set to
  `true` to switch the lower chart between dimensions using the same response.
- `project`, `model`, `reasoning`: optional exact normalized values. Repeat a parameter to select multiple values.
- `sort`: allowlisted conversation column; default `total_tokens`.
- `direction`: `asc`, `desc`; default `desc`.
- `limit`: `25`, `50`, `100`, `all`; default `50`. The Web dashboard uses
  the numeric values. Existing API callers can still request `all`.
- `page`: positive integer, default `1`. The service uses the last page
  when the requested page exceeds the available pages. An empty result and
  `limit=all` each have one page.
- `start`, `end`: optional timezone-aware ISO-8601 instants. Both are required
  together, `start` must precede `end`, the range must include elapsed time,
  and both endpoints must lie inside the last 72 hours for the normal recent
  store. A custom range takes precedence over `period`; the legacy factory
  retains its 90-day bound. See [Data retention](../RECENT_WINDOW.md).
- `interval_minutes`: optional aggregation interval, limited to supported
  intervals that produce at most 60 buckets. For a preset with an explicit
  interval, or either short preset, buckets start at the rolling cutoff and
  include their closing instant. The two short presets return 30 and 60
  one-minute buckets respectively. Older presets with automatic intervals keep
  UTC-aligned buckets. Explicit date ranges keep UTC-aligned buckets including
  both endpoints, with the smallest eligible interval used by default.

For a scoped request, `conversations`, `stats`, `series`, and `breakdown` are all
derived from token deltas within the selected period after metadata filters are
applied. Conversations with no selected-period token event are omitted.
`filter_options` keeps the available values from the complete snapshot so users can add selections after applying a filter. `model_last_used_at` maps normalized model IDs to the latest observed `token_snapshots.observed_at` timestamp for that model across the complete snapshot; a model with no observed token point is `null`. This is bounded usage-timeline metadata and does not claim a model's last conversation update time.

Repeated values within one dimension use OR semantics; different dimensions use AND semantics. Omitting a dimension selects all values.

```text
?project=Project+Alpha&project=Project+Beta&reasoning=high&reasoning=xhigh
```

Example response:

```json
{
  "snapshot_id": "opaque-string",
  "generated_at": "2026-09-12T00:00:00Z",
  "source_status": "supported",
  "currency": "USD",
  "pricing": {
    "source": "bundled",
    "provenance": "bundled-defaults",
    "schema_version": 1,
    "profile_version": "example-standard",
    "currency": "USD",
    "effective_from": "2026-09-01",
    "priced_models": 1
  },
  "compatibility": {"status": "unchecked"},
  "priced_coverage": 1.0,
  "series": [{"bucket": "2026-09-12T00:00:00Z", "tokens": 0, "cost": 0.0}],
  "series_breakdown": "total",
  "series_groups": [],
  "series_interval_minutes": 120,
  "breakdown": [{"key": "gpt-example", "label": "gpt-example", "tokens": 0, "cost": 0.0}],
  "stats": {
    "sessions": 0,
    "total_tokens": 0,
    "today_tokens": 0,
    "estimated_cost": 0.0,
    "cache_hit_rate": null,
    "incomplete_sessions": 0
  },
  "filter_options": {"projects": [], "models": [], "model_last_used_at": {}, "reasoning": []},
  "conversations": [],
  "total_conversations": 0,
  "total_groups": 0,
  "conversation_page": 1,
  "conversation_pages": 1,
  "findings": []
}
```

`series` remains the backwards-compatible total for every response.
`series_groups` is empty for the `total` view. For a non-total view it contains
up to 10 objects with `key`, `label`, ranked-period `tokens` and `cost`, plus
`points` using exactly the same zero-filled bucket sequence as `series`.
Ranking, points, and totals are derived after the selected period and metadata
filters are applied. Model × Reasoning labels use `model · reasoning`.
When requested, `series_variants` contains the `model`, `model_reasoning`, and
`project` group arrays for the same snapshot, period, metric, and filters.
Each array has the same shape and ranking as the corresponding `series_groups`.
When requested, `breakdown_variants` contains the `model`,
`model_reasoning`, and `project` breakdown arrays for the same snapshot,
period, and filters. The selected dimension also remains in `breakdown`.
Each array includes the token and price fields needed to rank the groups by
the selected metric.

### Conversation Health

Each conversation item may include additive `health` metadata. It is calculated
from the complete locally observed source population before period, project,
model, reasoning, sorting, and row-limit filters; those filters control only
which rows are returned. Existing Tokens/Cost and `stats` semantics are
unchanged. The same `health` object is served from the immutable snapshot; no
per-row endpoint or source-log read is performed.

```json
{
  "version": 1,
  "collected_at": "ISO-8601 timestamp or null",
  "history_scope": "locally_observed_history",
  "recent_calls": {
    "sample_size": 5,
    "median_total_tokens": 1200,
    "trend": "up",
    "latest_call_at": "ISO-8601 timestamp or null",
    "coverage": "complete, partial, or unknown",
    "reasons": [],
    "crosses_compaction_boundary": "boolean or null"
  },
  "compaction": {
    "count": "integer or null",
    "known_count": "integer lower bound",
    "latest_at": "ISO-8601 timestamp or null",
    "coverage": "complete, partial, or unknown",
    "reasons": []
  },
  "descendants_compaction": {
    "count": "integer or null",
    "known_count": "integer lower bound",
    "latest_at": "ISO-8601 timestamp or null",
    "coverage": "complete or partial",
    "reasons": []
  }
}
```

`descendants_compaction` is present on primary conversation rows and counts
known descendants, excluding the primary itself. Recent-call statistics always
use the row's own eligible calls. `collected_at` is the persisted latest
collection/update time for that conversation's normalized source records; a
pricing-only rebuild does not advance it. Unknown/Partial median and trend are
not shown as definitive values, and Partial counts are not presented as exact
counts. Health covers locally observed history, not deleted or unavailable
sources.

### Usage characteristics

The `usage_characteristics`
object on returned conversation rows summarizes normalized token deltas in the
selected period and the corresponding owner-scoped observed Health calls. It
does not read source logs during filtering and is served from the immutable
snapshot. Legacy snapshots without the private call rollup report response
count and average as Unknown.

`input_tokens`, `output_tokens`, `cached_input_tokens`, and `cache_write_tokens`
follow the selected period and metadata filters. `non_cached_input_tokens` is
input minus cached input (so it includes cache-write input); `ordinary_input_tokens`
is input minus cached and cache-write input. For parent group rows, usage totals
include the parent and displayed sub-agents. Response count and average remain
for the row owner's own calls. They are not attributed by Model or Reasoning
filters, and the UI discloses that limitation.

The `responses` object has `observed_count`, `known_count`,
`average_input_tokens`, `coverage`, `reasons`, and
`model_reasoning_attribution: "unavailable"`. Complete windows may report zero
with a null average. Valid resolved observed calls remain numeric under Partial
coverage and carry a Partial label; absent population evidence or identity and
ownership conflicts report Unknown. Partial known counts are lower bounds.
Average input is calculated from matching eligible calls, never from aggregate
input divided by response count. Ordering conflicts do not affect count or mean,
which do not depend on call order.

When one or more normalized model names have no price-table entry, `priced_coverage`
is the token-weighted coverage of priced conversations and `findings` contains one
short finding with that percentage and the unpriced model names. The finding is
derived from model metadata only; it never includes project names, paths, IDs, or
source content. Missing prices are represented as `null` on conversation rows and
are not treated as zero cost. `currency` and `pricing` describe the profile used
to construct the snapshot; they never expose a local profile path or rate table.

Each conversation contains only normalized metadata:

```json
{
  "id": "normalized-id",
  "thread_id": "validated-id-or-null",
  "title": "non-prompt-derived display value",
  "project": "project-name-or-unknown",
  "model": "model-id-or-unknown",
  "reasoning": "effort-or-unknown",
  "updated_at": "2026-09-12T00:00:00Z",
  "input_tokens": 0,
  "cached_input_tokens": 0,
  "cache_write_tokens": 0,
  "output_tokens": 0,
  "reasoning_tokens": 0,
  "total_tokens": 0,
  "estimated_cost": null,
  "quality": "complete",
  "quality_reasons": [],
  "quality_diagnostics": [],
  "agent_kind": "primary",
  "agent_nickname": null,
  "agent_workstream": null,
  "parent_thread_id": null,
  "agent_depth": null
}
```

When available, `title` and `project` are resolved from the local Codex metadata
store by thread ID. Only the bounded task `name`, explicit local thread-to-project
assignment, and project-name fields are used;
absent or corrupt stores fall back to rollout metadata and the existing generated
session title. Prompt-derived title/preview fields and metadata blobs are never
read or returned.

Project resolution honors an owner's explicit Desktop, project-table or JSON
project assignment before cwd basename. An unassigned internal SUB with an
explicit `parent_thread_id` inherits its parent's effective Project before
period/project/model filters; multi-level links resolve through the same rule.
A differently assigned SUB keeps its own Project. Missing/ambiguous parents,
self-links and cycles retain safe own cwd/unknown fallbacks. A cached Project
whose origin is unknown is preserved rather than guessed to be cwd-derived;
SUBs absent from current metadata may therefore retain a different cached name.
Project prefixes and task/agent titles are not used as aliases.

The same internal resolver is used by collection snapshot construction and the
existing immediate Web metadata overlay. Origin tags are not public fields and
require no schema migration. Each owner contributes once to Project breakdown,
series and global stats; inclusive parent totals remain display-only. The
read-only Native helper gains no metadata/source access and uses the saved
snapshot's resolved Project. A normal full collection publishes current
resolution even for unchanged normalized owners; an active refresh with no
changes can reuse the prior snapshot. Metadata-only changes may thus appear
on Web before a matching snapshot is published for Native. Old cached origin
cannot be reconstructed by string heuristics or a history rewrite.

For internal sub-agent sessions, the adapter reads only the explicit spawn
identity fields under `session_meta.source.subagent.thread_spawn`: nickname,
the final workstream segment of `agent_path`, parent thread ID, and bounded
depth. The list uses these fields to show a compact `SUB` marker and a
human-recognizable nickname/workstream label. It does not infer a purpose from
prompt or response content.

Conversation sorting and pagination operate on groups. A
primary row followed by all reachable filtered descendants is one group;
missing-parent or cyclic Sub metadata remains a safe one-row orphan group. A
multi-row primary is returned as a display-only aggregate with
`group_aggregate`, `group_child_count`, `own_total_tokens`,
`own_estimated_cost`, and inclusive token/cost fields. Each returned descendant
keeps its immediate `parent_thread_id` and receives `group_root_thread_id` for
display grouping. `total_groups` counts sortable groups, while
`total_conversations` and all Stats, series, and breakdowns count each source
conversation once.

Codex Hook is the default for new Web starts and the managed Mac collector.
It projects captured usage and available OpenTelemetry effort. A separate
local title index can supply conversation names. Hook collection reads usage
from the Hook database and does not read Session logs. Fresh Hook collections
publish independent conversation rows with opaque `hook:` IDs and a null
`thread_id`.

Web collects the configured source at startup. When the source picker is
enabled, explicitly selecting Session logs loads that source separately. Its
metadata can supply parent and attached-thread relationships for `SUB` and
`SIDE` labels.

For Codex Hook conversation rows, `reasoning` is the single known effort in the
selected scope, `mixed` if two or more known efforts occur, or `unknown` if no
effort is confirmed. `hook_effort_coverage` reports `known_count` and
`observed_count` for the recorded requests in that scope. Request-level Effort
filters, series, and breakdowns keep their separate `unknown` category.

`quality` describes parser coverage, not task completion. `complete` is the
normal state and is omitted from the conversation UI. `partial` means one or
more records were skipped or source analysis stopped at a bounded safety limit,
so totals may be incomplete. `quality_reasons` contains only allowlisted reason
codes: `legacy_partial`, `malformed_record`, `oversized_record`, `record_limit`,
`session_character_limit`, and `token_point_limit`. The list UI shows one compact
warning icon; the conversation detail panel explains the reason. Old snapshots
without a reason are read as `legacy_partial` rather than failing the UI. The
next explicit refresh reparses those legacy-partial sources once to record the
specific allowlisted reason; period and filter changes do not trigger this work.
The per-record limit is 16 MiB. A stored `oversized_record` diagnostic created
under a lower limit makes the source stale once, so the next refresh reparses it
even when file size and modification time are unchanged.

`quality_diagnostics` is a backwards-compatible detail list for partial rows.
Each entry contains an allowlisted `reason`, the applied numeric
`configured_limit`, an `occurrence_count`, and optional privacy-safe
`provenance` (`file` is a basename, plus line and timestamp). It contains no
source content or absolute path. The detail panel keeps the impact summary
visible and places these technical fields in a nested disclosure.

## `POST /api/v1/refresh`

Accepts `mode=full` (default) or `mode=active`. For Codex Hook, both modes read the same bounded capture. For Session logs, full mode discovers the source tree, incrementally scans changed files, reconciles removed sources, and atomically commits a snapshot. Active mode revalidates and scans only a bounded set of recently known regular, non-symlink sources. It does not discover new files or reconcile removed sources. Overlapping refreshes are serialized.

The normal Web server collects its configured source every 30 seconds. While server-side collection is active for the selected source, automatic dashboard updates poll snapshot-status and request a new snapshot when its ID changes. Otherwise the Live setting requests active refresh every five seconds and full refresh every sixth tick.

## `POST /api/v1/compatibility-check`

For Codex Hook, checks the bounded capture and returns `status`, `usage_source`, `observed_attempts`, `attempts_with_usage`, and `population_coverage`. An unavailable capture returns HTTP 503.

For Session logs, runs a deliberate, read-only schema inventory. The response and subsequent in-process snapshot compatibility object contain its status, recognized and unrecognized record counts, files checked, last scan time, and coverage. Unknown shapes are counted without returning source values. Ordinary snapshot requests and scheduled collection do not run this extra inventory.

## Pricing profile endpoints

Pricing profiles are local-only. They are never sent to a cloud service and
their filesystem path is never returned by the API.

`GET /api/v1/pricing-profile` returns
`{ "pricing": ..., "profile": ..., "profile_digest": "<sha256>" }`.
`pricing` is the active source and provenance shown in the snapshot response;
`profile` is the complete editable JSON document, including bundled defaults.
Neither object contains a filesystem path.

`profile_digest` is the SHA-256 hex digest of the validated profile serialized
with sorted keys and compact JSON separators. Optional `If-Match: <sha256>`
on PUT compares this token under the activation mutation lock. A mismatch
returns HTTP 409 without changing the file or active profile. Requests without
the header retain unconditional behavior. This is a concurrency check, not
catalog authenticity verification.

`PUT /api/v1/pricing-profile` accepts exactly this JSON document and atomically
activates it after strict validation:

```json
{
  "schema_version": 1,
  "profile_version": "team-budget-2026-10",
  "currency": "JPY",
  "effective_from": "2026-10-01",
  "model_rates": {
    "gpt-5.6-sol": {"input": 8.0, "cached_input": 0.8, "cache_write": 10.0, "output": 40.0}
  }
}
```

All top-level and per-rate keys are required; unknown keys, invalid model IDs,
invalid dates, booleans, negative, non-finite, and non-numeric rates are
rejected with HTTP 422. A failed update leaves both the persisted file and the
active profile unchanged. A successful update re-prices normalized local data
without re-reading source logs and returns the new `snapshot_id`, `pricing`, and
the complete active `profile`. Profile-file activation and snapshot rebuild are
one operation: if rebuild fails, the prior active profile and exact local file
contents are restored. `DELETE /api/v1/pricing-profile` provides the same
rollback behavior while restoring bundled defaults.

`profile_version` must be printable text with no control characters. Profiles
contain at most 128 model entries, and each per-million-token rate is finite,
non-negative, and no more than `1000000000000`. These bounds ensure aggregate
cost values remain JSON-safe for accepted token counters.

The request body is read as at most 1 MiB before JSON parsing; oversized bodies
return HTTP 413, malformed JSON and non-object JSON return HTTP 422. Existing
regular local profile files above this limit are not loaded. Valid loaded files
are forced to owner-only mode; a failed mode change leaves bundled defaults
active.

`effective_from` records the price-table date. The selected active rates apply to
the entire requested snapshot period, including earlier usage.

The delete operation removes the local override and re-prices the current
snapshot using immutable bundled defaults.

## `POST /api/v1/update-check`

The Web dashboard calls this endpoint on explicit user action. It returns `{"status":"current","source":"local-manifest"}` locally. This response does not check remotely for a newer release. Use [Releases](https://github.com/exaedge/Runfacet/releases/latest) to check the latest available release.

## Security headers

- `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'`
- `X-Content-Type-Options: nosniff`
- `Referrer-Policy: no-referrer`
- no wildcard CORS
- reject non-loopback Host and disallowed Origin values
