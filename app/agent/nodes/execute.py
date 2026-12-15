from __future__ import annotations

from typing import Any

from app.agent import policy, prompts
from app.agent.llm.base import LLMClient, LLMError, complete_json
from app.agent.nodes._common import bump_budget, fingerprint
from app.agent.state import AgentState
from app.tools.context import ToolContext
from app.tools.mock_env import MockEnvironment
from app.tools.registry import ToolRegistry
from app.tools.stores import IncidentStore


def make_execute_node(
    llm: LLMClient,
    registry: ToolRegistry,
    env: MockEnvironment,
    incidents: IncidentStore,
):
    async def execute(state: AgentState) -> dict[str, Any]:
        errors: list[dict[str, Any]] = []
        try:
            proposal = await complete_json(
                llm,
                node="execute",
                messages=prompts.execute_messages(state, registry.openai_schemas()),
                context=dict(state),
            )
        except LLMError as exc:
            proposal = {}
            errors.append({"node": "execute", "code": "llm_degraded", "detail": str(exc)[:200]})

        tool = proposal.get("tool")
        args = policy.coerce_args(proposal.get("args"))

        # 模型没给出可用工具 → 优先用决策节点的建议，其次规则兜底
        if not tool:
            suggested = state.get("pending_tool")
            if suggested and suggested in registry:
                tool = suggested
                args = state.get("pending_args") or {}
                errors.append(
                    {"node": "execute", "code": "use_decision_hint", "detail": suggested}
                )

        if not tool:
            fallback = policy.next_tool_for_missing(state, registry)
            if fallback:
                tool, args = fallback["tool"], fallback["args"]
                errors.append(
                    {
                        "node": "execute",
                        "code": "tool_fallback",
                        "detail": f"规则兜底：{fallback['tool']}",
                    }
                )

        if not tool:
            return {
                "errors": [
                    *errors,
                    {"node": "execute", "code": "no_tool", "detail": "没有可执行的工具"},
                ],
                "budget": bump_budget(state, steps=1),
            }

        ctx = ToolContext(
            env=env,
            incidents=incidents,
            task_id=str(state.get("task_id", "-")),
            step_no=int((state.get("budget") or {}).get("steps_used", 0)),
        )
        result = await registry.invoke(tool, args, ctx)
        observation = {
            **result.to_observation(max_data_chars=6000),
            "args": args,
            "step": int((state.get("budget") or {}).get("steps_used", 0)),
            "risk_level": result.risk_level.value,
        }

        called: dict[str, int] = {}
        call_fingerprint = fingerprint(registry, tool, args)
        if call_fingerprint:
            called[call_fingerprint] = int((state.get("called") or {}).get(call_fingerprint, 0)) + 1

        return {
            "observations": [observation],
            "called": called,
            "budget": bump_budget(state, steps=1, tool_calls=1),
            "errors": errors,
        }

    return execute
