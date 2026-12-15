from __future__ import annotations

from typing import Any

from app.agent import prompts
from app.agent.llm.base import LLMClient, LLMError, complete_json
from app.agent.nodes._common import next_evidence_id
from app.agent.policy import TOOL_EVIDENCE_KIND, evidence_kinds
from app.agent.state import AgentState


def _clean_hypotheses(raw: Any) -> dict[str, dict[str, Any]]:
    """归一化模型输出：只保留结构合法的假设，置信度夹到 0..1。"""
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, dict[str, Any]] = {}
    for key, value in list(raw.items())[:6]:
        if not isinstance(value, dict):
            continue
        try:
            confidence = float(value.get("confidence", 0))
        except (TypeError, ValueError):
            confidence = 0.0
        status = value.get("status")
        cleaned[str(key)] = {
            "cause": str(value.get("cause") or "未命名的根因假设"),
            "confidence": round(max(0.0, min(1.0, confidence)), 2),
            "support": [str(item) for item in (value.get("support") or [])][:5],
            "status": status if status in {"active", "refuted"} else "active",
            "suggestion": str(value.get("suggestion") or ""),
        }
    return cleaned


def make_analyze_node(llm: LLMClient):
    async def analyze(state: AgentState) -> dict[str, Any]:
        observations = state.get("observations") or []
        errors: list[dict[str, Any]] = []
        if not observations:
            return {"stagnant_rounds": int(state.get("stagnant_rounds", 0)) + 1}

        observation = observations[-1]
        tool = str(observation.get("tool") or "")
        kind = TOOL_EVIDENCE_KIND.get(tool, "")

        new_evidence: list[dict[str, Any]] = []
        if kind:
            new_evidence.append(
                {
                    "evidence_id": next_evidence_id(state),
                    "tool_call_id": observation.get("tool_call_id", "-"),
                    "kind": kind,
                    "claim": str(observation.get("summary") or ""),
                    "polarity": "supports" if observation.get("ok") else "inconclusive",
                    "weight": 0.8 if observation.get("ok") else 0.2,
                }
            )

        before = evidence_kinds(state)
        after = before | ({kind} if kind else set())
        stagnant = int(state.get("stagnant_rounds", 0)) + (1 if after == before else 0)

        merged_evidence = [*state.get("evidence", []), *new_evidence]
        try:
            data = await complete_json(
                llm,
                node="analyze",
                messages=prompts.analyze_messages(
                    {**state, "evidence": merged_evidence}, observation
                ),
                context={**state, "evidence": merged_evidence, "observations": observations},
            )
            hypotheses = _clean_hypotheses(data.get("hypotheses"))
        except LLMError as exc:
            hypotheses = {}
            errors.append({"node": "analyze", "code": "llm_degraded", "detail": str(exc)[:200]})

        return {
            "evidence": new_evidence,
            "hypotheses": hypotheses,
            "stagnant_rounds": stagnant,
            "errors": errors,
        }

    return analyze
