from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now_iso
from app.models import Task


async def create(session: AsyncSession, task: Task) -> Task:
    session.add(task)
    await session.flush()
    return task


async def get(session: AsyncSession, task_id: str) -> Task | None:
    return await session.get(Task, task_id)


async def get_by_idempotency(session: AsyncSession, key: str) -> Task | None:
    result = await session.execute(select(Task).where(Task.idempotency_key == key))
    return result.scalar_one_or_none()


async def list_tasks(
    session: AsyncSession,
    *,
    status: str | None = None,
    limit: int = 20,
    cursor: str | None = None,
) -> list[Task]:
    stmt = select(Task).order_by(Task.created_at.desc()).limit(limit)
    if status:
        stmt = stmt.where(Task.status == status)
    if cursor:
        stmt = stmt.where(Task.created_at < cursor)
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def update_fields(session: AsyncSession, task_id: str, **fields: object) -> Task | None:
    """乐观锁式更新：每次写都 version+1，便于发现并发覆盖。"""
    task = await session.get(Task, task_id)
    if task is None:
        return None
    for key, value in fields.items():
        setattr(task, key, value)
    task.version = int(task.version or 0) + 1
    task.updated_at = now_iso()
    return task
