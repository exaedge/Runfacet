from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "license_review_continuation", ROOT / "scripts/generate-dependency-license-review.py"
)
assert SPEC is not None and SPEC.loader is not None
LICENSE_REVIEW = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = LICENSE_REVIEW
SPEC.loader.exec_module(LICENSE_REVIEW)


def component(name: str, version: str, lockfile: str) -> dict[str, object]:
    return {
        "name": name,
        "version": version,
        "purl": f"pkg:{'pypi' if lockfile == 'uv.lock' else 'npm'}/{name}@{version}",
        "properties": [{"name": "agent-usage-insights:lockfile", "value": lockfile}],
    }


@pytest.mark.parametrize("arguments", [[], ["--check"], ["--stdout"]])
def test_incomplete_inventory_reports_checkable_scope_and_preserves_artifact(
    arguments: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    (tmp_path / "SBOM.cdx.json").write_text(json.dumps({
        "components": [
            component("fastapi", "0.1.0", "uv.lock"),
            component("@esbuild/aix-ppc64", "0.28.2", "pnpm-lock.yaml"),
            component("example-package", "1.0.0", "pnpm-lock.yaml"),
        ]
    }))
    output = tmp_path / "DEPENDENCY_LICENSES.json"
    output.write_text("preserve this incomplete-run sentinel\n")
    monkeypatch.setattr(LICENSE_REVIEW, "ROOT", tmp_path)
    monkeypatch.setattr(LICENSE_REVIEW, "OUTPUT", output)
    monkeypatch.setattr(LICENSE_REVIEW, "installed_python", lambda: {("fastapi", "0.1.0"): "MIT"})
    monkeypatch.setattr(
        LICENSE_REVIEW,
        "installed_javascript",
        lambda: ({}, "pnpm license inventory exited 1 (ERR_PNPM_MISSING_PACKAGE_INDEX_FILE for @tailwindcss/vite@4.3.3)"),
    )
    monkeypatch.setattr(sys, "argv", ["generate-dependency-license-review.py", *arguments])

    assert LICENSE_REVIEW.main() == 2
    assert output.read_text() == "preserve this incomplete-run sentinel\n"
    captured = capsys.readouterr()
    assert "[PASS] PyPI license metadata: 1/1" in captured.err
    assert "[PARTIAL] JavaScript license metadata: 1/2" in captured.err
    assert "@tailwindcss/vite@4.3.3" in captured.err
    assert "example-package@1.0.0" in captured.err
    assert "no artifact written" in captured.err


def test_pnpm_error_payload_keeps_safe_partial_rows_and_hides_local_paths(
    monkeypatch: pytest.MonkeyPatch,
):
    payload = {
        "MIT": [{"name": "example-package", "versions": ["1.0.0"]}],
        "error": {
            "code": "ERR_PNPM_MISSING_PACKAGE_INDEX_FILE",
            "message": "Failed to find package index file for @tailwindcss/vite@4.3.3 (at /private/tmp/private-path)",
        },
    }
    monkeypatch.setattr(
        LICENSE_REVIEW.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout=json.dumps(payload), stderr="private output"),
    )

    metadata, issue = LICENSE_REVIEW.installed_javascript()
    assert metadata == {("example-package", "1.0.0"): "MIT"}
    assert issue == "pnpm license inventory exited 1 (ERR_PNPM_MISSING_PACKAGE_INDEX_FILE for @tailwindcss/vite@4.3.3)"
    assert "/private/tmp" not in issue


def test_incomplete_inventory_stays_unverified_when_fallbacks_cover_all_components(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    (tmp_path / "SBOM.cdx.json").write_text(json.dumps({
        "components": [component("@esbuild/aix-ppc64", "0.28.2", "pnpm-lock.yaml")]
    }))
    output = tmp_path / "DEPENDENCY_LICENSES.json"
    output.write_text("preserve incomplete inventory sentinel\n")
    monkeypatch.setattr(LICENSE_REVIEW, "ROOT", tmp_path)
    monkeypatch.setattr(LICENSE_REVIEW, "OUTPUT", output)
    monkeypatch.setattr(LICENSE_REVIEW, "installed_python", lambda: {})
    monkeypatch.setattr(LICENSE_REVIEW, "installed_javascript", lambda: ({}, "pnpm inventory failed"))
    monkeypatch.setattr(sys, "argv", ["generate-dependency-license-review.py"])

    assert LICENSE_REVIEW.main() == 2
    assert output.read_text() == "preserve incomplete inventory sentinel\n"
    captured = capsys.readouterr()
    assert "[PASS] JavaScript license metadata: 1/1" in captured.err
    assert "[UNVERIFIED] pnpm inventory failed" in captured.err
    assert "no artifact written" in captured.err


def test_unavailable_pnpm_command_is_an_unverified_inventory_without_path_leak(
    monkeypatch: pytest.MonkeyPatch,
):
    def unavailable(*args: object, **kwargs: object) -> None:
        raise PermissionError("private local path")

    monkeypatch.setattr(LICENSE_REVIEW.subprocess, "run", unavailable)
    metadata, issue = LICENSE_REVIEW.installed_javascript()
    assert metadata == {}
    assert issue == "pnpm license inventory could not run (PermissionError)"
    assert "private local path" not in issue


def test_complete_inventory_still_writes_a_complete_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    (tmp_path / "SBOM.cdx.json").write_text(json.dumps({
        "components": [
            component("fastapi", "0.1.0", "uv.lock"),
            component("example-package", "1.0.0", "pnpm-lock.yaml"),
        ]
    }))
    output = tmp_path / "DEPENDENCY_LICENSES.json"
    monkeypatch.setattr(LICENSE_REVIEW, "ROOT", tmp_path)
    monkeypatch.setattr(LICENSE_REVIEW, "OUTPUT", output)
    monkeypatch.setattr(LICENSE_REVIEW, "installed_python", lambda: {("fastapi", "0.1.0"): "MIT"})
    monkeypatch.setattr(
        LICENSE_REVIEW,
        "installed_javascript",
        lambda: ({("example-package", "1.0.0"): "MIT"}, None),
    )
    monkeypatch.setattr(sys, "argv", ["generate-dependency-license-review.py"])

    assert LICENSE_REVIEW.main() is None
    document = json.loads(output.read_text())
    assert document["sbom_component_count"] == 2
    assert {item["name"] for item in document["components"]} == {"fastapi", "example-package"}


@pytest.mark.parametrize("installed", [False, True])
def test_optional_fsevents_has_identical_review_on_linux_and_macos(
    installed: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    (tmp_path / "SBOM.cdx.json").write_text(json.dumps({
        "components": [component("fsevents", "2.3.3", "pnpm-lock.yaml")]
    }))
    monkeypatch.setattr(LICENSE_REVIEW, "ROOT", tmp_path)
    monkeypatch.setattr(LICENSE_REVIEW, "installed_python", lambda: {})
    metadata = {("fsevents", "2.3.3"): "MIT"} if installed else {}
    monkeypatch.setattr(LICENSE_REVIEW, "installed_javascript", lambda: (metadata, None))

    entry, = LICENSE_REVIEW.build()["components"]
    assert entry["license"] == "MIT"
    assert entry["evidence"] == "upstream-package-metadata"
    assert entry["source"] == "https://registry.npmjs.org/fsevents/2.3.3"
    assert entry["scope"] == "build-or-test-only"


@pytest.mark.parametrize(
    ("version", "metadata", "reason"),
    [
        ("2.3.3", {("fsevents", "2.3.3"): "UNKNOWN"}, "installed license disagrees with upstream metadata"),
        ("2.3.4", {}, "JavaScript license metadata unavailable"),
    ],
)
def test_fsevents_stays_unverified_if_evidence_conflicts_or_version_changes(
    version: str, metadata: dict[tuple[str, str], str], reason: str,
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    (tmp_path / "SBOM.cdx.json").write_text(json.dumps({
        "components": [component("fsevents", version, "pnpm-lock.yaml")]
    }))
    monkeypatch.setattr(LICENSE_REVIEW, "ROOT", tmp_path)
    monkeypatch.setattr(LICENSE_REVIEW, "installed_python", lambda: {})
    monkeypatch.setattr(LICENSE_REVIEW, "installed_javascript", lambda: (metadata, None))

    with pytest.raises(LICENSE_REVIEW.IncompleteLicenseReview) as exc:
        LICENSE_REVIEW.build()
    assert exc.value.unverified == [("npm", "fsevents", version, reason)]


def test_wasm_tslib_is_not_the_bundled_browser_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    (tmp_path / "SBOM.cdx.json").write_text(json.dumps({
        "components": [
            component("tslib", "2.3.0", "pnpm-lock.yaml"),
            component("tslib", "2.9.1", "pnpm-lock.yaml"),
        ]
    }))
    monkeypatch.setattr(LICENSE_REVIEW, "ROOT", tmp_path)
    monkeypatch.setattr(LICENSE_REVIEW, "installed_python", lambda: {})
    monkeypatch.setattr(LICENSE_REVIEW, "installed_javascript", lambda: ({("tslib", "2.3.0"): "0BSD"}, None))

    entries = {entry["version"]: entry for entry in LICENSE_REVIEW.build()["components"]}
    assert entries["2.3.0"]["scope"] == "bundled-runtime"
    assert entries["2.9.1"]["scope"] == "build-or-test-only"
    assert entries["2.9.1"]["evidence"] == "upstream-package-metadata"


def run_verifier(
    tmp_path: Path,
    *,
    build: int = 0,
    sbom: int = 0,
    license_review: int = 0,
    diff: int = 0,
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    bindir = tmp_path / "bin"
    scripts.mkdir(parents=True)
    bindir.mkdir()
    verifier = scripts / "verify-generated.sh"
    verifier.write_bytes((ROOT / "scripts/verify-generated.sh").read_bytes())
    verifier.chmod(0o755)
    (repo / "scripts/generate-sbom.py").write_text("")
    (repo / "scripts/generate-dependency-license-review.py").write_text("")

    def write_stub(name: str, body: str) -> None:
        path = bindir / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)

    write_stub("pnpm", 'echo pnpm >> "$CALL_LOG"\nexit "$BUILD_EXIT"\n')
    write_stub(
        "python3",
        'case "$*" in *generate-sbom.py*) echo sbom >> "$CALL_LOG"; exit "$SBOM_EXIT" ;; '
        '*generate-dependency-license-review.py*) echo license >> "$CALL_LOG"; exit "$LICENSE_EXIT" ;; esac\nexit 90\n',
    )
    write_stub(
        "git",
        'case "$*" in *--stat*) echo stat >> "$CALL_LOG"; echo "synthetic diff summary"; exit 0 ;; esac\n'
        'echo diff >> "$CALL_LOG"\nexit "$DIFF_EXIT"\n',
    )
    log = tmp_path / "calls.txt"
    env = os.environ | {
        "PATH": f"{bindir}:{os.environ.get('PATH', '')}",
        "CALL_LOG": str(log),
        "BUILD_EXIT": str(build),
        "SBOM_EXIT": str(sbom),
        "LICENSE_EXIT": str(license_review),
        "DIFF_EXIT": str(diff),
    }
    result = subprocess.run([str(verifier)], cwd=repo, env=env, capture_output=True, text=True)
    return result, log.read_text().splitlines()


def test_verifier_runs_later_checks_and_diff_after_license_unknown(tmp_path: Path):
    result, calls = run_verifier(tmp_path, build=7, license_review=2, diff=1)
    assert result.returncode == 1
    assert calls == ["pnpm", "sbom", "license", "diff", "stat"]
    assert "[FAIL] frontend build (exit 7)" in result.stdout
    assert "[PASS] SBOM check" in result.stdout
    assert "[UNVERIFIED] dependency license review check (exit 2)" in result.stdout
    assert "synthetic diff summary" in result.stdout
    assert "[FAIL] generated artifact diff (git diff exit 1; see summary above)" in result.stdout
    assert "VERIFY RESULT: FAIL" in result.stdout


def test_verifier_skips_license_when_sbom_prerequisite_fails_but_runs_diff(tmp_path: Path):
    result, calls = run_verifier(tmp_path, sbom=1)
    assert result.returncode == 1
    assert calls == ["pnpm", "sbom", "diff"]
    assert "[UNVERIFIED] dependency license review check skipped" in result.stdout
    assert "[PASS] generated artifact diff" in result.stdout


def test_verifier_does_not_pass_diff_when_build_failed(tmp_path: Path):
    result, calls = run_verifier(tmp_path, build=7)
    assert result.returncode == 1
    assert calls == ["pnpm", "sbom", "license", "diff"]
    assert "[UNVERIFIED] generated artifact diff (build failed" in result.stdout
    assert "[PASS] generated artifact diff" not in result.stdout


def test_verifier_reports_pass_only_when_all_stages_pass(tmp_path: Path):
    result, calls = run_verifier(tmp_path)
    assert result.returncode == 0
    assert calls == ["pnpm", "sbom", "license", "diff"]
    assert "VERIFY RESULT: PASS" in result.stdout
