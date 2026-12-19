"""Check the packaged helper against the existing Web API and the running Mac app."""

from datetime import UTC, datetime
import json
import os
from pathlib import Path
import plistlib
import runpy
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from agent_usage_insights.app import create_app


def compact_values(snapshot: dict) -> dict:
    stats = snapshot["stats"]
    top_three = sorted(snapshot["breakdown"], key=lambda row: row["tokens"], reverse=True)[:3]
    return {
        "total_tokens": stats["total_tokens"],
        "estimated_cost": stats["estimated_cost"],
        "priced_coverage": snapshot["priced_coverage"],
        "cost_partial": stats["cost_partial"],
        "top_three": [(row["label"], row["tokens"]) for row in top_three],
    }


def main(app: Path) -> None:
    root = app / "Contents/Resources/SyntheticHelper"
    python = root / "python/bin/python3.13"
    script = root / "synthetic_helper.py"
    environment = {"HOME": str(root), "CODEX_HOME": str(root)}
    runtime = [str(python), "-I", "-B"]
    prefix = subprocess.check_output(runtime + ["-c", "import sqlite3, sys; print(sys.prefix)"],
                                     text=True, env=environment, timeout=10).strip()
    assert Path(prefix).resolve() == (root / "python").resolve(), prefix

    snapshot = json.loads(subprocess.check_output(runtime + [str(script), "snapshot"], env=environment, timeout=10))
    with TemporaryDirectory(prefix="aui-synthetic-web-reference-") as directory:
        workspace = Path(directory)
        source = workspace / "sessions"
        fixture = runpy.run_path(str(script))["write_fixture"]
        fixture(source, datetime.now(UTC))
        with patch.dict(os.environ, environment, clear=True):
            web = create_app(usage_source="session-jsonl", database=workspace / "web.sqlite3", source_root=source)
            with TestClient(web, base_url="http://127.0.0.1") as client:
                client.post("/api/v1/refresh").raise_for_status()
                response = client.get("/api/v1/snapshot", params={
                    "period": "3h", "metric": "tokens", "breakdown": "project", "series_breakdown": "project",
                }).raise_for_status()
    values = compact_values(snapshot)
    assert values == compact_values(response.json()), (values, compact_values(response.json()))
    assert values == {
        "total_tokens": 83_500,
        "estimated_cost": 0.0648025,
        "priced_coverage": 55_500 / 83_500,
        "cost_partial": True,
        "top_three": [("Atlas", 40_000), ("Cedar", 28_000), ("Harbor", 14_000)],
    }, values
    print(json.dumps(values), flush=True)

    crash = subprocess.run(runtime + [str(script), "crash"], env=environment,
                           capture_output=True, timeout=10)
    assert crash.returncode == -signal.SIGKILL and not crash.stdout, crash.returncode
    with (app / "Contents/Info.plist").open("rb") as info:
        executable = app / "Contents/MacOS" / plistlib.load(info)["CFBundleExecutable"]
    subprocess.run([str(executable), "--verify-synthetic-helper"], check=True, timeout=20)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Pass the built synthetic .app path")
    main(Path(sys.argv[1]).resolve(strict=True))
