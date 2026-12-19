#!/usr/bin/env python3
"""Verify deterministic public-release source and release governance gates."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
APACHE_2_OFFICIAL_SHA256 = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
PRIVATE_PUBLIC_PATHS = (
    ROOT / "AGENTS.local.md",
    ROOT / "docs/REAL_LOG_VALIDATION.md",
    ROOT / "docs/PRIVATE_ALPHA_BUILD.md",
    ROOT / "docs/ai/CURRENT_CHECKPOINT.md",
)


def fail(message: str, failures: list[str]) -> None:
    failures.append(message)


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(args),
        cwd=ROOT,
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--include-history",
        action="store_true",
        help="also require the complete reachable local history audit to pass",
    )
    args = parser.parse_args()
    failures: list[str] = []

    license_bytes = (ROOT / "LICENSE").read_bytes()
    if hashlib.sha256(license_bytes).hexdigest() != APACHE_2_OFFICIAL_SHA256:
        fail("LICENSE does not byte-match the official Apache-2.0 text", failures)
    if b"pyenv: cannot rehash" in license_bytes:
        fail("LICENSE contains shell initialization output", failures)

    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    root_package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    frontend_package = json.loads((ROOT / "frontend/package.json").read_text(encoding="utf-8"))
    if pyproject.get("license") != "Apache-2.0":
        fail("pyproject.toml license is not Apache-2.0", failures)
    if root_package.get("license") != "Apache-2.0":
        fail("package.json license is not Apache-2.0", failures)
    if frontend_package.get("license") != "Apache-2.0":
        fail("frontend/package.json license is not Apache-2.0", failures)
    version = str(pyproject.get("version"))
    if not version or any(package.get("version", version) != version for package in (root_package, frontend_package)):
        fail("declared package versions differ from pyproject.toml", failures)

    register = (ROOT / "third-party.yml").read_text(encoding="utf-8")
    if "project_license: Apache-2.0" not in register:
        fail("third-party.yml project license is not Apache-2.0", failures)
    if "release_status: unreviewed" in register:
        fail("third-party.yml still contains unreviewed public-release components", failures)

    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    if not notice.startswith("Runfacet by ExaEdge\n") or "Copyright 2026 ExaEdge" not in notice:
        fail("NOTICE is missing current Runfacet project attribution", failures)
    third_party = (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes()
    packaged_third_party = (ROOT / "src/agent_usage_insights/static/THIRD_PARTY_NOTICES.md").read_bytes()
    if third_party != packaged_third_party:
        fail("packaged third-party notices are stale", failures)
    if b"Apache ECharts 6.1.0" not in third_party or b"Apache ECharts 6.1.0 \xe2\x80\x94 NOTICE" not in third_party:
        fail("Apache ECharts license or NOTICE material is missing", failures)

    sbom = run(sys.executable, "scripts/generate-sbom.py", "--check")
    if sbom.returncode:
        fail("SBOM.cdx.json is missing or stale", failures)
    license_review_check = run(
        sys.executable, "scripts/generate-dependency-license-review.py", "--check"
    )
    if license_review_check.returncode:
        fail("DEPENDENCY_LICENSES.json is missing or stale", failures)
    else:
        sbom_payload = json.loads((ROOT / "SBOM.cdx.json").read_text(encoding="utf-8"))
        review_payload = json.loads(
            (ROOT / "DEPENDENCY_LICENSES.json").read_text(encoding="utf-8")
        )
        sbom_components = {item["purl"]: item for item in sbom_payload["components"]}
        reviewed_components = {item["purl"]: item for item in review_payload["components"]}
        if set(sbom_components) != set(reviewed_components):
            fail("dependency license review does not exactly cover the SBOM", failures)
        else:
            for purl, item in reviewed_components.items():
                expressions = [
                    entry.get("expression")
                    for entry in sbom_components[purl].get("licenses", [])
                ]
                if expressions != [item["license"]]:
                    fail(f"SBOM license mismatch for {purl}", failures)
            bundled = {
                item["name"]
                for item in reviewed_components.values()
                if item["scope"] == "bundled-runtime"
            }
            expected_bundled = {
                "echarts", "react", "react-dom", "scheduler", "tailwindcss",
                "tslib", "vite", "zrender",
            }
            if bundled != expected_bundled:
                fail("bundled-runtime inventory changed without notice review", failures)
            pending = [
                item
                for item in reviewed_components.values()
                if item["review_status"] == "needs-legal-review"
            ]
            if pending:
                fail(f"{len(pending)} SBOM components still need legal license review", failures)
            reviewed_external = [
                item
                for item in reviewed_components.values()
                if item["review_status"] == "reviewed-external-build-test-only"
            ]
            if len(reviewed_external) != 25:
                fail("reviewed external build/test-only inventory is not exactly 25 components", failures)
            for item in reviewed_external:
                if item["license"] != "MPL-2.0":
                    fail(f"unexpected license in external build/test review: {item['purl']}", failures)
                if item["scope"] not in {"build-or-test-only", "test-only"}:
                    fail(f"reviewed external component changed distribution scope: {item['purl']}", failures)
                if item["notice_disposition"] != "not-distributed":
                    fail(f"reviewed external component is marked distributed: {item['purl']}", failures)
            bundled_mpl = [
                item
                for item in reviewed_components.values()
                if item["license"] == "MPL-2.0" and item["scope"] == "bundled-runtime"
            ]
            if bundled_mpl:
                fail("MPL-2.0 component entered the bundled runtime", failures)

    tracked = set(run("git", "ls-files").stdout.splitlines())
    for path in PRIVATE_PUBLIC_PATHS[1:]:
        relative = path.relative_to(ROOT).as_posix()
        if relative in tracked or path.exists():
            fail(f"private operational file remains publishable: {relative}", failures)
    if "AGENTS.local.md" in tracked:
        fail("AGENTS.local.md is tracked", failures)
    ignored = run("git", "check-ignore", "--quiet", "AGENTS.local.md")
    if ignored.returncode:
        fail("AGENTS.local.md is not ignored", failures)

    audit_args = [sys.executable, "scripts/public-release-audit.py", "--scope"]
    audit_args.append("all" if args.include_history else "current")
    audit = run(*audit_args)
    if audit.returncode:
        fail(
            "public-release data audit is blocked; run scripts/public-release-audit.py "
            f"--scope {'all' if args.include_history else 'current'} for redacted findings",
            failures,
        )

    if failures:
        print("Public-release verification BLOCKED")
        for message in failures:
            print(f"- {message}")
        return 1

    print("Public-release verification passed for the selected local scope")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
