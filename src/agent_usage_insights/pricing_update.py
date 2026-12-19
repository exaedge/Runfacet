"""Operator-driven pricing updates. Only the local dashboard receives requests."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler

from .pricing import (CATALOG_PATH, MAX_PROFILE_BYTES, PricingProfileError,
                      profile_digest, profile_document, validate_catalog, validate_profile)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("dashboard redirects are not permitted")


def read_document(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        raise ValueError("document must be a regular file")
    with path.open("rb") as stream:
        contents = stream.read(MAX_PROFILE_BYTES + 1)
    if len(contents) > MAX_PROFILE_BYTES:
        raise ValueError("document exceeds size limit")
    document = json.loads(contents)
    if not isinstance(document, dict):
        raise ValueError("document must be an object")
    return document


def write_document(path: Path, document: dict) -> None:
    """Replace a single explicit owner-only artifact atomically."""
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("output must not be a symlink or directory")
    contents = (json.dumps(document, indent=2, allow_nan=False) + "\n").encode()
    if len(contents) > MAX_PROFILE_BYTES:
        raise ValueError("document exceeds size limit")
    descriptor, temporary = tempfile.mkstemp(prefix=".pricing-update-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class Dashboard:
    def __init__(self, port: int):
        if not 1 <= port <= 65535:
            raise ValueError("invalid dashboard port")
        self.url = f"http://127.0.0.1:{port}/api/v1/pricing-profile"
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, profile: dict | None = None, digest: str | None = None) -> dict:
        headers = {"Content-Type": "application/json"}
        if digest:
            headers["If-Match"] = digest
        request = Request(self.url, data=None if profile is None else json.dumps(profile).encode(),
                          headers=headers, method="GET" if profile is None else "PUT")
        with self.opener.open(request, timeout=30) as response:
            contents = response.read(MAX_PROFILE_BYTES + 1)
        if len(contents) > MAX_PROFILE_BYTES:
            raise ValueError("dashboard response exceeds size limit")
        result = json.loads(contents)
        validate_profile(result["profile"])
        return result

    def current(self) -> dict:
        result = self.request()
        if result.get("profile_digest") != profile_digest(validate_profile(result["profile"])):
            raise ValueError("dashboard lacks conditional pricing updates; restart with current code")
        return result["profile"]


def prepare(catalog: dict, before: dict, replace_models: list[str]) -> dict:
    published = profile_document(validate_catalog(catalog))
    before = profile_document(validate_profile(before))
    if before["currency"] != published["currency"]:
        raise ValueError("catalog and active currency differ; conversion is not supported")
    if set(replace_models) - set(published["model_rates"]):
        raise ValueError("replacement model is absent from catalog")
    after = {**published, "model_rates": {model: dict(rate) for model, rate in before["model_rates"].items()}}
    added, changed, preserved = [], [], []
    for model, rate in published["model_rates"].items():
        previous = before["model_rates"].get(model)
        if previous is None:
            after["model_rates"][model] = rate
            added.append(model)
        elif previous != rate:
            if model in replace_models:
                after["model_rates"][model] = rate
                changed.append({"model": model, "before": previous, "after": rate})
            else:
                preserved.append({"model": model, "active": previous, "catalog": rate})
    validate_profile(after)
    return {"schema_version": 1, "before": before, "after": after,
            "catalog": catalog, "replace_models": sorted(set(replace_models)),
            "summary": {"added": added, "changed": changed, "preserved": preserved,
                        "kept_outside_catalog": sorted(set(before["model_rates"]) - set(published["model_rates"]))}}


def validate_candidate(document: dict) -> dict:
    if set(document) != {"schema_version", "before", "after", "catalog", "replace_models", "summary"}:
        raise ValueError("invalid candidate fields")
    if document["schema_version"] != 1 or not isinstance(document["replace_models"], list):
        raise ValueError("invalid candidate version or replacement list")
    expected = prepare(document["catalog"], document["before"], document["replace_models"])
    if document != expected:
        raise ValueError("candidate differs from validated catalog merge; prepare again")
    return document


def apply(dashboard: Dashboard, candidate: dict, backup: Path, *, rollback: bool = False) -> dict:
    candidate = validate_candidate(candidate)
    before, after = candidate["before"], candidate["after"]
    expected, target = (after, before) if rollback else (before, after)
    if dashboard.current() != expected:
        raise ValueError("active pricing changed; prepare again or review recovery manually")
    if not rollback:
        write_document(backup, candidate)
    result = dashboard.request(target, profile_digest(validate_profile(expected)))
    if result["profile"] != target or dashboard.current() != target:
        raise ValueError("pricing read-back failed; retain backup and inspect active profile before retry")
    return {"status": "restored" if rollback else "applied", "pricing": result["pricing"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=28768)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="validate catalog offline")
    check.add_argument("--catalog", type=Path, default=CATALOG_PATH)
    draft = commands.add_parser("prepare", help="save reviewed merge candidate; active pricing is unchanged")
    draft.add_argument("--catalog", type=Path, default=CATALOG_PATH)
    draft.add_argument("--candidate", type=Path, required=True)
    draft.add_argument("--replace-model", action="append", default=[])
    activate = commands.add_parser("apply", help="apply candidate and retain one rollback generation")
    activate.add_argument("--candidate", type=Path, required=True)
    activate.add_argument("--backup", type=Path, required=True)
    restore = commands.add_parser("rollback", help="restore saved pre-update profile")
    restore.add_argument("--backup", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            catalog = read_document(args.catalog)
            validated = validate_catalog(catalog)
            result = {"status": "valid", "profile_version": validated.profile_version,
                      "currency": validated.currency, "models": len(catalog["profile"]["model_rates"]),
                      "checked_at": catalog["checked_at"]}
        elif args.command == "prepare":
            candidate = prepare(read_document(args.catalog), Dashboard(args.port).current(), args.replace_model)
            if args.candidate.resolve() == args.catalog.resolve():
                raise ValueError("candidate must not overwrite catalog")
            write_document(args.candidate, candidate)
            result = {"status": "prepared", **candidate["summary"]}
        elif args.command == "apply":
            if args.candidate.resolve() == args.backup.resolve():
                raise ValueError("candidate and backup must differ")
            result = apply(Dashboard(args.port), read_document(args.candidate), args.backup)
        else:
            result = apply(Dashboard(args.port), read_document(args.backup), args.backup, rollback=True)
        print(json.dumps(result, allow_nan=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError, PricingProfileError) as exc:
        print(f"Pricing update failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
