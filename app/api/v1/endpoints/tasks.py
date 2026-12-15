"""任务查询：详情、报告、执行日志、历史列表。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from app.api.deps import get_database
from app.core.enums import TaskStatus
from app.core.exceptions import NotReadyError
from app.db.session import Database
from app.repositories import event_repo
from app.schemas.agent import (
    ApprovalOut,
    LogItem,
    LogsResponse,
    ReportOut,
    TaskDetailResponse,
    TaskListResponse,
    TaskOut,
)
from app.services.serializers import task_view
from app.services.task_service import get_task, list_tasks

router = APIRouter(tags=["tasks"])

TERMINAL = {
    TaskStatus.COMPLETED,
    TaskStatus.FAILED,
    TaskStatus.TIMEOUT,
    TaskStatus.CANCELLED,
}


@router.get("/tasks/{task_id}", response_model=TaskDetailResponse, summary="查询任务状态")
async def get_task_detail(task_id: str, request: Request) -> TaskDetailResponse:
    snapshot = await request.app.state.runner.snapshot(task_id)
    return TaskDetailResponse(
        task=TaskOut(**snapshot["task"]),
        report=ReportOut(**snapshot["report"]) if snapshot["report"] else None,
        pending_approval=(
            ApprovalOut(**snapshot["pending_approval"])
            if snapshot["pending_approval"]
            else None
        ),
    )


@router.get("/tasks/{task_id}/report", response_model=ReportOut, summary="获取诊断报告")
async def get_report(task_id: str, request: Request) -> ReportOut:
    snapshot = await request.app.state.runner.snapshot(task_id)
    task_status = snapshot["task"]["status"]
    if task_status not in TERMINAL:
        raise NotReadyError(
            "任务尚未结束，报告未生成",
            code="REPORT_NOT_READY",
            details={"task_id": task_id, "status": task_status},
        )
    if snapshot["report"] is None:
        raise NotReadyError(
            "任务已结束但没有生成报告（可能失败或超时）",
            code="REPORT_MISSING",
            details={"task_id": task_id, "status": task_status},
        )
    return ReportOut(**snapshot["report"])


@router.get("/tasks/{task_id}/logs", response_model=LogsResponse, summary="查询执行日志")
async def get_logs(
    task_id: str,
    after_id: int = Query(default=0, ge=0, description="游标：只返回 id > after_id 的事件"),
    limit: int = Query(default=50, ge=1, le=200),
    db: Database = Depends(get_database),
) -> LogsResponse:
    await get_task(db, task_id)  # 404 语义
    async with db.session() as session:
        events = await event_repo.list_events(session, task_id, after_id=after_id, limit=limit)
    items = [
        LogItem(
            id=event.id,
            step=event.step_no,
            node=event.node,
            type=event.event_type,
            level=event.level,
            message=event.message,
            duration_ms=event.duration_ms,
        )
        for event in events
    ]
    return LogsResponse(
        task_id=task_id,
        items=items,
        next_after_id=items[-1].id if items else after_id,
    )


@router.get("/tasks", response_model=TaskListResponse, summary="查询历史任务")
async def get_tasks(
    status: str | None = Query(default=None, description="按状态过滤"),
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, description="上一页最后一条的 created_at"),
    db: Database = Depends(get_database),
) -> TaskListResponse:
    tasks = await list_tasks(db, status=status, limit=limit, cursor=cursor)
    return TaskListResponse(
        items=[TaskOut(**task_view(task)) for task in tasks],
        next_cursor=tasks[-1].created_at if len(tasks) == limit and tasks else None,
    )
