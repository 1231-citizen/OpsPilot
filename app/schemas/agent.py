"""Agent 与任务相关的 API 契约。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class AgentRunRequest(BaseModel):
    query: str = Field(min_length=4, max_length=2000, description="故障描述")
    scenario: str = Field(default="auto", max_length=32, description="模拟场景 id 或 auto")
    idempotency_key: str | None = Field(
        default=None, max_length=64, description="幂等键：同键重复提交返回同一任务"
    )


class AgentRunResponse(BaseModel):
    task_id: str
    status: str
    links: dict[str, str]


class TaskOut(BaseModel):
    task_id: str
    status: str
    query: str
    scenario: str
    service: str | None = None
    fault_type: str | None = None
    severity: str | None = None
    root_cause: str | None = None
    confidence: float | None = None
    steps_used: int = 0
    tool_calls_used: int = 0
    error_code: str | None = None
    error_message: str | None = None
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    updated_at: str | None = None
    version: int = 0


class ReportOut(BaseModel):
    task_id: str
    summary: str
    root_cause: str
    severity: str | None = None
    confidence: float = 0.0
    status: str
    evidence: list[Any] = Field(default_factory=list)
    actions_taken: list[Any] = Field(default_factory=list)
    recommendations: list[Any] = Field(default_factory=list)
    uncertainties: list[Any] = Field(default_factory=list)
    model: str = "unknown"
    created_at: str


class ApprovalOut(BaseModel):
    approval_id: str
    task_id: str
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""
    risk_level: str = "destructive"
    status: str = "pending"
    created_at: str
    expires_at: str
    decided_at: str | None = None
    decided_by: str | None = None
    comment: str | None = None


class TaskDetailResponse(BaseModel):
    task: TaskOut
    report: ReportOut | None = None
    pending_approval: ApprovalOut | None = None


class ApprovalDecisionRequest(BaseModel):
    comment: str = Field(default="", max_length=500)
    decided_by: str = Field(default="user", max_length=64)


class ApprovalDecisionResponse(BaseModel):
    task_id: str
    approval_id: str
    decision: str
    task_status: str


class LogItem(BaseModel):
    id: int
    step: int
    node: str
    type: str
    level: str
    message: str
    duration_ms: int | None = None


class LogsResponse(BaseModel):
    task_id: str
    items: list[LogItem]
    next_after_id: int


class TaskListResponse(BaseModel):
    items: list[TaskOut]
    next_cursor: str | None = None


class ToolInfo(BaseModel):
    name: str
    description: str
    risk_level: str
    requires_approval: bool
    timeout_s: float
    parameters: dict[str, Any]


class ToolsResponse(BaseModel):
    items: list[ToolInfo]
