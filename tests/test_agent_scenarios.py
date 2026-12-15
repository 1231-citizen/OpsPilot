"""三个演示场景的端到端测试（规则替身模型，离线可跑）。

断言的是"行为轨迹"，不是模型输出文本：
- 该调的工具调了、不该调的工具没调；
- 证据不足时继续排查、证据充分时收口；
- 高危操作必须挂起，批准后才执行，执行后必须验证。
"""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agent.graph import build_agent_graph
from app.agent.llm.heuristic import HeuristicLLM
from app.agent.state import initial_state
from app.tools import build_default_registry
from app.tools.mock_env import MockEnvironment
from app.tools.stores import InMemoryIncidentStore


def _build(scenario: str, clock=None):
    env = MockEnvironment(scenario, clock=clock) if clock else MockEnvironment(scenario)
    graph = build_agent_graph(
        llm=HeuristicLLM(),
        registry=build_default_registry(),
        env=env,
        incidents=InMemoryIncidentStore(),
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": f"t-{scenario}"}, "recursion_limit": 80}
    return graph, env, config


async def _start(graph, config, *, query: str, scenario: str) -> dict[str, Any]:
    state = initial_state(
        task_id=f"t-{scenario}",
        user_query=query,
        scenario=scenario,
        max_steps=12,
        max_tool_calls=8,
    )
    return await graph.ainvoke(state, config)


async def test_scenario_1_service_ok_but_api_broken() -> None:
    graph, _, config = _build("s1_api_error")
    result = await _start(
        graph, config, query="订单服务最近请求经常超时，帮我排查一下", scenario="s1_api_error"
    )

    tools = [item["tool"] for item in result["observations"]]
    assert tools[:3] == ["check_service_status", "check_api_health", "query_service_logs"]
    # 关键行为：服务 healthy 时没有误判为宕机，也没有动重启；
    # 接口 5xx 后会补查依赖（payment / inventory），而不是只凭 order 自己收口
    assert "restart_service" not in tools
    assert tools.count("check_service_status") >= 3
    assert "DOWNSTREAM_TIMEOUT" in result["report"]["root_cause"]
    assert result["report"]["confidence"] >= 0.6
    assert result["budget"]["tool_calls_used"] >= 5


async def test_scenario_2_oom_from_logs() -> None:
    graph, _, config = _build("s2_oom")
    result = await _start(
        graph, config, query="order-service 频繁 500，内存看着很高", scenario="s2_oom"
    )

    tools = [item["tool"] for item in result["observations"]]
    assert "query_service_logs" in tools
    assert "restart_service" not in tools
    assert "OOM" in result["report"]["root_cause"]
    assert result["report"]["status"] in {"resolved", "unresolved"}


async def test_scenario_3_requires_approval_then_verifies() -> None:
    graph, env, config = _build("s3_unhealthy")
    first = await _start(
        graph, config, query="order-service 无法访问了，帮我看看", scenario="s3_unhealthy"
    )

    interrupts = first.get("__interrupt__") or []
    assert interrupts, "重启必须挂起等待审批"
    tools_before = [item["tool"] for item in first["observations"]]
    assert tools_before == ["check_service_status", "check_api_health", "query_service_logs"]
    assert "restart_service" not in tools_before

    resumed = await graph.ainvoke(Command(resume={"approved": True, "comment": "同意"}), config)
    tools_after = [item["tool"] for item in resumed["observations"]]
    assert "restart_service" in tools_after
    # 动作 → 验证：重启之后必须再查一次状态
    restart_index = tools_after.index("restart_service")
    assert "check_service_status" in tools_after[restart_index + 1 :]
    assert resumed["approval"]["decision"] == "approved"
    assert resumed["report"]["status"] == "mitigated"


async def test_scenario_3_recovered_with_fast_restart(monkeypatch) -> None:
    """把重启窗口调成 0，模拟"重启后已恢复"："动作→验证"后应判定 resolved。"""
    monkeypatch.setattr("app.tools.mock_env.RESTART_WINDOW_S", 0.0)
    graph, _, config = _build("s3_unhealthy")
    await _start(
        graph, config, query="order-service 无法访问了，帮我看看", scenario="s3_unhealthy"
    )
    resumed = await graph.ainvoke(Command(resume={"approved": True}), config)
    assert "已恢复" in resumed["report"]["root_cause"]
    assert resumed["report"]["status"] == "resolved"


async def test_scenario_3_rejected_stays_broken() -> None:
    graph, env, config = _build("s3_unhealthy")
    await _start(
        graph, config, query="order-service 无法访问了，帮我看看", scenario="s3_unhealthy"
    )
    resumed = await graph.ainvoke(Command(resume={"approved": False, "comment": "先观察"}), config)

    assert resumed["approval"]["decision"] == "rejected"
    assert env.service_state("order-service")["state"] == "unhealthy"
    assert "restart_service" not in [item["tool"] for item in resumed["observations"]]


async def test_budget_stops_runaway_loop() -> None:
    """把预算压到 2 次工具调用，Agent 必须收口而不是死循环。"""
    env = MockEnvironment("s1_api_error")
    graph = build_agent_graph(
        llm=HeuristicLLM(),
        registry=build_default_registry(),
        env=env,
        incidents=InMemoryIncidentStore(),
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "t-budget"}, "recursion_limit": 80}
    state = initial_state(
        task_id="t-budget",
        user_query="订单服务超时",
        scenario="s1_api_error",
        max_steps=12,
        max_tool_calls=2,
    )
    result = await graph.ainvoke(state, config)

    assert result["report"] is not None
    assert result["budget"]["tool_calls_used"] <= 2
