# Runfacet contributor instructions

[日本語](AGENTS.ja.md)

- Use synthetic fixtures only. Never commit local logs, conversation contents, secrets, or generated local databases.
- Keep source-log access read-only and the Web server bound to loopback.
- Preserve user selections and loaded content during refresh.
- Update dependency and license notices when dependencies change.
- Follow [frontend standards](docs/development/frontend-standards.md) and run the applicable checks in the [developer guide](docs/development/README.md#development-checks).
