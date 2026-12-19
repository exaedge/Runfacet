"""Synthetic acceptance checks for the operator-driven price update flow."""

from copy import deepcopy
import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from agent_usage_insights.app import create_app
from agent_usage_insights.pricing import CATALOG_PATH, profile_digest, validate_catalog, validate_profile
from agent_usage_insights.pricing_update import apply, prepare, read_document, validate_candidate, write_document, Dashboard, main


def catalog():
    return read_document(CATALOG_PATH)


def active():
    profile = deepcopy(catalog()["profile"])
    profile["model_rates"].pop("gpt-6-luna")
    profile["model_rates"]["gpt-6-sol"]["input"] = 99
    profile["model_rates"]["local-synthetic"] = dict.fromkeys(
        ["input", "cached_input", "cache_write", "output"], 0)
    return profile


def test_merge_adds_models_and_preserves_custom_rates_by_default():
    candidate = prepare(catalog(), active(), [])
    assert candidate["summary"]["added"] == ["gpt-6-luna"]
    assert candidate["after"]["model_rates"]["gpt-6-sol"]["input"] == 99
    assert candidate["summary"]["kept_outside_catalog"] == ["local-synthetic"]
    assert candidate["summary"]["preserved"][0]["model"] == "gpt-6-sol"
    replacement = prepare(catalog(), active(), ["gpt-6-sol"])
    assert replacement["after"]["model_rates"]["gpt-6-sol"]["input"] == 2
    assert replacement["summary"]["changed"][0]["before"]["input"] == 99
    assert replacement["before"] == active()


@pytest.mark.parametrize("custom_terra", [False, True])
def test_terra_addition_preserves_existing_custom_and_zero_rates(custom_terra):
    before = active()
    before["model_rates"]["gpt-6-luna"] = catalog()["profile"]["model_rates"]["gpt-6-luna"]
    before["model_rates"].pop("gpt-6.1-terra", None)
    if custom_terra:
        before["model_rates"]["gpt-6.1-terra"] = dict.fromkeys(
            ["input", "cached_input", "cache_write", "output"], 0)
    candidate = prepare(catalog(), before, [])
    validate_candidate(candidate)
    assert candidate["summary"]["changed"] == []
    assert candidate["summary"]["added"] == ([] if custom_terra else ["gpt-6.1-terra"])
    assert candidate["summary"]["kept_outside_catalog"] == ["local-synthetic"]
    for model, rate in before["model_rates"].items():
        assert candidate["after"]["model_rates"][model] == rate
    if custom_terra:
        assert "gpt-6.1-terra" in [entry["model"] for entry in candidate["summary"]["preserved"]]
    else:
        assert candidate["after"]["model_rates"]["gpt-6.1-terra"] == {
            "input": 1, "cached_input": 0.05, "cache_write": 1.25, "output": 5}


@pytest.mark.parametrize("custom_models", [(), ("gpt-6.2-sol",),
                                         ("gpt-6.2-astra",),
                                         ("gpt-6.2-sol", "gpt-6.2-astra")])
def test_62_addition_preserves_existing_custom_and_zero_rates(custom_models):
    expected = {
        "gpt-6.2-sol": {"input": 2, "cached_input": 0.1, "cache_write": 2.5, "output": 10},
        "gpt-6.2-astra": {"input": 8, "cached_input": 0.4, "cache_write": 10, "output": 40},
    }
    before = active()
    before["model_rates"]["gpt-6-luna"] = catalog()["profile"]["model_rates"]["gpt-6-luna"]
    for model in expected:
        before["model_rates"].pop(model)
    for model in custom_models:
        before["model_rates"][model] = dict.fromkeys(expected[model], 0)
    candidate = prepare(catalog(), before, [])
    validate_candidate(candidate)
    assert candidate["summary"]["changed"] == []
    assert set(candidate["summary"]["added"]) == set(expected) - set(custom_models)
    assert candidate["summary"]["kept_outside_catalog"] == ["local-synthetic"]
    for model, rate in before["model_rates"].items():
        assert candidate["after"]["model_rates"][model] == rate
    for model, rate in expected.items():
        assert catalog()["profile"]["model_rates"][model] == rate
        if model in custom_models:
            assert model in [entry["model"] for entry in candidate["summary"]["preserved"]]
        else:
            assert candidate["after"]["model_rates"][model] == rate


@pytest.mark.parametrize("mutation", [
    lambda c: c["sources"].update({"gpt-6-sol": ["http://developers.openai.com/pricing"]}),
    lambda c: c["sources"].update({"gpt-6-sol": ["https://example.org/pricing"]}),
    lambda c: c["sources"].pop("gpt-6-sol"),
    lambda c: c["profile"].update(currency="JPY"),
    lambda c: c["profile"]["model_rates"]["gpt-6-sol"].update(input=True),
    lambda c: c.update(checked_at="not-a-date"),
])
def test_catalog_rejects_invalid_provenance_and_rates(mutation):
    document = catalog()
    mutation(document)
    with pytest.raises(ValueError):
        validate_catalog(document)


def test_candidate_tampering_currency_and_unknown_replacement_fail():
    candidate = prepare(catalog(), active(), [])
    candidate["after"]["model_rates"]["gpt-6-sol"]["input"] = 1
    with pytest.raises(ValueError, match="prepare again"):
        validate_candidate(candidate)
    with pytest.raises(ValueError, match="absent"):
        prepare(catalog(), active(), ["nonexistent-model"])
    foreign = active()
    foreign["currency"] = "JPY"
    with pytest.raises(ValueError, match="currency"):
        prepare(catalog(), foreign, [])


class TestDashboard:
    __test__ = False

    def __init__(self, client):
        self.client = client

    def current(self):
        return self.client.get("/api/v1/pricing-profile").json()["profile"]

    def request(self, profile, digest):
        response = self.client.put("/api/v1/pricing-profile", json=profile, headers={"If-Match": digest})
        response.raise_for_status()
        return response.json()


def test_apply_readback_owner_only_backup_and_rollback(tmp_path):
    source = tmp_path / "synthetic-sessions"
    source.mkdir()
    app = create_app(usage_source="session-jsonl", database=tmp_path / "synthetic.sqlite3", source_root=source,
                     pricing_profile=tmp_path / "synthetic-profile.json")
    with TestClient(app, base_url="http://localhost") as client:
        client.put("/api/v1/pricing-profile", json=active()).raise_for_status()
        dashboard = TestDashboard(client)
        candidate = prepare(catalog(), dashboard.current(), ["gpt-6-sol"])
        backup = tmp_path / "backup.json"
        assert apply(dashboard, candidate, backup)["status"] == "applied"
        assert dashboard.current() == candidate["after"]
        assert backup.stat().st_mode & 0o777 == 0o600
        assert apply(dashboard, read_document(backup), backup, rollback=True)["status"] == "restored"
        assert dashboard.current() == candidate["before"]
        assert read_document(backup) == candidate


def test_stale_candidate_and_conditional_race_do_not_mutate(tmp_path):
    source = tmp_path / "synthetic-sessions"
    source.mkdir()
    profile_path = tmp_path / "profile.json"
    app = create_app(usage_source="session-jsonl", database=tmp_path / "synthetic.sqlite3", source_root=source, pricing_profile=profile_path)
    with TestClient(app, base_url="http://localhost") as client:
        dashboard = TestDashboard(client)
        previous = dashboard.current()
        candidate = prepare(catalog(), previous, [])
        client.put("/api/v1/pricing-profile", json=active()).raise_for_status()
        persisted = profile_path.read_bytes()
        backup = tmp_path / "backup.json"
        with pytest.raises(ValueError, match="active pricing changed"):
            apply(dashboard, candidate, backup)
        assert not backup.exists()
        response = client.put("/api/v1/pricing-profile", json=previous,
                              headers={"If-Match": profile_digest(validate_profile(previous))})
        assert response.status_code == 409
        assert profile_path.read_bytes() == persisted
        assert dashboard.current() == active()


def test_local_files_and_offline_cli(tmp_path, capsys):
    path = tmp_path / "candidate.json"
    write_document(path, prepare(catalog(), active(), []))
    assert validate_candidate(read_document(path))
    symlink = tmp_path / "link.json"
    symlink.symlink_to(path)
    with pytest.raises(ValueError):
        write_document(symlink, {})
    with pytest.raises(ValueError):
        read_document(symlink)
    assert main(["check"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "valid"
    assert main(["check", "--catalog", str(tmp_path / "missing.json")]) == 1
    assert "failed" in capsys.readouterr().err
    assert Dashboard(8765).url == "http://127.0.0.1:8765/api/v1/pricing-profile"
    with pytest.raises(ValueError):
        Dashboard(0)


def test_cli_prepare_apply_and_rollback(tmp_path, monkeypatch, capsys):
    class MemoryDashboard:
        profile = active()

        def __init__(self, port):
            assert port == 8765

        def current(self):
            return deepcopy(self.profile)

        def request(self, profile, digest):
            assert digest == profile_digest(validate_profile(self.profile))
            MemoryDashboard.profile = deepcopy(profile)
            return {"profile": deepcopy(profile), "pricing": {"currency": "USD"}}

    monkeypatch.setattr("agent_usage_insights.pricing_update.Dashboard", MemoryDashboard)
    candidate = tmp_path / "candidate.json"
    backup = tmp_path / "backup.json"
    assert main(["--port", "8765", "prepare", "--candidate", str(candidate),
                 "--replace-model", "gpt-6-sol"]) == 0
    assert MemoryDashboard.profile == active()
    assert main(["--port", "8765", "apply", "--candidate", str(candidate),
                 "--backup", str(backup)]) == 0
    assert MemoryDashboard.profile == read_document(candidate)["after"]
    assert main(["--port", "8765", "rollback", "--backup", str(backup)]) == 0
    assert MemoryDashboard.profile == active()
    assert len(capsys.readouterr().out.splitlines()) == 3


def test_backup_failure_does_not_activate(tmp_path):
    class UnchangedDashboard:
        called = False

        def current(self):
            return active()

        def request(self, *args):
            self.called = True
            raise AssertionError("must not activate without backup")

    dashboard = UnchangedDashboard()
    with pytest.raises(ValueError):
        apply(dashboard, prepare(catalog(), active(), []), tmp_path)
    assert not dashboard.called


def test_documented_rates_match_bundled_catalog():
    pricing_doc = Path(__file__).resolve().parents[1] / "docs" / "PRICING.md"
    documented = {}
    for line in pricing_doc.read_text().splitlines():
        if line.startswith("| `gpt-"):
            fields = [field.strip() for field in line.split("|")]
            model = fields[1].split("`")[1]
            documented[model] = list(map(float, fields[2:6]))
    rates = catalog()["profile"]["model_rates"]
    assert set(documented) == set(rates)
    for model, rate in rates.items():
        assert documented[model] == [rate[key] for key in ("input", "cached_input", "cache_write", "output")]


def test_real_loopback_transport_apply_and_restore(tmp_path):
    import socket
    import threading
    import time
    import uvicorn

    source = tmp_path / "synthetic-sessions"
    source.mkdir()
    app = create_app(usage_source="session-jsonl", database=tmp_path / "synthetic.sqlite3", source_root=source,
                     pricing_profile=tmp_path / "synthetic-profile.json")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                          log_level="critical", access_log=False))
    thread = threading.Thread(target=lambda: server.run(sockets=[listener]), daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        dashboard = Dashboard(port)
        dashboard.request(active())
        before = dashboard.current()
        candidate = prepare(catalog(), before, ["gpt-6-sol"])
        backup = tmp_path / "backup.json"
        assert apply(dashboard, candidate, backup)["status"] == "applied"
        assert dashboard.current() == candidate["after"]
        assert apply(dashboard, read_document(backup), backup, rollback=True)["status"] == "restored"
        assert dashboard.current() == before
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        listener.close()
    assert not thread.is_alive()
