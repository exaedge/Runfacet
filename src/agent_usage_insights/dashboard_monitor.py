"""Pure state policy for a five-minute, locally probed dashboard monitor.

Scheduling and Kuma notification routing are owned by the independent Web
runner (or the legacy combined watchdog during migration). This module never opens a network connection or classifies failures.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

MonitorStatus = Literal["pending", "up", "down"]


@dataclass(frozen=True)
class DashboardMonitorState:
    status: MonitorStatus = "pending"
    consecutive_failures: int = 0
    consecutive_successes: int = 0


def advance(state: DashboardMonitorState, *, probe_succeeded: bool) -> DashboardMonitorState:
    """Require two consecutive results to enter or leave a published state."""
    successes = min(state.consecutive_successes + 1, 2) if probe_succeeded else 0
    failures = min(state.consecutive_failures + 1, 2) if not probe_succeeded else 0
    if state.status == "down":
        status: MonitorStatus = "up" if successes == 2 else "down"
    elif state.status == "up":
        status = "down" if failures == 2 else "up"
    else:
        status = "up" if successes == 2 else "down" if failures == 2 else "pending"
    return DashboardMonitorState(status, failures, successes)


def from_record(value: object) -> DashboardMonitorState:
    """Fail closed on an invalid persisted state instead of inventing Up."""
    if not isinstance(value, dict):
        return DashboardMonitorState()
    status = value.get("status")
    failures = value.get("consecutive_failures")
    successes = value.get("consecutive_successes")
    if (status not in {"pending", "up", "down"} or type(failures) is not int
            or type(successes) is not int or not 0 <= failures <= 2 or not 0 <= successes <= 2):
        return DashboardMonitorState()
    return DashboardMonitorState(status, failures, successes)
