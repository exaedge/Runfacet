# Privacy boundary

## Read

Claude Code (preview) reads usage from local session logs. The account picker may display your email and organization from `~/.claude.json`. Check those labels before sharing screenshots.

The default Codex Hook receives `PostModelRequest` events. Runfacet keeps the receipt time, request kind and status, model, token counters, project folder basename and hashed identifiers needed to group recorded usage. Optional local OpenTelemetry supplies reasoning effort when matching evidence is available.

The optional Session logs adapter reads local session JSONL files in read-only mode. It accepts only known `session_meta`, `turn_context`, and token-count, token-usage and compaction event envelopes. It accepts only the identifiers, project display name, model, allowlisted `model_provider` value, reasoning effort, timestamps, token counters, and compaction metadata required by the dashboard and conversation health. Unknown provider strings are discarded. The provider label is not treated as proof of a local or hosted execution endpoint.

For conversation identity, it also reads only the bounded user-visible task
`name`, explicit thread-to-project assignment, and project name from local
Codex state. It does not read prompt-derived title, preview, first-message, or
metadata blob fields.
For sub-agent identification it accepts only explicit spawn metadata: bounded
nickname, workstream slug, parent thread ID, and depth. It does not derive
labels from delegated prompts or agent messages.

## Stored

- local source-path fingerprint and file modification checkpoint;
- normalized conversation and thread identifiers;
- bounded task name and project display name; the full source path remains in
  the owner-only local database and never enters the API;
- model, allowlisted provider label, reasoning effort, and timestamps;
- sub-agent kind, nickname, workstream, parent thread ID, and depth when present;
- cumulative token snapshots and derived deltas;
- compatibility and data-quality findings.

The optional Mac allowance history stores observation timestamps, remaining allowance, reset times, and hashed account/workspace identifiers and plan fingerprints used to group observations and detect plan changes.

The SQLite database and checkpoint files use user-only permissions.

## Excluded

- prompts and assistant responses;
- reasoning summaries or encrypted reasoning content;
- tool calls, tool output, patches, and shell snapshots;
- credentials, environment variables, and authentication state;
- unrecognized payload bodies.

Unknown record shapes are classified without storing their content.

Known JSONL records are read with a 16 MiB per-line bound. A record beyond that
bound is skipped and represented only by an allowlisted reason, numeric limit,
occurrence count, basename, line number, and timestamp; its content is not
stored or returned.

## Network

Ordinary usage recording, analysis and dashboard refresh make no external requests. The Web dashboard update-check endpoint responds locally. The optional Mac allowance feature uses the local Codex CLI and its existing sign-in to request allowance and credit information; that operation may communicate with OpenAI. The Mac app contacts GitHub when you check for pricing catalog updates. Automatic checks are off by default.

## Cost estimates

Cost is an API-equivalent estimate based on a versioned price table. It is not an OpenAI or Anthropic invoice and does not represent ChatGPT or Codex subscription usage.

<a name="public-issue-and-release-boundary"></a>

## Public bug reports

Project names, paths, timestamps, conversation identifiers, task names, and
usage patterns remain sensitive metadata even though conversation content is
excluded. Do not attach local databases, source logs, exported snapshots,
or raw audit findings to public issues. Use synthetic reproduction data or screenshots with sensitive information removed when reporting bugs publicly.
