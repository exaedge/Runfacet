"""Catalog review and one-generation restore for Runfacet-owned pricing.

Called after the native application verifies the signed catalog envelope.
All mutations run inside the existing managed-data lifecycle lock.
"""
import base64
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent_usage_insights.pricing import (BUNDLED_PRICING_PROFILE, CATALOG_PATH, MAX_PROFILE_BYTES,
                                         profile_document, profile_digest, validate_catalog, validate_profile)
from agent_usage_insights.pricing_update import prepare
from managed_hook import LifecycleError, MAX_CONFIG, atomic_json, directory, file_info, object_file, unique_object

BUNDLED_CATALOG = json.loads(CATALOG_PATH.read_text())


def digest(profile):
    return profile_digest(validate_profile(profile))


def initial_state():
    return {"baseline": profile_document(BUNDLED_PRICING_PROFILE),
            "checked_at": BUNDLED_CATALOG["checked_at"], "sources": BUNDLED_CATALOG["sources"], "sequence": 0,
            "highest_sequence": 0, "highest_payload": None, "applied_at": None, "previous": None}


class ManagedPricing:
    def __init__(self, manager):
        self.manager = manager
        self.folder = manager.root.parent / "Pricing"
        self.path = self.folder / "catalog-state.json"

    def _active(self):
        self.manager.check_files((self.manager.pricing.name,))
        raw, profile = object_file(self.manager.pricing, profile_document(BUNDLED_PRICING_PROFILE))
        return raw, profile_document(validate_profile(profile))

    def _state(self, profile):
        if not self.folder.exists() and not self.folder.is_symlink():
            return None, initial_state()
        directory(self.folder, private=True)
        info = file_info(self.path)
        if info and info.st_mode & 0o077:
            raise LifecycleError("Pricing data is not private.")
        raw, document = object_file(self.path, {"committed": initial_state(), "pending": None})
        if set(document) != {"committed", "pending"}:
            raise LifecycleError("Pricing state is invalid.")
        state = document["committed"]
        pending = document["pending"]
        if pending is not None:
            current = digest(profile)
            if current == pending["after"]:
                state = pending["state"]
            elif current != pending["before"]:
                raise LifecycleError("Pricing changed during an interrupted update.")
            atomic_json(self.path, {"committed": state, "pending": None}, raw)
            raw, _ = object_file(self.path, {})
        validate_profile(state["baseline"])
        return raw, state

    def _summary(self, profile, state):
        previous = state["previous"]
        can_restore = bool(previous and digest(profile) == previous["expected"])
        return {"profile_version": profile["profile_version"], "checked_at": state["checked_at"],
                "applied_at": state["applied_at"],
                "previous_version": previous["profile"]["profile_version"] if previous else None,
                "can_restore": can_restore,
                "restore_token": hashlib.sha256(json.dumps(previous, sort_keys=True).encode()).hexdigest() if can_restore else None}

    @staticmethod
    def _payload(request):
        raw = base64.b64decode(request["payload"], validate=True)
        if len(raw) > MAX_PROFILE_BYTES:
            raise LifecycleError("Catalog request exceeds the supported size.")
        return json.loads(raw, object_pairs_hook=unique_object)

    def _review(self, payload, profile, state):
        if set(payload) - {"sequence", "catalog", "next_url"} or not {"sequence", "catalog"} <= set(payload):
            raise LifecycleError("Invalid pricing catalog envelope.")
        sequence = payload["sequence"]
        if type(sequence) is not int or not 1 <= sequence <= 2**53 - 1:
            raise LifecycleError("Invalid pricing catalog sequence.")
        catalog = payload["catalog"]
        official = profile_document(validate_catalog(catalog))
        identity = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                             allow_nan=False).encode()).hexdigest()
        if (sequence < state["highest_sequence"] or
                (sequence == state["highest_sequence"] and identity != state["highest_payload"]) or
                catalog["checked_at"] < state["checked_at"]):
            raise LifecycleError("This pricing catalog is older than the last applied catalog.")
        baseline = state["baseline"]["model_rates"]
        current = profile["model_rates"]
        replacements = sorted(model for model in official["model_rates"]
                              if model in current and current[model] == baseline.get(model))
        candidate = prepare(catalog, profile, replacements)
        changes = []
        for model in candidate["summary"]["added"]:
            changes.append({"model": model, "before": None, "after": official["model_rates"][model], "preserved": False})
        for row in candidate["summary"]["changed"]:
            changes.append({**row, "preserved": False})
        for row in candidate["summary"]["preserved"]:
            changes.append({"model": row["model"], "before": row["active"], "after": row["catalog"], "preserved": True})
        # The state fingerprint covers both the active profile and the baseline used to classify custom rates.
        review = hashlib.sha256(json.dumps([candidate, state], sort_keys=True, separators=(",", ":"),
                                           allow_nan=False).encode()).hexdigest()
        available = sequence != state["sequence"] and official != state["baseline"]
        return candidate, identity, {"available": available, "review": review,
                                     "version": official["profile_version"], "checked_at": catalog["checked_at"],
                                     "changes": sorted(changes, key=lambda row: row["model"])}

    def _commit(self, raw, profile, state_raw, old, target, new):
        self.folder.mkdir(mode=0o700, exist_ok=True)
        directory(self.folder, private=True)
        pending = {"before": digest(profile), "after": digest(target), "state": new}
        # A durable journal preserves the old restore generation if activation fails.
        # Recovery selects the committed side from the actual active profile digest.
        journal_document = {"committed": old, "pending": pending}
        if len((json.dumps(journal_document, indent=2, allow_nan=False) + "\n").encode()) > MAX_CONFIG:
            raise LifecycleError("The local pricing catalog exceeds the supported size.")
        atomic_json(self.path, journal_document, state_raw)
        if profile != target or raw is None:
            atomic_json(self.manager.pricing, target, raw)
        _, actual = self._active()
        if actual != target:
            raise LifecycleError("Pricing read-back failed.")
        journal, _ = object_file(self.path, {})
        atomic_json(self.path, {"committed": new, "pending": None}, journal)
        return self._summary(actual, new)

    def run(self, action, request):
        if not self.manager.root.exists() and not self.manager.root.is_symlink() and action != "apply":
            if self.folder.exists():
                raise LifecycleError("Pricing folder exists without its managed data folder.")
            profile, state = profile_document(BUNDLED_PRICING_PROFILE), initial_state()
            if action == "status":
                return self._summary(profile, state)
            if action == "preview":
                return {**self._summary(profile, state), **self._review(self._payload(request), profile, state)[2]}
            raise LifecycleError("There is no previous catalog to restore.")
        with self.manager.locked(create=action == "apply"):
            raw, profile = self._active()
            state_raw, state = self._state(profile)
            if action == "status":
                return self._summary(profile, state)
            if action in {"preview", "apply"}:
                payload = self._payload(request)
                candidate, identity, result = self._review(payload, profile, state)
                if action == "preview":
                    return {**self._summary(profile, state), **result}
                if not result["available"] or result["review"] != request.get("review"):
                    raise LifecycleError("Pricing changed; review the update again.")
                target = candidate["after"]
                new = {"baseline": profile_document(validate_catalog(payload["catalog"])),
                       "checked_at": payload["catalog"]["checked_at"], "sources": payload["catalog"]["sources"],
                       "sequence": payload["sequence"],
                       "highest_sequence": payload["sequence"], "highest_payload": identity,
                       "applied_at": datetime.now(UTC).isoformat(),
                       "previous": {"profile": profile, "baseline": state["baseline"],
                                    "checked_at": state["checked_at"], "sources": state["sources"], "sequence": state["sequence"],
                                    "applied_at": state["applied_at"], "expected": digest(target)}}
            else:
                previous = state["previous"]
                if not previous or previous["expected"] != digest(profile):
                    raise LifecycleError("Pricing changed or no previous catalog is available.")
                if request.get("restore_token") != self._summary(profile, state)["restore_token"]:
                    raise LifecycleError("The previous catalog changed; review it again.")
                target = profile_document(validate_profile(previous["profile"]))
                new = {**state, "baseline": previous["baseline"], "checked_at": previous["checked_at"],
                       "sources": previous["sources"], "sequence": previous["sequence"],
                       "applied_at": previous["applied_at"], "previous": None}
            return self._commit(raw, profile, state_raw, state, target, new)

    def clear(self):
        if self.manager.telemetry_log and self.manager.telemetry_log.resolve() == self.path:
            raise LifecycleError("An external telemetry file overlaps managed storage. Move it before retrying.")
        if self.folder.exists() or self.folder.is_symlink():
            directory(self.folder, private=True)
            file_info(self.path)
            self.path.unlink(missing_ok=True)


def main():
    from managed_hook import ManagedHook
    action, root = sys.argv[1:]
    if action not in {"status", "preview", "apply", "restore"}:
        raise ValueError("invalid catalog operation")
    try:
        data = sys.stdin.buffer.read(2 * MAX_PROFILE_BYTES + 1)
        if len(data) > 2 * MAX_PROFILE_BYTES:
            raise ValueError("catalog request too large")
        request = json.loads(data, object_pairs_hook=unique_object) if data else {}
        result = ManagedPricing(ManagedHook(Path(root))).run(action, request)
    except (ValueError, OSError, RuntimeError, KeyError, TypeError) as error:
        result = {"error": str(error) if isinstance(error, LifecycleError) else "The local pricing catalog could not be processed."}
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
