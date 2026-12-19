#!/usr/bin/env python3
"""Generate a lock-complete third-party license review from installed metadata."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from email import policy
from email.parser import BytesParser
from pathlib import Path
from urllib.parse import quote


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "DEPENDENCY_LICENSES.json"
PYTHON_RUNTIME = {
    "annotated-doc", "annotated-types", "anyio", "click", "fastapi", "h11",
    "idna", "pydantic", "pydantic-core", "starlette", "typing-extensions",
    "typing-inspection", "uvicorn",
}
BUNDLED_JAVASCRIPT = {
    "echarts", "react", "react-dom", "scheduler", "tailwindcss", "tslib",
    "vite", "zrender",
}
OPTIONAL_JAVASCRIPT_FAMILIES = (
    (re.compile(r"^@esbuild/"), "MIT", "https://github.com/evanw/esbuild"),
    (re.compile(r"^@rolldown/binding-"), "MIT", "https://github.com/rolldown/rolldown"),
    (re.compile(r"^@tailwindcss/oxide-"), "MIT", "https://github.com/tailwindlabs/tailwindcss"),
    (re.compile(r"^lightningcss-"), "MPL-2.0", "https://github.com/parcel-bundler/lightningcss"),
)
# Exact upstream metadata for a platform-specific optional dependency.
# Use the same evidence on every host so the generated review is reproducible.
JAVASCRIPT_FALLBACK = {
    ("fsevents", "2.3.3"): ("MIT", "https://registry.npmjs.org/fsevents/2.3.3"),
    # Rolldown’s optional WASM backend is absent on native platforms.
    ("@emnapi/core", "2.0.0-beta.2"): ("MIT", "https://registry.npmjs.org/@emnapi/core/2.0.0-beta.2"),
    ("@emnapi/runtime", "2.0.0-beta.2"): ("MIT", "https://registry.npmjs.org/@emnapi/runtime/2.0.0-beta.2"),
    ("@emnapi/wasi-threads", "2.2.0"): ("MIT", "https://registry.npmjs.org/@emnapi/wasi-threads/2.2.0"),
    ("@napi-rs/wasm-runtime", "1.2.6"): ("MIT", "https://registry.npmjs.org/@napi-rs/wasm-runtime/1.2.6"),
    ("@tybys/wasm-util", "0.10.5"): ("MIT", "https://registry.npmjs.org/@tybys/wasm-util/0.10.5"),
    ("tslib", "2.9.1"): ("0BSD", "https://registry.npmjs.org/tslib/2.9.1"),
}
PYTHON_FALLBACK = {
    ("colorama", "0.4.6"): ("BSD-3-Clause", "https://pypi.org/project/colorama/0.4.6/"),
}
PERMISSIVE_SPDX = {
    "0BSD",
    "Apache-2.0",
    "Apache-2.0 OR BSD-2-Clause",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "ISC",
    "MIT",
    "PSF-2.0",
}
ATTRIBUTION_BUILD_ONLY = {"CC-BY-4.0"}
REVIEWED_EXTERNAL_BUILD_TEST_ONLY = {
    ("pypi", "certifi", "2026.11.20", "test-only", "MPL-2.0"),
    *{
        ("npm", name, version, "build-or-test-only", "MPL-2.0")
        for name in {
            "lightningcss",
            "lightningcss-android-arm64",
            "lightningcss-darwin-arm64",
            "lightningcss-darwin-x64",
            "lightningcss-freebsd-x64",
            "lightningcss-linux-arm-gnueabihf",
            "lightningcss-linux-arm64-gnu",
            "lightningcss-linux-arm64-musl",
            "lightningcss-linux-x64-gnu",
            "lightningcss-linux-x64-musl",
            "lightningcss-win32-arm64-msvc",
            "lightningcss-win32-x64-msvc",
        }
        for version in {"1.32.0", "1.33.0"}
    },
}


def normalize_python_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def installed_python() -> dict[tuple[str, str], str]:
    candidates = sorted((ROOT / ".venv" / "lib").glob("python*/site-packages/*.dist-info/METADATA"))
    result: dict[tuple[str, str], str] = {}
    for metadata_path in candidates:
        metadata = BytesParser(policy=policy.default).parsebytes(metadata_path.read_bytes())
        name = normalize_python_name(str(metadata["Name"]))
        if name == "agent-usage-insights":
            continue
        version = str(metadata["Version"])
        expression = metadata.get("License-Expression") or metadata.get("License")
        if not expression:
            raise ValueError(f"Python package has no license metadata: {name}@{version}")
        result[(name, version)] = str(expression)
    return result


def installed_javascript() -> tuple[dict[tuple[str, str], str], str | None]:
    try:
        process = subprocess.run(
            ["pnpm", "licenses", "list", "--json", "--long"],
            cwd=ROOT,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as exc:
        return {}, f"pnpm license inventory could not run ({type(exc).__name__})"
    payload: object
    try:
        payload = json.loads(process.stdout)
    except json.JSONDecodeError:
        payload = None
    result: dict[tuple[str, str], str] = {}
    if isinstance(payload, dict):
        for group, entries in payload.items():
            if group == "error" or not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                name = entry.get("name")
                versions = entry.get("versions")
                if not isinstance(name, str) or not isinstance(versions, list):
                    continue
                expression = str(entry.get("license") or group)
                for version in versions:
                    if isinstance(version, str):
                        result[(name, version)] = expression

    issue = None
    if process.returncode:
        error = payload.get("error") if isinstance(payload, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        message = error.get("message") if isinstance(error, dict) else None
        safe_code = code if isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]{1,80}", code) else None
        blocked_package = None
        if isinstance(message, str) and "package index file for " in message:
            candidate = message.split("package index file for ", 1)[1].split("(", 1)[0].strip()
            if re.fullmatch(r"(?:@[A-Za-z0-9_.-]+/)?[A-Za-z0-9_.-]+@[^\s()]+", candidate):
                blocked_package = candidate
        detail = f" ({safe_code}" if safe_code else ""
        if blocked_package:
            detail += f" for {blocked_package}"
        if detail:
            detail += ")"
        issue = f"pnpm license inventory exited {process.returncode}{detail}"
    elif not isinstance(payload, dict) or "error" in payload:
        issue = "pnpm license inventory returned invalid or incomplete JSON"
    return result, issue


def optional_javascript_license(name: str) -> tuple[str, str] | None:
    for pattern, expression, source in OPTIONAL_JAVASCRIPT_FAMILIES:
        if pattern.search(name):
            return expression, source
    return None


def scope_for(ecosystem: str, name: str, version: str) -> str:
    if ecosystem == "pypi":
        return "runtime-install-dependency" if name in PYTHON_RUNTIME else "test-only"
    # This separate tslib version is used exclusively by the WASM build backend.
    if (name, version) == ("tslib", "2.9.1"):
        return "build-or-test-only"
    return "bundled-runtime" if name in BUNDLED_JAVASCRIPT else "build-or-test-only"


def review_status(
    expression: str,
    scope: str,
    *,
    ecosystem: str | None = None,
    name: str | None = None,
    version: str | None = None,
) -> str:
    if expression in PERMISSIVE_SPDX:
        return "reviewed"
    if expression in ATTRIBUTION_BUILD_ONLY and scope == "build-or-test-only":
        return "reviewed-build-only"
    identity = (ecosystem, name, version, scope, expression)
    if identity in REVIEWED_EXTERNAL_BUILD_TEST_ONLY:
        return "reviewed-external-build-test-only"
    return "needs-legal-review"


def notice_disposition(name: str, scope: str) -> str:
    if name == "echarts":
        return "apache-notice-included"
    if scope == "bundled-runtime":
        return "canonical-license-text-included"
    if scope == "runtime-install-dependency":
        return "distributed-separately-by-package-manager"
    return "not-distributed"


class IncompleteLicenseReview(ValueError):
    def __init__(
        self,
        *,
        total: dict[str, int],
        verified: dict[str, int],
        unverified: list[tuple[str, str, str, str]],
        inventory_issue: str | None,
    ) -> None:
        self.total = total
        self.verified = verified
        self.unverified = unverified
        self.inventory_issue = inventory_issue
        super().__init__("dependency license review is incomplete")


def build() -> dict[str, object]:
    sbom = json.loads((ROOT / "SBOM.cdx.json").read_text(encoding="utf-8"))
    python_metadata = installed_python()
    javascript_metadata, inventory_issue = installed_javascript()
    components: list[dict[str, object]] = []
    total = {"pypi": 0, "npm": 0}
    verified = {"pypi": 0, "npm": 0}
    unverified: list[tuple[str, str, str, str]] = []

    for component in sbom["components"]:
        properties = {item["name"]: item["value"] for item in component["properties"]}
        lockfile = properties["agent-usage-insights:lockfile"]
        ecosystem = "pypi" if lockfile == "uv.lock" else "npm"
        name = str(component["name"])
        version = str(component["version"])
        total[ecosystem] += 1
        source: str
        if ecosystem == "pypi":
            key = (normalize_python_name(name), version)
            if key in python_metadata:
                expression = python_metadata[key]
                source = f"https://pypi.org/project/{quote(name)}/{quote(version)}/"
                evidence = "installed-core-metadata"
            elif key in PYTHON_FALLBACK:
                expression, source = PYTHON_FALLBACK[key]
                evidence = "upstream-package-metadata"
            else:
                unverified.append((ecosystem, name, version, "Python license metadata unavailable"))
                continue
            normalized_name = key[0]
        else:
            key = (name, version)
            family = optional_javascript_license(name)
            if family is not None:
                expression, source = family
                evidence = "upstream-family-package-metadata"
            elif key in JAVASCRIPT_FALLBACK:
                expression, source = JAVASCRIPT_FALLBACK[key]
                if key in javascript_metadata and javascript_metadata[key] != expression:
                    unverified.append((ecosystem, name, version, "installed license disagrees with upstream metadata"))
                    continue
                evidence = "upstream-package-metadata"
            elif key in javascript_metadata:
                expression = javascript_metadata[key]
                source = f"https://registry.npmjs.org/{quote(name, safe='')}/{quote(version)}"
                evidence = "installed-package-metadata"
            else:
                reason = "JavaScript license metadata unavailable"
                if inventory_issue:
                    reason = "JavaScript inventory incomplete; package license metadata unavailable"
                unverified.append((ecosystem, name, version, reason))
                continue
            normalized_name = name

        scope = scope_for(ecosystem, normalized_name, version)
        components.append(
            {
                "purl": component["purl"],
                "name": name,
                "version": version,
                "ecosystem": ecosystem,
                "license": expression,
                "scope": scope,
                "notice_disposition": notice_disposition(normalized_name, scope),
                "review_status": review_status(
                    expression,
                    scope,
                    ecosystem=ecosystem,
                    name=normalized_name,
                    version=version,
                ),
                "evidence": evidence,
                "source": source,
            }
        )
        verified[ecosystem] += 1

    # A failed or malformed pnpm inventory is itself incomplete evidence, even
    # when fallback metadata happens to cover every component in this SBOM.
    if unverified or inventory_issue:
        raise IncompleteLicenseReview(
            total=total,
            verified=verified,
            unverified=unverified,
            inventory_issue=inventory_issue,
        )

    components.sort(key=lambda item: str(item["purl"]))
    return {
        "schema_version": 1,
        "sbom_component_count": len(components),
        "review_policy": {
            "permissive_spdx": [
                *sorted(PERMISSIVE_SPDX),
            ],
            "attribution_build_only": sorted(ATTRIBUTION_BUILD_ONLY),
            "blocking_pending_legal": "any expression outside the explicit reviewed allowlists",
        },
        "components": components,
    }


def serialized() -> str:
    return json.dumps(build(), indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def report_incomplete(error: IncompleteLicenseReview) -> None:
    verified_total = sum(error.verified.values())
    component_total = sum(error.total.values())
    print(
        f"[UNVERIFIED] dependency license review: {verified_total}/{component_total} "
        "components have current license evidence; no artifact written",
        file=sys.stderr,
    )
    for ecosystem in ("pypi", "npm"):
        label = "PyPI" if ecosystem == "pypi" else "JavaScript"
        count = error.verified[ecosystem]
        total = error.total[ecosystem]
        status = "PASS" if count == total else "PARTIAL"
        print(f"[{status}] {label} license metadata: {count}/{total}", file=sys.stderr)
    if error.inventory_issue:
        print(f"[UNVERIFIED] {error.inventory_issue}", file=sys.stderr)
    grouped: dict[tuple[str, str], list[str]] = {}
    for ecosystem, name, version, reason in error.unverified:
        grouped.setdefault((ecosystem, reason), []).append(f"{name}@{version}")
    for (ecosystem, reason), packages in sorted(grouped.items()):
        print(f"[UNVERIFIED] {ecosystem} license metadata ({len(packages)}): {reason}", file=sys.stderr)
        for package in sorted(packages):
            print(f"  {package}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--stdout", action="store_true")
    args = parser.parse_args()
    try:
        document = build()
    except IncompleteLicenseReview as exc:
        report_incomplete(exc)
        return 2
    expected = json.dumps(document, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    if args.check:
        if not OUTPUT.is_file() or OUTPUT.read_text(encoding="utf-8") != expected:
            print("DEPENDENCY_LICENSES.json is stale", file=sys.stderr)
            return 1
        print(f"dependency license review verified: {document['sbom_component_count']} components")
        return 0
    if args.stdout:
        sys.stdout.write(expected)
        return 0
    OUTPUT.write_text(expected, encoding="utf-8")
    print(f"wrote {OUTPUT.name}")


if __name__ == "__main__":
    raise SystemExit(main())
