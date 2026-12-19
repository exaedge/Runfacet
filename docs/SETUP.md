# Set up Runfacet

[Back to Runfacet](../README.md) · [日本語](SETUP.ja.md)

Runfacet works with a local Codex installation. The native Mac app provides
menu-bar access and Codex allowance history. A local Web dashboard is also
available as a companion interface. Both can read the same compatible Hook capture.

## Mac app

### Compatibility

| Item | Status |
| --- | --- |
| Target operating system | macOS 15 or later |
| Supported Macs | Apple silicon (arm64) |
| Verified environments | macOS 27.2, macOS 27.3 |
| Other macOS versions within the target range | Unverified |
| Intel Mac (x86_64) | Unsupported |

### Requirements

- An Apple silicon Mac running macOS 15 or later.
- Codex in the ChatGPT desktop app or Codex CLI with support for the `PostModelRequest` hook.
  Complete Codex's initial setup and sign in before connecting Runfacet.

The Mac release includes its Python interpreter and local usage helpers. To
build from source, see the [developer guide](development/README.md#build-from-source).

### Install the Mac release

1. Open the repository’s [Releases page](https://github.com/exaedge/Runfacet/releases/latest) and download the Apple silicon ZIP (`Runfacet-*-macos-arm64.zip`) and its matching `.sha256` file.
2. In Terminal, from a directory containing the downloaded ZIP and its matching checksum, run `shasum -a 256 -c Runfacet-*-macos-arm64.zip.sha256`. Confirm that the result is `OK`.
3. Double-click the ZIP to extract `Runfacet.app`, then drag it to Applications in Finder.
4. Open Runfacet from Applications. Its icon appears in the macOS menu bar. The app bundles Python, so a separate Python installation, Xcode, and Node.js are unnecessary.
5. Continue with [Connect Codex](#connect-codex).

The Mac release uses an ad hoc code signature required for native Apple silicon executables. It has no Developer ID signature or Apple notarization. If macOS refuses the first launch, verify the origin and checksum, then consult Apple's [instructions for opening an unnotarized app](https://support.apple.com/en-us/102445). On a trusted download, you can approve the individual app in System Settings → Privacy & Security after attempting to open it. Managed Macs may prohibit this. Do not change global Gatekeeper settings.

An ad hoc release may require renewed approval after updating the app. Background usage-limit collection also depends on the system's acceptance of the new app's background registration. Verify the next recorded reading after an update.

### Connect Codex

1. Click the Runfacet menu-bar icon and select Open Full View. In Overview,
   select Connect Codex, review the recording path and choose Add Runfacet
   hook.
2. In the ChatGPT desktop app, open Codex Settings → Hooks, review and trust Record Runfacet
   usage. In Codex CLI, use `/hooks` to review and trust the same user hook.
3. Complete a request in a local Codex chat. Return to Overview and choose
   a recent period such as 30m or 3h. The first successful capture is shown
   as First usage recorded.
4. Check the model, timestamp, and token counts in Runfacet. Use Refresh if
   necessary. Select Open Full View or use Compact for a quick check later.

Runfacet's managed setup stores the capture under
`~/Library/Application Support/Runfacet/Managed Codex/hook.sqlite3`.
If a Runfacet hook is already registered manually, review the existing
configuration before attempting to add a second one. The managed setup
preserves other Codex hooks.

### Usage limits and Activity

In Full View, open Activity. Codex Usage Limits uses a supported local Codex
CLI with an existing ChatGPT sign-in. If the allowance data is unavailable,
install or update the Codex CLI, sign in, and use Refresh.

Use Enable 15-minute history to record allowance readings in the background.
If macOS requests approval, open Login Items in System Settings and allow
Runfacet's background recording. The history records available readings over
time; there may be gaps when collection cannot run. The weekly chart retains
history when a plan changes within the same account and workspace, and marks
the first detected change. Select Stop recording to turn off background
history. The history feature depends on macOS accepting the app's signing
identity and background registration.

Compact refresh is set to one minute by default and can be changed by
right-clicking Refresh. Full View provides additional period, interval and
filter controls. Use Settings → Display → Language to choose English,
Japanese, Vietnamese, or the system language.

## Web dashboard

### Requirements

- Python 3.11 or later and [uv](https://docs.astral.sh/uv/).
- Node.js 22.12 or later and [pnpm](https://pnpm.io/installation). Use the version specified in [package.json](../package.json).
- A local Codex installation supporting the recording hook, or local Session
  logs if you choose that optional source.

Clone this repository using GitHub's Code menu, then open a terminal in the
checkout. To prepare the pinned Python environment and register a Hook, use
the steps below before starting the dashboard.

### Manual Codex Hook registration

Runfacet uses Codex's user-scoped `PostModelRequest` hook. If you already
connected the Mac app, skip the following registration and use its capture
path when starting Web.

1. From the checkout, install the recorder and create a private capture
   directory outside the repository.

   ```sh
   uv sync --extra dev --frozen
   mkdir -p -m 700 "$HOME/.runfacet-hook"
   ```

2. Open `~/.codex/hooks.json` (or `$CODEX_HOME/hooks.json` if you have set
   `CODEX_HOME`). The following is an example for a fresh file. Substitute
   the real absolute paths to the checkout's `.venv/bin/python` and your
   capture file. If the file already contains hooks, merge only the new
   group into its `PostModelRequest` array, preserving the other definitions.

   ```json
   {
     "hooks": {
       "PostModelRequest": [
         {
           "hooks": [
             {
               "type": "command",
               "command": "'/absolute/path/to/runfacet/.venv/bin/python' -I -m agent_usage_insights.usage_source_preview record-hook --spool '/absolute/path/to/.runfacet-hook/hook.sqlite3'",
               "timeout": 3,
               "statusMessage": "Record Runfacet usage"
             }
           ]
         }
       ]
     }
   }
   ```

3. Review and trust Record Runfacet usage in Codex Desktop under
   Settings → Hooks, or with `/hooks` in Codex CLI.
4. Complete a request in a local Codex chat. The first accepted event
   creates the local SQLite capture. See the
   [official Codex Hooks guide](https://learn.chatgpt.com/docs/hooks) for
   registration format and trust behavior.

### Start the dashboard

From the repository root:

```sh
./scripts/run-local.sh
```

The script installs the locked dependencies, builds the frontend, and starts
the local Web server. Open [http://127.0.0.1:8765](http://127.0.0.1:8765)
when using the default port. Runfacet defaults to Codex Hook and the capture
at `~/.runfacet-hook/hook.sqlite3`. If you use the Mac app's managed capture,
or a different capture location, specify that path at startup.

```sh
AGENT_USAGE_HOOK_SPOOL="$HOME/Library/Application Support/Runfacet/Managed Codex/hook.sqlite3" \
  ./scripts/run-local.sh
```

If you set `AGENT_USAGE_PORT`, use the same port in the browser. The server
listens on loopback. In Overview, choose 3h and check for the new usage.
Use Ctrl-C in the terminal when you want to stop the Web server. Stopping
the Web server does not remove or disable the Codex recording hook.

### Optional source selection

Session logs can show earlier usage still present in the local Codex logs.
The Session logs reader is unofficial and a Codex update may affect its
ability to read records. Use its data at your own risk.

To allow source selection in Web Settings → Data source, start the
dashboard with:

```sh
AGENT_USAGE_SELECTABLE_SOURCES=1 ./scripts/run-local.sh
```

To start directly with Session logs instead:

```sh
AGENT_USAGE_SOURCE=session-jsonl ./scripts/run-local.sh
```

The default Session logs directory is `~/.codex/sessions`. Use
`CODEX_SESSIONS_DIR` to specify an alternate directory. On Mac, Session
logs require a compatible saved snapshot and configuration. The
[Native read-only source setup](development/USAGE_SOURCES.md#switch-between-configured-sources-in-settings)
describes this separate configuration. Keep derived data and original logs
in separate locations.

## Optional OpenTelemetry metadata

Codex Hook supplies usage counters. Runfacet can also match bounded local
OpenTelemetry metadata from Codex to Hook records, including reasoning
effort. Unmatched, conflicting or missing metadata is displayed as Unknown.

For Web, configure a Codex OTLP logs exporter to the local server's
`/v1/logs` endpoint (by default `http://127.0.0.1:8765/v1/logs`).
The local receiver is enabled for the Hook source by default.
To disable it, set `AGENT_USAGE_CODEX_OTEL_INGEST=0` at startup.

For the manual Hook command above, adding `--capture-turn-id` retains a
hashed turn identifier for matching. Review the revised hook in Codex before
trusting it again. A supported local OTLP JSON Lines export can instead
be supplied via `AGENT_USAGE_CODEX_OTEL_LOG` in the collector's environment.
See the [usage source and telemetry setup](development/USAGE_SOURCES.md)
for details. Keep exporters local and limit telemetry to usage metadata.

## Updating or reinstalling the Mac app

Quit Runfacet, replace `Runfacet.app` in Applications, and open the new copy.
Keep the existing app location so the registered Hook's command remains valid.
If the app's location or recording command changes, reconnect Runfacet and
review Hook trust again in Codex. Check Activity to confirm background history
is still enabled and verify that the next reading is collected.

The app stores its managed usage outside the app bundle in
`~/Library/Application Support/Runfacet/Managed Codex`. Usage-limit history is
stored separately under `~/Library/Application Support/Runfacet/Codex Usage Limits`.
Replacing the app bundle preserves these files. If you uninstall first, choose
to keep data and settings when offered by Prepare to Uninstall.

- Codex Hook can reload retained capture data (up to 72 hours and 50,000 attempts). It cannot recreate requests that were never captured or have been deleted.
- Session logs can be read again if the original local files remain available and their format is supported. The recent view covers up to 72 hours.
- Usage-limit history depends on previously recorded samples. It cannot reconstruct historical allowance readings from Codex on demand.

## Managing local data

- Codex Hook starts collecting new requests after trust approval. Its capture
  retains up to 72 hours and 50,000 attempts. Session logs and allowance
  history have separate storage and retention.
- The Web server writes a derived database and pricing profile. Set
  `AGENT_USAGE_DB` to a base database path outside the checkout if you
  prefer a different location. Use `AGENT_USAGE_PRICING_PROFILE` for a
  custom Session logs pricing profile.
- On Mac, if Settings → Data & Privacy offers Disconnect Codex or Delete
  Saved Usage, use those controls to manage the app-owned capture. For
  manual setup, remove only the Runfacet recording group from your Codex
  user hooks file to stop recording. Leave other hooks in place.
- Before uninstalling Mac Runfacet, stop usage-limit recording in Activity.
  Use Prepare to Uninstall if it is offered, or remove the manual recorder
  entry. Quit and move the app to Trash. Existing manual capture files can
  be retained for later use.
- Original Codex chats and Session logs are separate from Runfacet-managed
  records. See the [data and privacy boundary](PRIVACY.md).

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Waiting for usage or empty Overview | In Codex, review Hook trust, complete a new request in a local chat, and select a period including the request. |
| Hook is missing | Check the Codex user hooks file and its command paths. Reopen Codex and review Hooks. |
| Two Runfacet recording entries | Check the existing managed or manual registration and keep one recorder. |
| Web shows sample data or cannot connect | Check that the local server is running, its port matches the address, and the configured capture is available. |
| Missing Effort | Check the optional OpenTelemetry configuration. Effort is Unknown when matching evidence is unavailable. |
| Usage limits unavailable | Check the supported Codex CLI and ChatGPT sign-in. For background recording, check Runfacet's Login Items approval. |
| Session logs data is incomplete | The unofficial source depends on Codex's log format and available local history. Switch to Codex Hook for newly recorded usage. |
| Estimated cost differs from billing | Runfacet uses API-equivalent rates and priced-token coverage. Subscription charges and invoices are separate. |
