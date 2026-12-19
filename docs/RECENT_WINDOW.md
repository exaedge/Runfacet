# Usage data retention

## Retention and source safety

Runfacet keeps a rolling 72 hours of token usage. Codex Hook capture prunes
older records on each successful write and reads at most 50,000 attempts from
the last 72 hours. Session logs remain read-only. Their retention is managed
by Codex.

Expired token usage is removed following a successful collection, including when original logs have not changed. The original source logs and pricing settings are preserved. Some metadata used to recognize sources or prevent duplicate counting may remain longer. Expiry is logical deletion.

The optional [Codex allowance history](SETUP.md#usage-limits-and-activity) on Mac
is stored separately. When recording is enabled, samples are kept for up to
14 days. A change of plan within the same account and workspace preserves
this history; a different account or workspace starts a new history.

## Reading state and performance limits

Before the first result, Web and Mac show a reading indicator. If a refresh
fails, previously loaded data remains available. When using Session logs,
initial scans and changed-file reads parse the complete source file. The Mac
collection process has a 120-second timeout.
