from __future__ import annotations

from typing import Any

from app.agent import prompts
from app.agent.llm.base import LLMClient, LLMError, complete_json
from app.agent.nodes._common import (
    UnderstandingResult,
    bump_budget,
    fallback_understanding,
    normalize_understanding,
)
from app.agent.state import AgentState


def make_understand_node(llm: LLMClient, services: list[str]):
    async def understand(state: AgentState) -> dict[str, Any]:
        query = str(state.get("user_query", ""))
        errors: list[dict[str, Any]] = []
        try:
            data = await complete_json(
                llm,
                node="understand",
                messages=prompts.understand_messages(query, services),
                context=dict(state),
                schema=UnderstandingResult,
            )
        except LLMError as exc:
            data = fallback_understanding(query, services)
            errors.append(
                {"node": "understand", "code": "llm_degraded", "detail": str(exc)[:200]}
            )
        return {
            "understanding": normalize_understanding(data, services),
            "budget": bump_budget(state, steps=1),
            "errors": errors,
        }

    return understand
