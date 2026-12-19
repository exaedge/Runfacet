"""Rolling 72-hour derived storage, kept separate from legacy databases."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from .store import UsageStore
from .token_cache import instant

RETENTION_HOURS = 72
RECENT_PERIODS = {"30m", "1h", "3h", "12h", "24h", "3d"}


def recent_database(legacy: Path) -> Path:
    return legacy.with_name(legacy.stem + ".recent-72h" + legacy.suffix)


def validate_range(period, start, end, now):
    if period not in RECENT_PERIODS:
        raise ValueError("supported periods are 30m, 1h, 3h, 12h, 24h and 3d")
    if start or end:
        first = instant(start) if isinstance(start, str) else None
        last = instant(end) if isinstance(end, str) else None
        if first is None or last is None or not now - timedelta(hours=72) <= first < last <= now:
            raise ValueError("custom range must be within the last 72 hours")


class RecentUsageStore(UsageStore):
    """Prune normalized events atomically before publishing each snapshot.

    Small source/owner metadata survives expiry so unchanged sources stay cached
    and parent/subagent relationships do not disappear at the retention boundary.
    Future events are retained but excluded by query evaluation until due.
    """
    retention_hours = RETENTION_HOURS

    def initialize(self):
        super().initialize()
        with self.connect() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS recent_signatures (source_key TEXT PRIMARY KEY, signature TEXT NOT NULL)")
            conn.commit()

    @staticmethod
    def _signature(info):
        return f"{info.st_dev}:{info.st_ino}:{info.st_ctime_ns}"

    def source_is_current(self, key, info):
        with self.connect() as conn:
            row = conn.execute("SELECT signature FROM recent_signatures WHERE source_key=?", (key,)).fetchone()
            clock = conn.execute("SELECT value FROM health_meta WHERE key='retention_clock'").fetchone()
        if clock and (previous := instant(clock[0])) is not None and datetime.now(UTC) < previous:
            return False
        return bool(row and row[0] == self._signature(info) and super().source_is_current(key, info))

    @staticmethod
    def _upsert(conn, usage, info):
        UsageStore._upsert(conn, usage, info)
        conn.execute("INSERT OR REPLACE INTO recent_signatures VALUES(?,?)", (usage.source_key, RecentUsageStore._signature(info)))

    @staticmethod
    def _upsert_health(conn, source, info, source_path):
        UsageStore._upsert_health(conn, source, info, source_path)
        conn.execute("INSERT OR REPLACE INTO recent_signatures VALUES(?,?)", (source.source_key, RecentUsageStore._signature(info)))

    def _commit_snapshot(self, conn, builder, price_table_version):
        now = datetime.now(UTC)
        cutoff = now - timedelta(hours=RETENTION_HOURS)
        for table in ("token_snapshots", "health_call_occurrences", "health_compaction_occurrences"):
            expired = [(rowid,) for rowid, when in conn.execute(f"SELECT rowid,observed_at FROM {table}")
                       if (observed := instant(when)) is None or observed < cutoff]
            conn.executemany(f"DELETE FROM {table} WHERE rowid=?", expired)
        # Lifetime scalar counters remain solely for canonical-source selection.
        # Replacing them with window totals would select a different resume file.
        conn.execute("INSERT OR REPLACE INTO health_meta VALUES('retention_clock',?)", (now.isoformat(),))
        conn.execute("DELETE FROM recent_signatures WHERE source_key NOT IN (SELECT source_key FROM files)")
        def bounded_builder(connection, rows):
            payload, timeline = builder(connection, rows)
            payload["retention_hours"] = RETENTION_HOURS
            return payload, timeline
        return super()._commit_snapshot(conn, bounded_builder, price_table_version)
