from __future__ import annotations

from typing import Any

from app.agent import prompts
from app.agent.llm.base import LLMClient, LLMError, complete_json
from app.agent.nodes._common import (
    PlanResult,
    bump_budget,
    fallback_plan,
)
from app.agent.state import AgentState


def make_plan_node(llm: LLMClient, tools: list[str]):
    async def plan(state: AgentState) -> dict[str, Any]:
        is_replan = bool(state.get("plan"))
        errors: list[dict[str, Any]] = []
        try:
            data = await complete_json(
                llm,
                node="plan",
                messages=prompts.plan_messages(state, tools),
                context=dict(state),
                schema=PlanResult,
            )
        except LLMError as exc:
            data = fallback_plan(state)
            errors.append({"node": "plan", "code": "llm_degraded", "detail": str(exc)[:200]})

        previous = state.get("plan") or {}
        revision = int(data.get("revision") or 0)
        if is_replan:
            revision = max(revision, int(previous.get("revision", 0)) + 1)
        else:
            revision = max(revision, 1)

        steps = data.get("steps") or []
        if not steps:
            data = fallback_plan(state)
            steps = data["steps"]
            errors.append(
                {
                    "node": "plan",
                    "code": "empty_plan",
                    "detail": "模型给出的计划为空，已用兜底计划",
                }
            )

        return {
            "plan": {
                "goal": data.get("goal") or "定位故障根因",
                "steps": steps,
                "revision": revision,
            },
            "budget": bump_budget(state, steps=1, plan_revision=is_replan),
            "errors": errors,
        }

    return plan
