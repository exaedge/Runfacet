#!/usr/bin/env python3
"""Scan public-release surfaces without printing matched sensitive content."""

from __future__ import annotations

import argparse
import codecs
import dataclasses
import io
import re
import stat
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile


ROOT = Path(__file__).resolve().parents[1]
CHUNK_BYTES = 64 * 1024
PATTERN_OVERLAP_BYTES = 1024
MAX_ARCHIVE_MEMBER_BYTES = 256 * 1024 * 1024
SKIP_IGNORED_PARTS = {".git", ".venv", "node_modules", ".pytest_cache", "__pycache__"}
SYNTHETIC_PATHS = (
    "tests/",
    "native-mac/Tests/",
    "tools/",
    "frontend/src/fixture.ts",
    "SBOM.cdx.json",
    "docs/API_CONTRACT.md",
    "AGENTS.local.example.md",
    "scripts/public-release-audit.py",
    "scripts/verify-wheel.py",
)
SDIST_ROOT = re.compile(r"^agent_usage_insights-[0-9A-Za-z.+-]+/")
RELEASE_ARCHIVE_SUFFIXES = (".zip", ".whl", ".tar", ".tar.gz", ".tgz")
PRIVATE_TRACKED_PATHS = {
    "AGENTS.local.md",
    "docs/REAL_LOG_VALIDATION.md",
    "docs/PRIVATE_ALPHA_BUILD.md",
    "docs/ai/CURRENT_CHECKPOINT.md",
}
PROHIBITED_SUFFIXES = (
    ".jsonl",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".db-wal",
    ".db-shm",
    ".pem",
    ".p12",
    ".key",
    ".log",
    ".patch",
    ".diff",
    ".map",
)
TEXT_SUFFIXES = {
    ".c",
    ".cfg",
    ".conf",
    ".css",
    ".csv",
    ".h",
    ".html",
    ".ini",
    ".js",
    ".json",
    ".jsx",
    ".md",
    ".mjs",
    ".py",
    ".rst",
    ".sh",
    ".svg",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
}
TEXT_BASENAMES = {
    ".gitignore",
    ".gitattributes",
    "LICENSE",
    "NOTICE",
    "METADATA",
    "RECORD",
    "WHEEL",
}
BINARY_SUFFIXES = {
    ".avif",
    ".gif",
    ".ico",
    ".jpeg",
    ".jpg",
    ".otf",
    ".png",
    ".ttf",
    ".webp",
    ".woff",
    ".woff2",
}
SECRET_PATTERNS = {
    "private-key": re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "github-token": re.compile(rb"(?:gh[oprsu]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    "openai-key": re.compile(rb"sk-[A-Za-z0-9_-]{20,}"),
    "aws-access-key": re.compile(rb"AKIA[0-9A-Z]{16}"),
}
CONTEXT_PATTERNS = {
    "local-absolute-path": re.compile(
        rb"(?:/(?:Users|home)/[^\s\"'<>\x00]+|/private/tmp/[^\s\"'<>\x00]+|[A-Za-z]:\\Users\\[^\s\"'<>\x00]+)"
    ),
    "conversation-or-thread-id": re.compile(
        rb"\b[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\b",
        re.IGNORECASE,
    ),
}
PERSONAL_PROFILE = re.compile(rb"(?:Chrome|browser) profile\s+\x60[^<>\x60]+\x60", re.IGNORECASE)
UTF16_OR_32_BOMS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE, codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)


@dataclasses.dataclass(frozen=True, order=True)
class Finding:
    scope: str
    rule: str
    path: str
    object_id: str = ""


def run_git(*args: str) -> bytes:
    result = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if result.returncode:
        raise RuntimeError(f"git {' '.join(args)} failed with exit {result.returncode}")
    return result.stdout


def nul_paths(*args: str) -> list[str]:
    return [
        item.decode("utf-8", "surrogateescape")
        for item in run_git(*args).split(b"\0")
        if item
    ]


def normalized_scanned_path(path: str) -> str:
    candidate = path.split("!/", 1)[-1]
    if "!/" in path:
        candidate = SDIST_ROOT.sub("", candidate, count=1)
    return candidate


def synthetic(path: str) -> bool:
    candidate = normalized_scanned_path(path)
    return (
        any(candidate == prefix or candidate.startswith(prefix) for prefix in SYNTHETIC_PATHS)
        or (candidate.startswith("frontend/src/") and ".test." in candidate)
        or candidate.endswith("/SBOM.cdx.json")
    )


def ignored_vendor(path: str) -> bool:
    return any(part in SKIP_IGNORED_PARTS for part in Path(path).parts)


def redacted_ref(refname: str) -> str:
    if refname.startswith("refs/codex/"):
        return "refs/codex/<private-local-ref>"
    return refname


def display_member(container: str, member: str) -> str:
    return f"{Path(container).name}!/{member}"


def inspect_name(scope: str, path: str, object_id: str = "") -> set[Finding]:
    findings: set[Finding] = set()
    candidate = normalized_scanned_path(path)
    lower = candidate.lower()
    if candidate in PRIVATE_TRACKED_PATHS and scope != "ignored":
        findings.add(Finding(scope, "private-operational-path", path, object_id))
    if lower.endswith(PROHIBITED_SUFFIXES) or lower.endswith(RELEASE_ARCHIVE_SUFFIXES):
        findings.add(Finding(scope, "prohibited-or-release-artifact-path", path, object_id))
    if "/.env" in f"/{lower}" or lower == ".env":
        findings.add(Finding(scope, "environment-file-path", path, object_id))
    return findings


def content_kind(path: str) -> str:
    member = path.split("!/", 1)[-1]
    basename = PurePosixPath(member).name
    suffix = PurePosixPath(member).suffix.lower()
    if basename in TEXT_BASENAMES or suffix in TEXT_SUFFIXES:
        return "text"
    if suffix in BINARY_SUFFIXES:
        return "binary"
    return "unknown"


def inspect_chunk(
    scope: str,
    path: str,
    data: bytes,
    object_id: str,
    binary: bool,
) -> set[Finding]:
    findings: set[Finding] = set()
    for rule, pattern in SECRET_PATTERNS.items():
        if pattern.search(data):
            findings.add(Finding(scope, rule, path, object_id))
    if not binary and not synthetic(path):
        for rule, pattern in CONTEXT_PATTERNS.items():
            if pattern.search(data):
                findings.add(Finding(scope, rule, path, object_id))
        if path == "AGENTS.md" and PERSONAL_PROFILE.search(data):
            findings.add(Finding(scope, "personal-browser-profile", path, object_id))
    return findings


def inspect_stream(
    scope: str,
    path: str,
    stream: BinaryIO,
    object_id: str = "",
    declared_size: int | None = None,
) -> set[Finding]:
    findings: set[Finding] = set()
    kind = content_kind(path)
    decoder = codecs.getincrementaldecoder("utf-8")("strict") if kind != "binary" else None
    carry = b""
    first = True
    total = 0
    encoding_failed = False

    while True:
        chunk = stream.read(CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if declared_size is not None and total > declared_size:
            findings.add(Finding(scope, "size-mismatch", path, object_id))
            declared_size = None
        if first:
            first = False
            if kind != "binary" and any(chunk.startswith(bom) for bom in UTF16_OR_32_BOMS):
                findings.add(Finding(scope, "unsupported-text-encoding", path, object_id))
                encoding_failed = True
            if kind == "unknown" and b"\x00" not in chunk:
                kind = "text"
        if kind == "text" and b"\x00" in chunk:
            findings.add(Finding(scope, "unsupported-text-encoding", path, object_id))
            encoding_failed = True
        elif kind == "unknown" and b"\x00" in chunk:
            findings.add(Finding(scope, "unsupported-binary-type", path, object_id))
            kind = "binary"
            decoder = None
        window = carry + chunk
        findings.update(inspect_chunk(scope, path, window, object_id, kind == "binary"))
        carry = window[-PATTERN_OVERLAP_BYTES:]
        if decoder is not None and not encoding_failed:
            try:
                decoder.decode(chunk, final=False)
            except UnicodeDecodeError:
                findings.add(Finding(scope, "unsupported-text-encoding", path, object_id))
                encoding_failed = True

    if declared_size is not None and total != declared_size:
        findings.add(Finding(scope, "size-mismatch", path, object_id))
    if decoder is not None and not encoding_failed:
        try:
            decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            findings.add(Finding(scope, "unsupported-text-encoding", path, object_id))
    return findings


def inspect_git_blob(scope: str, path: str, object_id: str, size: int) -> set[Finding]:
    return inspect_git_object(scope, path, object_id, size, "blob")


def inspect_git_object(
    scope: str,
    path: str,
    object_id: str,
    size: int,
    object_type: str,
) -> set[Finding]:
    process = subprocess.Popen(
        ["git", "cat-file", object_type, object_id],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    if process.stdout is None:
        return {Finding(scope, "unreadable-git-blob", path, object_id[:12])}
    findings = inspect_stream(scope, path, process.stdout, object_id[:12], size)
    process.stdout.close()
    if process.wait() != 0:
        findings.add(Finding(scope, "unreadable-git-blob", path, object_id[:12]))
    return findings


def zip_member_is_symlink(member: object) -> bool:
    mode = getattr(member, "external_attr", 0) >> 16
    return stat.S_IFMT(mode) == stat.S_IFLNK


def inspect_archive(scope: str, path: Path) -> set[Finding]:
    findings: set[Finding] = set()
    lower = path.name.lower()
    if lower.endswith((".whl", ".zip")):
        try:
            with ZipFile(path) as archive:
                for member in archive.infolist():
                    shown = display_member(path.name, member.filename)
                    findings.update(inspect_name(scope, shown))
                    pure = PurePosixPath(member.filename)
                    if pure.is_absolute() or ".." in pure.parts or "\\" in member.filename:
                        findings.add(Finding(scope, "unsafe-archive-path", shown))
                    if zip_member_is_symlink(member):
                        findings.add(Finding(scope, "symlink", shown))
                        continue
                    if member.is_dir():
                        continue
                    if member.file_size > MAX_ARCHIVE_MEMBER_BYTES:
                        findings.add(Finding(scope, "archive-member-too-large", shown))
                        continue
                    with archive.open(member) as stream:
                        findings.update(
                            inspect_stream(scope, shown, stream, declared_size=member.file_size)
                        )
        except (BadZipFile, OSError, RuntimeError):
            findings.add(Finding(scope, "unreadable-release-archive", path.name))
    elif lower.endswith((".tar", ".tar.gz", ".tgz")):
        try:
            with tarfile.open(path, mode="r:*") as archive:
                for member in archive.getmembers():
                    shown = display_member(path.name, member.name)
                    findings.update(inspect_name(scope, shown))
                    pure = PurePosixPath(member.name)
                    if pure.is_absolute() or ".." in pure.parts:
                        findings.add(Finding(scope, "unsafe-archive-path", shown))
                    if member.issym() or member.islnk():
                        findings.add(Finding(scope, "symlink", shown))
                        continue
                    if not member.isfile():
                        continue
                    if member.size > MAX_ARCHIVE_MEMBER_BYTES:
                        findings.add(Finding(scope, "archive-member-too-large", shown))
                        continue
                    stream = archive.extractfile(member)
                    if stream is None:
                        findings.add(Finding(scope, "unreadable-archive-member", shown))
                        continue
                    with stream:
                        findings.update(
                            inspect_stream(scope, shown, stream, declared_size=member.size)
                        )
        except (tarfile.TarError, OSError):
            findings.add(Finding(scope, "unreadable-release-archive", path.name))
    return findings


def supported_release_archive(path: Path) -> bool:
    return path.name.lower().endswith(RELEASE_ARCHIVE_SUFFIXES)


def current_findings() -> set[Finding]:
    findings: set[Finding] = set()
    tracked = nul_paths("ls-files", "-z")
    untracked = nul_paths("ls-files", "--others", "--exclude-standard", "-z")
    ignored = [
        path
        for path in nul_paths("ls-files", "--others", "--ignored", "--exclude-standard", "-z")
        if not ignored_vendor(path)
    ]
    for origin, paths in (("working-tree", tracked + untracked), ("ignored", ignored)):
        for path in paths:
            disk_path = ROOT / path
            if disk_path.is_symlink():
                findings.add(Finding(origin, "symlink", path))
                continue
            if not disk_path.is_file():
                continue
            findings.update(inspect_name(origin, path))
            try:
                with disk_path.open("rb") as stream:
                    findings.update(
                        inspect_stream(origin, path, stream, declared_size=disk_path.stat().st_size)
                    )
                findings.update(inspect_archive(origin, disk_path))
            except OSError:
                findings.add(Finding(origin, "unreadable-file", path))

    for record in run_git("ls-files", "-s", "-z").split(b"\0"):
        if not record:
            continue
        metadata, encoded_path = record.split(b"\t", 1)
        mode, object_id, stage = metadata.decode("ascii").split()
        path = encoded_path.decode("utf-8", "surrogateescape")
        if stage != "0":
            findings.add(Finding("index", "unmerged-index-entry", path))
            continue
        findings.update(inspect_name("index", path, object_id[:12]))
        if mode == "120000":
            findings.add(Finding("index", "symlink", path, object_id[:12]))
            continue
        size = int(run_git("cat-file", "-s", object_id))
        findings.update(inspect_git_blob("index", path, object_id, size))
    return findings


def history_findings() -> set[Finding]:
    findings: set[Finding] = set()
    seen_path_blobs: set[tuple[str, str, str]] = set()
    commits = run_git("rev-list", "--all").splitlines()
    for encoded_commit in commits:
        commit = encoded_commit.decode("ascii")
        for record in run_git("ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0"):
            if not record:
                continue
            metadata, encoded_path = record.split(b"\t", 1)
            mode, kind, object_id = metadata.decode("ascii").split()
            path = encoded_path.decode("utf-8", "surrogateescape")
            findings.update(inspect_name("history", path, object_id[:12]))
            if mode == "120000":
                findings.add(Finding("history", "symlink", path, object_id[:12]))
                continue
            if kind != "blob":
                continue
            key = (object_id, path, mode)
            if key in seen_path_blobs:
                continue
            seen_path_blobs.add(key)
            size = int(run_git("cat-file", "-s", object_id))
            findings.update(inspect_git_blob("history", path, object_id, size))

    log_records = run_git("log", "--all", "--format=%H%x00%B%x00").split(b"\0")
    for index in range(0, len(log_records) - 1, 2):
        commit = log_records[index].decode("ascii", "ignore")[:12]
        findings.update(
            inspect_stream(
                "commit-message",
                "<commit-message>",
                io.BytesIO(log_records[index + 1]),
                commit,
                len(log_records[index + 1]),
            )
        )

    for line in run_git("for-each-ref", "--format=%(objectname)%09%(objecttype)%09%(refname)").splitlines():
        object_id, object_type, refname = line.decode("utf-8", "surrogateescape").split("\t", 2)
        shown = redacted_ref(refname)
        findings.update(
            inspect_stream("ref", shown, io.BytesIO(refname.encode()), object_id[:12], len(refname.encode()))
        )
        if object_type == "tag":
            size = int(run_git("cat-file", "-s", object_id))
            findings.update(
                inspect_git_object("tag", "<annotated-tag>", object_id, size, "tag")
            )
    return findings


def report(findings: set[Finding], refs: list[str]) -> int:
    print("Public-release data audit")
    print(f"reachable refs: {len(refs)}")
    for ref in refs:
        print(f"- {redacted_ref(ref)}")
    if not findings:
        print("PASS: no prohibited-data indicators found in the selected local scope")
        return 0
    print(f"BLOCKED: {len(findings)} indicator(s) found; matched content is intentionally redacted")
    for finding in sorted(findings):
        suffix = f" object={finding.object_id}" if finding.object_id else ""
        print(f"- [{finding.scope}] {finding.rule}: {finding.path}{suffix}")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scope", choices=("current", "history", "all"), default="all")
    parser.add_argument(
        "--archive",
        action="append",
        type=Path,
        default=[],
        help="also inspect a generated .zip, .whl, .tar, .tar.gz, or .tgz archive",
    )
    args = parser.parse_args()
    findings: set[Finding] = set()
    if args.scope in {"current", "all"}:
        findings.update(current_findings())
    if args.scope in {"history", "all"}:
        findings.update(history_findings())
    for archive in args.archive:
        if not archive.is_file():
            findings.add(Finding("release-archive", "unreadable-release-archive", archive.name))
            continue
        if not supported_release_archive(archive):
            findings.add(Finding("release-archive", "unsupported-release-archive-type", archive.name))
            continue
        findings.update(inspect_archive("release-archive", archive))
    refs = run_git("for-each-ref", "--format=%(refname)").decode().splitlines()
    return report(findings, refs)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as error:
        print(f"audit failed: {error}", file=sys.stderr)
        raise SystemExit(2)
