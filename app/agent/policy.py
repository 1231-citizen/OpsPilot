"""决策裁决（R1–R6）。

**LLM 提议，代码裁决**。这里是"可控性"的落点：
模型说"我要再调一次"不代表真能调；模型说"可以收口"也不代表真能收口。
所有函数都是纯函数（除 registry.fingerprint_for 会做一次校验），
因此可以在不启动 LangGraph、不调用任何模型的情况下单测。
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from app.agent.state import AgentState

# 故障类型 → 必需证据集（缺一个就不能收口）
REQUIRED_EVIDENCE: dict[str, tuple[str, ...]] = {
    "LATENCY": ("service_status", "api_health", "logs"),
    "ERROR_5XX": ("service_status", "api_health", "logs"),
    "UNAVAILABLE": ("service_status", "api_health", "logs"),
    "RESOURCE_PRESSURE": ("service_status", "logs"),
    "UNKNOWN": ("service_status", "logs"),
}

# 证据种类 → 能产出它的工具
TOOL_FOR_EVIDENCE: dict[str, str] = {
    "service_status": "check_service_status",
    "api_health": "check_api_health",
    "logs": "query_service_logs",
    "error_analysis": "analyze_error",
}

# 工具 → 它产出的证据种类
TOOL_EVIDENCE_KIND: dict[str, str] = {
    "check_service_status": "service_status",
    "check_api_health": "api_health",
    "query_service_logs": "logs",
    "analyze_error": "error_analysis",
    "create_incident": "incident",
    "restart_service": "action",
}

MIN_CONFIDENCE = 0.6
MAX_PLAN_REVISIONS = 2


def evidence_kinds(state: AgentState) -> set[str]:
    return {item.get("kind", "") for item in state.get("evidence", []) if item.get("kind")}


def missing_kinds(state: AgentState) -> list[str]:
    fault_type = state.get("understanding", {}).get("fault_type") or "UNKNOWN"
    required = REQUIRED_EVIDENCE.get(fault_type, REQUIRED_EVIDENCE["UNKNOWN"])
    have = evidence_kinds(state)
    return [kind for kind in required if kind not in have]


def best_hypothesis(state: AgentState) -> tuple[str, dict[str, Any]] | None:
    hypotheses = state.get("hypotheses") or {}
    if not hypotheses:
        return None
    key = max(hypotheses, key=lambda name: float(hypotheses[name].get("confidence", 0)))
    return key, hypotheses[key]


def can_finish(state: AgentState) -> tuple[bool, str]:
    """R1 + R2：证据齐全且最高置信假设可信，才允许出报告。"""
    missing = missing_kinds(state)
    if missing:
        return False, f"缺少必需证据：{', '.join(missing)}"
    best = best_hypothesis(state)
    if best is None:
        return False, "尚未形成任何假设"
    name, hypothesis = best
    if hypothesis.get("status") == "refuted":
        return False, f"最高置信假设 {name} 已被证伪"
    confidence = float(hypothesis.get("confidence", 0))
    if confidence < MIN_CONFIDENCE:
        return False, f"最高置信假设 {name} 置信度仅 {confidence:.2f}"
    return True, f"证据充分，根因假设 {name}（置信 {confidence:.2f}）"


def budget_exhausted(state: AgentState) -> bool:
    """R3：留 1 步余量，保证还能走到 report。"""
    budget = state.get("budget", {})
    steps = int(budget.get("steps_used", 0))
    calls = int(budget.get("tool_calls_used", 0))
    return steps >= int(budget.get("max_steps", 12)) - 1 or calls >= int(
        budget.get("max_tool_calls", 8)
    ) - 1


def _default_args(tool: str, state: AgentState) -> dict[str, Any] | None:
    understanding = state.get("understanding", {})
    service = understanding.get("service")
    fault_type = understanding.get("fault_type") or "UNKNOWN"
    if tool in {"check_service_status", "check_api_health", "analyze_error"}:
        return {"service": service} if service else None
    if tool == "query_service_logs":
        if not service:
            return None
        args: dict[str, Any] = {"service": service}
        if fault_type in {"LATENCY", "ERROR_5XX"}:
            args["keyword"] = "timeout" if fault_type == "LATENCY" else ""
            if not args["keyword"]:
                args.pop("keyword")
        return args
    return None


def next_tool_for_missing(state: AgentState, registry: Any) -> dict[str, Any] | None:
    """规则兜底：按缺失证据挑一个还没调用过的工具。"""
    called = state.get("called", {})
    for kind in missing_kinds(state):
        tool = TOOL_FOR_EVIDENCE.get(kind)
        if not tool or tool not in registry:
            continue
        args = _default_args(tool, state)
        if args is None:
            continue
        fingerprint = _safe_fingerprint(registry, tool, args)
        if fingerprint and called.get(fingerprint):
            continue
        return {"tool": tool, "args": args}
    return None


def _tool_call_count(state: AgentState, tool: str) -> int:
    return sum(
        1 for observation in state.get("observations") or [] if observation.get("tool") == tool
    )


def coerce_args(value: Any) -> dict[str, Any]:
    """兼容模型把 args 返回成 JSON 字符串的情况（真实模型高频行为）。"""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _safe_fingerprint(registry: Any, tool: str, args: dict[str, Any]) -> str | None:
    try:
        return registry.fingerprint_for(tool, args)
    except (KeyError, ValidationError):
        return None


def _decision(action: str, reason: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "next_action": action,
        "decision_reason": reason,
        "pending_action": None,
    }
    payload.update(extra)
    return payload


def target_service_unhealthy(state: AgentState) -> bool:
    """只看目标服务自己的状态观测，别被"顺手查了依赖"的健康结果带偏。"""
    service = (state.get("understanding") or {}).get("service")
    for observation in reversed(state.get("observations") or []):
        if observation.get("tool") != "check_service_status":
            continue
        data = observation.get("data") or {}
        if service and data.get("service") != service:
            continue
        return not bool(data.get("healthy", True))
    return False


def _is_reverification(state: AgentState, tool: str) -> bool:
    """动作之后的复查允许重复调用同一工具。

    例：重启前调用过 check_service_status，重启后必须再查一次——
    参数完全相同，但它不是"重复调用"，而是"验证动作效果"。
    判定：该工具最近一次调用早于最近一次动作。
    """
    observations = state.get("observations") or []
    last_action = -1
    last_same = -1
    for index, observation in enumerate(observations):
        name = observation.get("tool")
        if name == "restart_service":
            last_action = index
        if name == tool:
            last_same = index
    return last_action >= 0 and last_same < last_action


def _dependencies_of(state: AgentState) -> list[str]:
    service = (state.get("understanding") or {}).get("service")
    for observation in reversed(state.get("observations") or []):
        if observation.get("tool") != "check_service_status":
            continue
        data = observation.get("data") or {}
        if data.get("service") == service:
            return [str(item) for item in (data.get("dependencies") or [])]
    return []


def _latest_status(state: AgentState, service: str) -> dict[str, Any] | None:
    for observation in reversed(state.get("observations") or []):
        if observation.get("tool") != "check_service_status":
            continue
        data = observation.get("data") or {}
        if data.get("service") == service:
            return data
    return None


def _has_logs(state: AgentState, service: str) -> bool:
    for observation in state.get("observations") or []:
        if observation.get("tool") != "query_service_logs":
            continue
        data = observation.get("data") or {}
        if data.get("service") == service:
            return True
    return False


def _target_api_failed(state: AgentState) -> bool:
    service = (state.get("understanding") or {}).get("service")
    for observation in reversed(state.get("observations") or []):
        if observation.get("tool") != "check_api_health":
            continue
        data = observation.get("data") or {}
        if data.get("service") != service:
            continue
        endpoints = data.get("endpoints") or []
        return any(int(item.get("status", 200)) >= 500 for item in endpoints)
    return False


def _unprobed_dependency(state: AgentState) -> str | None:
    """接口已经在 5xx，依赖却一次都没查过 —— 先查依赖，别急着收口。"""
    if not _target_api_failed(state):
        return None
    for dependency in _dependencies_of(state):
        if _latest_status(state, dependency) is None:
            return dependency
    return None


def _pool_gap_dependency(state: AgentState) -> str | None:
    """依赖暴露了资源额度且已耗尽（pool_free < pool_size），但还没看它的日志。"""
    for dependency in _dependencies_of(state):
        status = _latest_status(state, dependency)
        if not status:
            continue
        free, total = status.get("pool_free"), status.get("pool_size")
        if (
            isinstance(free, int)
            and isinstance(total, int)
            and free < total
            and not _has_logs(state, dependency)
        ):
            return dependency
    return None


def _request_restart(state: AgentState, registry: Any, reason: str) -> dict[str, Any]:
    service = (state.get("understanding") or {}).get("service")
    return _decision(
        "request_approval",
        reason,
        pending_action={
            "tool": "restart_service",
            "args": {
                "service": service,
                "reason": f"{service} 持续不可用，申请重启尝试恢复",
            },
            "reason": reason,
            "risk_level": registry.get("restart_service").risk_level.value,
        },
    )


def _conclude(state: AgentState, registry: Any, why: str) -> dict[str, Any]:
    """统一收口：优先出报告，出不了就升级给人工，最后由规则强制结束。"""
    # 依赖已经暴露"额度耗尽"这种硬信号时，必须看它的日志再下结论
    dependency = _unprobed_dependency(state)
    if dependency and "check_service_status" in registry:
        return _decision(
            "call_tool",
            f"目标接口已在 5xx，但依赖 {dependency} 还没查过，先看它的状态",
            tool="check_service_status",
            args={"service": dependency},
        )

    gap = _pool_gap_dependency(state)
    if gap and "query_service_logs" in registry:
        return _decision(
            "call_tool",
            f"{gap} 的资源额度已耗尽，先查它的日志确认是泄漏还是正常排队",
            tool="query_service_logs",
            args={"service": gap},
        )

    ok, reason = can_finish(state)
    if ok:
        # 服务还挂着且没做任何动作：先问人要不要重启，别宣布"处理完成"
        if (
            target_service_unhealthy(state)
            and "action" not in evidence_kinds(state)
            and "restart_service" in registry
        ):
            return _request_restart(
                state, registry, "服务仍不可用且尚未采取任何恢复动作，收口前请人工决定是否重启"
            )
        return _decision("finish", reason)

    if int(state.get("stagnant_rounds", 0)) >= 2:
        return _decision("finish", f"连续两轮无新增证据，收口：{reason}")

    fallback = next_tool_for_missing(state, registry)
    if fallback:
        return _decision("call_tool", f"证据不足（{reason}），继续排查", **fallback)

    if (
        not missing_kinds(state)
        and target_service_unhealthy(state)
        and "action" not in evidence_kinds(state)
        and "restart_service" in registry
    ):
        return _request_restart(
            state, registry, "根因未收敛但服务仍不可用，申请重启由人工决策"
        )
    return _decision("finish", f"证据不足且无可用工具，如实说明：{reason}")


def reconcile(
    state: AgentState, proposal: dict[str, Any], registry: Any
) -> dict[str, Any]:
    """把 LLM 的提议修正成可执行的动作。"""
    budget = state.get("budget", {})
    called = state.get("called", {})
    revisions = int(budget.get("plan_revisions", 0))

    if budget_exhausted(state):
        return _decision("finish", "预算耗尽，输出阶段性结论并说明未完成项")

    # L5 无进展熔断：连续多轮证据种类没有增长，说明再调工具也问不出新东西
    stagnant = int(state.get("stagnant_rounds", 0))
    if stagnant >= 3:
        return _decision("finish", "连续多轮没有新增证据，收口并说明未定位")

    # 证据已齐但仍不可用、且模型只会重复查 → 把"要不要重启"交给人，而不是空转
    if (
        stagnant >= 2
        and not missing_kinds(state)
        and target_service_unhealthy(state)
        and "action" not in evidence_kinds(state)
        and "restart_service" in registry
    ):
        service = (state.get("understanding") or {}).get("service")
        return _decision(
            "request_approval",
            "连续多轮无新增证据，服务仍不可用，申请重启并由人工决策",
            pending_action={
                "tool": "restart_service",
                "args": {
                    "service": service,
                    "reason": f"{service} 持续不可用且证据无法进一步收敛，申请重启恢复",
                },
                "reason": "诊断证据已齐但根因未确认，服务仍不可用",
                "risk_level": registry.get("restart_service").risk_level.value,
            },
        )

    action = str(proposal.get("next_action") or "").strip()

    if action == "request_approval":
        tool = proposal.get("tool")
        args = coerce_args(proposal.get("args"))
        prior = state.get("approval") or {}
        if prior.get("decision") == "rejected" and prior.get("tool") == tool:
            # 人工已经拒绝过这个动作，不允许换个理由再问一次
            return _decision("finish", "该操作已被人工拒绝，不再重复申请，收口并说明")

        if not tool or tool not in registry:
            fallback = next_tool_for_missing(state, registry)
            if fallback:
                return _decision(
                    "call_tool",
                    f"审批目标无效（{tool!r}），改为补齐证据",
                    **fallback,
                )
            return _decision("finish", "审批目标无效且无可用工具")
        tool_obj = registry.get(tool)
        if not tool_obj.requires_approval:
            return _decision(
                "call_tool",
                f"{tool} 不是高危操作，无需审批，直接执行",
                tool=tool,
                args=args,
            )
        return _decision(
            "request_approval",
            proposal.get("reason") or f"需要执行高危操作 {tool}",
            pending_action={
                "tool": tool,
                "args": args,
                "reason": proposal.get("reason") or f"执行 {tool}",
                "risk_level": tool_obj.risk_level.value,
            },
        )

    if action == "call_tool":
        tool = proposal.get("tool")
        args = coerce_args(proposal.get("args"))
        if not tool:
            # 模型只给了方向、没给具体工具：交给规则按缺失证据选
            fallback = next_tool_for_missing(state, registry)
            if fallback:
                return _decision("call_tool", "模型未指定工具，按缺失证据选择", **fallback)
            return _decision("finish", "没有可继续补齐的证据维度，收口")
        if tool not in registry:
            fallback = next_tool_for_missing(state, registry)
            if fallback:
                return _decision(
                    "call_tool", f"模型给出无效工具（{tool!r}），改用规则兜底", **fallback
                )
            return _decision("finish", "模型给出无效工具，且没有可补的证据维度")
        fingerprint = _safe_fingerprint(registry, tool, args)
        if fingerprint is None:
            # 参数不合法时不要直接收口：先按缺失证据兜底，再走统一收口逻辑
            return _conclude(state, registry, f"{tool} 参数不合法")
        if _tool_call_count(state, tool) >= 2 and not _is_reverification(state, tool):
            if revisions < MAX_PLAN_REVISIONS:
                return _decision("replan", f"{tool} 已调用 2 次，换一个排查方向")
            return _decision("finish", f"{tool} 调用次数已达上限，收口")

        if called.get(fingerprint) and not _is_reverification(state, tool):
            # R4：同工具同参数不重复执行（动作后的复查除外）
            if revisions < MAX_PLAN_REVISIONS:
                return _decision("replan", "该工具与参数已调用过，改换排查方向")
            return _decision("finish", "重复调用同一工具且重规划次数用尽，收口")
        if registry.get(tool).requires_approval:
            return _decision(
                "request_approval",
                proposal.get("reason") or f"{tool} 属于高危操作",
                pending_action={
                    "tool": tool,
                    "args": args,
                    "reason": proposal.get("reason") or f"执行 {tool}",
                    "risk_level": registry.get(tool).risk_level.value,
                },
            )
        return _decision(
            "call_tool", proposal.get("reason") or f"调用 {tool}", tool=tool, args=args
        )

    if action == "replan":
        if revisions >= MAX_PLAN_REVISIONS:
            return _decision("finish", "重规划次数用尽，输出当前最优结论")
        return _decision("replan", proposal.get("reason") or "重新制定排查计划")

    return _conclude(state, registry, "模型建议收口")
