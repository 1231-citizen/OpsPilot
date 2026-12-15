"""图接线测试：用 ScriptedLLM 精确控制每一步模型输出。

覆盖：
- 正常闭环（understand → plan → execute → analyze → decide → report）
- 决策建议被 execute 采纳（pending_tool 通道）
- 高危操作真的挂起，批准/拒绝两条路径
- 模型完全不可用时仍能靠规则收口，不抛异常
"""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agent.graph import build_agent_graph, graph_mermaid
from app.agent.llm.scripted import ScriptedLLM
from app.agent.state import initial_state
from app.tools import build_default_registry
from app.tools.mock_env import MockEnvironment
from app.tools.stores import InMemoryIncidentStore

HAPPY_SCRIPT: dict[str, Any] = {
    "understand": [
        {
            "service": "order-service",
            "symptoms": ["请求超时"],
            "fault_type": "UNKNOWN",
            "severity_hint": "P2",
            "missing_info": [],
        }
    ],
    "plan": [
        {
            "goal": "定位 order-service 超时原因",
            "steps": [
                {"step_id": "s1", "intent": "查进程", "tool_hint": "check_service_status"},
                {"step_id": "s2", "intent": "查日志", "tool_hint": "query_service_logs"},
            ],
            "revision": 1,
        }
    ],
    "execute": [
        {"tool": "check_service_status", "args": {"service": "order-service"}, "reason": "先看进程"},
        {"tool": None, "args": {}, "reason": "交给决策兜底"},
    ],
    "analyze": [
        {
            "hypotheses": {
                "H1": {"cause": "进程健康", "confidence": 0.3, "support": ["E1"], "status": "active"}
            }
        },
        {
            "hypotheses": {
                "H1": {
                    "cause": "下游依赖超时",
                    "confidence": 0.8,
                    "support": ["E2"],
                    "status": "active",
                }
            }
        },
    ],
    "decide": [
        {"next_action": "call_tool", "reason": "还缺日志证据"},
        {"next_action": "finish", "reason": "证据够了"},
    ],
    "report": [
        {
            "summary": "order-service 因下游超时导致 503",
            "root_cause": "下游依赖超时",
            "severity": "P2",
            "confidence": 0.8,
            "evidence": ["下游依赖超时"],
            "actions_taken": [],
            "recommendations": ["给下游加熔断"],
            "uncertainties": [],
            "status": "resolved",
        }
    ],
}

APPROVAL_SCRIPT: dict[str, Any] = {
    "understand": [
        {
            "service": "order-service",
            "symptoms": ["无法访问"],
            "fault_type": "UNAVAILABLE",
            "severity_hint": "P1",
            "missing_info": [],
        }
    ],
    "plan": [
        {
            "goal": "恢复 order-service",
            "steps": [
                {"step_id": "s1", "intent": "查进程", "tool_hint": "check_service_status"},
                {"step_id": "s2", "intent": "查接口", "tool_hint": "check_api_health"},
                {"step_id": "s3", "intent": "查日志", "tool_hint": "query_service_logs"},
            ],
            "revision": 1,
        }
    ],
    "execute": [
        {"tool": "check_service_status", "args": {"service": "order-service"}, "reason": "先看进程"},
        {"tool": "check_api_health", "args": {"service": "order-service"}, "reason": "看接口"},
        {"tool": "query_service_logs", "args": {"service": "order-service"}, "reason": "看日志"},
    ],
    "analyze": [
        {"hypotheses": {"H1": {"cause": "进程异常", "confidence": 0.5, "support": ["E1"], "status": "active"}}},
        {"hypotheses": {"H1": {"cause": "进程异常", "confidence": 0.7, "support": ["E2"], "status": "active"}}},
        {"hypotheses": {"H1": {"cause": "进程假死", "confidence": 0.75, "support": ["E3"], "status": "active"}}},
        {"hypotheses": {"H2": {"cause": "已重启待验证", "confidence": 0.7, "support": ["E4"], "status": "active"}}},
    ],
    "decide": [
        {"next_action": "call_tool", "reason": "继续查"},
        {"next_action": "call_tool", "reason": "继续查"},
        {
            "next_action": "request_approval",
            "tool": "restart_service",
            "args": {"service": "order-service", "reason": "进程假死，健康检查连续失败"},
            "reason": "需要重启",
        },
        {"next_action": "finish", "reason": "重启已下发"},
    ],
    "report": [
        {
            "summary": "order-service 已重启",
            "root_cause": "进程假死",
            "severity": "P1",
            "confidence": 0.7,
            "evidence": ["已重启待验证"],
            "actions_taken": ["重启 order-service"],
            "recommendations": ["持续观察"],
            "uncertainties": [],
            "status": "mitigated",
        }
    ],
}


def _make(script: dict[str, Any], scenario: str = "s1_api_error"):
    env = MockEnvironment(scenario)
    graph = build_agent_graph(
        llm=ScriptedLLM(script),
        registry=build_default_registry(),
        env=env,
        incidents=InMemoryIncidentStore(),
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "t1"}, "recursion_limit": 80}
    return graph, env, config


def _state(scenario: str = "s1_api_error"):
    return initial_state(
        task_id="t1",
        user_query="订单服务最近经常超时",
        scenario=scenario,
        max_steps=12,
        max_tool_calls=8,
    )


async def test_happy_path_runs_to_report() -> None:
    graph, _, config = _make(HAPPY_SCRIPT)
    result = await graph.ainvoke(_state(), config)

    assert not result.get("__interrupt__")
    tools = [item["tool"] for item in result["observations"]]
    assert tools == ["check_service_status", "query_service_logs"]
    assert result["report"]["root_cause"] == "下游依赖超时"
    assert result["budget"]["tool_calls_used"] == 2


async def test_decision_hint_is_followed_by_execute() -> None:
    """第二次 execute 模型返回 tool=null，应改用决策节点建议的 query_service_logs。"""
    graph, _, config = _make(HAPPY_SCRIPT)
    result = await graph.ainvoke(_state(), config)
    assert any(
        error.get("code") == "use_decision_hint" for error in result.get("errors", [])
    )


async def test_approval_interrupts_then_resumes() -> None:
    graph, env, config = _make(APPROVAL_SCRIPT, "s3_unhealthy")
    first = await graph.ainvoke(_state("s3_unhealthy"), config)

    interrupts = first.get("__interrupt__") or []
    assert interrupts, "高危操作必须触发中断"
    payload = interrupts[0].value
    assert payload["type"] == "approval_required"
    assert payload["action"]["tool"] == "restart_service"

    # 中断时工具还没有执行
    tools_before = [item["tool"] for item in first.get("observations", [])]
    assert "restart_service" not in tools_before

    resumed = await graph.ainvoke(
        Command(resume={"approved": True, "comment": "同意重启", "decided_by": "oncall"}),
        config,
    )
    tools_after = [item["tool"] for item in resumed.get("observations", [])]
    assert "restart_service" in tools_after
    assert resumed["approval"]["decision"] == "approved"
    assert env.service_state("order-service")["state"] in {"restarting", "running"}


async def test_rejection_does_not_execute_tool() -> None:
    graph, env, config = _make(APPROVAL_SCRIPT, "s3_unhealthy")
    await graph.ainvoke(_state("s3_unhealthy"), config)
    resumed = await graph.ainvoke(
        Command(resume={"approved": False, "comment": "先别重启"}), config
    )

    assert resumed["approval"]["decision"] == "rejected"
    tools = [item["tool"] for item in resumed.get("observations", [])]
    assert "restart_service" not in tools
    # 拒绝后环境状态没变
    assert env.service_state("order-service")["restarts"] == 0


async def test_graph_falls_back_when_llm_is_dead() -> None:
    """模型全挂：理解用关键词、计划用兜底、工具用规则、报告用模板。"""
    graph, _, config = _make({}, "s1_api_error")
    result = await graph.ainvoke(_state(), config)

    assert result.get("report") is not None
    assert result["report"]["root_cause"]
    assert result.get("errors"), "降级路径必须留下记录"


def test_mermaid_export_contains_nodes() -> None:
    graph, _, _ = _make(HAPPY_SCRIPT)
    mermaid = graph_mermaid(graph)
    for node in ("understand", "plan", "execute", "analyze", "decide", "approval", "report"):
        assert node in mermaid
