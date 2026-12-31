![Runfacet — See where your tokens go.](docs/images/header.png)

# Runfacet by ExaEdge

[日本語](README.ja.md)

See where your tokens go.

Runfacet is a native macOS usage dashboard for AI coding agents. Compare
token usage and API-equivalent cost estimates across projects and models
in the full dashboard, and check recent usage at a glance from your menu bar.

Your usage data stays on your Mac. Runfacet collects, analyzes, and displays
it locally. Ordinary usage monitoring needs no external network requests or
cloud service.

Runfacet is an independent project by ExaEdge, with no affiliation,
sponsorship, or endorsement from OpenAI or Anthropic.

Supported agents

- Codex in the ChatGPT desktop app
- Codex CLI
- [Claude Code (preview)](docs/SETUP.md#claude-code)

Using Claude Code? [Tell us on GitHub](https://github.com/exaedge/Runfacet/issues/new) what helped and where the numbers looked off. Please leave out transcripts, logs and email addresses.

[Download for Mac](https://github.com/exaedge/Runfacet/releases/latest) · [Installation guide](docs/SETUP.md#install-the-mac-release)

## What you can do

- **Overview** — Compare token usage and API-equivalent costs over time by
  project, model, or reasoning effort. Explore a busy period as short as
  30 minutes, or look back over the past 72 hours.

  ![Overview usage timeline](docs/images/overview-timeline.png)
- **Activity** — Find peak usage in a time-of-day heatmap and monitor
  Codex usage allowances, remaining percentages, reset times, and available credit
  balance. Optional 15-minute recording builds a history of your allowances.

  <table>
    <tr>
      <th scope="col">Usage heatmap</th>
      <th scope="col">5-hour and weekly limits</th>
    </tr>
    <tr>
      <td width="50%" valign="top"><a href="docs/images/activity-heatmap.png"><img src="docs/images/activity-heatmap.png" alt="Activity heatmap with synthetic data"></a></td>
      <td width="50%" valign="top"><a href="docs/images/activity-usage-limits.png"><img src="docs/images/activity-usage-limits.png" alt="5-hour and weekly allowances with synthetic data"></a></td>
    </tr>
  </table>

- **Conversations** — Investigate individual conversations, including input,
  output, cached and reasoning tokens, estimated cost, and available health
  indicators. With Session logs, explore side chats and subagents.

  ![Conversations table and details](docs/images/conversations.png)
- **Compact** — Check usage at a glance from the macOS menu bar, with a
  one-minute default refresh interval and access to the full dashboard.

Runfacet supports English, Japanese, and Vietnamese on macOS.

## Get started

Runfacet for Mac targets Apple silicon (arm64) with macOS 15 or later. Intel Macs are unsupported.
See [compatibility and verified environments](docs/SETUP.md#compatibility).

Download the macOS ZIP from [Releases](https://github.com/exaedge/Runfacet/releases/latest) and move Runfacet to Applications.
Follow the [installation and setup guide](docs/SETUP.md#install-the-mac-release)
for the first launch, integrity check, and Codex connection.

### Set up Codex Hook

Codex Hook is Runfacet's default usage source. A user-level recording hook
captures new model requests after you review and trust it in Codex. Follow
the [guided Mac setup](docs/SETUP.md#connect-codex). Use only one Runfacet
recording hook per Codex installation.

Session logs are an optional source for earlier usage that remains in local
Codex logs. This reader relies on an unofficial internal format and may
become incomplete or stop working after a Codex update. Use its data at your
own risk. Optional OpenTelemetry metadata can enrich Hook records with
reasoning effort.

## Your data stays local

- Runfacet stores structured usage metadata such as counts, model names, and
  timestamps on your computer. It excludes prompts, responses, reasoning
  text, tool output, shell snapshots, and credentials from its usage storage.
- Session logs are read-only. The Web server listens on loopback only.
  Ordinary usage collection, analysis, and dashboard refresh make no external
  network requests. The optional Codex usage-limit feature uses the local
  Codex CLI and existing sign-in to retrieve allowances, which may involve
  communication with OpenAI. The Mac app contacts GitHub when you check for pricing catalog updates. Automatic checks are off by default.
- Estimated cost represents API-equivalent pricing for tokens with known
  rates. Your subscription charge and actual invoice are separate.
- Project names, task names, and usage patterns can contain sensitive
  information. Keep local databases, logs, and screenshots private when they
  include those details.

Read more in the [privacy and data handling guide](docs/PRIVACY.md).

## Web dashboard

A local, English-language Web dashboard is available as a companion interface
for exploring usage data in your browser. See [Web setup](docs/SETUP.md#web-dashboard)
and the [manual Hook registration example](docs/SETUP.md#manual-codex-hook-registration).

## Documentation

- [Setup and troubleshooting](docs/SETUP.md) · [Product roadmap](docs/PUBLIC_ROADMAP.md) · [Release notes](CHANGELOG.md)
- [Data retention](docs/RECENT_WINDOW.md) · [Pricing](docs/PRICING.md) · [Privacy](docs/PRIVACY.md)
- [Security policy](SECURITY.md) · [Third-party notices](THIRD_PARTY_NOTICES.md)

### For developers

- [Developer guide](docs/development/README.md) · [Contributing](CONTRIBUTING.md)

## License

Runfacet is open-source software licensed under Apache-2.0.
