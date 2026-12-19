"""SQLite storage for normalized source aliases and token delta time series."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sqlite3
from typing import Callable, Iterable, Iterator
import uuid

from .adapter import MAX_JSONL_LINE_CHARS, QUALITY_REASONS, SAFE_MODEL_PROVIDERS, SessionUsage, TOKEN_FIELDS
from .conversation_health import HealthCall, HealthCompaction, HealthSource
from .pricing import BUNDLED_PRICING_PROFILE, PricingProfile, estimate_cost

MAX_ACTIVE_SOURCE_CANDIDATES = 64
HEALTH_PARSER_VERSION = 1


class UsageStore:
    def __init__(self, database: Path) -> None:
        self.database = database
        database.parent.mkdir(parents=True, exist_ok=True)
        if database.is_symlink():
            raise ValueError("database path must not be a symbolic link")
        # The database can contain normalized identifiers and local source aliases.
        # Keep both newly created and pre-existing files owner-readable only.
        self._private_files()
        self.initialize()
        self._private_files()

    def _private_files(self) -> None:
        """Apply owner-only mode to DB and any WAL/SHM sidecars when supported."""
        for path in (self.database, Path(f"{self.database}-wal"), Path(f"{self.database}-shm")):
            try:
                if path.is_symlink():
                    raise ValueError("database files must not be symbolic links")
                os.chmod(path, 0o600)
            except (FileNotFoundError, OSError):
                pass

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.database)
        conn.row_factory = sqlite3.Row
        try:
            self._private_files()
            yield conn
        finally:
            try:
                self._private_files()
            finally:
                conn.close()
            self._private_files()

    def initialize(self) -> None:
        with self.connect() as conn:
            conn.executescript("""
              PRAGMA journal_mode=WAL;
              CREATE TABLE IF NOT EXISTS files (source_key TEXT PRIMARY KEY, mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL);
              CREATE TABLE IF NOT EXISTS source_aliases (source_key TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, source_path TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS source_sessions (
                source_key TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, id TEXT NOT NULL, thread_id TEXT,
                project TEXT NOT NULL, model TEXT NOT NULL, model_provider TEXT NOT NULL DEFAULT 'unknown',
                reasoning TEXT NOT NULL, updated_at TEXT NOT NULL,
                input_tokens INTEGER NOT NULL, cached_input_tokens INTEGER NOT NULL, cache_write_tokens INTEGER NOT NULL,
                output_tokens INTEGER NOT NULL, reasoning_tokens INTEGER NOT NULL, quality TEXT NOT NULL,
                quality_reasons TEXT NOT NULL DEFAULT '[]', quality_diagnostics TEXT NOT NULL DEFAULT '[]',
                title TEXT NOT NULL DEFAULT '', agent_kind TEXT NOT NULL DEFAULT 'primary',
                agent_nickname TEXT NOT NULL DEFAULT '', agent_workstream TEXT NOT NULL DEFAULT '',
                parent_thread_id TEXT, agent_depth INTEGER, is_side_chat INTEGER
              );
              CREATE TABLE IF NOT EXISTS token_snapshots (
                source_key TEXT NOT NULL, ordinal INTEGER NOT NULL, observed_at TEXT NOT NULL,
                input_tokens INTEGER NOT NULL, cached_input_tokens INTEGER NOT NULL, cache_write_tokens INTEGER NOT NULL,
                output_tokens INTEGER NOT NULL, reasoning_tokens INTEGER NOT NULL,
                model TEXT NOT NULL DEFAULT 'unknown', reasoning TEXT NOT NULL DEFAULT 'unknown',
                PRIMARY KEY(source_key, ordinal)
              );
              CREATE TABLE IF NOT EXISTS snapshots (
                snapshot_id TEXT PRIMARY KEY, generated_at TEXT NOT NULL, payload TEXT NOT NULL,
                timeline TEXT NOT NULL DEFAULT '[]', price_table_version TEXT NOT NULL
              );
              CREATE TABLE IF NOT EXISTS health_meta (
                key TEXT PRIMARY KEY, value TEXT NOT NULL
              );
              CREATE TABLE IF NOT EXISTS health_sources (
                source_key TEXT PRIMARY KEY, thread_id TEXT, parent_thread_id TEXT,
                mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL,
                parser_version INTEGER NOT NULL, producer_coverage TEXT NOT NULL,
                usage_coverage TEXT NOT NULL, usage_reasons TEXT NOT NULL,
                compaction_coverage TEXT NOT NULL, compaction_reasons TEXT NOT NULL,
                present INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL
              );
              CREATE TABLE IF NOT EXISTS health_call_occurrences (
                source_key TEXT NOT NULL, ordinal INTEGER NOT NULL,
                thread_id TEXT NOT NULL, session_id TEXT, turn_id TEXT, root_turn_id TEXT,
                response_id TEXT NOT NULL, observed_at TEXT NOT NULL,
                input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
                PRIMARY KEY(source_key, ordinal)
              );
              CREATE TABLE IF NOT EXISTS health_compaction_occurrences (
                source_key TEXT NOT NULL, ordinal INTEGER NOT NULL,
                thread_id TEXT NOT NULL, observed_at TEXT NOT NULL,
                PRIMARY KEY(source_key, ordinal)
              );
              CREATE INDEX IF NOT EXISTS health_sources_by_thread
                ON health_sources(thread_id, parent_thread_id, source_key);
              CREATE INDEX IF NOT EXISTS health_calls_by_thread_response
                ON health_call_occurrences(thread_id, response_id);
              CREATE INDEX IF NOT EXISTS health_calls_by_thread_time
                ON health_call_occurrences(thread_id, observed_at, source_key, ordinal);
              CREATE INDEX IF NOT EXISTS health_calls_by_thread_source_ordinal
                ON health_call_occurrences(thread_id, source_key, ordinal);
              CREATE INDEX IF NOT EXISTS health_compactions_by_thread_time
                ON health_compaction_occurrences(thread_id, observed_at, source_key, ordinal);
              CREATE INDEX IF NOT EXISTS health_compactions_by_thread_source_ordinal
                ON health_compaction_occurrences(thread_id, source_key, ordinal);
              INSERT OR IGNORE INTO health_meta(key,value) VALUES('schema_version','1');
            """)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(snapshots)")}
            if "timeline" not in columns:
                conn.execute("ALTER TABLE snapshots ADD COLUMN timeline TEXT NOT NULL DEFAULT '[]'")
            point_columns = {row[1] for row in conn.execute("PRAGMA table_info(token_snapshots)")}
            if "model" not in point_columns:
                conn.execute("ALTER TABLE token_snapshots ADD COLUMN model TEXT NOT NULL DEFAULT 'unknown'")
                conn.execute("ALTER TABLE token_snapshots ADD COLUMN reasoning TEXT NOT NULL DEFAULT 'unknown'")
                conn.execute("UPDATE files SET mtime_ns=-1")
            session_columns = {row[1] for row in conn.execute("PRAGMA table_info(source_sessions)")}
            if "quality_reasons" not in session_columns:
                conn.execute("ALTER TABLE source_sessions ADD COLUMN quality_reasons TEXT NOT NULL DEFAULT '[]'")
                conn.execute("UPDATE source_sessions SET quality_reasons='[\"legacy_partial\"]' WHERE quality='partial'")
            if "quality_diagnostics" not in session_columns:
                conn.execute("ALTER TABLE source_sessions ADD COLUMN quality_diagnostics TEXT NOT NULL DEFAULT '[]'")
            if "title" not in session_columns:
                conn.execute("ALTER TABLE source_sessions ADD COLUMN title TEXT NOT NULL DEFAULT ''")
            if "agent_kind" not in session_columns:
                conn.execute("ALTER TABLE source_sessions ADD COLUMN agent_kind TEXT NOT NULL DEFAULT ''")
            if "agent_nickname" not in session_columns:
                conn.execute("ALTER TABLE source_sessions ADD COLUMN agent_nickname TEXT NOT NULL DEFAULT ''")
            if "agent_workstream" not in session_columns:
                conn.execute("ALTER TABLE source_sessions ADD COLUMN agent_workstream TEXT NOT NULL DEFAULT ''")
            if "parent_thread_id" not in session_columns:
                conn.execute("ALTER TABLE source_sessions ADD COLUMN parent_thread_id TEXT")
            if "agent_depth" not in session_columns:
                conn.execute("ALTER TABLE source_sessions ADD COLUMN agent_depth INTEGER")
            if "is_side_chat" not in session_columns:
                conn.execute("ALTER TABLE source_sessions ADD COLUMN is_side_chat INTEGER")
            if "model_provider" not in session_columns:
                conn.execute("ALTER TABLE source_sessions ADD COLUMN model_provider TEXT NOT NULL DEFAULT 'unknown'")
                # Re-ingest existing sources on the next explicit refresh to collect metadata.
                conn.execute("UPDATE files SET mtime_ns=-1")
            conn.commit()

    def wal_enabled(self) -> bool:
        with self.connect() as conn:
            return conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"

    def source_is_current(self, key: str, stat: object) -> bool:
        with self.connect() as conn:
            row = conn.execute("""SELECT files.mtime_ns,files.size,source_sessions.quality_reasons,
                source_sessions.quality_diagnostics,source_sessions.quality,source_sessions.agent_kind,
                source_sessions.is_side_chat
                FROM files LEFT JOIN source_sessions USING(source_key) WHERE files.source_key=?""", (key,)).fetchone()
            health = conn.execute("SELECT mtime_ns,size,parser_version FROM health_sources WHERE source_key=?", (key,)).fetchone()
        health_current = bool(health and health["mtime_ns"] == stat.st_mtime_ns
                              and health["size"] == stat.st_size
                              and health["parser_version"] == HEALTH_PARSER_VERSION)
        if row is None:
            return False
        if row["quality"] is None:
            return health_current
        # A NULL value marks a session cached before side-chat metadata was extracted.
        if row["is_side_chat"] is None:
            return False
        if row["mtime_ns"] != stat.st_mtime_ns or row["size"] != stat.st_size or not health_current:
            return False
        try:
            reasons = json.loads(row["quality_reasons"] or "[]")
        except (TypeError, ValueError):
            return False
        # Reparse old partial rows once, but only during an explicit refresh.
        if reasons == ["legacy_partial"]:
            return False
        if row["quality"] == "partial":
            try:
                diagnostics = json.loads(row["quality_diagnostics"] or "[]")
            except (TypeError, ValueError):
                return False
            if not diagnostics:
                return False
            if any(isinstance(diagnostic, dict)
                   and diagnostic.get("reason") == "oversized_record"
                   and isinstance(diagnostic.get("configured_limit"), int)
                   and not isinstance(diagnostic.get("configured_limit"), bool)
                   and diagnostic["configured_limit"] < MAX_JSONL_LINE_CHARS
                   for diagnostic in diagnostics):
                # Older rows may have been truncated under a smaller record cap.
                return False
        if row["agent_kind"] not in {"primary", "subagent"}:
            return False
        return True

    def recent_source_paths(self, *, limit: int = MAX_ACTIVE_SOURCE_CANDIDATES) -> list[tuple[str, str]]:
        """Return a bounded internal-only set of recently updated known sources.

        Absolute paths remain local database metadata and must never be copied
        into an API payload. Callers must independently revalidate every path.
        """
        bounded_limit = min(max(limit, 0), MAX_ACTIVE_SOURCE_CANDIDATES)
        if bounded_limit == 0:
            return []
        with self.connect() as conn:
            rows = conn.execute("""SELECT source_aliases.source_key,source_aliases.source_path
                FROM source_aliases
                JOIN files USING(source_key)
                LEFT JOIN source_sessions USING(source_key)
                LEFT JOIN health_sources USING(source_key)
                WHERE source_sessions.source_key IS NOT NULL OR health_sources.source_key IS NOT NULL
                ORDER BY files.mtime_ns DESC,COALESCE(source_sessions.updated_at,health_sources.updated_at) DESC,source_aliases.source_key ASC
                LIMIT ?""", (bounded_limit,)).fetchall()
        return [(str(row["source_key"]), str(row["source_path"])) for row in rows]

    @staticmethod
    def _upsert(conn: sqlite3.Connection, usage: SessionUsage, stat: object) -> None:
        totals = usage.totals
        conversation_id = usage.thread_id or usage.source_key
        conn.execute("INSERT INTO files VALUES(?,?,?) ON CONFLICT(source_key) DO UPDATE SET mtime_ns=excluded.mtime_ns,size=excluded.size", (usage.source_key, stat.st_mtime_ns, stat.st_size))
        # Local absolute path is allowed only in the DB. It is never copied to responses.
        conn.execute("INSERT INTO source_aliases VALUES(?,?,?) ON CONFLICT(source_key) DO UPDATE SET conversation_id=excluded.conversation_id,source_path=excluded.source_path", (usage.source_key, conversation_id, usage.source_path))
        conn.execute("""INSERT INTO source_sessions (
          source_key,conversation_id,id,thread_id,project,model,model_provider,reasoning,updated_at,
          input_tokens,cached_input_tokens,cache_write_tokens,output_tokens,reasoning_tokens,
          quality,quality_reasons,quality_diagnostics,title,agent_kind,agent_nickname,
          agent_workstream,parent_thread_id,agent_depth,is_side_chat
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
          ON CONFLICT(source_key) DO UPDATE SET conversation_id=excluded.conversation_id,id=excluded.id,thread_id=excluded.thread_id,project=excluded.project,model=excluded.model,model_provider=excluded.model_provider,reasoning=excluded.reasoning,updated_at=excluded.updated_at,input_tokens=excluded.input_tokens,cached_input_tokens=excluded.cached_input_tokens,cache_write_tokens=excluded.cache_write_tokens,output_tokens=excluded.output_tokens,reasoning_tokens=excluded.reasoning_tokens,quality=excluded.quality,quality_reasons=excluded.quality_reasons,quality_diagnostics=excluded.quality_diagnostics,title=excluded.title,agent_kind=excluded.agent_kind,agent_nickname=excluded.agent_nickname,agent_workstream=excluded.agent_workstream,parent_thread_id=excluded.parent_thread_id,agent_depth=excluded.agent_depth,
          is_side_chat=excluded.is_side_chat""", (usage.source_key, conversation_id, usage.id, usage.thread_id, usage.project, usage.model, usage.model_provider, usage.reasoning, usage.updated_at, totals["input_tokens"], totals["cached_input_tokens"], totals["cache_write_tokens"], totals["output_tokens"], totals["reasoning_tokens"], usage.quality, json.dumps(usage.quality_reasons), json.dumps(usage.quality_diagnostics), usage.title, usage.agent_kind, usage.agent_nickname, usage.agent_workstream, usage.parent_thread_id, usage.agent_depth, usage.is_side_chat))
        conn.execute("DELETE FROM token_snapshots WHERE source_key=?", (usage.source_key,))
        conn.executemany("""INSERT INTO token_snapshots (
            source_key,ordinal,observed_at,input_tokens,cached_input_tokens,cache_write_tokens,
            output_tokens,reasoning_tokens,model,reasoning
        ) VALUES(?,?,?,?,?,?,?,?,?,?)""", [
            (usage.source_key, n, point.observed_at, point.input_tokens, point.cached_input_tokens,
             point.cache_write_tokens, point.output_tokens, point.reasoning_tokens, point.model, point.reasoning)
            for n, point in enumerate(usage.points)
        ])

    @staticmethod
    def _upsert_health(conn: sqlite3.Connection, source: HealthSource,
                       stat: object, source_path: str) -> None:
        now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        conversation_id = source.thread_id or source.source_key
        conn.execute("INSERT INTO files VALUES(?,?,?) ON CONFLICT(source_key) DO UPDATE SET mtime_ns=excluded.mtime_ns,size=excluded.size", (source.source_key, stat.st_mtime_ns, stat.st_size))
        conn.execute("INSERT INTO source_aliases VALUES(?,?,?) ON CONFLICT(source_key) DO UPDATE SET conversation_id=excluded.conversation_id,source_path=excluded.source_path", (source.source_key, conversation_id, source_path))
        conn.execute("""INSERT INTO health_sources (
          source_key,thread_id,parent_thread_id,mtime_ns,size,parser_version,
          producer_coverage,usage_coverage,usage_reasons,compaction_coverage,
          compaction_reasons,present,updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(source_key) DO UPDATE SET thread_id=excluded.thread_id,
          parent_thread_id=excluded.parent_thread_id,mtime_ns=excluded.mtime_ns,
          size=excluded.size,parser_version=excluded.parser_version,
          producer_coverage=excluded.producer_coverage,usage_coverage=excluded.usage_coverage,
          usage_reasons=excluded.usage_reasons,compaction_coverage=excluded.compaction_coverage,
          compaction_reasons=excluded.compaction_reasons,present=1,updated_at=excluded.updated_at""",
          (source.source_key, source.thread_id, source.parent_thread_id,
           stat.st_mtime_ns, stat.st_size, HEALTH_PARSER_VERSION,
           source.producer_coverage, source.usage_coverage,
           json.dumps(source.usage_reasons, separators=(",", ":")),
           source.compaction_coverage,
           json.dumps(source.compaction_reasons, separators=(",", ":")),
           1, now))
        # A changed revision replaces all Health evidence for this source in
        # the same SQLite transaction as its revision and coverage metadata.
        conn.execute("DELETE FROM health_call_occurrences WHERE source_key=?", (source.source_key,))
        conn.execute("DELETE FROM health_compaction_occurrences WHERE source_key=?", (source.source_key,))
        conn.executemany("INSERT INTO health_call_occurrences VALUES(?,?,?,?,?,?,?,?,?,?)",
                         [(item.source_key, item.ordinal, item.thread_id, item.session_id,
                           item.turn_id, item.root_turn_id, item.response_id,
                           item.observed_at, item.input_tokens, item.output_tokens)
                          for item in source.calls])
        conn.executemany("INSERT INTO health_compaction_occurrences VALUES(?,?,?,?)",
                         [(item.source_key, item.ordinal, item.thread_id, item.observed_at)
                          for item in source.compactions])

    @staticmethod
    def _reconcile(conn: sqlite3.Connection, active: set[str]) -> bool:
        existing = {row[0] for row in conn.execute("SELECT source_key FROM files")}
        stale = existing - active
        if not stale:
            return False
        placeholders = ",".join("?" for _ in stale)
        conn.execute(f"""UPDATE health_sources SET present=0,
          usage_coverage='partial',compaction_coverage='partial',
          usage_reasons='[\"source_missing\"]',
          compaction_reasons='[\"source_missing\"]',updated_at=?
          WHERE source_key IN ({placeholders})""",
          (datetime.now(UTC).isoformat().replace("+00:00", "Z"), *tuple(stale)))
        for table in ("files", "source_aliases", "source_sessions", "token_snapshots"):
            conn.execute(f"DELETE FROM {table} WHERE source_key IN ({placeholders})", tuple(stale))
        return True

    @staticmethod
    def public_snapshot(payload: dict[str, object]) -> dict[str, object]:
        return {key: value for key, value in payload.items() if not key.startswith("__")}

    def _commit_snapshot(self, conn: sqlite3.Connection,
                         builder: Callable,
                         price_table_version: str) -> dict[str, object]:
        rows = self.rows_from(conn)
        payload, timeline = builder(conn, rows)
        snapshot_id = uuid.uuid4().hex
        generated_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        immutable = {**payload, "snapshot_id": snapshot_id, "generated_at": generated_at}
        conn.execute("INSERT INTO snapshots VALUES(?,?,?,?,?)", (snapshot_id, generated_at, json.dumps(immutable, separators=(",", ":"), allow_nan=False), json.dumps(timeline, separators=(",", ":"), allow_nan=False), price_table_version))
        # The service exposes only a current immutable view. token_snapshots is the
        # durable accounting source; retaining response payloads would duplicate it.
        conn.execute("DELETE FROM snapshots WHERE snapshot_id <> ?", (snapshot_id,))
        # Health call rollups are needed only while filtering this immutable
        # snapshot; they are never part of a public refresh/rebuild response.
        return self.public_snapshot(immutable)

    @staticmethod
    def _persist_collection_reasons(conn: sqlite3.Connection, reasons: Iterable[str], *, replace: bool) -> None:
        if not replace and not reasons:
            return
        current: set[str] = set()
        if not replace:
            row = conn.execute("SELECT value FROM health_meta WHERE key='collection_reasons'").fetchone()
            if row:
                try:
                    current.update(str(value) for value in json.loads(row["value"]) if isinstance(value, str))
                except (TypeError, ValueError):
                    current.add("collection_state_unknown")
        current.update(reasons)
        conn.execute("""INSERT INTO health_meta(key,value) VALUES('collection_reasons',?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
            (json.dumps(sorted(current), separators=(",", ":")),))

    def commit_refresh(self, changed: list[tuple[SessionUsage, object]], active_keys: set[str],
                       builder: Callable,
                       price_table_version: str,
                       health_changed: list[tuple[HealthSource, object, str]] | None = None,
                       collection_reasons: Iterable[str] = (), *, scheduled: bool = False,
                       metadata_fingerprint: str | None = None) -> dict[str, object]:
        """Reconcile paths, apply changes, and commit payload/timeline atomically."""
        with self.connect() as conn:
            with conn:
                removed = self._reconcile(conn, active_keys)
                if scheduled:
                    state = dict(conn.execute(
                        "SELECT key, value FROM health_meta WHERE key IN ('collection_reasons', 'collection_metadata')"))
                    checked = datetime.now(UTC).isoformat().replace("+00:00", "Z")
                    conn.execute("INSERT OR REPLACE INTO health_meta VALUES ('last_collection_at', ?)", (checked,))
                    if metadata_fingerprint is not None and not (removed or changed or health_changed):
                        reasons = json.dumps(sorted(set(collection_reasons)), separators=(",", ":"))
                        if (state.get("collection_metadata") == metadata_fingerprint
                                and state.get("collection_reasons") == reasons):
                            row = conn.execute(
                                """SELECT snapshot_id, generated_at, price_table_version
                                FROM snapshots ORDER BY generated_at DESC LIMIT 1""").fetchone()
                            if row is not None and row["price_table_version"] == price_table_version:
                                return {"snapshot_id": row["snapshot_id"], "generated_at": row["generated_at"]}
                    if metadata_fingerprint is not None:
                        conn.execute("INSERT OR REPLACE INTO health_meta VALUES ('collection_metadata', ?)",
                                     (metadata_fingerprint,))
                for usage, stat in changed:
                    self._upsert(conn, usage, stat)
                for source, stat, source_path in health_changed or []:
                    self._upsert_health(conn, source, stat, source_path)
                self._persist_collection_reasons(conn, collection_reasons, replace=True)
                return self._commit_snapshot(conn, builder, price_table_version)

    def commit_active_refresh(self, changed: list[tuple[SessionUsage, object]],
                              builder: Callable,
                              price_table_version: str,
                              health_changed: list[tuple[HealthSource, object, str]] | None = None,
                              collection_reasons: Iterable[str] = ()) -> dict[str, object]:
        """Apply active-source changes without source discovery or stale cleanup."""
        with self.connect() as conn:
            with conn:
                for usage, stat in changed:
                    self._upsert(conn, usage, stat)
                for source, stat, source_path in health_changed or []:
                    self._upsert_health(conn, source, stat, source_path)
                self._persist_collection_reasons(conn, collection_reasons, replace=False)
                return self._commit_snapshot(conn, builder, price_table_version)

    def health_sources_for(self, thread_id: str | None = None) -> list[HealthSource]:
        """Load only normalized Health metadata; source paths are never returned."""
        with self.connect() as conn:
            if thread_id is None:
                rows = conn.execute("SELECT * FROM health_sources ORDER BY source_key").fetchall()
            else:
                rows = conn.execute("SELECT * FROM health_sources WHERE thread_id=? ORDER BY source_key", (thread_id,)).fetchall()
            output: list[HealthSource] = []
            for row in rows:
                key = str(row["source_key"])
                calls = tuple(HealthCall(**dict(item)) for item in conn.execute(
                    "SELECT source_key,ordinal,thread_id,session_id,turn_id,root_turn_id,response_id,observed_at,input_tokens,output_tokens FROM health_call_occurrences WHERE source_key=? ORDER BY ordinal", (key,)))
                compactions = tuple(HealthCompaction(**dict(item)) for item in conn.execute(
                    "SELECT source_key,ordinal,thread_id,observed_at FROM health_compaction_occurrences WHERE source_key=? ORDER BY ordinal", (key,)))
                output.append(HealthSource(
                    source_key=key, thread_id=row["thread_id"], parent_thread_id=row["parent_thread_id"],
                    calls=calls, compactions=compactions, producer_coverage=row["producer_coverage"],
                    usage_coverage=row["usage_coverage"], compaction_coverage=row["compaction_coverage"],
                    usage_reasons=tuple(json.loads(row["usage_reasons"])),
                    compaction_reasons=tuple(json.loads(row["compaction_reasons"])),
                    present=bool(row["present"])))
            return output

    @staticmethod
    def health_snapshot_data(conn: sqlite3.Connection) -> tuple[list[HealthSource], dict[str, str | None], dict[str, bool], bool, list[str], dict[str, str]]:
        """Bulk-read normalized Health and relationship metadata inside the snapshot transaction."""
        source_rows = [dict(row) for row in conn.execute(
            "SELECT * FROM health_sources ORDER BY thread_id,source_key")]
        collected_instants: dict[str, tuple[datetime, str]] = {}
        for row in source_rows:
            thread_id, updated_at = row["thread_id"], row["updated_at"]
            if not thread_id or not updated_at:
                continue
            try:
                instant = datetime.fromisoformat(str(updated_at).replace("Z", "+00:00"))
                if instant.tzinfo is None:
                    continue
                instant = instant.astimezone(UTC)
            except (TypeError, ValueError, OverflowError):
                continue
            old = collected_instants.get(str(thread_id))
            if old is None or instant > old[0]:
                collected_instants[str(thread_id)] = (instant, str(updated_at))
        collected_at_by_thread = {thread_id: value[1]
                                  for thread_id, value in collected_instants.items()}
        calls_by_source: dict[str, list[HealthCall]] = {}
        for row in conn.execute("""SELECT source_key,ordinal,thread_id,session_id,turn_id,
            root_turn_id,response_id,observed_at,input_tokens,output_tokens
            FROM health_call_occurrences INDEXED BY health_calls_by_thread_source_ordinal
            ORDER BY thread_id,source_key,ordinal"""):
            item = HealthCall(**dict(row))
            calls_by_source.setdefault(item.source_key, []).append(item)
        compactions_by_source: dict[str, list[HealthCompaction]] = {}
        for row in conn.execute("""SELECT source_key,ordinal,thread_id,observed_at
            FROM health_compaction_occurrences INDEXED BY health_compactions_by_thread_source_ordinal
            ORDER BY thread_id,source_key,ordinal"""):
            item = HealthCompaction(**dict(row))
            compactions_by_source.setdefault(item.source_key, []).append(item)
        sources = [HealthSource(
            source_key=str(row["source_key"]), thread_id=row["thread_id"],
            parent_thread_id=row["parent_thread_id"],
            calls=tuple(calls_by_source.get(str(row["source_key"]), ())),
            compactions=tuple(compactions_by_source.get(str(row["source_key"]), ())),
            producer_coverage=str(row["producer_coverage"]),
            usage_coverage=str(row["usage_coverage"]),
            compaction_coverage=str(row["compaction_coverage"]),
            usage_reasons=tuple(json.loads(row["usage_reasons"] or "[]")),
            compaction_reasons=tuple(json.loads(row["compaction_reasons"] or "[]")),
            present=bool(row["present"])) for row in source_rows]

        sources_by_key = {source.source_key: source for source in sources}
        known_threads = {source.thread_id for source in sources if source.thread_id}
        parent_candidates: dict[str, set[str]] = {}
        reasons: set[str] = set()
        owner_complete: dict[str, bool] = {}
        global_complete = True
        collection_row = conn.execute(
            "SELECT value FROM health_meta WHERE key='collection_reasons'"
        ).fetchone()
        if collection_row is None:
            if sources:
                global_complete = False
                reasons.add("collection_state_unknown")
        else:
            allowed_collection_reasons = {
                "source_read_failure", "canonical_owner_unknown", "collection_state_unknown",
            }
            try:
                stored_reasons = json.loads(collection_row["value"])
            except (TypeError, ValueError):
                stored_reasons = None
            if not isinstance(stored_reasons, list) or any(
                not isinstance(value, str) or value not in allowed_collection_reasons
                for value in stored_reasons
            ):
                global_complete = False
                reasons.add("collection_state_unknown")
            else:
                reasons.update(stored_reasons)
                if stored_reasons:
                    global_complete = False
        files = conn.execute("""SELECT f.source_key,sa.conversation_id,
            ss.thread_id AS session_thread,ss.parent_thread_id AS session_parent,
            ss.agent_kind,h.thread_id AS health_thread,h.parent_thread_id AS health_parent,
            h.present AS health_present
            FROM files f LEFT JOIN source_aliases sa USING(source_key)
            LEFT JOIN source_sessions ss USING(source_key)
            LEFT JOIN health_sources h USING(source_key)
            ORDER BY f.source_key""").fetchall()
        for row in files:
            owner = row["health_thread"] or row["session_thread"] or row["conversation_id"]
            owner = str(owner) if owner else None
            if owner:
                owner_complete.setdefault(owner, True)
                if row["health_present"] is None or not bool(row["health_present"]):
                    owner_complete[owner] = False
            else:
                global_complete = False
                reasons.add("canonical_owner_unknown")
            if row["health_present"] is None:
                global_complete = False
                reasons.add("health_source_missing")
            elif not bool(row["health_present"]):
                global_complete = False
                reasons.add("source_missing")
            child = str(row["health_thread"] or row["session_thread"] or "")
            parent = row["health_parent"] or row["session_parent"]
            if child and parent:
                parent_candidates.setdefault(child, set()).add(str(parent))
            if child and row["agent_kind"] == "subagent" and not parent:
                global_complete = False
                reasons.add("subagent_parent_unknown")
        for source in sources:
            if not source.thread_id:
                global_complete = False
                reasons.add("canonical_owner_unknown")
                continue
            owner_complete.setdefault(source.thread_id, True)
            known_threads.add(source.thread_id)
            if not source.present:
                owner_complete[source.thread_id] = False
                global_complete = False
                reasons.add("source_missing")
            if source.parent_thread_id:
                parent_candidates.setdefault(source.thread_id, set()).add(source.parent_thread_id)
        parent_by_child: dict[str, str | None] = {}
        for child, parents in parent_candidates.items():
            if len(parents) != 1:
                global_complete = False
                reasons.add("relationship_conflict")
                continue
            parent = next(iter(parents))
            if parent not in known_threads:
                global_complete = False
                reasons.add("orphan_parent_reference")
            parent_by_child[child] = parent
        return sources, parent_by_child, owner_complete, global_complete, sorted(reasons), collected_at_by_thread

    def rebuild_snapshot(self,
                         builder: Callable,
                         price_table_version: str) -> dict[str, object]:
        """Reprice existing normalized local data without reading source logs."""
        with self.connect() as conn:
            with conn:
                return self._commit_snapshot(conn, builder, price_table_version)

    @staticmethod
    def rows_from(conn: sqlite3.Connection) -> list[dict[str, object]]:
        """One largest source contribution per canonical thread prevents resume duplicates."""
        chosen: dict[str, dict[str, object]] = {}
        for row in (dict(item) for item in conn.execute("SELECT * FROM source_sessions")):
            key = str(row["conversation_id"])
            score = int(row["input_tokens"]) + int(row["output_tokens"])
            old = chosen.get(key)
            old_score = -1 if old is None else int(old["input_tokens"]) + int(old["output_tokens"])
            if old is None or score > old_score or (score == old_score and str(row["updated_at"]) > str(old["updated_at"])):
                chosen[key] = row
        return list(chosen.values())

    @staticmethod
    def timeline_from(conn: sqlite3.Connection, rows: list[dict[str, object]]) -> list[dict[str, object]]:
        output: list[dict[str, object]] = []
        for row in rows:
            token_rows = conn.execute("""SELECT observed_at,input_tokens,cached_input_tokens,cache_write_tokens,
                output_tokens,reasoning_tokens,model,reasoning FROM token_snapshots
                WHERE source_key=? ORDER BY ordinal""", (row["source_key"],))
            for point in token_rows:
                point_dict = dict(point)
                output.append({"conversation_id": str(row["conversation_id"]), "id": str(row["id"]), **point_dict})
        return output

    def rows(self) -> list[dict[str, object]]:
        with self.connect() as conn:
            return self.rows_from(conn)

    def latest_snapshot(self) -> dict[str, object] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT payload,timeline FROM snapshots ORDER BY generated_at DESC LIMIT 1").fetchone()
        return ({**json.loads(row["payload"]), "__timeline": json.loads(row["timeline"])} if row else None)


def conversation(row: dict[str, object], *, profile: PricingProfile = BUNDLED_PRICING_PROFILE) -> dict[str, object]:
    input_tokens, cached, written, output, reasoning = (int(row[field]) for field in TOKEN_FIELDS)
    try:
        reasons = json.loads(str(row.get("quality_reasons", "[]")))
    except (TypeError, ValueError):
        reasons = []
    safe_reasons = sorted({reason for reason in reasons if isinstance(reason, str) and reason in QUALITY_REASONS})
    if row["quality"] == "partial" and not safe_reasons:
        safe_reasons = ["legacy_partial"]
    try:
        diagnostics = json.loads(str(row.get("quality_diagnostics", "[]")))
    except (TypeError, ValueError):
        diagnostics = []
    safe_diagnostics: list[dict[str, object]] = []
    if isinstance(diagnostics, list):
        for diagnostic in diagnostics:
            if not isinstance(diagnostic, dict) or diagnostic.get("reason") not in safe_reasons:
                continue
            provenance = diagnostic.get("provenance")
            safe_provenance: dict[str, object] = {}
            if isinstance(provenance, dict):
                file_name = provenance.get("file")
                line = provenance.get("line")
                timestamp = provenance.get("timestamp")
                if isinstance(file_name, str) and Path(file_name).name == file_name and len(file_name) <= 255:
                    safe_provenance["file"] = file_name
                if isinstance(line, int) and 1 <= line <= 1_000_001:
                    safe_provenance["line"] = line
                if isinstance(timestamp, str) and len(timestamp) <= 40:
                    safe_provenance["timestamp"] = timestamp
            configured_limit = diagnostic.get("configured_limit")
            occurrence_count = diagnostic.get("occurrence_count")
            safe_diagnostics.append({
                "reason": diagnostic["reason"],
                "configured_limit": configured_limit if isinstance(configured_limit, int) and configured_limit >= 0 else None,
                "occurrence_count": occurrence_count if isinstance(occurrence_count, int) and occurrence_count >= 1 else 1,
                "provenance": safe_provenance,
            })
    agent_kind = "subagent" if row.get("agent_kind") == "subagent" else "primary"
    title = str(row.get("title") or f"Session {str(row['id'])[-12:]}")
    if agent_kind == "subagent":
        workstream = str(row.get("agent_workstream") or "").replace("_", " ").replace("-", " ")
        workstream = workstream[:1].upper() + workstream[1:] if workstream else ""
        identity = [str(value) for value in (row.get("agent_nickname"), workstream) if value]
        if identity:
            title = " · ".join(identity)
    provider = row.get("model_provider", "unknown")
    safe_provider = provider if provider in SAFE_MODEL_PROVIDERS else "unknown"
    side_chat = {"is_side_chat": True} if row.get("is_side_chat") == 1 else {}
    return {**side_chat, "id": row["id"], "thread_id": row["thread_id"], "title": title, "project": row["project"], "model": row["model"], "model_provider": safe_provider, "execution_environment": "unknown", "reasoning": row["reasoning"], "updated_at": row["updated_at"], "input_tokens": input_tokens, "cached_input_tokens": cached, "cache_write_tokens": written, "output_tokens": output, "reasoning_tokens": reasoning, "total_tokens": input_tokens + output, "estimated_cost": estimate_cost(str(row["model"]), input_tokens=input_tokens, cached_input_tokens=cached, cache_write_tokens=written, output_tokens=output, profile=profile), "quality": row["quality"], "quality_reasons": safe_reasons, "quality_diagnostics": safe_diagnostics, "agent_kind": agent_kind, "agent_nickname": row.get("agent_nickname") or None, "agent_workstream": row.get("agent_workstream") or None, "parent_thread_id": row.get("parent_thread_id") or None, "agent_depth": row.get("agent_depth") if agent_kind == "subagent" else None}
