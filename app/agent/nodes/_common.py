"""节点公共件：预算递增、输出归一化、兜底构造。

为什么要把这些放一处：
- 预算递增如果散落在各节点，早晚出现"某个分支忘了加"，导致死循环；
- 模型输出必须归一化（服务名可能不在白名单、置信度可能越界），
  否则下游拿到的 state 形状不稳定。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agent import policy, signals
from app.agent.state import AgentState
from app.core.enums import FaultType

VALID_FAULTS = {item.value for item in FaultType}
VALID_SEVERITIES = {"P0", "P1", "P2", "P3"}


class UnderstandingResult(BaseModel):
    service: str | None = None
    symptoms: list[str] = Field(default_factory=list)
    fault_type: str = "UNKNOWN"
    severity_hint: str | None = None
    missing_info: list[str] = Field(default_factory=list)


class PlanStep(BaseModel):
    step_id: str
    intent: str
    tool_hint: str | None = None


class PlanResult(BaseModel):
    goal: str
    steps: list[PlanStep] = Field(default_factory=list)
    revision: int = 1


class ReportResult(BaseModel):
    summary: str
    root_cause: str
    severity: str | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    evidence: list[str] = Field(default_factory=list)
    actions_taken: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    status: Literal["resolved", "mitigated", "unresolved"] = "unresolved"


def bump_budget(
    state: AgentState,
    *,
    steps: int = 0,
    tool_calls: int = 0,
    plan_revision: bool = False,
) -> dict[str, Any]:
    budget = dict(state.get("budget") or {})
    budget["steps_used"] = int(budget.get("steps_used", 0)) + steps
    budget["tool_calls_used"] = int(budget.get("tool_calls_used", 0)) + tool_calls
    if plan_revision:
        budget["plan_revisions"] = int(budget.get("plan_revisions", 0)) + 1
    return budget


def next_evidence_id(state: AgentState) -> str:
    return f"E{len(state.get('evidence', [])) + 1}"


def normalize_understanding(data: dict[str, Any], services: list[str]) -> dict[str, Any]:
    raw_service = data.get("service")
    missing = [str(item) for item in data.get("missing_info") or []]
    service = signals.resolve_service(raw_service, services)
    if raw_service and service is None:
        missing.append(
            f"无法映射服务 {raw_service!r}，已知服务：{', '.join(services)}"
        )
    fault_type = str(data.get("fault_type") or "UNKNOWN").upper()
    if fault_type not in VALID_FAULTS:
        fault_type = "UNKNOWN"
    severity = data.get("severity_hint")
    if severity not in VALID_SEVERITIES:
        severity = None
    symptoms = [str(item) for item in data.get("symptoms") or [] if str(item).strip()]
    return {
        "service": service,
        "symptoms": symptoms,
        "fault_type": fault_type,
        "severity_hint": severity,
        "missing_info": missing,
    }


def fallback_understanding(query: str, services: list[str]) -> dict[str, Any]:
    service, fault, symptoms = signals.detect(query)
    if service and service not in services:
        service = None
    return {
        "service": service,
        "symptoms": symptoms,
        "fault_type": fault,
        "severity_hint": None,
        "missing_info": [] if service else ["具体是哪个服务"],
    }


def fallback_plan(state: AgentState) -> dict[str, Any]:
    understanding = state.get("understanding", {})
    service = understanding.get("service") or "目标服务"
    fault = understanding.get("fault_type", "UNKNOWN")
    steps = [
        {
            "step_id": "s1",
            "intent": f"确认 {service} 进程与资源状态",
            "tool_hint": "check_service_status",
        },
        {"step_id": "s2", "intent": "检查接口健康度", "tool_hint": "check_api_health"},
        {"step_id": "s3", "intent": "查看错误日志", "tool_hint": "query_service_logs"},
    ]
    if fault in {"RESOURCE_PRESSURE", "ERROR_5XX"}:
        steps.append(
            {"step_id": "s4", "intent": "对错误做结构化归因", "tool_hint": "analyze_error"}
        )
    previous = state.get("plan") or {}
    return {
        "goal": f"定位 {service} 的 {fault} 根因",
        "steps": steps,
        "revision": int(previous.get("revision", 0)) + 1 if previous else 1,
    }


def fallback_report(state: AgentState) -> dict[str, Any]:
    understanding = state.get("understanding", {})
    service = understanding.get("service") or "目标服务"
    best = policy.best_hypothesis(state)
    missing = policy.missing_kinds(state)
    if best:
        name, hypothesis = best
        cause = str(hypothesis.get("cause") or "未定位")
        confidence = float(hypothesis.get("confidence", 0))
        suggestions = [str(hypothesis.get("suggestion"))] if hypothesis.get("suggestion") else []
    else:
        cause, confidence, suggestions = "证据不足，未定位根因", 0.0, []

    actions = [
        str(item.get("summary", ""))
        for item in state.get("observations", [])
        if item.get("tool") in {"restart_service", "create_incident"} and item.get("ok")
    ]
    uncertainties = []
    if missing:
        uncertainties.append(f"未获取的证据：{', '.join(missing)}")
    if confidence < policy.MIN_CONFIDENCE:
        uncertainties.append("置信度不足，结论需要人工复核")
    return {
        "summary": f"{service} 排查结束：{cause}",
        "root_cause": cause,
        "severity": understanding.get("severity_hint"),
        "confidence": round(confidence, 2),
        "evidence": [str(item.get("claim", "")) for item in state.get("evidence", [])][:8],
        "actions_taken": actions,
        "recommendations": suggestions or ["结合监控与近期变更继续排查"],
        "uncertainties": uncertainties,
        "status": "resolved" if confidence >= policy.MIN_CONFIDENCE else "unresolved",
    }


def fingerprint(registry: Any, tool: str, args: dict[str, Any]) -> str | None:
    try:
        return registry.fingerprint_for(tool, args)
    except Exception:
        return None


def observation_of(
    state: AgentState, tool: str, summary: str, ok: bool, **extra: Any
) -> dict[str, Any]:
    return {
        "tool": tool,
        "ok": ok,
        "summary": summary,
        "tool_call_id": extra.pop("tool_call_id", "-"),
        "step": int((state.get("budget") or {}).get("steps_used", 0)),
        **extra,
    }
