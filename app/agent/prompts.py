"""Prompt 组装。

每个节点一个函数，返回 OpenAI 风格的 messages。
原则：
1. 每个 prompt 只做一件事（理解 / 计划 / 选工具 / 更新假设 / 决策 / 写报告）；
2. **只喂状态摘要**，不喂完整历史（上下文预算）；
3. 输出契约写在 system 里，字段名与 Pydantic 模型逐字对应。
"""

from __future__ import annotations

import json
from typing import Any

from app.agent.policy import missing_kinds
from app.agent.state import AgentState

SYSTEM_BASE = "你是企业内网的资深 SRE（站点可靠性工程师），擅长用最少的信息定位线上故障。"
JSON_ONLY = "只输出一个 JSON 对象，不要解释、不要 Markdown 代码块。"


def _dump(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def evidence_brief(state: AgentState, limit: int = 8) -> list[dict[str, Any]]:
    items = state.get("evidence", [])
    return [
        {
            "id": item.get("evidence_id"),
            "kind": item.get("kind"),
            "claim": item.get("claim"),
            "polarity": item.get("polarity"),
        }
        for item in items[-limit:]
    ]


def hypotheses_brief(state: AgentState) -> dict[str, Any]:
    return {
        key: {
            "cause": value.get("cause"),
            "confidence": value.get("confidence"),
            "status": value.get("status", "active"),
        }
        for key, value in (state.get("hypotheses") or {}).items()
    }


def understand_messages(query: str, services: list[str]) -> list[dict[str, str]]:
    system = (
        SYSTEM_BASE
        + "\n"
        + "任务：把用户的故障描述抽取成结构化信息。\n"
        + JSON_ONLY
        + "\n"
        '字段：{"service": "服务名或 null", "symptoms": ["症状"], '
        '"fault_type": "LATENCY|ERROR_5XX|UNAVAILABLE|RESOURCE_PRESSURE|UNKNOWN", '
        '"severity_hint": "P0|P1|P2|P3", "missing_info": ["还需要问用户什么"]}\n'
        "规则：service 只能从已知服务列表中选；判断不了就给 null，并写清缺什么。"
    )
    user = _dump({"known_services": services, "user_query": query})
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def plan_messages(state: AgentState, tools: list[str]) -> list[dict[str, str]]:
    system = (
        SYSTEM_BASE
        + "\n"
        + "任务：制定排查计划。先低成本只读工具，再深挖；每步只做一件事。\n"
        + JSON_ONLY
        + "\n"
        '字段：{"goal": "本次排查目标", "steps": [{"step_id": "s1", '
        '"intent": "这一步要确认什么", "tool_hint": "工具名或 null"}]}\n'
        "规则：最多 5 步；不要安排重复步骤；如果是重规划，结合已有证据说明新的方向。"
    )
    user = _dump(
        {
            "understanding": state.get("understanding", {}),
            "available_tools": tools,
            "evidence": evidence_brief(state),
            "hypotheses": hypotheses_brief(state),
            "previous_plan": state.get("plan", {}),
        }
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def execute_messages(
    state: AgentState, tool_schemas: list[dict[str, Any]]
) -> list[dict[str, str]]:
    system = (
        SYSTEM_BASE
        + "\n"
        + "任务：决定下一步调用哪个工具，并给出参数。\n"
        + JSON_ONLY
        + "\n"
        + '字段：{"tool": "工具名或 null", "args": {}, "reason": "为什么现在调它"}\n'
        + "硬约束：\n"
        "1. 不要重复调用 called_tools 里出现过的 工具+参数 组合；\n"
        "2. args 必须符合工具的 parameters schema；\n"
        "3. service 只能取 known_services 里的值；\n"
        "4. 证据已足够时返回 tool=null。"
    )
    observations = state.get("observations", [])
    user = _dump(
        {
            "understanding": state.get("understanding", {}),
            "plan": state.get("plan", {}),
            "evidence": evidence_brief(state),
            "missing_evidence": missing_kinds(state),
            "called_tools": list((state.get("called") or {}).keys()),
            "budget": state.get("budget", {}),
            "last_observation": observations[-1] if observations else None,
            "decision_hint": {
                "tool": state.get("pending_tool"),
                "args": state.get("pending_args"),
                "reason": state.get("decision_reason"),
            },
            "tools": tool_schemas,
        }
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def analyze_messages(state: AgentState, observation: dict[str, Any]) -> list[dict[str, str]]:
    system = (
        SYSTEM_BASE
        + "\n"
        + "任务：根据最新工具结果更新故障假设。\n"
        + JSON_ONLY
        + "\n"
        + '字段：{"hypotheses": {"H1": {"cause": "根因判断", "confidence": 0.0, '
        '"support": ["E1"], "status": "active|refuted", "suggestion": "处置建议"}}}\n'
        "规则：support 只能引用给定 evidence 的 id；新证据可以证伪旧假设"
        "（status=refuted 并把 confidence 下调）；不确定就给低置信度。"
    )
    user = _dump(
        {
            "fault_type": state.get("understanding", {}).get("fault_type"),
            "evidence": evidence_brief(state),
            "hypotheses": hypotheses_brief(state),
            "latest_observation": observation,
        }
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def decide_messages(state: AgentState) -> list[dict[str, str]]:
    system = (
        SYSTEM_BASE
        + "\n"
        + "任务：决定下一步动作。\n"
        + JSON_ONLY
        + "\n"
        + '字段：{"next_action": "call_tool|replan|request_approval|finish", '
        '"tool": "工具名或 null", "args": {}, "reason": "依据", "confidence": 0.0}\n'
        + "判据：\n"
        "- 证据不足以支撑结论 → call_tool；\n"
        "- 新证据指向计划外的服务/方向 → replan；\n"
        "- 需要重启等高风险动作 → request_approval（系统会真正挂起等人工确认）；\n"
        "- 证据充分且置信度 ≥ 0.6 → finish；\n"
        "- 无论何时都不要编造证据；证据不足时宁可 finish 并说明未定位。"
    )
    user = _dump(
        {
            "understanding": state.get("understanding", {}),
            "plan": state.get("plan", {}),
            "evidence": evidence_brief(state),
            "missing_evidence": missing_kinds(state),
            "hypotheses": hypotheses_brief(state),
            "budget": state.get("budget", {}),
            "recent_observations": [
                {"tool": item.get("tool"), "ok": item.get("ok"), "summary": item.get("summary")}
                for item in state.get("observations", [])[-3:]
            ],
        }
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def report_messages(state: AgentState) -> list[dict[str, str]]:
    system = (
        SYSTEM_BASE
        + "\n"
        + "任务：生成结构化故障诊断报告。\n"
        + JSON_ONLY
        + "\n"
        + '字段：{"summary": "一句话结论", "root_cause": "根因", '
        '"severity": "P0|P1|P2|P3|null", "confidence": 0.0, '
        '"evidence": ["证据"], "actions_taken": ["已执行动作"], '
        '"recommendations": ["建议"], "uncertainties": ["不确定项"], '
        '"status": "resolved|mitigated|unresolved"}\n'
        "规则：evidence 只能来自给定证据；没有把握就写 uncertainties 并把 status 设为 "
        "unresolved；绝不要编造日志或指标。"
    )
    user = _dump(
        {
            "understanding": state.get("understanding", {}),
            "evidence": [item.get("claim") for item in state.get("evidence", [])],
            "hypotheses": hypotheses_brief(state),
            "observations": [
                {"tool": item.get("tool"), "ok": item.get("ok"), "summary": item.get("summary")}
                for item in state.get("observations", [])
            ],
            "budget": state.get("budget", {}),
            "decision_reason": state.get("decision_reason"),
        }
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]
