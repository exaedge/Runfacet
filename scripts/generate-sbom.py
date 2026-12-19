#!/usr/bin/env python3
"""Generate a deterministic CycloneDX inventory from both project lockfiles."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tomllib
import uuid
from pathlib import Path
from urllib.parse import quote


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "SBOM.cdx.json"
LICENSE_REVIEW = ROOT / "DEPENDENCY_LICENSES.json"


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def purl(kind: str, name: str, version: str) -> str:
    return f"pkg:{kind}/{quote(name, safe='/')}@{quote(version, safe='.-_')}"


def python_components() -> list[dict[str, object]]:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    components = []
    for package in lock["package"]:
        if package.get("source", {}).get("editable") == ".":
            continue
        name = str(package["name"])
        version = str(package["version"])
        package_purl = purl("pypi", name, version)
        components.append(
            {
                "type": "library",
                "bom-ref": package_purl,
                "name": name,
                "version": version,
                "purl": package_purl,
                "properties": [{"name": "agent-usage-insights:lockfile", "value": "uv.lock"}],
            }
        )
    return components


def parse_yaml_scalar(value: str) -> str:
    if value.startswith("'"):
        if len(value) < 2 or not value.endswith("'"):
            raise ValueError(f"unsupported pnpm package key scalar: {value}")
        return value[1:-1].replace("''", "'")
    if value.startswith('"'):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"unsupported pnpm package key scalar: {value}") from exc
        if not isinstance(parsed, str):
            raise ValueError(f"unsupported pnpm package key scalar: {value}")
        return parsed
    if value != value.strip() or not value:
        raise ValueError(f"unsupported pnpm package key scalar: {value}")
    return value


def parse_pnpm_package_keys(lock_text: str) -> list[str]:
    lines = lock_text.splitlines()
    try:
        start = lines.index("packages:") + 1
        end = lines.index("snapshots:")
    except ValueError as exc:
        raise ValueError("unsupported pnpm lockfile: packages/snapshots section missing") from exc
    if end <= start:
        raise ValueError("unsupported pnpm lockfile: invalid packages section")

    keys: list[str] = []
    for line in lines[start:end]:
        if not line.strip() or line.startswith("    "):
            continue
        if not line.startswith("  ") or not line.endswith(":"):
            raise ValueError(f"unsupported pnpm packages-section line: {line}")
        raw_key = line[2:-1]
        key = parse_yaml_scalar(raw_key)
        if "@" not in key:
            raise ValueError(f"unsupported pnpm package key: {key}")
        keys.append(key)
    if not keys:
        raise ValueError("unsupported pnpm lockfile: empty packages section")
    return keys


def npm_components(lock_text: str | None = None) -> list[dict[str, object]]:
    if lock_text is None:
        lock_text = (ROOT / "pnpm-lock.yaml").read_text(encoding="utf-8")

    components = []
    for key in parse_pnpm_package_keys(lock_text):
        base = key.split("(", 1)[0]
        name, version = base.rsplit("@", 1)
        if not name or not version:
            raise ValueError(f"unsupported pnpm package key: {key}")
        package_purl = purl("npm", name, version)
        components.append(
            {
                "type": "library",
                "bom-ref": package_purl,
                "name": name,
                "version": version,
                "purl": package_purl,
                "properties": [{"name": "agent-usage-insights:lockfile", "value": "pnpm-lock.yaml"}],
            }
        )
    return components


def build() -> dict[str, object]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    project_purl = purl("pypi", str(project["name"]), str(project["version"]))
    components = python_components() + npm_components()
    components.sort(key=lambda item: (str(item["purl"]), str(item["name"])))
    if LICENSE_REVIEW.is_file():
        review = json.loads(LICENSE_REVIEW.read_text(encoding="utf-8"))
        reviewed = {str(item["purl"]): item for item in review["components"]}
        purls = {str(item["purl"]) for item in components}
        if set(reviewed) != purls:
            raise ValueError("DEPENDENCY_LICENSES.json does not exactly cover the lockfile inventory")
        for component in components:
            item = reviewed[str(component["purl"])]
            component["licenses"] = [{"expression": item["license"]}]
            component["properties"].extend(
                [
                    {"name": "agent-usage-insights:scope", "value": item["scope"]},
                    {
                        "name": "agent-usage-insights:license-review-status",
                        "value": item["review_status"],
                    },
                ]
            )
    lock_digest = hashlib.sha256(
        ((ROOT / "uv.lock").read_bytes() + (ROOT / "pnpm-lock.yaml").read_bytes())
    ).hexdigest()
    serial = uuid.uuid5(uuid.NAMESPACE_URL, f"agent-usage-insights:{lock_digest}")
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{serial}",
        "version": 1,
        "metadata": {
            "component": {
                "type": "application",
                "bom-ref": project_purl,
                "name": project["name"],
                "version": project["version"],
                "purl": project_purl,
                "licenses": [{"license": {"id": "Apache-2.0"}}],
            },
            "properties": [
                {"name": "agent-usage-insights:uv-lock-sha256", "value": file_hash(ROOT / "uv.lock")},
                {
                    "name": "agent-usage-insights:pnpm-lock-sha256",
                    "value": file_hash(ROOT / "pnpm-lock.yaml"),
                },
                {"name": "agent-usage-insights:scope", "value": "runtime-and-development"},
            ],
        },
        "components": components,
    }


def serialized() -> str:
    return json.dumps(build(), indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="fail if SBOM.cdx.json is stale")
    parser.add_argument("--stdout", action="store_true", help="write the generated SBOM to stdout")
    args = parser.parse_args()
    expected = serialized()
    if args.check:
        if not OUTPUT.is_file() or OUTPUT.read_text(encoding="utf-8") != expected:
            print("SBOM.cdx.json is stale; run scripts/generate-sbom.py", file=sys.stderr)
            return 1
        print(f"SBOM verified: {len(build()['components'])} locked components")
        return 0
    if args.stdout:
        sys.stdout.write(expected)
        return 0
    OUTPUT.write_text(expected, encoding="utf-8")
    print(f"wrote {OUTPUT.name}: {len(build()['components'])} locked components")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
