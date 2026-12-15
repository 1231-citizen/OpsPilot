from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Event


async def add(
    session: AsyncSession,
    *,
    task_id: str,
    event_type: str,
    node: str = "-",
    step_no: int = 0,
    message: str = "",
    data: dict[str, Any] | None = None,
    duration_ms: int | None = None,
    level: str = "INFO",
) -> Event:
    event = Event(
        task_id=task_id,
        event_type=event_type,
        node=node,
        step_no=step_no,
        message=message,
        data=data,
        duration_ms=duration_ms,
        level=level,
    )
    session.add(event)
    await session.flush()
    return event


async def list_events(
    session: AsyncSession,
    task_id: str,
    *,
    after_id: int = 0,
    limit: int = 100,
) -> list[Event]:
    stmt = (
        select(Event)
        .where(Event.task_id == task_id, Event.id > after_id)
        .order_by(Event.id.asc())
        .limit(limit)
    )
    result = await session.execute(stmt)
    return list(result.scalars().all())
