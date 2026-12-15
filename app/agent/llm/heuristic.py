"""规则替身模型（离线演示 / 集成测试用）。

**它不是产品逻辑**：真实场景由大模型完成 understand/plan/decide。
它存在的意义是：
- 没有 API Key 也能 `python -m app.cli run --mock` 跑通三个演示场景；
- 集成测试可以断言"图的接线、政策、工具、报告"是否正确，而不受模型随机性影响。

它读取 `context`（节点传入的状态快照）来制定下一步，因此比"纯脚本回放"
更接近真实 Agent 的行为轨迹。
"""

from __future__ import annotations

import json
from typing import Any

from app.agent.llm.base import LLMResponse
from app.agent.signals import detect
from app.tools.analyzer import RuleErrorAnalyzer

REQUIRED_BY_FAULT: dict[str, set[str]] = {
    "LATENCY": {"service_status", "api_health", "logs"},
    "ERROR_5XX": {"service_status", "api_health", "logs"},
    "UNAVAILABLE": {"service_status", "api_health", "logs"},
    "RESOURCE_PRESSURE": {"service_status", "logs"},
    "UNKNOWN": {"service_status", "logs"},
}
TOOL_BY_EVIDENCE = {
    "service_status": "check_service_status",
    "api_health": "check_api_health",
    "logs": "query_service_logs",
    "error_analysis": "analyze_error",
}


def _last_index(observations: list[dict[str, Any]], tool: str) -> int:
    for index in range(len(observations) - 1, -1, -1):
        if observations[index].get("tool") == tool:
            return index
    return -1


class HeuristicLLM:
    model_name = "heuristic-mock"

    def __init__(self) -> None:
        self._analyzer = RuleErrorAnalyzer()

    async def complete(
        self,
        *,
        node: str,
        messages: list[dict[str, str]],
        context: dict[str, Any] | None = None,
    ) -> LLMResponse:
        state = context or {}
        handler = getattr(self, f"_node_{node}", None)
        payload = await handler(state) if handler else {"note": f"未实现节点 {node}"}
        return LLMResponse(content=json.dumps(payload, ensure_ascii=False), model="heuristic")

    # ---- understand ----
    async def _node_understand(self, state: dict[str, Any]) -> dict[str, Any]:
        service, fault, symptoms = detect(state.get("user_query", ""))
        return {
            "service": service,
            "symptoms": symptoms,
            "fault_type": fault,
            "severity_hint": "P1" if fault == "UNAVAILABLE" else "P2",
            "missing_info": [] if service else ["具体服务名"],
        }

    # ---- plan ----
    async def _node_plan(self, state: dict[str, Any]) -> dict[str, Any]:
        understanding = state.get("understanding", {})
        service = understanding.get("service") or "目标服务"
        fault = understanding.get("fault_type", "UNKNOWN")
        steps = [
            {
                "step_id": "s1",
                "intent": f"确认 {service} 进程状态与资源占用",
                "tool_hint": "check_service_status",
            },
            {
                "step_id": "s2",
                "intent": "检查核心接口状态码与错误率",
                "tool_hint": "check_api_health",
            },
            {
                "step_id": "s3",
                "intent": "查看错误日志定位具体异常",
                "tool_hint": "query_service_logs",
            },
        ]
        if fault in {"RESOURCE_PRESSURE", "ERROR_5XX"}:
            steps.append(
                {
                    "step_id": "s4",
                    "intent": "对错误日志做结构化归因",
                    "tool_hint": "analyze_error",
                }
            )
        revision = (
            int(state.get("plan", {}).get("revision", 0)) + 1 if state.get("plan") else 1
        )
        return {
            "goal": f"定位 {service} 的 {fault} 根因并给出处置建议",
            "steps": steps,
            "revision": revision,
        }

    # ---- execute ----
    async def _node_execute(self, state: dict[str, Any]) -> dict[str, Any]:
        hint = state.get("pending_tool")
        if hint:
            return {
                "tool": hint,
                "args": state.get("pending_args") or {},
                "reason": state.get("decision_reason") or "按决策节点建议执行",
            }
        understanding = state.get("understanding", {})
        service = understanding.get("service")
        if not service:
            return {"tool": None, "args": {}, "reason": "缺少服务名，无法调用工具"}
        have = {item.get("kind") for item in state.get("evidence", [])}
        for kind in ("service_status", "api_health", "logs", "error_analysis"):
            if kind not in have:
                return {
                    "tool": TOOL_BY_EVIDENCE[kind],
                    "args": {"service": service},
                    "reason": f"还缺 {kind} 证据",
                }
        return {"tool": None, "args": {}, "reason": "证据已齐"}

    # ---- analyze ----
    async def _node_analyze(self, state: dict[str, Any]) -> dict[str, Any]:
        observations = state.get("observations") or []
        if not observations:
            return {"hypotheses": {}}
        observation = observations[-1]
        evidence = state.get("evidence") or []
        evidence_id = evidence[-1]["evidence_id"] if evidence else "-"
        tool = observation.get("tool")
        data = observation.get("data") or {}
        service = state.get("understanding", {}).get("service") or "目标服务"
        hypotheses: dict[str, Any] = {}

        if tool == "check_service_status":
            status = str(data.get("state") or "")
            restarts = int(data.get("restarts", 0) or 0)
            action_done = any(
                item.get("kind") == "action" for item in state.get("evidence", [])
            )
            if status == "restarting":
                hypotheses["H_restarting"] = {
                    "cause": f"{service} 重启已下发，服务正在恢复中",
                    "confidence": 0.65,
                    "support": [evidence_id],
                    "status": "active",
                    "suggestion": "等待重启完成后复查服务状态与接口错误率",
                }
                hypotheses["H_process_down"] = {
                    "cause": f"{service} 进程异常（unhealthy）",
                    "confidence": 0.15,
                    "support": [evidence_id],
                    "status": "refuted",
                }
            elif data.get("healthy") and action_done and restarts >= 1:
                # 只有"我们下发过重启"且重启计数增加，才能判定为已恢复；
                # 否则场景里自带的 restarts 会被误读成"刚刚重启过"
                hypotheses["H_recovered"] = {
                    "cause": f"{service} 重启后已恢复（重启计数 {restarts}）",
                    "confidence": 0.85,
                    "support": [evidence_id],
                    "status": "active",
                    "suggestion": "持续观察 30 分钟，确认错误率与延迟回到基线",
                }
                hypotheses["H_process_down"] = {
                    "cause": f"{service} 进程异常（unhealthy）",
                    "confidence": 0.1,
                    "support": [evidence_id],
                    "status": "refuted",
                }
            elif data.get("healthy"):
                hypotheses["H_process"] = {
                    "cause": "服务进程健康，问题不在进程层",
                    "confidence": 0.35,
                    "support": [evidence_id],
                    "status": "active",
                }
            else:
                hypotheses["H_process_down"] = {
                    "cause": f"{service} 进程异常（{status}），接口不可用",
                    "confidence": 0.75,
                    "support": [evidence_id],
                    "status": "active",
                }
        elif tool == "check_api_health":
            endpoints = data.get("endpoints") or []
            worst = (
                max(endpoints, key=lambda row: row.get("error_rate", 0)) if endpoints else {}
            )
            if int(worst.get("status", 200)) >= 500:
                hypotheses["H_api_failure"] = {
                    "cause": (
                        f"{worst.get('endpoint')} 返回 {worst.get('status')}，"
                        f"错误率 {float(worst.get('error_rate', 0)):.0%}，"
                        "进程健康但接口失败，优先怀疑下游依赖"
                    ),
                    "confidence": 0.62,
                    "support": [evidence_id],
                    "status": "active",
                }
        elif tool == "query_service_logs":
            text = " ".join(str(item.get("message", "")) for item in data.get("entries", []))
            analysis = await self._analyzer.analyze(service=service, text=text)
            if analysis["category"] != "UNKNOWN":
                hypotheses[f"H_{analysis['category'].lower()}"] = {
                    "cause": f"{analysis['layer']}异常：{analysis['category']}",
                    "confidence": float(analysis["confidence"]),
                    "support": [evidence_id],
                    "status": "active",
                    "suggestion": analysis["suggestion"],
                }
        elif tool == "analyze_error":
            category = data.get("category", "UNKNOWN")
            if category not in {"UNKNOWN", "INSUFFICIENT_EVIDENCE"}:
                hypotheses[f"H_{category.lower()}"] = {
                    "cause": f"{data.get('layer', '未知层')}异常：{category}",
                    "confidence": float(data.get("confidence", 0.6)),
                    "support": [evidence_id],
                    "status": "active",
                    "suggestion": data.get("suggestion", ""),
                }
        elif tool == "restart_service":
            hypotheses["H_restarted"] = {
                "cause": f"{service} 已下发重启，等待验证恢复结果",
                "confidence": 0.6,
                "support": [evidence_id],
                "status": "active",
                "suggestion": "重启后必须复查状态，确认是否真正恢复",
            }
        return {"hypotheses": hypotheses}

    # ---- decide ----
    async def _node_decide(self, state: dict[str, Any]) -> dict[str, Any]:
        understanding = state.get("understanding", {})
        service = understanding.get("service")
        fault = understanding.get("fault_type", "UNKNOWN")
        evidence = state.get("evidence") or []
        have = {item.get("kind") for item in evidence if item.get("kind")}
        observations = state.get("observations") or []
        hypotheses = state.get("hypotheses") or {}
        action_done = "action" in have

        status_index = _last_index(observations, "check_service_status")
        restart_index = _last_index(observations, "restart_service")

        # 1) 动作 → 验证：重启后还没有新的状态观测
        if action_done and restart_index > status_index:
            return {
                "next_action": "call_tool",
                "tool": "check_service_status",
                "args": {"service": service},
                "reason": "重启已下发，先验证服务是否真的恢复",
            }

        missing = sorted(REQUIRED_BY_FAULT.get(fault, {"service_status", "logs"}) - have)
        latest_status = observations[status_index].get("data", {}) if status_index >= 0 else {}
        unhealthy = bool(latest_status) and not latest_status.get("healthy")

        # 2) 诊断证据已齐但仍不健康 → 申请重启（不能靠猜，先排除其它层）
        if not missing and not action_done and unhealthy:
            return {
                "next_action": "request_approval",
                "tool": "restart_service",
                "args": {
                    "service": service,
                    "reason": f"{service} 进程假死、健康检查连续失败，重启可恢复服务",
                },
                "reason": "已排除接口与日志层原因，进程不可用，申请重启",
            }

        # 3) 补缺失证据
        if missing:
            kind = missing[0]
            tool = TOOL_BY_EVIDENCE[kind]
            args: dict[str, Any] = {"service": service}
            if tool == "query_service_logs" and fault == "LATENCY":
                args["keyword"] = "timeout"
            return {
                "next_action": "call_tool",
                "tool": tool,
                "args": args,
                "reason": f"还缺 {kind} 证据",
            }

        confidence = max(
            (float(item.get("confidence", 0)) for item in hypotheses.values()), default=0
        )
        return {"next_action": "finish", "reason": f"证据充分，最高置信度 {confidence:.2f}"}

    # ---- report ----
    async def _node_report(self, state: dict[str, Any]) -> dict[str, Any]:
        hypotheses = state.get("hypotheses") or {}
        understanding = state.get("understanding", {})
        service = understanding.get("service") or "目标服务"
        if hypotheses:
            best_key = max(hypotheses, key=lambda key: float(hypotheses[key].get("confidence", 0)))
            best = hypotheses[best_key]
            cause = best.get("cause", "未定位")
            confidence = float(best.get("confidence", 0))
            status = "resolved"
            if best_key in {"H_restarted", "H_restarting"}:
                status = "mitigated"
        else:
            cause, confidence, status = "证据不足，未定位根因", 0.0, "unresolved"

        approval = state.get("approval") or {}
        rejected = approval.get("decision") == "rejected"

        claims = [item.get("claim", "") for item in state.get("evidence", [])]
        actions = [
            item.get("summary", "")
            for item in state.get("observations", [])
            if item.get("tool") == "restart_service" and item.get("ok")
        ]
        suggestions = [
            value.get("suggestion", "")
            for value in hypotheses.values()
            if value.get("suggestion")
        ]
        return {
            "summary": f"{service} 排查完成：{cause}",
            "root_cause": cause,
            "severity": understanding.get("severity_hint"),
            "confidence": confidence,
            "evidence": claims[:6],
            "actions_taken": actions,
            "recommendations": suggestions[:3] or ["补充监控与告警，持续观察 30 分钟"],
            "uncertainties": (
                ["人工拒绝执行危险操作，服务可能仍未恢复"]
                if rejected
                else ([] if confidence >= 0.6 else ["证据有限，结论需人工复核"])
            ),
            "status": "unresolved" if rejected else status,
        }
