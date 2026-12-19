"""Private watchdog cache: hashed file keys and bounded normalized token points.

No source paths, chat identifiers, prompts, or Health records are persisted.
Changed files are parsed in full; unchanged files still expire as time advances.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import stat

from . import adapter


def instant(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


class TokenCache:
    def __init__(self, conn: sqlite3.Connection, root: Path, now: datetime):
        self.conn, self.root, self.now = conn, root, now
        self.cutoff = now - timedelta(hours=72)
        self.active: set[str] = set()
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS files (key TEXT PRIMARY KEY, signature TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS points (
                key TEXT NOT NULL, observed_at TEXT NOT NULL, tokens TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS points_key ON points(key);
        """)
        version = json.dumps([2, adapter.MAX_JSONL_LINE_CHARS, adapter.MAX_SESSION_CHARS,
                              adapter.MAX_SESSION_RECORDS, adapter.MAX_TOKEN_POINTS])
        previous = dict(conn.execute("SELECT key,value FROM meta"))
        # A backward clock jump can bring already-pruned points into scope.
        if previous.get("version") != version or (previous.get("now") and
                (old := instant(previous["now"])) is not None and now < old):
            conn.execute("DELETE FROM files")
            conn.execute("DELETE FROM points")
        conn.execute("INSERT OR REPLACE INTO meta VALUES('version',?)", (version,))

    @staticmethod
    def signature(info: os.stat_result) -> str:
        return json.dumps([info.st_dev, info.st_ino, info.st_size,
                           info.st_mtime_ns, info.st_ctime_ns])

    def read(self, path: Path, parser):
        key = adapter.source_key(path, source_root=self.root)
        if key is None:
            return ()
        try:
            info = path.stat(follow_symlinks=False)
        except OSError:
            return ()
        if not stat.S_ISREG(info.st_mode):
            return ()
        self.active.add(key)
        signature = self.signature(info)
        row = self.conn.execute("SELECT signature FROM files WHERE key=?", (key,)).fetchone()
        if row is None or row[0] != signature:
            parsed = parser(path, source_root=self.root)
            try:
                after = path.stat(follow_symlinks=False)
            except OSError:
                after = None
            if after is None or self.signature(after) != signature:
                # Match the existing reader's best-effort evaluation, but never
                # trust a signature for a file modified during the read.
                self.conn.execute("DELETE FROM files WHERE key=?", (key,))
                self.conn.execute("DELETE FROM points WHERE key=?", (key,))
                return tuple((point.observed_at, point.total_tokens) for point in parsed.points) if parsed else ()
            self.conn.execute("DELETE FROM points WHERE key=?", (key,))
            if parsed is not None:
                values = [(key, point.observed_at, str(point.total_tokens)) for point in parsed.points
                          if (observed := instant(point.observed_at)) is not None
                          and observed >= self.cutoff]
                self.conn.executemany("INSERT INTO points VALUES(?,?,?)", values)
            # Failed reads must be retried, never cached as an unchanged empty file.
            if parsed is not None:
                self.conn.execute("INSERT OR REPLACE INTO files VALUES(?,?)", (key, signature))
            else:
                self.conn.execute("DELETE FROM files WHERE key=?", (key,))
        return tuple((when, int(total)) for when, total in self.conn.execute(
            "SELECT observed_at,tokens FROM points WHERE key=?", (key,))
            if (observed := instant(when)) is not None and observed >= self.cutoff)

    def finish(self):
        stale = {row[0] for row in self.conn.execute("SELECT key FROM files")} - self.active
        for key in stale:
            self.conn.execute("DELETE FROM points WHERE key=?", (key,))
            self.conn.execute("DELETE FROM files WHERE key=?", (key,))
        # UTC-normalize comparisons in Python; source timestamps may use offsets.
        expired = [(rowid,) for rowid, when in self.conn.execute("SELECT rowid,observed_at FROM points")
                   if (observed := instant(when)) is None or observed < self.cutoff]
        self.conn.executemany("DELETE FROM points WHERE rowid=?", expired)
        self.conn.execute("INSERT OR REPLACE INTO meta VALUES('now',?)", (self.now.isoformat(),))


@contextmanager
def token_cache(path: Path, root: Path, now: datetime):
    path.parent.mkdir(parents=True, exist_ok=True)
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("unsafe token cache")
    for candidate in (path, Path(str(path) + '-journal')):
        if candidate.exists() or candidate.is_symlink():
            info = candidate.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
                raise ValueError("unsafe token cache")
            os.chmod(candidate, 0o600)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    try:
        conn = sqlite3.connect(path, timeout=1)
    except sqlite3.Error:
        raise OSError("token cache unavailable") from None
    try:
        with conn:
            cache = TokenCache(conn, root, now)
            yield cache
            cache.finish()
    except sqlite3.Error:
        raise OSError("token cache unavailable") from None
    finally:
        conn.close()
