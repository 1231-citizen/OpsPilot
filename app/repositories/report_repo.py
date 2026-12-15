from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now_iso
from app.core.ids import new_ulid
from app.models import Report


async def upsert(
    session: AsyncSession,
    *,
    task_id: str,
    report: dict[str, Any],
    model: str,
) -> Report:
    existing = await get_by_task(session, task_id)
    row = existing or Report(id=new_ulid(), task_id=task_id)
    row.summary = str(report.get("summary") or "")
    row.root_cause = str(report.get("root_cause") or "")
    row.severity = report.get("severity")
    row.confidence = float(report.get("confidence") or 0.0)
    row.status = str(report.get("status") or "unresolved")
    row.evidence = report.get("evidence") or []
    row.actions_taken = report.get("actions_taken") or []
    row.recommendations = report.get("recommendations") or []
    row.uncertainties = report.get("uncertainties") or []
    row.model = model
    row.created_at = now_iso()
    if existing is None:
        session.add(row)
    await session.flush()
    return row


async def get_by_task(session: AsyncSession, task_id: str) -> Report | None:
    result = await session.execute(select(Report).where(Report.task_id == task_id))
    return result.scalar_one_or_none()
