from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FORMULA_TEMPLATE = ROOT / "packaging" / "homebrew" / "agent-usage-insights.rb.tmpl"


def test_formula_template_keeps_service_local_and_state_persistent() -> None:
    formula = FORMULA_TEMPLATE.read_text(encoding="utf-8")

    required_contract = (
        'name macos: "ai.exaedge.agent-usage-insights"',
        'run opt_bin/"agent-usage-insights"',
        "run_at_load true",
        "keep_alive true",
        "restart_delay 5",
        "process_type :background",
        'working_dir var/"agent-usage-insights"',
        'AGENT_USAGE_PORT: "8765"',
        'log_path var/"log/agent-usage-insights.log"',
        'error_log_path var/"log/agent-usage-insights-error.log"',
    )
    for statement in required_contract:
        assert statement in formula

    assert "0.0.0.0" not in formula
    assert "sudo" not in formula
    assert 'var/"agent-usage-insights/agent-usage-insights.sqlite3"' in formula
    assert 'var/"agent-usage-insights/agent-usage-insights.pricing-profile.json"' in formula


def test_formula_template_stays_fail_closed_until_release_values_exist() -> None:
    formula = FORMULA_TEMPLATE.read_text(encoding="utf-8")

    assert 'url "RELEASE_SOURCE_URL"' in formula
    assert 'sha256 "RELEASE_SOURCE_SHA256"' in formula
    assert 'depends_on "RELEASE_PYTHON_FORMULA"' in formula
    assert "# RELEASE_PYTHON_RESOURCES" in formula
