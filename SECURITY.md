# Security policy

## Local application boundary

Runfacet is a local, single-user application. It is not designed for LAN or internet exposure.

- The Web server listens only on `127.0.0.1`.
- Do not place it behind a reverse proxy or expose it through a tunnel.
- Source Codex and Claude Code logs are read-only.
- The application stores normalized usage metadata, not conversation content.
- Ordinary usage collection and analysis are local. The optional Codex usage-limit feature may communicate with OpenAI through the locally signed-in Codex CLI. The Mac app contacts GitHub when you check for pricing catalog updates. Automatic checks are off by default.
- The Web update-check endpoint uses a local response and sends no log-derived data.

## Sensitive data

Local project names, paths, timestamps, conversation IDs, and usage patterns can be sensitive even when message content is excluded. Protect the application database and do not publish it, attach it to issues, or commit it.

Runfacet excludes the following information from its usage data storage and API responses:

- prompt or response text;
- reasoning text;
- tool arguments or output;
- shell snapshots or terminal output;
- authentication tokens, secrets, or environment values;
- unknown record bodies.

## Reporting

Report security findings privately to the ExaEdge maintainer. Do not open a
public issue containing source logs, local paths, credentials, database files,
or raw scanner findings.

Please use GitHub's private vulnerability reporting feature when it is available.

## Supported versions

The [latest release](https://github.com/exaedge/Runfacet/releases/latest) is the supported version.
