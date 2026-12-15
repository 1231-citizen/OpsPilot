"""审批节点：LangGraph 的 `interrupt()` 真挂起。

关键实现细节（面试高频追问）：
1. `interrupt()` **之前**不做任何有副作用的操作——恢复时节点会从头重放；
2. `pending_action` 由 decide 节点写进 state，所以重放时它一定还在；
3. `interrupt()` 的返回值就是 `Command(resume=...)` 传进来的对象；
4. 授权凭证（ApprovalGrant）只在恢复之后构造，绑定 `(tool, 参数指纹)`，
   工具层会再校验一次——"批准过一次"不等于"批准任意参数"。
"""

from __future__ import annotations

from typing import Any

from langgraph.types import interrupt

from app.agent.nodes._common import bump_budget, fingerprint, next_evidence_id
from app.agent.state import AgentState
from app.core.ids import new_id
from app.tools.context import ApprovalGrant, ToolContext
from app.tools.mock_env import MockEnvironment
from app.tools.registry import ToolRegistry
from app.tools.stores import IncidentStore


def make_approval_node(
    registry: ToolRegistry,
    env: MockEnvironment,
    incidents: IncidentStore,
):
    async def approval(state: AgentState) -> dict[str, Any]:
        pending = state.get("pending_action") or {}
        payload = interrupt(
            {
                "type": "approval_required",
                "task_id": state.get("task_id"),
                "action": pending,
                "message": f"Agent 请求执行高危操作：{pending.get('tool', 'unknown')}",
            }
        )

        decision = payload if isinstance(payload, dict) else {}
        approved = bool(decision.get("approved"))
        comment = str(decision.get("comment") or "")
        approval_id = new_id("ap")

        if not approved:
            evidence = {
                "evidence_id": next_evidence_id(state),
                "tool_call_id": approval_id,
                "kind": "approval",
                "claim": f"人工拒绝执行 {pending.get('tool')}：{comment or '未说明原因'}",
                "polarity": "refutes",
                "weight": 0.5,
            }
            return {
                "approval": {
                    "approval_id": approval_id,
                    "tool": pending.get("tool"),
                    "decision": "rejected",
                    "comment": comment,
                },
                "pending_action": None,
                "evidence": [evidence],
                "budget": bump_budget(state, steps=1),
            }

        tool = str(pending.get("tool") or "")
        args = pending.get("args") or {}
        call_fingerprint = fingerprint(registry, tool, args)
        if not call_fingerprint:
            return {
                "approval": {
                    "approval_id": approval_id,
                    "tool": tool,
                    "decision": "invalid",
                    "comment": "授权参数非法，未执行",
                },
                "pending_action": None,
                "budget": bump_budget(state, steps=1),
            }

        grant = ApprovalGrant(
            approval_id=approval_id,
            tool=tool,
            args_fingerprint=call_fingerprint,
            granted_by=str(decision.get("decided_by") or "user"),
        )
        ctx = ToolContext(
            env=env,
            incidents=incidents,
            task_id=str(state.get("task_id", "-")),
            step_no=int((state.get("budget") or {}).get("steps_used", 0)),
        ).with_approval(grant)
        result = await registry.invoke(tool, args, ctx)

        return {
            "approval": {
                "approval_id": approval_id,
                "tool": tool,
                "decision": "approved",
                "comment": comment,
                "result_ok": result.ok,
            },
            "observations": [
                {
                    **result.to_observation(max_data_chars=4000),
                    "args": args,
                    "step": int((state.get("budget") or {}).get("steps_used", 0)),
                    "risk_level": result.risk_level.value,
                }
            ],
            "called": {
                call_fingerprint: int((state.get("called") or {}).get(call_fingerprint, 0)) + 1
            },
            "pending_action": None,
            "budget": bump_budget(state, steps=1, tool_calls=1),
        }

    return approval
