"""Synthetic coverage for the native managed catalog lifecycle."""
import base64
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native-mac"))
import managed_pricing
from managed_hook import ManagedHook, LifecycleError, atomic_json
from agent_usage_insights.pricing import estimate_cost, validate_profile


def catalog(sequence):
    source = deepcopy(managed_pricing.BUNDLED_CATALOG)
    source["checked_at"] = f"2026-12-{13 + sequence}"
    profile = source["profile"]
    profile["profile_version"] = f"synthetic-{sequence}"
    profile["effective_from"] = source["checked_at"]
    profile["model_rates"]["gpt-6-sol"]["input"] = 2 + sequence
    profile["model_rates"]["gpt-6.2-sol"]["output"] += sequence
    return {"sequence": sequence, "catalog": source}


def request(sequence):
    return {"payload": base64.b64encode(json.dumps(catalog(sequence)).encode()).decode()}


def apply(updater, sequence):
    candidate = request(sequence)
    review = updater.run("preview", candidate)
    return updater.run("apply", {**candidate, "review": review["review"]})


@pytest.fixture
def updater(tmp_path):
    return managed_pricing.ManagedPricing(ManagedHook(tmp_path.resolve() / "Managed Codex"))


def test_one_previous_generation_and_estimates(updater):
    initial = updater.run("status", {})
    review = updater.run("preview", request(1))
    assert not updater.manager.root.exists()
    assert review["available"] and len(review["changes"]) == 2
    with updater.manager.locked(create=True):
        profile = deepcopy(managed_pricing.BUNDLED_CATALOG["profile"])
        profile["model_rates"]["gpt-6.2-sol"]["output"] = 99
        atomic_json(updater.manager.pricing, profile, None)
    review = updater.run("preview", request(1))
    assert {row["model"]: row["preserved"] for row in review["changes"]} == {"gpt-6-sol": False, "gpt-6.2-sol": True}
    before = estimate_cost("gpt-6-sol", input_tokens=1000000, cached_input_tokens=0, cache_write_tokens=0,
                           output_tokens=0, profile=validate_profile(profile))
    first = apply(updater, 1)
    assert first["previous_version"] == initial["profile_version"]
    active = json.loads(updater.manager.pricing.read_bytes())
    after = estimate_cost("gpt-6-sol", input_tokens=1000000, cached_input_tokens=0, cache_write_tokens=0,
                          output_tokens=0, profile=validate_profile(active))
    assert (before, after) == (2, 3)
    assert active["model_rates"]["gpt-6.2-sol"]["output"] == 99
    second = apply(updater, 2)
    assert second["previous_version"] == "synthetic-1"
    assert updater.path.stat().st_mode & 0o077 == 0
    result = updater.run("restore", {"restore_token": second["restore_token"]})
    assert result["profile_version"] == "synthetic-1"
    assert result["previous_version"] is None
    assert json.loads(updater.manager.pricing.read_bytes()) == active
    with pytest.raises(LifecycleError, match="older"):
        updater.run("preview", request(1))
    assert updater.run("preview", request(2))["available"]


def test_stale_review_and_invalid_catalog_do_not_activate(updater):
    apply(updater, 1)
    review = updater.run("preview", request(2))
    _, current = updater._active()
    raw = updater.manager.pricing.read_bytes()
    current["model_rates"]["gpt-6-sol"]["input"] = 42
    atomic_json(updater.manager.pricing, current, raw)
    before = updater.manager.pricing.read_bytes()
    state = updater.path.read_bytes()
    with pytest.raises(LifecycleError, match="review"):
        updater.run("apply", {**request(2), "review": review["review"]})
    item = catalog(2)
    item["catalog"]["profile"]["currency"] = "JPY"
    with pytest.raises(ValueError):
        updater.run("preview", {"payload": base64.b64encode(json.dumps(item).encode()).decode()})
    assert updater.manager.pricing.read_bytes() == before
    assert updater.path.read_bytes() == state
    assert not updater.run("status", {})["can_restore"]


@pytest.mark.parametrize("after_activation", [False, True])
def test_interrupted_update_recovers_correct_generation(updater, monkeypatch, after_activation):
    apply(updater, 1)
    real_write = managed_pricing.atomic_json

    def interrupted(path, value, before):
        if after_activation and path == updater.path and value["pending"] is None:
            raise OSError("synthetic interruption after activation")
        if not after_activation and path == updater.manager.pricing:
            raise OSError("synthetic interruption before activation")
        real_write(path, value, before)

    monkeypatch.setattr(managed_pricing, "atomic_json", interrupted)
    with pytest.raises(OSError):
        apply(updater, 2)
    monkeypatch.setattr(managed_pricing, "atomic_json", real_write)
    status = updater.run("status", {})
    assert status["profile_version"] == ("synthetic-2" if after_activation else "synthetic-1")
    assert status["previous_version"] == ("synthetic-1" if after_activation else managed_pricing.BUNDLED_CATALOG["profile"]["profile_version"])
    assert status["can_restore"]
    assert json.loads(updater.path.read_bytes())["pending"] is None


def test_combined_catalog_and_restore(updater):
    from agent_usage_insights.claude_dashboard import CLAUDE_PRICES
    from agent_usage_insights.pricing import profile_document, validate_catalog
    document = catalog(1)
    combined = document["catalog"]
    rates = profile_document(CLAUDE_PRICES)["model_rates"]
    combined["profile"]["model_rates"].update(rates)
    for model in rates:
        combined["sources"][model] = ["https://platform.claude.com/docs/en/about-claude/pricing"]
    candidate = {"payload": base64.b64encode(json.dumps(document).encode()).decode()}
    review = updater.run("preview", candidate)
    assert len(review["changes"]) == 2 + len(rates)
    status = updater.run("apply", {**candidate, "review": review["review"]})
    assert rates.keys() <= json.loads(updater.manager.pricing.read_text())["model_rates"].keys()
    updater.run("restore", {"restore_token": status["restore_token"]})
    assert not rates.keys() & json.loads(updater.manager.pricing.read_text())["model_rates"].keys()
    combined["sources"][next(iter(rates))] = ["https://platform.openai.com/"]
    with pytest.raises(ValueError, match="Anthropic"):
        validate_catalog(combined)
