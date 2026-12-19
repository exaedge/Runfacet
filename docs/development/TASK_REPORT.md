# Task report CLI

[日本語](TASK_REPORT.ja.md)

`agent-usage-task-report` emits a small, metadata-only JSON report for one
named Codex task. It does not start the dashboard, open SQLite, load pricing,
or send a network request.

This command relies on the unofficial Session logs format. It may stop working if Codex changes the format. Use the resulting data at your own discretion.

## Operator use

Run it from the project environment with a task identifier and the local
Codex session root:

```sh
agent-usage-task-report --task-id TASK_IDENTIFIER --source-root "$HOME/.codex/sessions"
```

The command prioritizes recently modified candidate session files and discovers
the requested task using only bounded `session_meta.id` metadata. It fully
parses only the matching JSONL files, aggregating all files that carry the
requested task ID. If candidate discovery reaches its limit, the report remains
`partial` with the allowlisted `candidate_file_limit` reason. An unknown task emits a
non-content JSON report with `quality.status` set to `not_found` and exits 1.

## Opt-in Health metadata schema v3

The default command provides schema v1, and `--health` provides schema v2.
Use `--health-metadata` for observed record counts, elapsed time from available metadata, and per-field token statistics:

```sh
agent-usage-task-report --health-metadata --task-id TASK_IDENTIFIER --source-root "$HOME/.codex/sessions"
```

The option is mutually exclusive with `--health`. It emits
`agent_usage_insights.task_report.health_metadata`, version 3. Its fixed top-level
fields are `task`, `history_quantity`, `elapsed_time`, `call_usage`, `health`,
`availability`, and `quality`. `health` reuses the existing v2 Health resolver
summary, including the existing compaction shape.

`history_quantity.record_counts` counts allowlisted JSONL envelope occurrences
in matched task files, by record type (`session_meta_records`,
`turn_context_records`, `event_msg_records`, `response_item_records`,
`token_usage_record_records`, `compacted_records`). It does not claim these
record counts equal semantic user/assistant messages or all task turns. The
separate `observed_token_usage_turn_id_count` counts unique valid turn IDs seen
on task-owned usage records. Resumed-file duplicate records count as observed
occurrences; the call metrics below use the strict resolver's deduplicated set.
The `unit`, `source`, `observed_at`, `coverage`, `reasons`, and `limits` fields
make these scope limits explicit. Candidate discovery itself is bounded to 64
records per file and 4096 candidate files; reaching a bound without proving
absence produces partial coverage, not a complete count or not-found result.

`elapsed_time.created_at` is populated only from an explicit, valid
`session_meta.payload.created_at` for the exact task. File mtime, resume time,
and earliest observed event are never promoted to task creation. If creation is
not present or conflicts, `elapsed_seconds` is `null` with a reason. The
`observable_range` reports the earliest and latest valid timestamps observed in
the scanned matching task records and their span; this span is not task age.
Elapsed time is wall-clock duration, not active runtime.

`call_usage` uses explicit `token_usage_record` envelopes and the common strict
Health resolver's owner validation, deduplication, and ordering. It returns the
latest resolved call and up to the latest five resolved calls. Each metric
(`input_tokens`, `cached_input_tokens`, `output_tokens`, and `total_tokens`)
has its own sample size, median, sampled maximum, trend, coverage, and reasons.
`total_tokens` retains the existing definition `input_tokens + output_tokens`;
`cached_input_tokens` is a subset of input. Missing or invalid cached values
remain `null` and lower only that field's coverage. Contradictory cached values
for one response ID make that response identity unresolved in v3. Existing v2
resolution ignores the additive cached field, preserving its prior call set.
With partial or unknown source coverage, median and trend remain unavailable;
`max_sampled` is explicitly limited to the selected sample. If selected call
ordering is ambiguous, v3 does not label one call as latest and does not report
a sampled maximum for that ambiguous window.

The `availability` map provides a compact status for the four requested
indicators:

| Indicator | Evidence | Unknown/partial behavior |
| --- | --- | --- |
| `history_quantity` | Allowlisted envelope occurrences and explicit observed turn IDs in matched local files | Null counts when no matching source is found; limits, owner ambiguity, malformed records, and incomplete discovery are reasons for partial coverage |
| `elapsed_time` | Explicit task `created_at` plus collection observation time; otherwise observed timestamp range | Null creation/elapsed when creation evidence is absent, conflicting, invalid, or after observation |
| `call_usage` | Task-owned completed usage records after strict Health resolution | Per-field nulls/coverage for missing cached values; unresolved identity or ambiguous ordering is not treated as a complete sample |
| `compaction` | Existing strict Health compaction summary | Existing null definitive count and `known_count` lower-bound behavior is retained |

Unknown task returns `quality.status: not_found` and exits 1. A discovery or
record limit is not converted to zero and is reported as partial/unknown with
its reason. The report contains no prompt, response, reasoning, tool output,
credential, or source path.

Complete sanitized v3 output from a synthetic two-call session. The example includes every field and nested field returned by the current implementation; values are illustrative and coverage remains partial when producer coverage is unknown.

```json
{
  "schema": "agent_usage_insights.task_report.health_metadata",
  "version": 3,
  "task": {
    "id": "TASK_IDENTIFIER",
    "observed_at": "2030-01-01T01:00:00Z"
  },
  "history_quantity": {
    "source": "matched local JSONL session envelopes for the exact task id",
    "observed_at": "2030-01-01T01:00:00Z",
    "unit": "allowlisted envelope records per matched file; resumed-file duplicates count as occurrences",
    "record_counts": {
      "session_meta_records": 1,
      "turn_context_records": 1,
      "event_msg_records": 1,
      "response_item_records": 1,
      "token_usage_record_records": 2,
      "compacted_records": 1
    },
    "observed_token_usage_turn_id_count": 2,
    "scanned_record_count": 7,
    "coverage": "complete",
    "reasons": [],
    "limits": {
      "candidate_files": 4096,
      "matched_files": 1,
      "records_per_file": 1000000,
      "characters_per_file": 536870912,
      "line_characters": 16777216,
      "discovery_record_limit_files": 0
    }
  },
  "elapsed_time": {
    "created_at": "2029-12-31T23:00:00Z",
    "creation_source": "session_meta.payload.created_at",
    "source": "explicit matched session metadata plus collection observation clock",
    "observed_at": "2030-01-01T01:00:00Z",
    "elapsed_seconds": 7200,
    "unit": "seconds",
    "elapsed_semantics": "wall_clock_elapsed_not_active_runtime",
    "observable_range": {
      "first_record_at": "2030-01-01T00:00:00Z",
      "last_record_at": "2030-01-01T00:08:00Z",
      "span_seconds": 480,
      "unit": "seconds between earliest and latest valid timestamps in scanned task records"
    },
    "coverage": "complete",
    "reasons": [],
    "limits": {
      "candidate_files": 4096,
      "matched_files": 1,
      "records_per_file": 1000000,
      "characters_per_file": 536870912,
      "line_characters": 16777216,
      "discovery_record_limit_files": 0
    }
  },
  "call_usage": {
    "source": "task-owned token_usage_record envelopes resolved by the shared strict Health resolver",
    "observed_at": "2030-01-01T01:00:00Z",
    "unit": "tokens per completed call; cached_input_tokens is a subset of input_tokens",
    "latest_completed_call": {
      "observed_at": "2030-01-01T00:03:00Z",
      "input_tokens": 20,
      "cached_input_tokens": 2,
      "output_tokens": 2,
      "total_tokens": 22
    },
    "recent_completed_calls": {
      "call_sample_size": 2,
      "window_limit": 5,
      "window": "latest strictly ordered and deduplicated completed calls",
      "metrics": {
        "input_tokens": {
          "sample_size": 2,
          "median": null,
          "max_sampled": 20,
          "trend": "insufficient_data",
          "coverage": "partial",
          "reasons": [
            "producer_coverage_unknown"
          ]
        },
        "cached_input_tokens": {
          "sample_size": 2,
          "median": null,
          "max_sampled": 2,
          "trend": "insufficient_data",
          "coverage": "partial",
          "reasons": [
            "producer_coverage_unknown"
          ]
        },
        "output_tokens": {
          "sample_size": 2,
          "median": null,
          "max_sampled": 2,
          "trend": "insufficient_data",
          "coverage": "partial",
          "reasons": [
            "producer_coverage_unknown"
          ]
        },
        "total_tokens": {
          "sample_size": 2,
          "median": null,
          "max_sampled": 22,
          "trend": "insufficient_data",
          "coverage": "partial",
          "reasons": [
            "producer_coverage_unknown"
          ]
        }
      }
    },
    "coverage": "partial",
    "reasons": [
      "producer_coverage_unknown"
    ],
    "limits": {
      "candidate_files": 4096,
      "discovery_records_per_file": 64,
      "session_records": 1000000,
      "session_chars": 536870912,
      "recent_calls": 5,
      "candidate_files_scanned": 1,
      "matched_sessions": 1,
      "discovery_record_limit_files": 0
    }
  },
  "health": {
    "version": 1,
    "collected_at": "2030-01-01T01:00:00Z",
    "history_scope": "locally_observed_history",
    "recent_calls": {
      "sample_size": 2,
      "median_total_tokens": null,
      "trend": "insufficient_data",
      "latest_call_at": "2030-01-01T00:03:00Z",
      "coverage": "partial",
      "reasons": [
        "producer_coverage_unknown"
      ],
      "crosses_compaction_boundary": null
    },
    "compaction": {
      "count": null,
      "known_count": 1,
      "latest_at": null,
      "coverage": "partial",
      "reasons": [
        "producer_coverage_unknown"
      ]
    }
  },
  "availability": {
    "history_quantity": {
      "coverage": "complete",
      "reasons": []
    },
    "elapsed_time": {
      "coverage": "complete",
      "reasons": []
    },
    "call_usage": {
      "coverage": "partial",
      "reasons": [
        "producer_coverage_unknown"
      ]
    },
    "compaction": {
      "coverage": "partial",
      "reasons": [
        "producer_coverage_unknown"
      ]
    }
  },
  "quality": {
    "status": "partial",
    "collection_limits": {
      "candidate_files": 4096,
      "discovery_records_per_file": 64,
      "session_records": 1000000,
      "session_chars": 536870912,
      "recent_calls": 5,
      "candidate_files_scanned": 1,
      "matched_sessions": 1,
      "discovery_record_limit_files": 0
    }
  }
}
```

The fixed report shape is:

```json
{
  "schema": "agent_usage_insights.task_report",
  "version": 1,
  "task": {
    "id": "TASK_IDENTIFIER",
    "observed_at": "ISO-8601 timestamp",
    "model": "string or null",
    "reasoning": "string or null"
  },
  "latest_completed_call": {
    "input_tokens": "integer or null",
    "cached_input_tokens": "integer or null",
    "output_tokens": "integer or null",
    "total_tokens": "integer or null"
  },
  "recent_completed_calls": {
    "sample_size": "integer",
    "median_total_tokens": "number or null",
    "max_total_tokens": "integer or null",
    "trend": "up, down, flat, or insufficient_data"
  },
  "compaction": {"count": "integer", "latest_at": "ISO-8601 timestamp or null"},
  "quality": {
    "status": "complete, partial, missing, or not_found",
    "reasons": ["allowlisted quality reason"],
    "collection_limits": {"bounded numeric limits": "..."}
  }
}
```

Absent model, reasoning, call, or compaction values are represented by
`null`; no value is inferred from a prompt, response, reasoning block, tool
output, shell snapshot, path, credential, or dashboard snapshot. Recent-call
statistics use at most the latest five token-count points. The report is
read-only and provides usage and Health metadata for one task.

## Opt-in Conversation Health schema v2

See [Conversation Health in the API reference](API_CONTRACT.md#conversation-health).

The default command above always emits the fixed schema v1 report. To request
the separate Conversation Health report, pass `--health` explicitly:

```sh
agent-usage-task-report --health --task-id TASK_IDENTIFIER --source-root "$HOME/.codex/sessions"
```

This mode does not change v1 fields or values. It uses explicit completed
`token_usage_record` envelopes and the shared Health resolver. Legacy
`event_msg.token_count` summaries alone are not eligible calls. The additive
v2 shape is:

```json
{
  "schema": "agent_usage_insights.task_report.health",
  "version": 2,
  "task": {"id": "TASK_IDENTIFIER", "observed_at": "ISO-8601 timestamp"},
  "health": {
    "version": 1,
    "collected_at": "ISO-8601 timestamp or null",
    "history_scope": "locally_observed_history",
    "recent_calls": {
      "sample_size": "integer",
      "median_total_tokens": "number or null",
      "trend": "up, down, flat, or insufficient_data",
      "latest_call_at": "ISO-8601 timestamp or null",
      "coverage": "complete, partial, or unknown",
      "reasons": ["allowlisted reason"],
      "crosses_compaction_boundary": "boolean or null"
    },
    "compaction": {
      "count": "integer or null",
      "known_count": "integer lower bound",
      "latest_at": "ISO-8601 timestamp or null",
      "coverage": "complete, partial, or unknown",
      "reasons": ["allowlisted reason"]
    }
  },
  "quality": {"status": "complete, partial, or unknown", "collection_limits": {}}
}
```

`--health` is bounded by the same candidate-file, record, line, session-size,
and five-call limits as the v1 collector. It reads only allowlisted identifiers,
timestamps, token counts, and compaction markers; it opens no SQLite database,
server, frontend, pricing profile, or network connection. Source paths, response
IDs, marker bodies, prompts, responses, reasoning, tool output, and credentials
are excluded from the v2 report. Partial or unknown call coverage returns a
null median and `insufficient_data` trend. Partial or unknown compaction
coverage returns a null definitive count; `known_count` is an observed lower
bound and is not presented as complete history. Best-effort producer records
do not by themselves establish complete source coverage.
