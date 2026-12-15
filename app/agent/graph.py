"""建图：节点装配 + 条件边。

图结构（与 docs/01 的设计一致）：

    START → understand ─┬→ plan → execute → analyze → decide ─┬→ execute（循环）
                        └→ report                             ├→ plan（重规划）
                                                              ├→ approval → analyze
                                                              └→ report → END

两个环（execute↔decide、plan→…→plan）是 Agent 与 Chain 的结构性区别。
"""

from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph

from app.agent import routing
from app.agent.llm.base import LLMClient
from app.agent.nodes import (
    make_analyze_node,
    make_approval_node,
    make_decide_node,
    make_execute_node,
    make_plan_node,
    make_report_node,
    make_understand_node,
)
from app.agent.routing import (
    NODE_ANALYZE,
    NODE_APPROVAL,
    NODE_DECIDE,
    NODE_EXECUTE,
    NODE_PLAN,
    NODE_REPORT,
    NODE_UNDERSTAND,
)
from app.agent.state import AgentState
from app.tools.mock_env import MockEnvironment
from app.tools.registry import ToolRegistry
from app.tools.stores import IncidentStore


def build_agent_graph(
    *,
    llm: LLMClient,
    registry: ToolRegistry,
    env: MockEnvironment,
    incidents: IncidentStore,
    checkpointer: Any | None = None,
):
    graph = StateGraph(AgentState)

    graph.add_node(NODE_UNDERSTAND, make_understand_node(llm, env.services()))
    graph.add_node(NODE_PLAN, make_plan_node(llm, registry.names()))
    graph.add_node(NODE_EXECUTE, make_execute_node(llm, registry, env, incidents))
    graph.add_node(NODE_ANALYZE, make_analyze_node(llm))
    graph.add_node(NODE_DECIDE, make_decide_node(llm, registry))
    graph.add_node(NODE_APPROVAL, make_approval_node(registry, env, incidents))
    graph.add_node(NODE_REPORT, make_report_node(llm))

    graph.add_edge(START, NODE_UNDERSTAND)
    graph.add_conditional_edges(
        NODE_UNDERSTAND,
        routing.route_after_understand,
        {NODE_PLAN: NODE_PLAN, NODE_REPORT: NODE_REPORT},
    )
    graph.add_edge(NODE_PLAN, NODE_EXECUTE)
    graph.add_edge(NODE_EXECUTE, NODE_ANALYZE)
    graph.add_edge(NODE_ANALYZE, NODE_DECIDE)
    graph.add_conditional_edges(
        NODE_DECIDE,
        routing.route_after_decide,
        {
            NODE_EXECUTE: NODE_EXECUTE,
            NODE_PLAN: NODE_PLAN,
            NODE_APPROVAL: NODE_APPROVAL,
            NODE_REPORT: NODE_REPORT,
        },
    )
    graph.add_edge(NODE_APPROVAL, NODE_ANALYZE)
    graph.add_edge(NODE_REPORT, END)

    return graph.compile(checkpointer=checkpointer)


def graph_mermaid(compiled: Any) -> str:
    """导出 mermaid（写文档 / README 用）。"""
    return compiled.get_graph().draw_mermaid()
