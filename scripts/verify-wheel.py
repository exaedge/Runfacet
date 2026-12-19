#!/usr/bin/env python3
"""Verify release-wheel structure, integrity, licenses, notices, and SBOM."""

from __future__ import annotations

import base64
import configparser
import csv
import hashlib
import io
import re
import stat
import sys
import tomllib
from email import policy
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile


ROOT = Path(__file__).resolve().parents[1]
REQUIRED_PACKAGE_FILES = {
    "agent_usage_insights/app.py",
    "agent_usage_insights/pricing.py",
    "agent_usage_insights/pricing-catalog.json",
    "agent_usage_insights/pricing_update.py",
    "agent_usage_insights/service.py",
    "agent_usage_insights/static/index.html",
    "agent_usage_insights/static/third-party-notices.html",
    "agent_usage_insights/static/third-party-notices.css",
    "agent_usage_insights/static/THIRD_PARTY_NOTICES.md",
    "agent_usage_insights/static/SBOM.cdx.json",
}
PROHIBITED_SUFFIXES = (".jsonl", ".sqlite", ".sqlite3", ".db", ".db-wal", ".db-shm", ".map", ".env")
MAX_MEMBER_BYTES = 2 * 1024 * 1024
TEXT_SUFFIXES = {
    ".css", ".csv", ".html", ".ini", ".js", ".json", ".md", ".mjs",
    ".py", ".rst", ".sh", ".svg", ".toml", ".ts", ".tsx", ".txt",
    ".xml", ".yaml", ".yml",
}
TEXT_BASENAMES = {"LICENSE", "NOTICE", "METADATA", "RECORD", "WHEEL"}
BINARY_SUFFIXES = {".avif", ".gif", ".ico", ".jpeg", ".jpg", ".otf", ".png", ".ttf", ".webp", ".woff", ".woff2"}
UTF16_OR_32_BOMS = (b"\xff\xfe", b"\xfe\xff", b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")
SENSITIVE_CONTENT = {
    "private-key": re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "credential-token": re.compile(
        rb"(?:gh[oprsu]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16})"
    ),
    "local-absolute-path": re.compile(
        rb"(?:/(?:Users|home)/[^\s\"'<>\x00]+|/private/tmp/[^\s\"'<>\x00]+|[A-Za-z]:\\Users\\[^\s\"'<>\x00]+)"
    ),
}


def digest(data: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")


def fail(messages: list[str]) -> int:
    print("wheel content verification failed:", file=sys.stderr)
    for message in messages:
        print(f"- {message}", file=sys.stderr)
    return 1


def encoding_error(name: str, data: bytes) -> str | None:
    path = PurePosixPath(name)
    if path.suffix.lower() in BINARY_SUFFIXES:
        return None
    text_like = path.name in TEXT_BASENAMES or path.suffix.lower() in TEXT_SUFFIXES
    if any(data.startswith(bom) for bom in UTF16_OR_32_BOMS) or b"\x00" in data:
        return "unsupported-text-encoding" if text_like else "unsupported-binary-type"
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return "unsupported-text-encoding" if text_like else "unsupported-binary-type"
    return None


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: verify-wheel.py PATH_TO_WHEEL", file=sys.stderr)
        return 2

    wheel = Path(sys.argv[1])
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    distribution = str(project["name"])
    version = str(project["version"])
    normalized_distribution = distribution.replace("-", "_")
    expected_prefix = f"{normalized_distribution}-{version}-"
    expected_dist_info = f"{normalized_distribution}-{version}.dist-info"
    if not wheel.is_file() or wheel.suffix != ".whl" or not wheel.name.startswith(expected_prefix):
        print(f"unexpected wheel path or version: {wheel}", file=sys.stderr)
        return 2

    errors: list[str] = []
    try:
        with ZipFile(wheel) as archive:
            if archive.testzip() is not None:
                errors.append("ZIP CRC verification failed")
            infos = archive.infolist()
            names = [info.filename for info in infos if not info.is_dir()]
            if len(names) != len(set(names)):
                errors.append("duplicate ZIP member names")
            for info in infos:
                pure = PurePosixPath(info.filename)
                if pure.is_absolute() or ".." in pure.parts or "\\" in info.filename:
                    errors.append(f"unsafe ZIP member path: {info.filename}")
                mode = info.external_attr >> 16
                if stat.S_IFMT(mode) == stat.S_IFLNK:
                    errors.append(f"symlink wheel member: {info.filename}")
                    continue
                if info.is_dir():
                    continue
                if not (
                    info.filename.startswith("agent_usage_insights/")
                    or ".dist-info/" in info.filename
                ):
                    errors.append(f"unexpected wheel member: {info.filename}")
                if info.filename.lower().endswith(PROHIBITED_SUFFIXES):
                    errors.append(f"prohibited wheel member: {info.filename}")
                if info.file_size > MAX_MEMBER_BYTES:
                    errors.append(f"wheel member exceeds {MAX_MEMBER_BYTES} bytes: {info.filename}")
                    continue
                data = archive.read(info)
                encoding_finding = encoding_error(info.filename, data)
                if encoding_finding:
                    errors.append(f"{encoding_finding} in wheel member: {info.filename}")
                for rule, pattern in SENSITIVE_CONTENT.items():
                    if pattern.search(data):
                        errors.append(f"{rule} indicator in wheel member: {info.filename}")

            name_set = set(names)
            missing = sorted(REQUIRED_PACKAGE_FILES - name_set)
            errors.extend(f"missing {name}" for name in missing)
            if not any(
                name.startswith("agent_usage_insights/static/assets/") and name.endswith(".js")
                for name in name_set
            ):
                errors.append("missing static/assets/*.js")
            if not any(
                name.startswith("agent_usage_insights/static/assets/") and name.endswith(".css")
                for name in name_set
            ):
                errors.append("missing static/assets/*.css")

            dist_info_roots = {
                name.split("/", 1)[0]
                for name in names
                if ".dist-info/" in name
            }
            if len(dist_info_roots) != 1:
                errors.append(f"expected one .dist-info directory, found {len(dist_info_roots)}")
            else:
                dist_info = next(iter(dist_info_roots))
                if dist_info != expected_dist_info:
                    errors.append(f"unexpected .dist-info directory: {dist_info}")
                required_dist = {
                    f"{dist_info}/entry_points.txt",
                    f"{dist_info}/licenses/LICENSE",
                    f"{dist_info}/licenses/NOTICE",
                    f"{dist_info}/METADATA",
                    f"{dist_info}/RECORD",
                    f"{dist_info}/WHEEL",
                }
                errors.extend(f"missing {name}" for name in sorted(required_dist - name_set))
                if required_dist <= name_set:
                    if archive.read(f"{dist_info}/licenses/LICENSE") != (ROOT / "LICENSE").read_bytes():
                        errors.append("wheel LICENSE differs from repository LICENSE")
                    if archive.read(f"{dist_info}/licenses/NOTICE") != (ROOT / "NOTICE").read_bytes():
                        errors.append("wheel NOTICE differs from repository NOTICE")

                metadata_name = f"{dist_info}/METADATA"
                if metadata_name in name_set:
                    metadata = BytesParser(policy=policy.default).parsebytes(archive.read(metadata_name))
                    if metadata.get("Name") != distribution:
                        errors.append("wheel METADATA distribution name mismatch")
                    if metadata.get("Version") != version:
                        errors.append("wheel METADATA version mismatch")
                    if metadata.get("License-Expression") != "Apache-2.0":
                        errors.append("wheel METADATA license is not Apache-2.0")

                wheel_name = f"{dist_info}/WHEEL"
                if wheel_name in name_set:
                    wheel_metadata = BytesParser(policy=policy.default).parsebytes(archive.read(wheel_name))
                    if not wheel_metadata.get("Wheel-Version"):
                        errors.append("wheel WHEEL metadata has no Wheel-Version")

                entry_points_name = f"{dist_info}/entry_points.txt"
                if entry_points_name in name_set:
                    entry_points = configparser.ConfigParser(interpolation=None)
                    try:
                        entry_points.read_string(archive.read(entry_points_name).decode("utf-8"))
                    except (UnicodeDecodeError, configparser.Error):
                        errors.append("wheel entry_points.txt is invalid")
                    else:
                        target = entry_points.get(
                            "console_scripts", "agent-usage-insights", fallback=None
                        )
                        if target != "agent_usage_insights.app:main":
                            errors.append("wheel console entry point mismatch")

                record_name = f"{dist_info}/RECORD"
                if record_name in name_set:
                    rows = list(
                        csv.reader(
                            io.StringIO(archive.read(record_name).decode("utf-8"), newline="")
                        )
                    )
                    record = {row[0]: row[1:] for row in rows if len(row) == 3}
                    if len(record) != len(rows):
                        errors.append("RECORD contains duplicate or malformed paths")
                    if set(record) != name_set:
                        errors.append("RECORD paths do not exactly match wheel members")
                    for name in sorted(name_set):
                        if name not in record:
                            continue
                        hash_field, size_field = record[name]
                        if name == record_name:
                            if hash_field or size_field:
                                errors.append("RECORD self-entry must omit hash and size")
                            continue
                        data = archive.read(name)
                        if hash_field != f"sha256={digest(data)}":
                            errors.append(f"RECORD hash mismatch: {name}")
                        if size_field != str(len(data)):
                            errors.append(f"RECORD size mismatch: {name}")

                sbom_name = "agent_usage_insights/static/SBOM.cdx.json"
                if sbom_name in name_set and archive.read(sbom_name) != (ROOT / "SBOM.cdx.json").read_bytes():
                    errors.append("wheel SBOM differs from repository SBOM")
                notices_name = "agent_usage_insights/static/THIRD_PARTY_NOTICES.md"
                if notices_name in name_set and archive.read(notices_name) != (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes():
                    errors.append("wheel third-party notices differ from canonical notices")
    except (BadZipFile, OSError, RuntimeError, UnicodeDecodeError) as error:
        errors.append(f"unreadable wheel: {type(error).__name__}")

    if errors:
        return fail(errors)
    print(f"wheel content and RECORD verified: {wheel}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
