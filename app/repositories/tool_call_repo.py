from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ToolCall


async def add(
    session: AsyncSession,
    *,
    call_id: str,
    task_id: str,
    step_no: int,
    tool: str,
    args: dict[str, Any] | None,
    status: str,
    summary: str,
    result: dict[str, Any] | None = None,
    error_code: str | None = None,
    latency_ms: int = 0,
    fingerprint: str | None = None,
) -> ToolCall:
    row = ToolCall(
        id=call_id,
        task_id=task_id,
        step_no=step_no,
        tool=tool,
        args=args,
        status=status,
        summary=summary,
        result=result,
        error_code=error_code,
        latency_ms=latency_ms,
        fingerprint=fingerprint,
    )
    session.add(row)
    await session.flush()
    return row


async def list_by_task(session: AsyncSession, task_id: str) -> list[ToolCall]:
    result = await session.execute(
        select(ToolCall).where(ToolCall.task_id == task_id).order_by(ToolCall.created_at.asc())
    )
    return list(result.scalars().all())
