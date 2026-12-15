"""审批决策：校验状态 → 落库 → 返回给调用方的 resume 载荷。

为什么不在 service 里直接恢复图：
CLI 希望同步等待结果，API 希望后台执行——编排差异留给调用方。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.clock import now_iso, parse_iso, utcnow
from app.core.enums import ApprovalStatus, TaskStatus
from app.core.exceptions import ConflictError, GoneError, NotFoundError
from app.db.session import Database
from app.repositories import approval_repo, task_repo
from app.services.events import emit


@dataclass(slots=True)
class ApprovalDecision:
    approval_id: str
    task_id: str
    decision: str
    resume: dict[str, Any]


async def decide(
    db: Database,
    *,
    task_id: str,
    approved: bool,
    comment: str = "",
    decided_by: str = "user",
) -> ApprovalDecision:
    async with db.session() as session:
        task = await task_repo.get(session, task_id)
        if task is None:
            raise NotFoundError("任务不存在", details={"task_id": task_id})
        if task.status != TaskStatus.WAITING_APPROVAL:
            raise ConflictError(
                "该任务当前没有待审批操作",
                code="APPROVAL_NOT_PENDING",
                details={"task_id": task_id, "status": task.status},
            )
        pending = await approval_repo.get_pending(session, task_id)
        if pending is None:
            raise ConflictError(
                "该任务当前没有待审批操作",
                code="APPROVAL_NOT_PENDING",
                details={"task_id": task_id},
            )
        if parse_iso(pending.expires_at) < utcnow():
            await approval_repo.decide(
                session,
                pending.id,
                status=ApprovalStatus.EXPIRED,
                decided_by="system",
                comment="审批超时",
            )
            await session.commit()
            raise GoneError(
                "审批已过期，请重新发起任务",
                code="APPROVAL_EXPIRED",
                details={"approval_id": pending.id},
            )

        status = ApprovalStatus.APPROVED if approved else ApprovalStatus.REJECTED
        await approval_repo.decide(
            session,
            pending.id,
            status=status,
            decided_by=decided_by,
            comment=comment or None,
        )
        await task_repo.update_fields(session, task_id, status=TaskStatus.RUNNING)
        await session.commit()

        approval_id = pending.id
        tool = pending.tool

    await emit(
        db,
        task_id=task_id,
        event_type="approval.decided",
        message=f"人工{'批准' if approved else '拒绝'} {tool}",
        data={"approval_id": approval_id, "decision": status.value, "comment": comment},
    )
    await emit(
        db,
        task_id=task_id,
        event_type="task.resumed",
        message="恢复 Agent 工作流",
        data={"at": now_iso()},
    )
    return ApprovalDecision(
        approval_id=approval_id,
        task_id=task_id,
        decision=status.value,
        resume={
            "approved": approved,
            "comment": comment,
            "decided_by": decided_by,
        },
    )
