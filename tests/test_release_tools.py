from __future__ import annotations

import csv
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import pytest


ROOT = Path(__file__).resolve().parents[1]
with (ROOT / "pyproject.toml").open("rb") as project:
    VERSION = tomllib.load(project)["project"]["version"]
WHEEL_STEM = f"agent_usage_insights-{VERSION}"


def load_script(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


AUDIT = load_script("public_release_audit", "public-release-audit.py")
SBOM = load_script("generate_sbom", "generate-sbom.py")
WHEEL = load_script("verify_wheel", "verify-wheel.py")
LICENSE_REVIEW = load_script(
    "generate_dependency_license_review", "generate-dependency-license-review.py"
)


def git(repository: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repository, check=True, capture_output=True)


def test_large_text_is_streamed_and_scanned_past_two_mib():
    token = b"ghp_" + b"A" * 24
    data = b"x" * (2 * 1024 * 1024 + 17) + token
    findings = AUDIT.inspect_stream(
        "working-tree", "public.txt", io.BytesIO(data), declared_size=len(data)
    )
    assert any(finding.rule == "github-token" for finding in findings)


def test_sdist_root_preserves_only_known_synthetic_path_exemptions():
    prefix = "agent_usage_insights-0.2.0/"
    assert AUDIT.synthetic(f"release.tar.gz!/{prefix}tests/test_backend.py")
    assert AUDIT.synthetic(
        f"release.tar.gz!/{prefix}scripts/public-release-audit.py"
    )
    assert not AUDIT.synthetic(f"release.tar.gz!/{prefix}src/private.py")
    assert not AUDIT.synthetic("release.tar.gz!/unexpected/tests/test_backend.py")
    assert not AUDIT.synthetic(f"{prefix}tests/test_backend.py")
    private = AUDIT.inspect_name(
        "release-archive",
        f"release.tar.gz!/{prefix}docs/ai/CURRENT_CHECKPOINT.md",
    )
    assert any(finding.rule == "private-operational-path" for finding in private)
    assert AUDIT.supported_release_archive(Path("release.tar.gz"))
    assert not AUDIT.supported_release_archive(Path("LICENSE"))


def test_utf16_text_is_blocked_but_known_binary_is_not():
    utf16 = "safe text".encode("utf-16")
    text_findings = AUDIT.inspect_stream(
        "working-tree", "docs/readme.md", io.BytesIO(utf16), declared_size=len(utf16)
    )
    assert any(finding.rule == "unsupported-text-encoding" for finding in text_findings)

    png = b"\x89PNG\r\n\x1a\n\x00\xff\x00\x10"
    binary_findings = AUDIT.inspect_stream(
        "working-tree", "assets/logo.png", io.BytesIO(png), declared_size=len(png)
    )
    assert not any("encoding" in finding.rule or "binary" in finding.rule for finding in binary_findings)


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_bomless_utf16_text_is_blocked(encoding: str):
    data = ("ghp" + "_" + "A" * 24).encode(encoding)
    findings = AUDIT.inspect_stream(
        "working-tree", "notes.txt", io.BytesIO(data), declared_size=len(data)
    )
    assert any(finding.rule == "unsupported-text-encoding" for finding in findings)


def test_utf16_after_first_stream_chunk_is_blocked():
    encoded = ("ghp" + "_" + "A" * 24).encode("utf-16-le")
    data = b"A" * AUDIT.CHUNK_BYTES + encoded
    findings = AUDIT.inspect_stream(
        "working-tree", "notes.txt", io.BytesIO(data), declared_size=len(data)
    )
    assert any(finding.rule == "unsupported-text-encoding" for finding in findings)


def test_current_tree_rejects_symlink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    git(tmp_path, "init", "-q")
    os.symlink("target", tmp_path / "public-link")
    monkeypatch.setattr(AUDIT, "ROOT", tmp_path)
    findings = AUDIT.current_findings()
    assert any(finding.rule == "symlink" and finding.path == "public-link" for finding in findings)


def test_history_applies_policy_per_path_before_blob_dedup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Synthetic Test")
    git(tmp_path, "config", "user.email", "synthetic@example.invalid")
    (tmp_path / "tests").mkdir()
    shared = b"019f5598-bc16-7841-85b3-66f7760588dd\n"
    (tmp_path / "tests" / "synthetic.txt").write_bytes(shared)
    (tmp_path / "public.txt").write_bytes(shared)
    os.symlink("public.txt", tmp_path / "public-link")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-q", "-m", "synthetic history")
    git(
        tmp_path,
        "tag",
        "-a",
        "v-test",
        "-m",
        "019f5598-bc16-7841-85b3-77f7760588ee",
    )
    monkeypatch.setattr(AUDIT, "ROOT", tmp_path)
    findings = AUDIT.history_findings()
    assert any(
        finding.rule == "conversation-or-thread-id" and finding.path == "public.txt"
        for finding in findings
    )
    assert not any(
        finding.rule == "conversation-or-thread-id" and finding.path.startswith("tests/")
        for finding in findings
    )
    assert any(finding.rule == "symlink" and finding.path == "public-link" for finding in findings)
    assert any(
        finding.scope == "tag" and finding.rule == "conversation-or-thread-id"
        for finding in findings
    )


def test_archive_rejects_symlink(tmp_path: Path):
    archive_path = tmp_path / "candidate.zip"
    link = ZipInfo("link")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with ZipFile(archive_path, "w") as archive:
        archive.writestr(link, "target")
    findings = AUDIT.inspect_archive("artifact", archive_path)
    assert any(finding.rule == "symlink" for finding in findings)


def test_archive_streams_large_member_past_two_mib(tmp_path: Path):
    archive_path = tmp_path / "candidate.zip"
    token = b"ghp_" + b"A" * 24
    with ZipFile(archive_path, "w") as archive:
        archive.writestr("large.txt", b"x" * (2 * 1024 * 1024 + 17) + token)
    findings = AUDIT.inspect_archive("artifact", archive_path)
    assert any(finding.rule == "github-token" for finding in findings)


def test_sdist_archive_detects_private_operational_member(tmp_path: Path):
    archive_path = tmp_path / "candidate.tar.gz"
    data = b"private checkpoint"
    with tarfile.open(archive_path, "w:gz") as archive:
        member = tarfile.TarInfo(
            "agent_usage_insights-0.2.0/docs/ai/CURRENT_CHECKPOINT.md"
        )
        member.size = len(data)
        archive.addfile(member, io.BytesIO(data))
    findings = AUDIT.inspect_archive("release-archive", archive_path)
    assert any(finding.rule == "private-operational-path" for finding in findings)


def test_pnpm_package_keys_accept_yaml_scalar_styles():
    lock = """lockfileVersion: '9.0'
packages:
  'alpha@1.0.0':
    resolution: {}
  "beta@2.0.0":
    resolution: {}
  gamma@3.0.0:
    resolution: {}
snapshots:
"""
    assert SBOM.parse_pnpm_package_keys(lock) == [
        "alpha@1.0.0",
        "beta@2.0.0",
        "gamma@3.0.0",
    ]


def test_pnpm_package_keys_reject_unknown_top_level_entry():
    lock = """lockfileVersion: '9.0'
packages:
  metadata:
    value: ignored
snapshots:
"""
    with pytest.raises(ValueError, match="unsupported pnpm package key"):
        SBOM.parse_pnpm_package_keys(lock)


def test_dependency_license_review_exactly_covers_sbom():
    sbom = json.loads((ROOT / "SBOM.cdx.json").read_text())
    review = json.loads((ROOT / "DEPENDENCY_LICENSES.json").read_text())
    sbom_components = {item["purl"]: item for item in sbom["components"]}
    review_components = {item["purl"]: item for item in review["components"]}
    locked_components = SBOM.python_components() + SBOM.npm_components()
    assert len(sbom_components) == len(locked_components) == len(sbom["components"])
    assert set(sbom_components) == {item["purl"] for item in locked_components}
    assert set(review_components) == set(sbom_components)
    for purl, item in review_components.items():
        assert sbom_components[purl]["licenses"] == [{"expression": item["license"]}]
    assert not any(
        item["review_status"] == "needs-legal-review"
        for item in review_components.values()
    )
    assert sum(
        item["review_status"] == "reviewed-external-build-test-only"
        for item in review_components.values()
    ) == 25


@pytest.mark.parametrize("expression", ["AGPL-3.0-only", "Proprietary", "UNKNOWN", "MPL-2.0"])
def test_non_allowlisted_license_requires_legal_review(expression: str):
    assert (
        LICENSE_REVIEW.review_status(expression, "build-or-test-only")
        == "needs-legal-review"
    )


def test_exact_mpl_build_test_identity_is_reviewed():
    assert LICENSE_REVIEW.review_status(
        "MPL-2.0",
        "test-only",
        ecosystem="pypi",
        name="certifi",
        version="2026.11.20",
    ) == "reviewed-external-build-test-only"
    assert LICENSE_REVIEW.review_status(
        "MPL-2.0",
        "build-or-test-only",
        ecosystem="npm",
        name="lightningcss",
        version="1.33.0",
    ) == "reviewed-external-build-test-only"


@pytest.mark.parametrize(
    ("name", "version", "scope"),
    [
        ("lightningcss", "1.34.0", "build-or-test-only"),
        ("lightningcss", "1.33.0", "bundled-runtime"),
        ("unreviewed-mpl-package", "1.0.0", "build-or-test-only"),
    ],
)
def test_changed_mpl_identity_or_scope_requires_review(name: str, version: str, scope: str):
    assert LICENSE_REVIEW.review_status(
        "MPL-2.0",
        scope,
        ecosystem="npm",
        name=name,
        version=version,
    ) == "needs-legal-review"


def test_explicit_permissive_license_is_reviewed():
    assert LICENSE_REVIEW.review_status("MIT", "bundled-runtime") == "reviewed"


def wheel_entries(
    *, bad_notice: bool = False, bad_metadata: bool = False,
    oversized: bool = False, invalid_encoding: bool = False
):
    dist = f"{WHEEL_STEM}.dist-info"
    notice = b"not canonical" if bad_notice else (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes()
    license_expression = "MIT" if bad_metadata else "Apache-2.0"
    entries = {
        "agent_usage_insights/app.py": b"\xff\x00" if invalid_encoding else b"",
        "agent_usage_insights/pricing.py": b"",
        "agent_usage_insights/pricing-catalog.json": b"{}",
        "agent_usage_insights/pricing_update.py": b"",
        "agent_usage_insights/service.py": b"",
        "agent_usage_insights/static/index.html": b"<html></html>",
        "agent_usage_insights/static/third-party-notices.html": b"<html lang=\"en\"></html>",
        "agent_usage_insights/static/third-party-notices.css": b"body{}",
        "agent_usage_insights/static/assets/app.js": b"console.log('synthetic')",
        "agent_usage_insights/static/assets/app.css": b"body{}",
        "agent_usage_insights/static/THIRD_PARTY_NOTICES.md": notice,
        "agent_usage_insights/static/SBOM.cdx.json": (ROOT / "SBOM.cdx.json").read_bytes(),
        f"{dist}/licenses/LICENSE": (ROOT / "LICENSE").read_bytes(),
        f"{dist}/licenses/NOTICE": (ROOT / "NOTICE").read_bytes(),
        f"{dist}/METADATA": (
            "Metadata-Version: 2.5\n"
            "Name: agent-usage-insights\n"
            f"Version: {VERSION}\n"
            f"License-Expression: {license_expression}\n\n"
        ).encode(),
        f"{dist}/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n\n",
        f"{dist}/entry_points.txt": (
            b"[console_scripts]\nagent-usage-insights = agent_usage_insights.app:main\n"
        ),
    }
    if oversized:
        entries["agent_usage_insights/static/assets/large.js"] = b"x" * (WHEEL.MAX_MEMBER_BYTES + 1)
    return entries


def write_wheel(
    destination: Path, *, bad_notice: bool = False, bad_metadata: bool = False,
    oversized: bool = False, symlink: bool = False, invalid_encoding: bool = False
) -> Path:
    entries = wheel_entries(
        bad_notice=bad_notice, bad_metadata=bad_metadata, oversized=oversized,
        invalid_encoding=invalid_encoding,
    )
    dist = f"{WHEEL_STEM}.dist-info"
    symlink_name = "agent_usage_insights/static/link"
    if symlink:
        entries[symlink_name] = b"index.html"
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    for name, data in sorted(entries.items()):
        writer.writerow([name, f"sha256={WHEEL.digest(data)}", str(len(data))])
    record_name = f"{dist}/RECORD"
    writer.writerow([record_name, "", ""])
    entries[record_name] = output.getvalue().encode()

    with ZipFile(destination, "w") as archive:
        for name, data in entries.items():
            if symlink and name == symlink_name:
                info = ZipInfo(name)
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(info, data)
            else:
                archive.writestr(name, data)
    return destination


def run_wheel_check(path: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(sys, "argv", ["verify-wheel.py", str(path)])
    return WHEEL.main()


def test_wheel_accepts_canonical_metadata_and_notices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    wheel = write_wheel(tmp_path / f"{WHEEL_STEM}-py3-none-any.whl")
    assert run_wheel_check(wheel, monkeypatch) == 0


@pytest.mark.parametrize(
    "options",
    [
        {"oversized": True},
        {"symlink": True},
        {"bad_notice": True},
        {"bad_metadata": True},
        {"invalid_encoding": True},
    ],
)
def test_wheel_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: dict[str, bool]
):
    wheel = write_wheel(
        tmp_path / f"{WHEEL_STEM}-py3-none-any.whl", **options
    )
    assert run_wheel_check(wheel, monkeypatch) == 1
