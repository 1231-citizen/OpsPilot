"""Agent 状态定义（LangGraph 的"白板"）。

三条硬约束：
1. **必须 JSON 可序列化**——checkpointer 会把 state 写进 SQLite；
   所以这里只放 dict/list/str/int/float/bool，不放 ORM 对象、datetime、Enum。
2. **只有列表字段用 reducer**（`operator.add` 追加）：证据与观测是单调累积的；
   标量字段直接覆盖，语义最直观。
3. **预算放在 state 里而不是全局变量**：中断恢复后预算必须还在，
   否则"重启后重放"会白送工具调用次数。
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


def merge_dict(
    left: dict[str, Any] | None, right: dict[str, Any] | None
) -> dict[str, Any]:
    """字典字段的 reducer：浅合并（假设/调用计数用）。"""
    merged: dict[str, Any] = dict(left or {})
    merged.update(right or {})
    return merged


class AgentState(TypedDict, total=False):
    # 身份
    task_id: str
    user_query: str
    scenario: str

    # 理解与计划
    understanding: dict[str, Any]
    plan: dict[str, Any]

    # 证据链
    observations: Annotated[list[dict[str, Any]], operator.add]
    evidence: Annotated[list[dict[str, Any]], operator.add]
    hypotheses: Annotated[dict[str, Any], merge_dict]

    # 去重与预算
    called: Annotated[dict[str, int], merge_dict]
    budget: dict[str, Any]
    stagnant_rounds: int

    # 决策与审批
    next_action: str
    decision_reason: str
    pending_tool: str | None
    pending_args: dict[str, Any]
    pending_action: dict[str, Any] | None
    approval: dict[str, Any] | None

    # 结果
    report: dict[str, Any] | None
    errors: Annotated[list[dict[str, Any]], operator.add]


def initial_state(
    *,
    task_id: str,
    user_query: str,
    scenario: str,
    max_steps: int,
    max_tool_calls: int,
) -> AgentState:
    return AgentState(
        task_id=task_id,
        user_query=user_query,
        scenario=scenario,
        understanding={},
        plan={},
        observations=[],
        evidence=[],
        hypotheses={},
        called={},
        budget={
            "max_steps": max_steps,
            "max_tool_calls": max_tool_calls,
            "steps_used": 0,
            "tool_calls_used": 0,
            "plan_revisions": 0,
        },
        stagnant_rounds=0,
        next_action="",
        decision_reason="",
        pending_tool=None,
        pending_args={},
        pending_action=None,
        approval=None,
        report=None,
        errors=[],
    )
