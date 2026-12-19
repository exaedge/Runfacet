from contextlib import closing
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sqlite3
import time

from fastapi.testclient import TestClient

from agent_usage_insights.app import create_app


SESSION = Path(__file__).parent / "fixtures/usage-source-preview/session.ndjson"


def wait_for_collection(database: Path, previous: str | None = None) -> tuple[str, str]:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            row = conn.execute("""
                SELECT snapshot_id, (SELECT value FROM health_meta WHERE key='last_collection_at')
                FROM snapshots ORDER BY generated_at DESC LIMIT 1
            """).fetchone()
        if row and row[1] and row[1] != previous:
            return row
        time.sleep(0.01)
    raise AssertionError("background collector did not publish")


def test_background_collection_recovers_without_a_browser(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    database = tmp_path / "usage.sqlite3"
    settings = dict(database=database, source_root=sessions, usage_source="session-jsonl", collection_interval=0.04)
    # First initialize an empty store and stop, as if the service had been quit.
    with TestClient(create_app(**settings), base_url="http://127.0.0.1"):
        empty_id, empty_checked = wait_for_collection(database)

    now = datetime.now(UTC)
    rows = []
    for index, line in enumerate(SESSION.read_text().splitlines()):
        item = json.loads(line)
        item["timestamp"] = (now - timedelta(minutes=20, seconds=-index)).isoformat()
        rows.append(json.dumps(item))
    (sessions / "preview.jsonl").write_text("\n".join(rows))

    with TestClient(create_app(**settings), base_url="http://127.0.0.1") as client:
        # Query only SQLite until the new data is saved. No request wakes the collector.
        current, checked = wait_for_collection(database, empty_checked)
        assert current != empty_id
        assert wait_for_collection(database, checked)[0] == current
        status = client.get("/api/v1/snapshot-status").json()
        assert status["generated_at"]
        usage = client.get("/api/v1/snapshot?period=3h").json()
        assert usage["background_collection"] is True
        assert usage["collection_checked_at"] >= status["collection_checked_at"]
        assert usage["stats"]["total_tokens"] == 220

        hidden = sessions.with_name("offline")
        sessions.rename(hidden)
        assert client.post("/api/v1/refresh").status_code == 503
        preserved = client.get("/api/v1/snapshot-status").json()
        time.sleep(0.12)
        assert client.get("/api/v1/snapshot-status").json() == preserved
        assert client.get("/api/v1/snapshot?period=3h").json()["stats"]["total_tokens"] == 220

        hidden.rename(sessions)
        assert wait_for_collection(database, preserved["collection_checked_at"])[0] == current
        assert client.get("/api/v1/snapshot?period=3h").json()["stats"]["total_tokens"] == 220
