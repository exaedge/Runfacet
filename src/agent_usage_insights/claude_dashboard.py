"""On-demand Claude Code snapshots shared by the Mac helper, Web and CLI."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from datetime import UTC, datetime, timedelta
from tempfile import TemporaryDirectory

from .claude_code import read_claude, account_pair
import json
import os
import stat
from .conversation_health import summarize_health, summarize_all_descendant_compactions
from .claude_signals import signal_path, limits, telemetry
from .pricing import MAX_PROFILE_BYTES, PricingProfile, ModelPrice, validate_profile
from .service import UsageService
from .store import UsageStore


# https://platform.claude.com/docs/en/about-claude/pricing
# Standard API USD / million tokens. The base write price covers five minutes.
CLAUDE_PRICES = PricingProfile("bundled", "anthropic-standard", 1, "anthropic-2026-12-26",
                               "USD", "2026-12-26", {
    "claude-sonnet-5-6": ModelPrice(2, .10, 2.5, 10),
    "claude-sonnet-5-5": ModelPrice(2, .10, 2.5, 10),
    "claude-sonnet-5": ModelPrice(2, .20, 2.5, 10),
    "claude-opus-5-6": ModelPrice(4, .20, 5, 20),
    "claude-opus-5-5": ModelPrice(4, .20, 5, 20),
})


def _local_home(projects):
    # The packaged helper uses an isolated HOME.
    from pwd import getpwuid
    try:
        home = Path(getpwuid(os.getuid()).pw_dir)
    except KeyError:
        return None
    if projects == home / ".claude/projects" and not projects.parent.is_symlink():
        return home
    return None


def local_claude_prices(projects: Path) -> PricingProfile:
    """Project only Claude rates from the managed catalog, once per scan."""
    home = _local_home(projects)
    if home is None:
        return CLAUDE_PRICES
    folder = home / "Library/Application Support/Runfacet/Managed Codex"
    try:
        if folder.is_symlink() or folder.parent.is_symlink():
            return CLAUDE_PRICES
        with os.fdopen(os.open(folder / "pricing.json", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                    or info.st_size > MAX_PROFILE_BYTES):
                return CLAUDE_PRICES
            data = stream.read(MAX_PROFILE_BYTES + 1)
            if len(data) > MAX_PROFILE_BYTES:
                return CLAUDE_PRICES
            profile = validate_profile(json.loads(data))
    except (ValueError, OSError, RecursionError):
        return CLAUDE_PRICES
    rates = {model: price for model, price in profile.rates.items() if model.startswith("claude-")}
    if not rates or profile.currency != "USD":
        return CLAUDE_PRICES
    return replace(profile, provenance=CLAUDE_PRICES.provenance, rates={**CLAUDE_PRICES.rates, **rates})


class ClaudeUsageService(UsageService):
    claude_prices = CLAUDE_PRICES

    def _metadata_index(self) -> dict[str, dict[str, str]]:
        # Never join Claude sessions to the Codex title or workspace indexes.
        return {}

    def _refresh_full(self, profile: PricingProfile, *, scheduled: bool = False) -> dict[str, object]:
        profile = self.claude_prices
        if hasattr(self, "batch"):
            changed = self.batch
            del self.batch
        else:
            # The standalone preview reads the full source once.
            self.observations = {}
            changed, self.diagnostics = read_claude(self.source_root, health=self.observations)
        self.sessions = [session for session, _ in changed]
        return self.store.commit_refresh(
            changed, {usage.source_key for usage, _ in changed},
            lambda conn, rows: self._build_from_rows(conn, rows, profile),
            profile.profile_version,
        )

    def _refresh_active(self, profile: PricingProfile) -> dict[str, object]:
        return self._refresh_full(profile)


def _local_identity(projects):
    home = _local_home(projects)
    if home is None:
        return "unassigned", {}
    try:
        with os.fdopen(os.open(projects.parent.parent / ".claude.json",
                               os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
            info = os.fstat(stream.fileno())
            if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_size <= 8388608:
                profile = json.loads(stream.read(8388609))["oauthAccount"]
                pair = account_pair(profile)
                if pair != "unassigned":
                    return pair, profile
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return "unassigned", {}


def active_pair(projects):
    return _local_identity(projects)[0]


def _label(pair, active, identity, multiple):
    if pair == "unassigned":
        return "Unassigned"

    def clean(key):
        value = identity.get(key)
        if not isinstance(value, str) or not value.isprintable() or len(value) > 254:
            return ""
        return value.strip()

    # A current login does not establish ownership of older workspaces.
    if pair[:24] == active[:24]:
        email = clean("emailAddress")
        org = clean("organizationName") if pair == active else ""
        label = " · ".join(part for part in (email, org) if part)
        if label:
            return label + (" · " + pair[25:31] if multiple else "")
    return f"Account {pair[:6]} · Workspace {pair[25:31]}"


def choose_pair(saved, account):
    if account not in saved:
        raise ValueError("Unknown Claude account")
    return saved[account]


def collect_claude(projects: Path, account=None):
    return choose_pair(collect_pairs(projects, account), account)


def collect_pairs(projects: Path, account=None, *, save_all=False):
    """Normalize locally on selection. Only the projected metadata outlives the private store."""
    if not projects.is_absolute() or projects.is_symlink() or not projects.is_dir():
        raise ValueError("Claude Code projects unavailable")
    observations, ownership = {}, {}
    changed, diagnostics = read_claude(projects, health=observations, ownership=ownership)
    prices = local_claude_prices(projects)
    active, identity = _local_identity(projects)
    groups = {active: []}
    known = {}
    for session, info in changed:
        pair, owner = ownership[session.id]
        groups.setdefault(pair, []).append((session, info))
        known.setdefault(owner, set()).add(pair)
    path = signal_path(projects)
    now = datetime.now(UTC)

    def belongs(owner):
        pairs = known.get(owner, set())
        return next(iter(pairs)) if len(pairs) == 1 else "unassigned"

    def unknown(owner):
        return belongs(owner) == "unassigned"

    recent = telemetry(path, now - timedelta(hours=72), now, unknown)
    if (limits(path, now, unknown)["available"] or recent["requests"]
            or recent["compactions"] or any(len(values) > 1 for values in known.values())):
        groups.setdefault("unassigned", [])
    choices = []
    for pair, batch in groups.items():
        multiple = sum(other[:24] == pair[:24] for other in groups) > 1
        label = _label(pair, active, identity, multiple)
        choices.append(dict(id=pair, label=label, current=pair == active and pair != "unassigned",
                            last_seen=max((s.updated_at for s, _ in batch), default=None)))
    saved = {}
    for pair, batch in groups.items():
        if save_all or pair == (account or active):
            saved[pair] = _project_pair(projects, batch, observations, diagnostics, pair, choices,
                                        lambda owner: belongs(owner) == pair, now, prices)
    if active in saved:
        saved[None] = saved[active]
    return saved


def _project_pair(projects, batch, observations, diagnostics, pair, choices, accepts, now, prices):
    with TemporaryDirectory(prefix="runfacet-claude-") as directory:
        service = ClaudeUsageService(UsageStore(Path(directory) / "usage.sqlite3"), projects)
        service.claude_prices = prices
        service.batch = batch
        service.observations = {s.id: observations[s.id] for s, _ in batch}
        service.diagnostics = diagnostics
        service.refresh()
        raw = service.store.latest_snapshot()
        if raw is None:
            raise ValueError("Claude Code usage unavailable")
        # SQLite preserves ordinal within each session, including timestamp ties.
        samples = {session.id: iter(session.points) for session in service.sessions}
        for point in raw["__timeline"]:
            sample = next(samples[point["id"]])
            if (sample.observed_at, sample.model) != (point["observed_at"], point["model"]):
                raise ValueError("Claude sample order mismatch")
            point["thinking_known"] = not sample.thinking_issue
            point["cache_write_1h"] = sample.cache_write_1h
        raw["claude_rates"] = [
            dict(model=model, input=r.input, cached_input=r.cached_input, cache_write=r.cache_write,
                 cache_write_1h=2*r.input, output=r.output) for model, r in prices.rates.items()
        ]
        sources = service.observations
        parents = {key: val.parent_thread_id for key, val in sources.items()}
        complete = not any(service.diagnostics[k] for k in
                           ("limits", "malformed", "skipped_files", "oversized_record", "missing_identity"))
        summaries = {key: summarize_health([source], key, declared_source_set_complete=complete,
                                            collected_at=raw["generated_at"])
                     for key, source in sources.items()}
        descendants = summarize_all_descendant_compactions(sources.values(), parents, summaries,
                                                           population_complete=complete)
        for row in raw.get("__conversation_metadata", raw["conversations"]):
            owner = row["id"]
            if owner in summaries:
                row["health"] = summaries[owner]
                if not parents[owner]:
                    row["health"]["descendants_compaction"] = descendants.get(owner)
        del service.observations
        raw["usage_source"] = "claude-code"
        raw["claude_accounts"] = dict(selected=pair, choices=choices)
        raw["claude_limits"] = limits(signal_path(projects), now, accepts)
        raw["claude_otel"] = telemetry(signal_path(projects), now - timedelta(hours=72), now, accepts)
        raw["claude_diagnostics"] = service.diagnostics
        service.sessions = []
        return service, raw, prices


def claude_activity(raw, scope, now):
    from .activity import project_activity
    return {**project_activity(raw, scope, now), "claude_accounts": raw.get("claude_accounts"), "claude_limits": raw.get("claude_limits"),
            "claude_otel": raw.get("claude_otel")}


def claude_snapshot(projects: Path, claude_account=None, **filters):
    service, raw, profile = collect_claude(projects, claude_account)
    return raw, profile, service._filter(raw, profile, **filters)
