from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now_iso
from app.models import Approval


async def create(
    session: AsyncSession,
    *,
    approval_id: str,
    task_id: str,
    step_no: int,
    tool: str,
    args: dict[str, Any],
    reason: str,
    risk_level: str,
    args_fingerprint: str,
    expires_at: str,
    idempotency_key: str,
) -> Approval:
    row = Approval(
        id=approval_id,
        task_id=task_id,
        step_no=step_no,
        tool=tool,
        args=args,
        reason=reason,
        risk_level=risk_level,
        args_fingerprint=args_fingerprint,
        expires_at=expires_at,
        idempotency_key=idempotency_key,
        status="pending",
    )
    session.add(row)
    await session.flush()
    return row


async def get_pending(session: AsyncSession, task_id: str) -> Approval | None:
    result = await session.execute(
        select(Approval)
        .where(Approval.task_id == task_id, Approval.status == "pending")
        .order_by(Approval.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def get_by_key(session: AsyncSession, key: str) -> Approval | None:
    result = await session.execute(
        select(Approval).where(Approval.idempotency_key == key)
    )
    return result.scalar_one_or_none()


async def decide(
    session: AsyncSession,
    approval_id: str,
    *,
    status: str,
    decided_by: str,
    comment: str | None,
) -> Approval | None:
    row = await session.get(Approval, approval_id)
    if row is None:
        return None
    row.status = status
    row.decided_at = now_iso()
    row.decided_by = decided_by
    row.comment = comment
    return row


async def expire_stale(session: AsyncSession, now: str) -> list[str]:
    """把过期未处理的审批置为 expired，返回对应 task_id（供调用方收口）。"""
    result = await session.execute(
        select(Approval).where(Approval.status == "pending", Approval.expires_at < now)
    )
    rows = list(result.scalars().all())
    for row in rows:
        row.status = "expired"
        row.decided_at = now
        row.comment = row.comment or "审批超时，自动放弃"
    return [row.task_id for row in rows]


async def list_by_task(session: AsyncSession, task_id: str) -> list[Approval]:
    result = await session.execute(
        select(Approval).where(Approval.task_id == task_id).order_by(Approval.created_at.asc())
    )
    return list(result.scalars().all())
