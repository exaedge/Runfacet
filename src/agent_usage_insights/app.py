"""Loopback-only FastAPI application."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from datetime import UTC, datetime
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
from typing import Annotated, Callable, Literal
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .activity import saved_activity
from .claude_dashboard import claude_snapshot, collect_pairs, choose_pair, claude_activity
from .usage_limit_history import default_history_path, read_usage_limits
from .adapter import SourceDiscoveryUnavailable
from .effort_telemetry import MAX_EXPORT_BYTES, effort_samples, record_effort
from .hook_usage import HOOK_SOURCE, HookSourceUnavailable, HookUsageService, codex_name_index, codex_sessions_root, hook_database
from .service import UsageService
from .store import UsageStore
from .recent import RecentUsageStore, recent_database
from .pricing import MAX_PROFILE_BYTES, PricingProfileConflict, PricingProfileError, PricingProfileStore, profile_document, profile_digest

BACKGROUND_COLLECTION_SECONDS = 30
logger = logging.getLogger(__name__)

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
}


def _loopback_host(host: str) -> bool:
    parsed = urlparse("//" + host)
    host = parsed.hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _same_origin(origin: str, host: str) -> bool:
    """Allow browser mutations only from this exact local HTTP origin."""
    supplied = urlparse(origin)
    expected = urlparse("//" + host)
    if supplied.scheme != "http" or supplied.hostname != expected.hostname:
        return False
    return (supplied.port or 80) == (expected.port or 80)


def default_static_dir() -> Path | None:
    """Use packaged assets first, then a repository frontend build when present."""
    package_assets = Path(__file__).with_name("static")
    repository_assets = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    return next((path for path in (package_assets, repository_assets) if path.is_dir()), None)


def third_party_notices_path() -> Path:
    """Fixed repository notice path; this is not derived from request input."""
    packaged = Path(__file__).with_name("static") / "THIRD_PARTY_NOTICES.md"
    repository = Path(__file__).resolve().parents[2] / "THIRD_PARTY_NOTICES.md"
    return packaged if packaged.is_file() else repository


def configured_port(value: str | None = None) -> int:
    """Return a non-privileged local port, falling back to the documented default."""
    try:
        port = int(value if value is not None else os.getenv("AGENT_USAGE_PORT", "8765"))
    except ValueError:
        return 8765
    return port if 1024 <= port <= 65535 else 8765


def default_pricing_profile_path(database: Path) -> Path:
    """Keep each default local profile scoped to one local database identity."""
    return database.with_name(f"{database.stem}.pricing-profile.json")


async def _pricing_profile_request(request: Request) -> dict[str, object]:
    """Read a bounded JSON object without relying on Content-Length."""
    chunks: list[bytes] = []
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > MAX_PROFILE_BYTES:
            raise HTTPException(status_code=413, detail="pricing profile exceeds maximum size")
        chunks.append(chunk)
    try:
        payload = json.loads(b"".join(chunks))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail="pricing profile must be valid JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="pricing profile must be a JSON object")
    return payload


UsageSource = Literal["session-jsonl", "codex-hook"]


@dataclass(frozen=True)
class SourceService:
    name: UsageSource
    database: Path
    recent_only: bool
    service: UsageService


def _source_service(name: UsageSource, base: Path, source_root: Path | None, pricing_profile: Path | None,
                    recent_only: bool, hook_spool: Path | None, *, strict_discovery: bool = False,
                    effort_store: Path | None = None) -> SourceService:
    if name == HOOK_SOURCE:
        if hook_spool is None:
            raise ValueError("AGENT_USAGE_HOOK_SPOOL is required for codex-hook")
        database = hook_database(base, hook_spool)
        store_path = recent_database(database)
        pricing_profile = default_pricing_profile_path(database)
        for output in (store_path, pricing_profile, Path(f"{store_path}-wal"), Path(f"{store_path}-shm")):
            if (output.resolve() == hook_spool.resolve() or output.is_symlink()
                    or (output.exists() and output.stat().st_nlink != 1)):
                raise ValueError("Hook capture, snapshots, and pricing require distinct local files")
        telemetry_log = os.getenv("AGENT_USAGE_CODEX_OTEL_LOG")
        sessions_root = source_root if source_root is not None else codex_sessions_root()
        return SourceService(name, store_path, True, HookUsageService(
            RecentUsageStore(store_path), hook_spool, PricingProfileStore(pricing_profile),
            name_index=codex_name_index(sessions_root), telemetry_log=Path(telemetry_log) if telemetry_log else None,
            effort_store=effort_store,
        ))

    store_path = recent_database(base) if recent_only else base
    source_root = source_root or Path(os.getenv("CODEX_SESSIONS_DIR", Path.home() / ".codex" / "sessions"))
    pricing_profile = pricing_profile or Path(os.getenv("AGENT_USAGE_PRICING_PROFILE", default_pricing_profile_path(base)))
    store = RecentUsageStore(store_path) if recent_only else UsageStore(store_path)
    return SourceService(name, store_path, recent_only, UsageService(
        store, source_root, PricingProfileStore(pricing_profile), strict_discovery=strict_discovery,
    ))


async def _collect_periodically(collect: Callable, interval: float, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.to_thread(collect)
        except Exception as exc:
            # Source failures can contain local paths. Report only the exception class.
            logger.warning("Background usage collection failed (%s)", type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            continue


def create_app(*, database: Path | None = None, source_root: Path | None = None,
               static_dir: Path | None = None, pricing_profile: Path | None = None,
               recent_only: bool = False, usage_source: str | None = None,
               hook_spool: Path | None = None, selectable_sources: bool = False,
               collection_interval: float | None = None,
               claude_projects: Path | None = None,
               usage_limit_history: Path | None = None) -> FastAPI:
    if collection_interval is not None and (not math.isfinite(collection_interval) or collection_interval <= 0):
        raise ValueError("collection_interval must be positive")
    base = database or Path(os.getenv("AGENT_USAGE_DB", "agent-usage-insights.sqlite3"))
    if usage_source is None:
        usage_source = os.getenv("AGENT_USAGE_SOURCE", HOOK_SOURCE)
    if usage_source not in {"session-jsonl", HOOK_SOURCE}:
        raise ValueError("AGENT_USAGE_SOURCE must be session-jsonl or codex-hook")
    if hook_spool is None:
        configured_spool = os.getenv("AGENT_USAGE_HOOK_SPOOL")
        hook_spool = Path(configured_spool) if configured_spool else Path.home() / ".runfacet-hook" / "hook.sqlite3"
    if re.search(r"\.codex-hook-[a-f0-9]{24}(\.|$)", base.name):
        raise ValueError("AGENT_USAGE_DB requires the base database path")
    alternate = "session-jsonl" if usage_source == HOOK_SOURCE else HOOK_SOURCE
    sources = [usage_source]
    if selectable_sources and (usage_source == HOOK_SOURCE or hook_spool.is_file()):
        sources.append(alternate)

    # Validate identities before initializing either output database.
    if len(sources) == 2:
        legacy_db = recent_database(base) if recent_only else base
        legacy_price = pricing_profile or Path(os.getenv("AGENT_USAGE_PRICING_PROFILE", default_pricing_profile_path(base)))
        hook_base = hook_database(base, hook_spool)
        hook_db = recent_database(hook_base)
        hook_files = {path.resolve() for path in (
            hook_spool, Path(f"{hook_spool}-wal"), Path(f"{hook_spool}-shm"),
            hook_db, Path(f"{hook_db}-wal"), Path(f"{hook_db}-shm"),
            default_pricing_profile_path(hook_base),
        )}
        legacy_outputs = (legacy_db, legacy_price, Path(f"{legacy_db}-wal"), Path(f"{legacy_db}-shm"))
        if any(path.resolve() in hook_files or (path.exists() and path.stat().st_nlink != 1)
               for path in legacy_outputs):
            raise ValueError("Selectable sources require independent snapshot and pricing files")

    effort_store = None
    if HOOK_SOURCE in sources and os.getenv("AGENT_USAGE_CODEX_OTEL_INGEST", "1") == "1":
        effort_store = hook_spool.absolute().with_name("codex-otel-effort.sqlite3")
        if effort_store == hook_spool.absolute():
            raise ValueError("Hook and effort stores must be distinct")

    providers = {
        name: _source_service(name, base, source_root, pricing_profile, recent_only, hook_spool,
                              strict_discovery=collection_interval is not None, effort_store=effort_store)
        for name in sources
    }
    primary = providers[usage_source]

    def claude_available() -> bool:
        return bool(claude_projects and claude_projects.is_absolute()
                    and not claude_projects.is_symlink() and claude_projects.is_dir())

    def dashboard_source(usage_source: Literal["session-jsonl", "codex-hook", "claude-code"] | None = None):
        if usage_source == "claude-code":
            if not claude_available():
                raise HTTPException(status_code=409, detail="Claude Code projects unavailable")
            return None
        return requested_source(usage_source)

    saved_claude = None

    def refresh_claude():
        nonlocal saved_claude
        try:
            saved_claude = collect_pairs(claude_projects, save_all=True)
        except Exception:
            saved_claude = None
            raise

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if collection_interval is None:
            yield
            return
        stop = asyncio.Event()
        collectors = [lambda: primary.service.refresh(mode="full", scheduled=True)]
        if claude_projects is not None:
            collectors.append(refresh_claude)
        tasks = [asyncio.create_task(_collect_periodically(fn, collection_interval, stop)) for fn in collectors]
        try:
            yield
        finally:
            stop.set()
            await asyncio.gather(*tasks)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.usage_service = primary.service

    def requested_source(usage_source: UsageSource | None = None) -> SourceService:
        if usage_source is None:
            return primary
        provider = providers.get(usage_source)
        if provider is None:
            raise HTTPException(status_code=409, detail="Data source is not configured")
        return provider

    @app.exception_handler(HookSourceUnavailable)
    async def hook_unavailable(_request: Request, _error: HookSourceUnavailable) -> JSONResponse:
        return JSONResponse({"detail": "Codex Hook capture unavailable"}, status_code=503)

    @app.exception_handler(SourceDiscoveryUnavailable)
    async def source_unavailable(_request: Request, _error: SourceDiscoveryUnavailable) -> JSONResponse:
        return JSONResponse({"detail": "Usage source directory unavailable"}, status_code=503)

    @app.middleware("http")
    async def loopback_only(request: Request, call_next):
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        if not _loopback_host(host) or (origin is not None and not _same_origin(origin, host)):
            return JSONResponse({"detail": "loopback origin required"}, status_code=403, headers=SECURITY_HEADERS)
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    @app.get("/api/v1/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "database": "ok", "adapter": "supported"}

    if effort_store is not None:
        @app.post("/v1/logs")
        async def codex_effort_export(request: Request) -> dict:
            if request.headers.get("origin") is not None or request.headers.get("sec-fetch-site") is not None:
                raise HTTPException(status_code=403, detail="local exporter required")
            media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if media_type != "application/json" or request.headers.get("content-encoding", "identity") != "identity":
                raise HTTPException(status_code=415, detail="uncompressed OTLP JSON required")
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_EXPORT_BYTES:
                    raise HTTPException(status_code=413, detail="OTLP batch exceeds maximum size")
                body.extend(chunk)
            try:
                payload = json.loads(body)
                if not isinstance(payload, dict) or not isinstance(payload.get("resourceLogs"), list):
                    raise ValueError
            except (ValueError, RecursionError) as exc:
                raise HTTPException(status_code=400, detail="invalid OTLP JSON") from exc
            try:
                await asyncio.to_thread(record_effort, effort_store, effort_samples(payload))
            except (OSError, ValueError, sqlite3.Error) as exc:
                raise HTTPException(status_code=503, detail="local effort store unavailable") from exc
            return {}

    def readiness_database_check() -> None:
        # A bounded read-only check, independent of the normal sync API pool.
        conn = sqlite3.connect(primary.database.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("SELECT 1 FROM source_sessions LIMIT 1").fetchone()
            if usage_source == HOOK_SOURCE and conn.execute("SELECT 1 FROM snapshots LIMIT 1").fetchone() is None:
                raise ValueError("Hook snapshot unavailable")
        finally:
            conn.close()

    @app.get("/api/v1/readiness")
    async def readiness() -> dict[str, str]:
        """Side-effect-free dashboard probe; never start a source refresh."""
        if static_dir is None or not (static_dir / "index.html").is_file():
            raise HTTPException(status_code=503, detail="dashboard assets unavailable")
        try:
            await asyncio.to_thread(readiness_database_check)
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            raise HTTPException(status_code=503, detail="dashboard database unavailable") from exc
        return {"status": "ready"}

    @app.get("/api/v1/data-sources")
    def data_sources() -> dict[str, object]:
        available = list(providers)
        if claude_available():
            available.append("claude-code")
        return {"default": primary.name, "available": available}

    @app.post("/api/v1/compatibility-check")
    def compatibility_check(source: SourceService = Depends(requested_source)) -> dict[str, object]:
        return source.service.compatibility_check()

    @app.get("/api/v1/pricing-profile")
    def get_pricing_profile(source: SourceService = Depends(requested_source)) -> dict[str, object]:
        """Return the active editable profile and provenance, never its local path."""
        profile = source.service.active_pricing_profile()
        return {"pricing": profile.api_view(), "profile": profile_document(profile), "profile_digest": profile_digest(profile)}

    @app.put("/api/v1/pricing-profile")
    async def put_pricing_profile(request: Request, source: SourceService = Depends(requested_source)) -> dict[str, object]:
        """Validate and atomically activate a local pricing profile."""
        try:
            snapshot, profile = source.service.activate_pricing_profile(await _pricing_profile_request(request),
                                                                expected_digest=request.headers.get("If-Match"))
        except PricingProfileConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except PricingProfileError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"pricing": profile.api_view(), "profile": profile_document(profile), "snapshot_id": snapshot["snapshot_id"]}

    @app.delete("/api/v1/pricing-profile")
    def reset_pricing_profile(source: SourceService = Depends(requested_source)) -> dict[str, object]:
        """Remove the local override and reprice with bundled immutable defaults."""
        try:
            snapshot, profile = source.service.reset_pricing_profile()
        except PricingProfileError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"pricing": profile.api_view(), "profile": profile_document(profile), "snapshot_id": snapshot["snapshot_id"]}

    def selected_pair(saved, account):
        if account not in saved:
            raise HTTPException(status_code=404, detail="Claude selection unavailable")
        return choose_pair(saved, account)

    @app.get("/api/v1/snapshot-status")
    def snapshot_status(source: SourceService | None = Depends(dashboard_source), claude_account: str | None = None) -> dict[str, str | None]:
        if source is None:
            current = saved_claude
            if current is None:
                raise HTTPException(status_code=503, detail="Saved snapshot unavailable")
            raw = selected_pair(current, claude_account)[1]
            return {"snapshot_id": raw["snapshot_id"], "generated_at": raw["generated_at"],
                    "collection_checked_at": raw["generated_at"]}
        try:
            with closing(sqlite3.connect(source.database.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
                row = conn.execute("""
                    SELECT snapshot_id, generated_at,
                        (SELECT value FROM health_meta WHERE key='last_collection_at')
                    FROM snapshots ORDER BY generated_at DESC LIMIT 1
                """).fetchone()
        except sqlite3.Error as exc:
            raise HTTPException(status_code=503, detail="Saved snapshot unavailable") from exc
        return {"snapshot_id": row[0] if row else None, "generated_at": row[1] if row else None,
                "collection_checked_at": row[2] if row and collection_interval is not None else None}

    @app.get("/api/v1/activity")
    def activity(source: SourceService | None = Depends(dashboard_source),
                 claude_account: str | None = None, saved_only: bool = False,
                 project: list[str] | None = Query(default=None),
                 model: list[str] | None = Query(default=None),
                 reasoning: list[str] | None = Query(default=None)):
        scope = {"project": project or [], "model": model or [], "reasoning": reasoning or []}
        try:
            if source is None:
                current = saved_claude
                if current is None:
                    if saved_only or collection_interval is not None:
                        raise HTTPException(status_code=503, detail="Saved Activity unavailable")
                    current = collect_pairs(claude_projects, claude_account)
                return claude_activity(selected_pair(current, claude_account)[1], scope, datetime.now(UTC))
            return saved_activity(source.database, source.name, scope, datetime.now(UTC))
        except (LookupError, sqlite3.Error) as exc:
            raise HTTPException(status_code=503, detail="Saved Activity unavailable") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid Activity request") from exc

    @app.get("/api/v1/usage-limits")
    def usage_limits(usage_source: Literal["session-jsonl", "codex-hook", "claude-code"] | None = None, claude_account: str | None = None, saved_only: bool = False):
        if usage_source == "claude-code":
            if not claude_available():
                raise HTTPException(status_code=409, detail="Claude Code unavailable")
            current = saved_claude
            if current is None:
                if saved_only or collection_interval is not None:
                    raise HTTPException(status_code=503, detail="Saved limits unavailable")
                current = collect_pairs(claude_projects, claude_account)
            return selected_pair(current, claude_account)[1]["claude_limits"]
        history = usage_limit_history
        if history is None and collection_interval is not None and sys.platform == "darwin":
            history = default_history_path()
        return read_usage_limits(history, datetime.now(UTC))

    @app.get("/api/v1/snapshot")
    def snapshot(source: SourceService | None = Depends(dashboard_source),
                 claude_account: str | None = None, saved_only: bool = False,
                 period: Literal["30m", "1h", "3h", "12h", "24h", "3d", "7d", "30d", "90d"] | None = None,
                 metric: Literal["tokens", "cost"] = "tokens",
                 breakdown: Literal["model", "model_reasoning", "project"] = "model",
                 series_breakdown: Literal["total", "model", "model_reasoning", "project"] = "total",
                 include_series_variants: bool = False,
                 include_breakdown_variants: bool = False,
                 project: list[str] | None = Query(default=None),
                 model: list[str] | None = Query(default=None),
                 reasoning: list[str] | None = Query(default=None),
                 sort: Literal["id", "thread_id", "title", "project", "model", "reasoning", "updated_at", "input_tokens", "cached_input_tokens", "cache_write_tokens", "output_tokens", "reasoning_tokens", "total_tokens", "estimated_cost", "quality"] = "total_tokens",
                 direction: Literal["asc", "desc"] = "desc",
                 limit: Literal["25", "50", "100", "all"] = "50",
                 page: Annotated[int, Query(ge=1)] = 1,
                 start: str | None = Query(default=None, max_length=40),
                 end: str | None = Query(default=None, max_length=40),
                 interval_minutes: int | None = Query(default=None, ge=1, le=4320)) -> JSONResponse:
        try:
            filters = dict(period=period or ("3d" if source and source.recent_only else "90d"), metric=metric, breakdown=breakdown,
                                series_breakdown=series_breakdown, include_series_variants=include_series_variants,
                                include_breakdown_variants=include_breakdown_variants,
                                project=project or [],
                                model=model or [], reasoning=reasoning or [], sort=sort,
                                direction=direction, limit=limit, page=page, start=start, end=end,
                                interval_minutes=interval_minutes)
            if source is None:
                try:
                    if saved_only:
                        current = saved_claude
                        if current is None:
                            raise HTTPException(status_code=503, detail="Saved snapshot unavailable")
                        service, raw, profile = selected_pair(current, claude_account)
                        result = service._filter(raw, profile, **filters)
                    else:
                        _, _, result = claude_snapshot(claude_projects, claude_account, **filters)
                except (OSError, ValueError, sqlite3.Error) as exc:
                    raise HTTPException(status_code=503, detail="Claude Code usage unavailable") from exc
                return JSONResponse({**result, "data_sources": data_sources(), "background_collection": False})
            result = source.service.snapshot(**filters)
            result = {**result, "usage_source": source.name, "data_sources": data_sources()}
            if collection_interval is not None:
                result["background_collection"] = source.name == primary.name
                result["collection_checked_at"] = snapshot_status(source)["collection_checked_at"]
            return JSONResponse(result)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/v1/refresh")
    def refresh(source: SourceService | None = Depends(dashboard_source), mode: Literal["full", "active"] = "full") -> JSONResponse:
        # The next local Claude snapshot always scans the selected source afresh.
        if source is None:
            return JSONResponse({"usage_source": "claude-code"})
        return JSONResponse(source.service.refresh(mode=mode))

    @app.post("/api/v1/update-check")
    def update_check() -> dict[str, str]:
        return {"status": "current", "source": "local-manifest"}

    @app.get("/THIRD_PARTY_NOTICES.md", include_in_schema=False)
    def third_party_notices() -> FileResponse:
        notice = third_party_notices_path()
        # A fixed, repository-owned file only; arbitrary filesystem paths are never accepted.
        if not notice.is_file():
            return JSONResponse({"detail": "notice unavailable"}, status_code=404)
        return FileResponse(notice, media_type="text/markdown; charset=utf-8")

    if static_dir and static_dir.is_dir():
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="static")
    return app


def main() -> None:
    import uvicorn
    # Binding is intentionally fixed: this app is never exposed to a LAN interface.
    assets = default_static_dir()
    if assets is None:
        print("Runfacet: frontend/dist is not built; serving loopback API only.")
    app = create_app(static_dir=assets, recent_only=True,
                     claude_projects=Path.home() / ".claude" / "projects",
                     selectable_sources=os.getenv("AGENT_USAGE_SELECTABLE_SOURCES") == "1",
                     collection_interval=BACKGROUND_COLLECTION_SECONDS)
    uvicorn.run(app, host="127.0.0.1", port=configured_port())
