#!/usr/bin/env sh
# Prepare and run Runfacet locally from a clean clone.
set -eu

repository_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repository_root"

command -v uv >/dev/null 2>&1 || {
  echo "uv is required. Install it from https://docs.astral.sh/uv/" >&2
  exit 1
}
command -v pnpm >/dev/null 2>&1 || {
  echo "pnpm 10 is required. Enable it with Corepack, then retry." >&2
  exit 1
}

uv sync --extra dev --frozen
pnpm install --frozen-lockfile
pnpm build

echo "Starting Runfacet at http://127.0.0.1:${AGENT_USAGE_PORT:-8765}"
echo "The server is fixed to loopback; no network host override is supported."
exec uv run --no-sync agent-usage-insights
