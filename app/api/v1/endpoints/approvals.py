"""人工审批：批准/拒绝后**后台**恢复工作流，接口立即返回。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.deps import get_database
from app.core.enums import TaskStatus
from app.db.session import Database
from app.schemas.agent import ApprovalDecisionRequest, ApprovalDecisionResponse
from app.services.approval_service import decide

router = APIRouter(tags=["approvals"])


async def _decide_and_resume(
    *,
    request: Request,
    task_id: str,
    approved: bool,
    payload: ApprovalDecisionRequest,
    db: Database,
) -> ApprovalDecisionResponse:
    decision = await decide(
        db,
        task_id=task_id,
        approved=approved,
        comment=payload.comment,
        decided_by=payload.decided_by,
    )
    # 恢复是长任务：立刻返回，客户端继续轮询任务状态
    request.app.state.runner.submit(task_id, resume=decision.resume)
    return ApprovalDecisionResponse(
        task_id=task_id,
        approval_id=decision.approval_id,
        decision=decision.decision,
        task_status=TaskStatus.RUNNING,
    )


@router.post(
    "/tasks/{task_id}/approve",
    response_model=ApprovalDecisionResponse,
    summary="批准待执行的高危操作",
    responses={409: {"description": "没有待审批操作"}, 410: {"description": "审批已过期"}},
)
async def approve(
    task_id: str,
    payload: ApprovalDecisionRequest,
    request: Request,
    db: Database = Depends(get_database),
) -> ApprovalDecisionResponse:
    return await _decide_and_resume(
        request=request, task_id=task_id, approved=True, payload=payload, db=db
    )


@router.post(
    "/tasks/{task_id}/reject",
    response_model=ApprovalDecisionResponse,
    summary="拒绝待执行的高危操作（任务继续收口）",
    responses={409: {"description": "没有待审批操作"}, 410: {"description": "审批已过期"}},
)
async def reject(
    task_id: str,
    payload: ApprovalDecisionRequest,
    request: Request,
    db: Database = Depends(get_database),
) -> ApprovalDecisionResponse:
    return await _decide_and_resume(
        request=request, task_id=task_id, approved=False, payload=payload, db=db
    )
