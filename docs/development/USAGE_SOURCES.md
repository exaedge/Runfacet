# Codex usage sources and telemetry

[日本語](USAGE_SOURCES.ja.md)

Runfacet can record new Codex usage through the official Hook and optionally enrich it with OpenTelemetry metadata. The Session logs reader relies on an unofficial format and may stop working after a Codex update. Use data derived from it at your own risk.

## Launch with the official Hook capture

Web defaults to Codex Hook and waits for a capture at
`~/.runfacet-hook/hook.sqlite3` or the path set by `AGENT_USAGE_HOOK_SPOOL`.
An explicit `AGENT_USAGE_SOURCE` overrides the default. Keep `AGENT_USAGE_DB` at the base
database path. For example, start an isolated loopback Web instance on a free
port with the following settings.

```sh
AGENT_USAGE_SOURCE=codex-hook \
AGENT_USAGE_HOOK_SPOOL="/absolute/private/capture/hook.sqlite3" \
AGENT_USAGE_DB="/absolute/private/usage.sqlite3" \
AGENT_USAGE_PORT=8875 agent-usage-insights
```

Use the following collector command with a local `PostModelRequest` sender
that provides the official JSON on stdin. Choose absolute paths in the
sender configuration. Create the capture's parent directory with mode
`0700` first. The CLI creates the database with mode `0600` on the first
valid event and emits no stdout when using `--spool`.

```sh
/absolute/venv/bin/python -m agent_usage_insights.usage_source_preview record-hook \
  --spool "/absolute/private/capture/hook.sqlite3"
```

Register the command once in `$CODEX_HOME/hooks.json` to receive usage
across projects on this Mac. The default location is
`~/.codex/hooks.json`. Review and trust the user-scoped definition in
Codex Desktop Settings → Hooks or with `/hooks` in the CLI. Keep one
Runfacet registration to avoid running both a user hook and a project hook
for the same event. Collection starts when Codex delivers new requests.

The capture keeps normalized attempt metadata and counters. Each new write
prunes records older than 72 hours. Reads are bounded to the last 72 hours
and 50,000 attempts. Replays with identical counts retain their original
receipt time within that window. Conflicting replays fail without changing
the capture. Archived files and backups are subject to their own retention.

Web writes `usage.codex-hook-<capture-key>.recent-72h.sqlite3` and uses
`usage.codex-hook-<capture-key>.pricing-profile.json` for independent prices.
Switching to another capture path creates another store. Refresh reads the Hook capture and available metadata from OpenTelemetry
and the separate Codex title index. Web accepts local OTLP JSON for effort
at `/v1/logs` when Codex is configured to export it. To disable reception,
set `AGENT_USAGE_CODEX_OTEL_INGEST=0`. A failed refresh returns HTTP 503 and leaves any
previously committed snapshot readable. Restart with
`AGENT_USAGE_SOURCE=session-jsonl` to return to the original database and
pricing settings.

For an isolated Native Full build, set `database` to the derived Hook
snapshot database and `pricing_profile` to the separate Hook profile in its
adjacent `read-only-config.json`. Web initially prices with its bundled rates.
To provide a matching file for Native, save the `profile` object returned by
`GET /api/v1/pricing-profile` at the Hook profile path with mode `0600`,
or save that profile through Web. Point Native back to its original pair to
switch back.

The snapshot API reports unknown population coverage. Native Activity leaves
cells without observed usage unknown. Project breakdown uses directory basenames.
Hook conversations appear as independent rows. Session logs can provide
subagent parent links and side-chat labels when explicitly selected.

## Switch between configured sources in Settings

For the local Web dashboard, set `AGENT_USAGE_SELECTABLE_SOURCES=1` to enable
the source picker. The launch setting selects the default. Settings → Data
source changes the source for the
current page. Refresh, diagnostics and pricing follow the selected source.
A page reload uses the configured default. With a background collection
interval configured, only the launch source publishes on a schedule. An
alternate source is read on demand after selection or explicit refresh.

For Native Full Read Only, place a private `read-only-alternate-config.json`
next to the active read-only config. Use the same config format, with the
snapshot and pricing paths of the other source. Both projections must have
saved data. Settings switches after confirming the other source is readable.
Compact and the collector continue using their launch configuration. A
relaunch uses the original Full configuration.

If only the default is configured, Settings displays that source. The option
does not register a Hook or start a collector.

## Compare closed fixture inputs in the terminal

Compare the Session logs and `PostModelRequest` adapters over the same time window.
The preview uses the Runfacet snapshot and bundled pricing calculations with a temporary
database and explicitly selected fixture inputs.

```sh
sessions_dir=$(mktemp -d)
cp tests/fixtures/usage-source-preview/session.ndjson "$sessions_dir/preview.jsonl"
python -m agent_usage_insights.usage_source_preview preview \
  --source session-jsonl --input "$sessions_dir" \
  --start 2026-11-30T12:00:00Z --end 2026-11-30T13:00:00Z

python -m agent_usage_insights.usage_source_preview preview \
  --source codex-hook --input tests/fixtures/usage-source-preview/hook.ndjson \
  --start 2026-11-30T12:00:00Z --end 2026-11-30T13:00:00Z
```

The fixture has 220 tokens in each mode with equal timeline, model and project
breakdowns, five component counters, cache share, priced coverage, and
estimated cost. An unavailable retry remains visible in Hook coverage and adds
no token sample. Two model requests in the same turn remain separate. A replay
of one attempt counts once. A replay with conflicting usage fails validation.

`record-hook` accepts one `PostModelRequest` JSON object on stdin and writes
one NDJSON record to stdout when `--spool` is omitted. With `--spool`, it records directly in the local database. It adds a receipt timestamp in UTC, hashes the local session,
thread and request identifiers, keeps the directory basename for project
comparison, and drops other fields. Keep any captured file in an owner-only
directory. Feed a copy of a closed capture to the preview. The command accepts a
single event of at most 64 KiB. The Hook NDJSON preview reads at most 16 MiB and 50,000 lines.
The CLI reads no transcript referenced by the hook. Runfacet can register its Hook through the Mac app; Codex handles trust approval.

## What the official data covers

| Runfacet area | Official Hook coverage and gaps |
| --- | --- |
| Overview, Activity, Breakdown | Receipt-time buckets, per-request model, the five component counters and reported total. Project is derived from the working-directory basename; identical basenames can group together. Total tokens are input plus output. |
| Estimated cost and cached input share | Same price catalog and observed counters. Unknown prices stay outside priced coverage. Estimates do not express subscription billing. |
| Conversation and task analysis | The referenced hook format includes `thread_id`, `request_id`, `attempt_number`, and request `kind`. Conversations groups captured usage within the selected period and filters under a short pseudonymous thread label. Saved Hook events within retention can be reprojected on the next collection. Effort, display names, chat links, and parent-thread relationships need separate metadata. Request kind alone does not establish feature-wide compaction or response coverage. |
| Completeness | Failed or cancelled attempts can have absent usage. Provider-reported incomplete responses can carry usage. A client/session with no observed hook has unknown coverage. An interval with no event cannot establish zero use when collection may have been off. |
| OpenTelemetry | The official `turn.token_usage` metric has token type and model context but lacks thread and project keys for like-for-like Runfacet grouping. Runfacet can enrich Hook records with reasoning effort from allowlisted local OpenTelemetry events when they can be matched. Hook counts remain the usage source. |

Sources: [Codex 0.172 hook payload](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/hooks/src/events/model_request.rs),
[Codex hooks](https://learn.chatgpt.com/docs/hooks#premodelrequest-and-postmodelrequest),
[Codex OpenTelemetry](https://learn.chatgpt.com/docs/config-file/config-advanced#observability-and-telemetry),
[Codex App Server thread metadata](https://learn.chatgpt.com/docs/app-server).

## Storage and expiry

The Web dashboard uses a derived `<database stem>.recent-72h.sqlite3` database;
the Mac app's managed collection uses `recent-72h.sqlite3`. The configured
pricing profile and any original databases are preserved. On successful
collection, expired normalized token events, Health calls and compactions are
removed when the snapshot is published, even if the source files have not
changed. Small metadata needed to identify sources and avoid duplicate counts
can remain after usage events expire. SQLite expiry is logical deletion.
