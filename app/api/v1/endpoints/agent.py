"""提交排查任务：立即返回 202，后台执行。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, status

from app.api.deps import get_database
from app.core.enums import TaskStatus
from app.db.session import Database
from app.schemas.agent import AgentRunRequest, AgentRunResponse
from app.services.task_service import create_task

router = APIRouter(tags=["agent"])


@router.post(
    "/agent/run",
    response_model=AgentRunResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="提交故障排查任务（异步执行）",
)
async def run_agent(
    payload: AgentRunRequest,
    request: Request,
    db: Database = Depends(get_database),
) -> AgentRunResponse:
    task = await create_task(
        db,
        query=payload.query,
        scenario=payload.scenario,
        idempotency_key=payload.idempotency_key,
    )
    runner = request.app.state.runner
    if task.status in {TaskStatus.PENDING, TaskStatus.INTERRUPTED}:
        runner.submit(task.id)
    return AgentRunResponse(
        task_id=task.id,
        status=task.status,
        links={
            "self": f"/api/v1/tasks/{task.id}",
            "logs": f"/api/v1/tasks/{task.id}/logs",
            "report": f"/api/v1/tasks/{task.id}/report",
        },
    )
