"""对外视图：把 ORM 行转成可 JSON 序列化的 dict。

不让 API/CLI 直接 model_dump() ORM：字段挑选是契约的一部分
（比如 `database_url`、`idempotency_key` 不该出现在响应里）。
"""

from __future__ import annotations

from typing import Any

from app.models import Approval, Report, Task


def task_view(task: Task) -> dict[str, Any]:
    return {
        "task_id": task.id,
        "status": task.status,
        "query": task.query,
        "scenario": task.scenario,
        "service": task.service,
        "fault_type": task.fault_type,
        "severity": task.severity,
        "root_cause": task.root_cause,
        "confidence": task.confidence,
        "steps_used": task.steps_used,
        "tool_calls_used": task.tool_calls_used,
        "error_code": task.error_code,
        "error_message": task.error_message,
        "created_at": task.created_at,
        "started_at": task.started_at,
        "finished_at": task.finished_at,
        "updated_at": task.updated_at,
        "version": task.version,
    }


def report_view(report: Report) -> dict[str, Any]:
    return {
        "task_id": report.task_id,
        "summary": report.summary,
        "root_cause": report.root_cause,
        "severity": report.severity,
        "confidence": report.confidence,
        "status": report.status,
        "evidence": report.evidence or [],
        "actions_taken": report.actions_taken or [],
        "recommendations": report.recommendations or [],
        "uncertainties": report.uncertainties or [],
        "model": report.model,
        "created_at": report.created_at,
    }


def approval_view(row: Approval) -> dict[str, Any]:
    return {
        "approval_id": row.id,
        "task_id": row.task_id,
        "tool": row.tool,
        "args": row.args or {},
        "reason": row.reason,
        "risk_level": row.risk_level,
        "status": row.status,
        "created_at": row.created_at,
        "expires_at": row.expires_at,
        "decided_at": row.decided_at,
        "decided_by": row.decided_by,
        "comment": row.comment,
    }
