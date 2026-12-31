"""Read the existing Mac usage-limit history; never contact Codex or collect."""
from datetime import UTC, datetime, timedelta
import json
import math
import os
from pathlib import Path
import re
import stat


SWIFT_EPOCH = datetime(2001, 1, 1, tzinfo=UTC)
MAX_HISTORY_BYTES = 8 * 1024 * 1024
MAX_SAMPLES = 14 * 24 * 4 + 1
INTERVAL = timedelta(minutes=15)
CREDIT_BALANCE = re.compile(r"(?:Unlimited|[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+))")


def default_history_path():
    return Path.home() / "Library/Application Support/Runfacet/Codex Usage Limits/history.json"


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _date(value):
    if _number(value):
        try:
            return SWIFT_EPOCH + timedelta(seconds=value)
        except OverflowError:
            pass
    return None


def _windows(sample):
    windows = sample.get("windows")
    if sample.get("observed") is not True or not isinstance(windows, list):
        return {}
    result = {}
    for window in windows[:64]:
        if not isinstance(window, dict) or not isinstance(window.get("key"), dict):
            continue
        key = window["key"]
        bucket, slot, minutes = key.get("bucket"), key.get("slot"), key.get("minutes")
        remaining = window.get("remaining")
        if (not isinstance(bucket, str) or not 1 <= len(bucket) <= 128 or not bucket.isprintable()
                or slot not in ("primary", "secondary")
                or (minutes is not None and (type(minutes) is not int or not 1 <= minutes <= 20160))
                or not _number(remaining) or not 0 <= remaining <= 100):
            continue
        result[(bucket, slot, minutes)] = (remaining, _date(window.get("reset")))
    return result


def _empty():
    return {"available": False, "updated_at": None, "last_attempt_at": None,
            "stale": False, "windows": [], "credit_balance": None}


def _credit_balance(sample):
    value = sample.get("creditBalance")
    if sample.get("observed") is True and isinstance(value, str) and len(value) <= 64:
        if CREDIT_BALANCE.fullmatch(value):
            return value
    return None


def read_usage_limits(path, now):
    if path is None:
        return _empty()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_size > MAX_HISTORY_BYTES):
                return _empty()
            content = stream.read(MAX_HISTORY_BYTES + 1)
        if len(content) > MAX_HISTORY_BYTES:
            return _empty()
        raw = json.loads(content)
    except (OSError, ValueError):
        return _empty()
    if not isinstance(raw, dict) or not isinstance(raw.get("samples"), list):
        return _empty()
    samples = []
    for sample in raw["samples"][-MAX_SAMPLES:]:
        if not isinstance(sample, dict):
            continue
        when = _date(sample.get("time"))
        if when is None or not now - timedelta(days=14) <= when <= now:
            continue
        samples.append((when, sample.get("observed") is True, _windows(sample),
                        sample.get("planChanged") is True, _credit_balance(sample)))
    samples.sort(key=lambda sample: sample[0])
    if not samples:
        return _empty()
    attempt = samples[-1][0]
    observed = next((sample for sample in reversed(samples) if sample[1]), None)
    if observed is None:
        return {**_empty(), "last_attempt_at": attempt.isoformat()}
    updated, _, current, _, balance = observed
    output = []
    for (bucket, slot, minutes), (remaining, reset) in current.items():
        start = now - timedelta(minutes=min(20160, max(60, minutes or 1440)))
        points, plan_changes = [], []
        previous = None
        missing = False
        segment = 0
        for when, _, windows, plan_changed, _ in samples:
            if when < start:
                continue
            if plan_changed:
                plan_changes.append(when.isoformat())
            value = windows.get((bucket, slot, minutes))
            if value is None and minutes == 10080:
                weekly = [value for key, value in windows.items() if key[0] == bucket and key[2] == minutes]
                if len(weekly) == 1:
                    value = weekly[0]
            if value is None:
                missing = True
                continue
            if previous is not None and (missing or when - previous > INTERVAL * 1.5):
                segment += 1
            points.append({"time": when.isoformat(), "remaining": value[0], "segment": segment})
            previous, missing = when, False
        output.append({"bucket": bucket, "slot": slot, "minutes": minutes,
                       "remaining": remaining, "reset_at": reset.isoformat() if reset else None,
                       "start_at": start.isoformat(), "end_at": now.isoformat(),
                       "points": points, "plan_changes": plan_changes})
    output.sort(key=lambda window: (window["bucket"] != "codex", window["bucket"], window["minutes"] or 0, window["slot"]))
    return {"available": bool(current) or balance is not None, "updated_at": updated.isoformat(),
            "last_attempt_at": attempt.isoformat(),
            "stale": updated < attempt or now - updated > INTERVAL * 1.5,
            "windows": output, "credit_balance": balance}
