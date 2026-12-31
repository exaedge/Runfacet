"""Offline Claude Code status and telemetry projections. Never persist event bodies."""
from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from contextlib import closing
from hashlib import sha256
import math
from pathlib import Path
import sqlite3

WINDOWS = {"five_hour": ("primary", 300), "seven_day": ("secondary", 10080)}
EFFORTS = {"low", "medium", "high", "xhigh", "max"}


def signal_path(projects: Path) -> Path:
    return projects.parent / "runfacet" / "signals.sqlite3"


def number(value):
    return type(value) in (int, float) and 0 <= value <= 10**15 and math.isfinite(value)


def status_rows(data, now):
    limits = data.get("rate_limits")
    if not isinstance(limits, dict):
        return []
    result = []
    for name, (slot, minutes) in WINDOWS.items():
        item = limits.get(name)
        if not isinstance(item, dict):
            continue
        used, reset = item.get("used_percentage"), item.get("resets_at")
        if number(used) and used <= 100 and number(reset) and now < reset <= now + minutes * 60 + 300:
            result.append((slot, minutes, now, 100 - used, reset))
    return result


def read_saved(path, query, args=()):
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        return []
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.15)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            return db.execute(query, args).fetchall()
    except sqlite3.Error:
        return []


def limits(path, now, accepts=None):
    from .usage_limit_history import INTERVAL, _empty
    result = _empty()
    for slot, minutes in WINDOWS.values():
        end = now.timestamp()
        start = end - minutes * 60
        rows = read_saved(path, """SELECT at, remaining, reset FROM readings
                            WHERE slot=? AND at BETWEEN ? AND ? ORDER BY at""", (slot, start, end))
        # Older readings lack an owner. Only the unassigned view may use them.
        if accepts is None or accepts(None):
            rows = [(*row, None) for row in rows]
        else:
            rows = []
        rows.extend(read_saved(path, """SELECT at,remaining,reset,owner FROM scoped_readings
                           WHERE slot=? AND at BETWEEN ? AND ?""", (slot, start, end)))
        rows = sorted(row[:3] for row in rows if accepts is None or accepts(row[3]))
        if not rows or rows[-1][2] <= end:
            continue
        points = []
        segment = 0
        previous = None
        for at, remaining, reset in rows:
            if previous and (at - previous[0] > INTERVAL.total_seconds() * 1.5 or previous[1] <= at):
                segment += 1
            points.append(dict(time=iso(at), remaining=remaining, segment=segment))
            previous = at, reset
        last = rows[-1]
        result["windows"].append(dict(bucket="Claude Code", slot=slot, minutes=minutes, remaining=last[1],
                                      reset_at=iso(last[2]), start_at=iso(start), end_at=iso(end),
                                      points=points, plan_changes=[]))
        result["available"] = True
        result["updated_at"] = result["last_attempt_at"] = max(result["updated_at"] or "", iso(last[0]))
        result["stale"] |= end - last[0] > INTERVAL.total_seconds() * 1.5
    return result


def iso(epoch):
    return datetime.fromtimestamp(epoch, UTC).isoformat()


def digest(value):
    return sha256(value.encode()).hexdigest()


def otlp_rows(data):
    for resource in data.get("resourceLogs", []):
        for scope in resource.get("scopeLogs", []):
            for event in scope.get("logRecords", []):
                attrs = {a["key"]: a["value"].get("stringValue", a["value"].get("doubleValue", a["value"].get("intValue")))
                         for a in event.get("attributes", []) if a.get("key") in {
                             "event.name", "request_id", "cost_usd", "effort", "success", "session.id"}}
                name = attrs.get("event.name")
                stamp = int(event.get("timeUnixNano", 0))
                if not 0 < stamp < 2**63 or name not in ("api_request", "compaction"):
                    continue
                session = attrs.get("session.id")
                if not isinstance(session, str) or not session:
                    continue
                owner = digest(session)
                if name == "compaction" and str(attrs.get("success")).lower() == "true":
                    yield (digest(f"{owner}:{stamp}:compact"), owner, stamp, name, None, None)
                elif name == "api_request":
                    rid = attrs.get("request_id")
                    if not isinstance(rid, str) or not rid:
                        continue
                    try:
                        cost = float(attrs.get("cost_usd"))
                    except (TypeError, ValueError):
                        cost = None
                    effort = attrs.get("effort")
                    yield (digest(rid), owner, stamp, name, cost if number(cost) else None,
                           effort if effort in EFFORTS else None)


def write(path, *, readings=(), events=(), session_id=None):
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS readings(slot TEXT, minutes INTEGER, at REAL, remaining REAL, reset REAL, PRIMARY KEY(slot, at))")
        db.execute("CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, owner TEXT, stamp INTEGER, kind TEXT, usd REAL, effort TEXT)")
        db.execute("CREATE INDEX IF NOT EXISTS by_time ON events(stamp)")
        db.execute("CREATE TABLE IF NOT EXISTS scoped_readings(slot TEXT, minutes INTEGER, at REAL, remaining REAL, reset REAL, owner TEXT, PRIMARY KEY(owner, slot, at))")
        if isinstance(session_id, str) and 0 < len(session_id) <= 256:
            owner = digest(session_id)
            for row in readings:
                last = db.execute("SELECT at,remaining,reset FROM scoped_readings WHERE owner=? AND slot=? ORDER BY at DESC LIMIT 1", (owner, row[0])).fetchone()
                if not last or row[2] - last[0] >= 900 or last[1:] != row[3:]:
                    db.execute("INSERT OR IGNORE INTO scoped_readings VALUES(?,?,?,?,?,?)", (*row, owner))
            readings = ()
        db.execute("DELETE FROM scoped_readings WHERE at < unixepoch()-14*86400")
        db.execute("DELETE FROM scoped_readings WHERE rowid IN (SELECT rowid FROM scoped_readings ORDER BY at DESC LIMIT -1 OFFSET 50000)")
        for row in readings:
            last = db.execute("SELECT at,remaining,reset FROM readings WHERE slot=? ORDER BY at DESC LIMIT 1", (row[0],)).fetchone()
            if not last or row[2] - last[0] >= 900 or last[1:] != row[3:]:
                db.execute("INSERT OR IGNORE INTO readings VALUES(?,?,?,?,?)", row)
        db.executemany("INSERT OR IGNORE INTO events VALUES(?,?,?,?,?,?)", events)
        db.execute("DELETE FROM readings WHERE at < unixepoch()-14*86400")
        db.execute("DELETE FROM readings WHERE rowid IN (SELECT rowid FROM readings ORDER BY at DESC LIMIT -1 OFFSET 50000)")
        db.execute("DELETE FROM events WHERE stamp < (unixepoch()-91*86400)*1000000000")


def telemetry(path, start, end, accepts=None):
    rows = read_saved(path, "SELECT kind, usd, effort, owner FROM events WHERE stamp > ? AND stamp <= ?",
                      (int(start.timestamp()*1e9), int(end.timestamp()*1e9)))
    rows = [row[:3] for row in rows if accepts is None or accepts(row[3])]
    costs = [cost for kind, cost, _ in rows if kind == "api_request" and number(cost)]
    efforts = Counter(effort for _, _, effort in rows if effort in EFFORTS)
    return dict(requests=sum(kind == "api_request" for kind, _, _ in rows),
                priced=len(costs), estimated_usd=math.fsum(costs) if costs else None,
                compactions=sum(kind == "compaction" for kind, _, _ in rows), effort=dict(efforts))
