"""Local lifecycle for the Native distribution's own Codex recording hook."""

from contextlib import contextmanager
from datetime import UTC, datetime
import fcntl
import json
import os
from pathlib import Path
import shlex
import sqlite3
import stat
import sys
import tempfile
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_usage_insights.effort_telemetry import MAX_EXPORT_BYTES, effort_samples, record_effort
from agent_usage_insights.hook_capture import MAX_RECORD_BYTES, append_hook, normalize_hook_input
from agent_usage_insights.hook_usage import HookUsageService, HookSourceUnavailable
from agent_usage_insights.pricing import BUNDLED_PRICING_PROFILE, PricingProfileStore, profile_document
from agent_usage_insights.recent import RecentUsageStore

MAX_CONFIG = 1024 * 1024
LABEL = "Record Runfacet usage"
USAGE_FILES = ("hook.sqlite3", "usage.recent-72h.sqlite3", "codex-otel-effort.sqlite3")
SETTINGS_FILES = ("connection.json", "projection.json", "pricing.json")


class LifecycleError(ValueError):
    pass


def directory(path, *, private=False):
    info = path.lstat()
    if (path.resolve() != path or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & (0o077 if private else 0o022)):
        raise LifecycleError("The folder is not a safe, user-owned directory.")


def file_info(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
        raise LifecycleError("A linked or unowned file was left untouched.")
    return info


def read_bytes(path):
    if file_info(path) is None:
        return None
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise LifecycleError("The file changed while opening it.")
        raw = stream.read(MAX_CONFIG + 1)
    if len(raw) > MAX_CONFIG:
        raise LifecycleError("The local configuration exceeds the supported size.")
    return raw


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise LifecycleError("Duplicate configuration keys need manual review.")
        result[key] = value
    return result


def atomic_json(path, value, before):
    mode = file_info(path)
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=".runfacet-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), stat.S_IMODE(mode.st_mode) if mode else 0o600)
            json.dump(value, stream, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        if read_bytes(path) != before:
            raise LifecycleError("The configuration changed. Review it and retry.")
        if before is None:
            # Publish a new file only if nobody created it while we prepared it.
            os.link(name, path)
        else:
            os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def object_file(path, default):
    raw = read_bytes(path)
    value = default if raw is None else json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(value, dict):
        raise LifecycleError("Expected a JSON object. Review the configuration manually.")
    return raw, value


class ManagedHook:
    def __init__(self, root, codex_home=None, telemetry_log=None):
        self.root = root
        self.codex_home = codex_home
        self.telemetry_log = telemetry_log
        self.state = root / "connection.json"
        self.config = root / "projection.json"
        self.pricing = root / "pricing.json"
        self.spool, self.database, self.effort = (root / name for name in USAGE_FILES)

    @contextmanager
    def locked(self, create=False):
        if not self.root.is_absolute() or self.root != self.root.resolve():
            raise LifecycleError("The Runfacet data folder must use a direct, absolute path.")
        if create:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory(self.root, private=True)
        marker = self.root / "runfacet-managed.json"
        lock = self.root / "lifecycle.lock"
        if not create and file_info(marker) is None:
            raise LifecycleError("This folder has no Runfacet ownership marker.")
        with os.fdopen(os.open(lock, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CREAT, 0o600), "r+") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.getuid() or info.st_mode & 0o077):
                raise LifecycleError("The Runfacet operation lock is unsafe.")
            fcntl.flock(stream, fcntl.LOCK_EX)
            raw, owner = object_file(marker, {})
            if raw is None and create and set(self.root.iterdir()) == {lock}:
                owner = {"format": 1, "directory": str(self.root)}
                atomic_json(marker, owner, None)
            if owner != {"format": 1, "directory": str(self.root)}:
                raise LifecycleError("This folder has no matching Runfacet ownership marker.")
            yield

    def codex_hooks(self):
        if self.codex_home is None or not self.codex_home.exists():
            raise LifecycleError("Open Codex once to create its settings folder, then try again.")
        directory(self.codex_home)
        path = self.codex_home / "hooks.json"
        raw, config = object_file(path, {})
        hooks = config.setdefault("hooks", {})
        if not isinstance(hooks, dict):
            raise LifecycleError("The hooks object needs manual review.")
        groups = hooks.get("PostModelRequest", [])
        if not isinstance(groups, list) or not all(isinstance(group, dict) for group in groups):
            raise LifecycleError("PostModelRequest needs manual review.")
        if any(not isinstance(group.get("hooks", []), list) for group in groups):
            raise LifecycleError("PostModelRequest needs manual review.")
        return path, raw, config, hooks, groups

    @staticmethod
    def runfacet_group(group):
        for hook in group.get("hooks", []):
            if not isinstance(hook, dict):
                continue
            if hook.get("statusMessage") == LABEL:
                return True
            command = hook.get("command", "")
            if isinstance(command, str) and ("managed_hook.py" in command
                    or ("agent_usage_insights.usage_source_preview" in command and "record-hook" in command)):
                return True
        return False

    def group(self, token):
        command = shlex.join([sys.executable, "-I", "-B", str(Path(__file__).resolve()),
                              "record", str(self.root), token])
        return {"hooks": [{"type": "command", "command": command, "timeout": 3, "statusMessage": LABEL}]}

    def set_connection(self, connected):
        state_before, state = object_file(self.state, {})
        path, before, config, hooks, groups = self.codex_hooks()
        if not connected and state.get("connected") and state.get("hooks_path") != str(path):
            raise LifecycleError("The connection belongs to a different Codex settings folder.")
        token = state.get("token")
        group = self.group(token) if isinstance(token, str) else None
        # Bind removal to the exact registered group, once, even if the app moved.
        owned = state.get("group") if state.get("hooks_path") == str(path) and group else None
        count = groups.count(owned) if owned else 0
        if count > 1 or any(self.runfacet_group(item) and item != owned for item in groups):
            raise LifecycleError("A Runfacet hook is already registered or was edited. Review it in Codex manually.")
        if connected:
            if count == 1 and owned != group:
                raise LifecycleError("The installed recorder moved. Disconnect its previous entry before reconnecting.")
            if count == 1 and state.get("connected") is True:
                return
            if state.get("connected") and state.get("hooks_path") != str(path):
                raise LifecycleError("The connection belongs to a different Codex settings folder.")
            token = token if owned == group and token else uuid4().hex
            group = self.group(token)
            # Persist intent first so retry can reconcile an interrupted update.
            state.update(token=token, group=group, hooks_path=str(path),
                         since=datetime.now(UTC).isoformat(), connected=True, received=False)
            atomic_json(self.state, state, state_before)
            if count == 0:
                hooks["PostModelRequest"] = [*groups, group]
                atomic_json(path, config, before)
        elif count:
            remaining = [item for item in groups if item != owned]
            if remaining:
                hooks["PostModelRequest"] = remaining
            else:
                hooks.pop("PostModelRequest", None)
            atomic_json(path, config, before)
        if not connected and state.get("connected"):
            state["connected"] = False
            atomic_json(self.state, state, state_before)

    def owned_files(self, names):
        return [self.root / candidate for name in names
                for candidate in (name, name + "-wal", name + "-shm", name + "-journal")]

    def check_files(self, names):
        for path in self.owned_files(names):
            info = file_info(path)
            if info is not None and info.st_mode & 0o077:
                raise LifecycleError(f"{path.name} is not private and was left untouched.")

    def collect(self, state):
        self.check_files((*USAGE_FILES, *SETTINGS_FILES))
        if not state.get("connected") or not self.spool.exists():
            if not self.database.exists():
                return None
            snapshot = RecentUsageStore(self.database).latest_snapshot()
        else:
            if not self.pricing.exists():
                atomic_json(self.pricing, profile_document(BUNDLED_PRICING_PROFILE), None)
            store = RecentUsageStore(self.database)
            service = HookUsageService(store, self.spool, PricingProfileStore(self.pricing),
                                       effort_store=self.effort, telemetry_log=self.telemetry_log)
            service.refresh(scheduled=True)
            snapshot = store.latest_snapshot()
        if snapshot is None:
            return None
        needed = {"database": str(self.database), "pricing_profile": str(self.pricing)}
        before, current = object_file(self.config, {})
        if current != needed:
            atomic_json(self.config, needed, before)
        return snapshot

    def run(self, action):
        if not self.root.exists() and not self.root.is_symlink():
            if action == "refresh":
                return {"state": "setup" if self.codex_home.is_dir() else "codex-missing"}
            if action in {"disconnect", "uninstall", "uninstall-delete"}:
                if self.codex_home.exists():
                    *_, groups = self.codex_hooks()
                    if any(self.runfacet_group(group) for group in groups):
                        raise LifecycleError("Review the manually registered Runfacet hook in Codex's hooks.json.")
                return {"state": "disconnected" if action == "disconnect" else "uninstall-ready"}
            if action == "delete":
                return {"state": "removed", "cleared": True}
        with self.locked(create=action == "connect"):
            if action in {"connect", "disconnect", "uninstall", "uninstall-delete"}:
                self.set_connection(action == "connect")
            before, state = object_file(self.state, {})
            if action in {"delete", "uninstall-delete"}:
                paths = USAGE_FILES + (SETTINGS_FILES if action == "uninstall-delete" else ())
                self.check_files(paths)
                if self.telemetry_log and self.telemetry_log.resolve() in self.owned_files(paths):
                    raise LifecycleError("An external telemetry file overlaps managed storage. Move it before retrying.")
                if action == "uninstall-delete":
                    from managed_pricing import ManagedPricing
                    if self.telemetry_log and self.telemetry_log.resolve() == ManagedPricing(self).path:
                        raise LifecycleError("An external telemetry file overlaps managed storage. Move it before retrying.")
                for path in self.owned_files(paths):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        raise LifecycleError(f"Could not remove {path.name}. Close other Runfacet copies and retry.") from None
                if action == "uninstall-delete":
                    ManagedPricing(self).clear()
                return {"state": "removed", "cleared": True, "connected": bool(state.get("connected")) and action == "delete"}
            if action in {"disconnect", "uninstall"}:
                return {"state": "disconnected" if action == "disconnect" else "uninstall-ready"}
            if action == "connect":
                return {"state": "waiting"}
            snapshot = self.collect(state)
            if not snapshot:
                if state.get("connected") and not state.get("received"):
                    return {"state": "waiting"}
                return {"state": ("disconnected" if not state.get("connected") else "empty")
                        if state else "setup"}
            points = snapshot.get("__timeline", [])
            since = state.get("since", "")
            eligible = [point for point in points if datetime.fromisoformat(point["observed_at"]) >= datetime.fromisoformat(since)] if since else []
            connection = "disconnected"
            if state.get("connected"):
                connection = "ready" if state.get("received") or eligible else "waiting"
            result = {"state": connection,
                      "config": str(self.config), "hasUsage": bool(points)}
            if connection == "ready" and eligible and not state.get("received"):
                last = max(eligible, key=lambda point: point["observed_at"])
                state["received"] = True
                atomic_json(self.state, state, before)
                result["first"] = {"tokens": last["input_tokens"] + last["output_tokens"],
                                   "model": last["model"], "time": last["observed_at"]}
            return result


def main():
    action, root, *arguments = sys.argv[1:]
    if action == "record":
        manager = ManagedHook(Path(root))
        with manager.locked():
            _, state = object_file(manager.state, {})
            if len(arguments) == 1 and state.get("connected") is True and state.get("token") == arguments[0]:
                record = normalize_hook_input(sys.stdin.buffer.read(MAX_RECORD_BYTES + 1))
                append_hook(manager.spool, record)
        return
    if action == "record-effort":
        manager = ManagedHook(Path(root))
        if not manager.root.exists() and not manager.root.is_symlink():
            return
        with manager.locked():
            _, state = object_file(manager.state, {})
            if state.get("connected") is not True:
                return
            raw = sys.stdin.buffer.read(MAX_EXPORT_BYTES + 1)
            if len(raw) > MAX_EXPORT_BYTES:
                raise ValueError("OTLP batch exceeds maximum size")
            data = json.loads(raw)
            if not isinstance(data, dict) or not isinstance(data.get("resourceLogs"), list):
                raise ValueError("invalid OTLP export")
            manager.check_files((manager.effort.name,))
            since = datetime.fromisoformat(state["since"]).timestamp()
            record_effort(manager.effort, {sample for sample in effort_samples(data) if sample[1] >= since})
        return
    if action not in {"connect", "refresh", "disconnect", "delete", "uninstall", "uninstall-delete"} or len(arguments) not in {1, 2}:
        raise ValueError("invalid managed operation")
    manager = ManagedHook(Path(root), Path(arguments[0]), Path(arguments[1]) if len(arguments) == 2 else None)
    try:
        result = manager.run(action)
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as error:
        message = str(error) if isinstance(error, LifecycleError) else (
            "The local capture could not be read. Check the connection and try again."
            if isinstance(error, HookSourceUnavailable)
            else "The local operation failed. Check folder access and the configuration, then try again.")
        result = {"state": "error", "error": message}
    print(json.dumps(result))


if __name__ == "__main__":
    os.umask(0o077)
    main()
