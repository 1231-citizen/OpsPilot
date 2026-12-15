from __future__ import annotations

from typing import Any

from app.agent import prompts
from app.agent.llm.base import LLMClient, LLMError, complete_json
from app.agent.nodes._common import ReportResult, fallback_report
from app.agent.state import AgentState


def make_report_node(llm: LLMClient):
    async def report(state: AgentState) -> dict[str, Any]:
        errors: list[dict[str, Any]] = []
        try:
            data = await complete_json(
                llm,
                node="report",
                messages=prompts.report_messages(state),
                context=dict(state),
                schema=ReportResult,
            )
        except LLMError as exc:
            data = fallback_report(state)
            errors.append({"node": "report", "code": "llm_degraded", "detail": str(exc)[:200]})

        # 证据必须能追溯到真实工具结果，报告里不允许出现模型自造的条目
        known_claims = {str(item.get("claim", "")) for item in state.get("evidence", [])}
        evidence = [item for item in data.get("evidence", []) if item in known_claims]
        data["evidence"] = evidence or [
            str(item.get("claim", "")) for item in state.get("evidence", [])
        ][:8]
        return {"report": data, "errors": errors}

    return report
