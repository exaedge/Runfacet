from agent_usage_insights.dashboard_monitor import DashboardMonitorState, advance, from_record


def test_every_five_minute_result_is_evaluated_while_down() -> None:
    state = DashboardMonitorState()
    state = advance(state, probe_succeeded=True)
    assert state.status == "pending"
    state = advance(state, probe_succeeded=True)
    assert state.status == "up"
    state = advance(state, probe_succeeded=False)
    assert state.status == "up"
    state = advance(state, probe_succeeded=False)
    assert state.status == "down"
    state = advance(state, probe_succeeded=False)
    assert state.status == "down"
    state = advance(state, probe_succeeded=True)
    assert state.status == "down"
    state = advance(state, probe_succeeded=True)
    assert state.status == "up"


def test_interrupted_recovery_requires_two_fresh_successes() -> None:
    state = DashboardMonitorState(status="down")
    state = advance(state, probe_succeeded=True)
    state = advance(state, probe_succeeded=False)
    assert state.status == "down" and state.consecutive_successes == 0
    assert advance(state, probe_succeeded=True).status == "down"


def test_pending_never_publishes_a_single_probe_and_corrupt_state_resets() -> None:
    state = DashboardMonitorState()
    assert advance(state, probe_succeeded=False).status == "pending"
    assert advance(state, probe_succeeded=True).status == "pending"
    assert from_record({"status": "up", "consecutive_failures": 0, "consecutive_successes": 2}) == DashboardMonitorState("up", 0, 2)
    assert from_record({"status": "up", "consecutive_failures": True, "consecutive_successes": 0}) == DashboardMonitorState()
    assert from_record({"status": "maintenance", "consecutive_failures": 0, "consecutive_successes": 0}) == DashboardMonitorState()
