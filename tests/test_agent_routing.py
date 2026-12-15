from __future__ import annotations

import pytest

from app.agent.routing import (
    NODE_APPROVAL,
    NODE_EXECUTE,
    NODE_PLAN,
    NODE_REPORT,
    route_after_decide,
    route_after_understand,
)


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("call_tool", NODE_EXECUTE),
        ("replan", NODE_PLAN),
        ("request_approval", NODE_APPROVAL),
        ("finish", NODE_REPORT),
    ],
)
def test_route_after_decide(action: str, expected: str) -> None:
    assert route_after_decide({"next_action": action}) == expected


def test_route_after_decide_unknown_action_falls_back_to_report() -> None:
    assert route_after_decide({"next_action": "wat"}) == NODE_REPORT
    assert route_after_decide({}) == NODE_REPORT


def test_route_after_understand_needs_service() -> None:
    assert route_after_understand({"understanding": {"service": None}}) == NODE_REPORT
    assert route_after_understand({"understanding": {}}) == NODE_REPORT
    assert route_after_understand({"understanding": {"service": "order-service"}}) == NODE_PLAN
