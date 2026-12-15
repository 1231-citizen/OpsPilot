from __future__ import annotations

from typing import Any

from app.agent import prompts
from app.agent.llm.base import LLMClient, LLMError, complete_json
from app.agent.policy import reconcile
from app.agent.state import AgentState
from app.tools.registry import ToolRegistry


def make_decide_node(llm: LLMClient, registry: ToolRegistry):
    async def decide(state: AgentState) -> dict[str, Any]:
        errors: list[dict[str, Any]] = []
        try:
            proposal = await complete_json(
                llm,
                node="decide",
                messages=prompts.decide_messages(state),
                context=dict(state),
            )
        except LLMError as exc:
            # 模型挂了不代表流程挂了：交给规则裁决（凭缺失证据继续或收口）
            proposal = {}
            errors.append({"node": "decide", "code": "llm_degraded", "detail": str(exc)[:200]})

        decision = reconcile(state, proposal, registry)
        is_call = decision["next_action"] == "call_tool"
        return {
            "next_action": decision["next_action"],
            "decision_reason": decision.get("decision_reason", ""),
            "pending_action": decision.get("pending_action"),
            # 决策选定的工具传给 execute：两者是"策略"与"战术"的关系，
            # 但至少让 execute 知道决策节点建议了什么，避免各说各话
            "pending_tool": decision.get("tool") if is_call else None,
            "pending_args": (decision.get("args") or {}) if is_call else {},
            "errors": errors,
        }

    return decide
