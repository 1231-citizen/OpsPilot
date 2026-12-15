"""裁决规则（R1–R6）的单元测试：不建图、不调模型。

这是"核心业务逻辑不依赖大模型"的最直接证据：
预算、去重、证据充分性、审批升级，全部是纯函数。
"""

from __future__ import annotations

from typing import Any

from app.agent.policy import (
    budget_exhausted,
    can_finish,
    missing_kinds,
    reconcile,
)
from app.agent.state import initial_state
from app.tools import build_default_registry

REGISTRY = build_default_registry()


def state_with(**overrides: Any) -> dict[str, Any]:
    state = initial_state(
        task_id="t1",
        user_query="订单服务超时",
        scenario="s1_api_error",
        max_steps=12,
        max_tool_calls=8,
    )
    state.update(overrides)
    return state


def evidence(kind: str, evidence_id: str = "E1") -> dict[str, Any]:
    return {"evidence_id": evidence_id, "kind": kind, "claim": f"{kind} 结论"}


def hypothesis(confidence: float = 0.8, status: str = "active") -> dict[str, Any]:
    return {"H1": {"cause": "下游超时", "confidence": confidence, "status": status}}


# ---------------- R1/R2 证据充分性 ----------------
def test_missing_evidence_for_latency() -> None:
    state = state_with(understanding={"service": "order-service", "fault_type": "LATENCY"})
    assert set(missing_kinds(state)) == {"service_status", "api_health", "logs"}


def test_cannot_finish_without_required_evidence() -> None:
    state = state_with(
        understanding={"service": "order-service", "fault_type": "LATENCY"},
        evidence=[evidence("service_status")],
        hypotheses=hypothesis(0.9),
    )
    ok, why = can_finish(state)
    assert ok is False
    assert "api_health" in why


def test_cannot_finish_with_low_confidence() -> None:
    state = state_with(
        understanding={"service": "order-service", "fault_type": "LATENCY"},
        evidence=[evidence("service_status"), evidence("api_health"), evidence("logs")],
        hypotheses=hypothesis(0.4),
    )
    ok, why = can_finish(state)
    assert ok is False
    assert "置信度" in why


def test_cannot_finish_with_refuted_hypothesis() -> None:
    state = state_with(
        understanding={"service": "order-service", "fault_type": "LATENCY"},
        evidence=[evidence("service_status"), evidence("api_health"), evidence("logs")],
        hypotheses=hypothesis(0.9, status="refuted"),
    )
    ok, _ = can_finish(state)
    assert ok is False


def test_can_finish_when_all_conditions_met() -> None:
    state = state_with(
        understanding={"service": "order-service", "fault_type": "LATENCY"},
        evidence=[evidence("service_status"), evidence("api_health"), evidence("logs")],
        hypotheses=hypothesis(0.85),
    )
    ok, _ = can_finish(state)
    assert ok is True


# ---------------- R3 预算 ----------------
def test_budget_exhausted_keeps_one_step_for_report() -> None:
    state = state_with(budget={"max_steps": 5, "steps_used": 4, "max_tool_calls": 8})
    assert budget_exhausted(state) is True
    state["budget"]["steps_used"] = 3
    assert budget_exhausted(state) is False


def test_reconcile_finishes_when_budget_exhausted() -> None:
    state = state_with(budget={"max_steps": 5, "steps_used": 4, "max_tool_calls": 8})
    decision = reconcile(state, {"next_action": "call_tool", "tool": "check_api_health"}, REGISTRY)
    assert decision["next_action"] == "finish"
    assert "预算" in decision["decision_reason"]


# ---------------- R4 去重 ----------------
def test_duplicate_call_triggers_replan() -> None:
    fingerprint = REGISTRY.fingerprint_for("check_service_status", {"service": "order-service"})
    state = state_with(
        understanding={"service": "order-service", "fault_type": "LATENCY"},
        called={fingerprint: 1},
    )
    decision = reconcile(
        state,
        {"next_action": "call_tool", "tool": "check_service_status", "args": {"service": "order-service"}},
        REGISTRY,
    )
    assert decision["next_action"] == "replan"


def test_duplicate_call_finishes_when_replans_exhausted() -> None:
    fingerprint = REGISTRY.fingerprint_for("check_service_status", {"service": "order-service"})
    state = state_with(
        understanding={"service": "order-service", "fault_type": "LATENCY"},
        called={fingerprint: 1},
        budget={"max_steps": 12, "steps_used": 2, "max_tool_calls": 8, "plan_revisions": 2},
    )
    decision = reconcile(
        state,
        {"next_action": "call_tool", "tool": "check_service_status", "args": {"service": "order-service"}},
        REGISTRY,
    )
    assert decision["next_action"] == "finish"


def test_reverification_after_action_is_allowed() -> None:
    """重启后复查状态：参数相同，但不是重复调用。"""
    fingerprint = REGISTRY.fingerprint_for("check_service_status", {"service": "order-service"})
    state = state_with(
        understanding={"service": "order-service", "fault_type": "UNAVAILABLE"},
        called={fingerprint: 1},
        observations=[
            {"tool": "check_service_status", "ok": True, "summary": "unhealthy"},
            {"tool": "restart_service", "ok": True, "summary": "restarted"},
        ],
    )
    decision = reconcile(
        state,
        {"next_action": "call_tool", "tool": "check_service_status", "args": {"service": "order-service"}},
        REGISTRY,
    )
    assert decision["next_action"] == "call_tool"


# ---------------- R6 风险升级 ----------------
def test_destructive_call_is_escalated_to_approval() -> None:
    state = state_with(understanding={"service": "order-service", "fault_type": "UNAVAILABLE"})
    decision = reconcile(
        state,
        {
            "next_action": "call_tool",
            "tool": "restart_service",
            "args": {"service": "order-service", "reason": "健康检查连续失败"},
        },
        REGISTRY,
    )
    assert decision["next_action"] == "request_approval"
    assert decision["pending_action"]["risk_level"] == "destructive"


def test_request_approval_for_safe_tool_is_downgraded() -> None:
    state = state_with(understanding={"service": "order-service", "fault_type": "LATENCY"})
    decision = reconcile(
        state,
        {"next_action": "request_approval", "tool": "check_service_status", "args": {"service": "order-service"}},
        REGISTRY,
    )
    assert decision["next_action"] == "call_tool"


# ---------------- 兜底 ----------------
def test_invalid_tool_falls_back_to_missing_evidence() -> None:
    state = state_with(understanding={"service": "order-service", "fault_type": "LATENCY"})
    decision = reconcile(
        state,
        {"next_action": "call_tool", "tool": "not_a_tool", "args": {}},
        REGISTRY,
    )
    assert decision["next_action"] == "call_tool"
    assert decision["tool"] in {"check_service_status", "check_api_health", "query_service_logs"}


def test_finish_with_missing_evidence_continues() -> None:
    state = state_with(
        understanding={"service": "order-service", "fault_type": "LATENCY"},
        evidence=[evidence("service_status")],
    )
    decision = reconcile(state, {"next_action": "finish"}, REGISTRY)
    assert decision["next_action"] == "call_tool"
    assert decision["tool"] == "check_api_health"


def test_stagnant_rounds_force_finish() -> None:
    state = state_with(
        understanding={"service": "order-service", "fault_type": "UNKNOWN"},
        stagnant_rounds=3,
    )
    decision = reconcile(state, {"next_action": "call_tool", "tool": "check_api_health"}, REGISTRY)
    assert decision["next_action"] == "finish"


# ---------------- L2 单工具上限 ----------------
def test_single_tool_cap_forces_replan() -> None:
    observations = [
        {"tool": "check_api_health", "ok": True, "summary": "第一次"},
        {"tool": "check_api_health", "ok": True, "summary": "第二次"},
    ]
    state = state_with(
        understanding={"service": "order-service", "fault_type": "LATENCY"},
        observations=observations,
    )
    decision = reconcile(
        state,
        {"next_action": "call_tool", "tool": "check_api_health", "args": {"service": "order-service"}},
        REGISTRY,
    )
    assert decision["next_action"] == "replan"


def test_single_tool_cap_respects_reverification() -> None:
    observations = [
        {"tool": "check_service_status", "ok": True, "summary": "重启前"},
        {"tool": "check_service_status", "ok": True, "summary": "第二份"},
        {"tool": "restart_service", "ok": True, "summary": "已重启"},
    ]
    state = state_with(
        understanding={"service": "order-service", "fault_type": "UNAVAILABLE"},
        observations=observations,
    )
    decision = reconcile(
        state,
        {"next_action": "call_tool", "tool": "check_service_status", "args": {"service": "order-service"}},
        REGISTRY,
    )
    assert decision["next_action"] == "call_tool"


# ---------------- 停滞 + 不可用 → 升级审批 ----------------
def test_stagnant_unhealthy_escalates_to_approval() -> None:
    observations = [
        {
            "tool": "check_service_status",
            "ok": True,
            "summary": "unhealthy",
            "data": {"service": "order-service", "healthy": False, "state": "unhealthy"},
        }
    ]
    state = state_with(
        understanding={"service": "order-service", "fault_type": "UNAVAILABLE"},
        evidence=[evidence("service_status"), evidence("api_health"), evidence("logs")],
        observations=observations,
        stagnant_rounds=2,
    )
    decision = reconcile(
        state,
        {"next_action": "call_tool", "tool": "check_api_health", "args": {"service": "order-service"}},
        REGISTRY,
    )
    assert decision["next_action"] == "request_approval"
    assert decision["pending_action"]["tool"] == "restart_service"


def test_escalation_ignores_dependency_health() -> None:
    """顺手查了 payment-service（健康）不能把目标服务的 unhealthy 判定带偏。"""
    observations = [
        {
            "tool": "check_service_status",
            "ok": True,
            "summary": "目标服务 unhealthy",
            "data": {"service": "order-service", "healthy": False},
        },
        {
            "tool": "check_service_status",
            "ok": True,
            "summary": "依赖健康",
            "data": {"service": "payment-service", "healthy": True},
        },
    ]
    state = state_with(
        understanding={"service": "order-service", "fault_type": "UNAVAILABLE"},
        evidence=[evidence("service_status"), evidence("api_health"), evidence("logs")],
        observations=observations,
        stagnant_rounds=2,
    )
    decision = reconcile(
        state,
        {"next_action": "call_tool", "tool": "check_api_health", "args": {"service": "order-service"}},
        REGISTRY,
    )
    assert decision["next_action"] == "request_approval"


def test_unresolved_but_unhealthy_escalates_instead_of_empty_report() -> None:
    """证据齐了、根因没收敛、服务还挂着：宁可升级给人，也不要交一份空 conclusion。"""
    observations = [
        {
            "tool": "check_service_status",
            "ok": True,
            "summary": "unhealthy",
            "data": {"service": "order-service", "healthy": False},
        }
    ]
    state = state_with(
        understanding={"service": "order-service", "fault_type": "UNAVAILABLE"},
        evidence=[evidence("service_status"), evidence("api_health"), evidence("logs")],
        observations=observations,
        hypotheses={"H1": {"cause": "未确认", "confidence": 0.35, "support": [], "status": "active"}},
    )
    decision = reconcile(state, {"next_action": "finish"}, REGISTRY)
    assert decision["next_action"] == "request_approval"
    assert decision["pending_action"]["args"]["service"] == "order-service"


def test_confident_but_still_down_needs_human_before_finish() -> None:
    """置信度够、证据齐，但服务还挂着且没做任何动作 → 先问人要不要重启。"""
    observations = [
        {
            "tool": "check_service_status",
            "ok": True,
            "summary": "unhealthy",
            "data": {"service": "order-service", "healthy": False},
        }
    ]
    state = state_with(
        understanding={"service": "order-service", "fault_type": "UNAVAILABLE"},
        evidence=[evidence("service_status"), evidence("api_health"), evidence("logs")],
        observations=observations,
        hypotheses={"H1": {"cause": "线程阻塞", "confidence": 0.85, "support": ["E1"], "status": "active"}},
    )
    decision = reconcile(state, {"next_action": "finish"}, REGISTRY)
    assert decision["next_action"] == "request_approval"
