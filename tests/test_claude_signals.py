import time
from datetime import UTC, datetime, timedelta

from agent_usage_insights.claude_signals import limits, otlp_rows, read_saved, status_rows, telemetry, write


def test_optional_windows_and_missing_samples(tmp_path):
    file = tmp_path / "signals.sqlite3"
    file.touch(mode=0o600)
    now = datetime.now(UTC)
    at = int(now.timestamp())
    assert not status_rows({}, at)
    assert not limits(file, now)["available"]
    event = {"rate_limits": {"five_hour": {"used_percentage": 19, "resets_at": at + 300},
                             "seven_day": {"used_percentage": True, "resets_at": at + 400}}}
    write(file, readings=status_rows(event, at-1800))
    event["rate_limits"]["five_hour"]["used_percentage"] = 20
    write(file, readings=status_rows(event, at))
    result = limits(file, now)
    assert len(result["windows"]) == 1
    window = result["windows"][0]
    assert window["remaining"] == 80
    assert [x["segment"] for x in window["points"]] == [0, 1]
    assert not limits(file, now + timedelta(minutes=6))["available"]


def test_local_otlp_redaction_and_retries(tmp_path):
    file = tmp_path / "signals.sqlite3"
    file.touch(mode=0o600)
    def record(**fields):
        return {"timeUnixNano": str(time.time_ns()), "body": {"stringValue": "private-canary"},
                "attributes": [{"key": k, "value": {"stringValue": v}}
                               for k, v in {"session.id": "private-canary", **fields}.items()]}
    events = [record(**{"event.name": "api_request"}, request_id="private-canary", effort="medium", cost_usd="0.07"),
              record(**{"event.name": "compaction"}, success="true"),
              record(**{"event.name": "compaction"}, success="false"),
              record(**{"event.name": "api_request"}, request_id="other", effort="private-canary")]
    data = {"resourceLogs": [{"scopeLogs": [{"logRecords": events * 2}]}]}
    write(file, events=otlp_rows(data))
    now = datetime.now(UTC)
    assert telemetry(file, now - timedelta(minutes=5), now) == dict(
        requests=2, priced=1, estimated_usd=0.07, compactions=1, effort={"medium": 1})
    assert b"private-canary" not in file.read_bytes()
    file.chmod(0o644)
    assert not read_saved(file, "SELECT * FROM events")
