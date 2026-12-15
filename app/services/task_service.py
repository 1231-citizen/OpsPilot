"""任务生命周期。

场景解析（`auto`）只是演示便利：真实项目里应由前端或告警系统给出场景/服务，
不要指望关键词能理解"昨天改完配置之后订单就变慢了"。
"""

from __future__ import annotations

from app.agent.signals import detect
from app.core.clock import now_iso
from app.core.enums import TaskStatus
from app.core.exceptions import NotFoundError
from app.core.ids import new_ulid
from app.db.session import Database
from app.models import Task
from app.repositories import task_repo


def resolve_scenario(query: str, scenario: str) -> str:
    if scenario and scenario != "auto":
        return scenario
    _, fault, _ = detect(query)
    if fault == "UNAVAILABLE":
        return "s3_unhealthy"
    if fault == "RESOURCE_PRESSURE":
        return "s2_oom"
    return "s1_api_error"


async def create_task(
    db: Database,
    *,
    query: str,
    scenario: str = "auto",
    idempotency_key: str | None = None,
) -> Task:
    async with db.session() as session:
        if idempotency_key:
            existing = await task_repo.get_by_idempotency(session, idempotency_key)
            if existing is not None:
                return existing
        task = Task(
            id=new_ulid(),
            query=query,
            scenario=resolve_scenario(query, scenario),
            status=TaskStatus.PENDING,
            created_at=now_iso(),
            updated_at=now_iso(),
            idempotency_key=idempotency_key,
        )
        session.add(task)
        await session.commit()
        return task


async def get_task(db: Database, task_id: str) -> Task:
    async with db.session() as session:
        task = await task_repo.get(session, task_id)
    if task is None:
        raise NotFoundError("任务不存在", details={"task_id": task_id})
    return task


async def list_tasks(
    db: Database, *, status: str | None = None, limit: int = 20, cursor: str | None = None
) -> list[Task]:
    async with db.session() as session:
        return await task_repo.list_tasks(session, status=status, limit=limit, cursor=cursor)


async def set_status(db: Database, task_id: str, status: str, **fields: object) -> Task:
    async with db.session() as session:
        task = await task_repo.update_fields(session, task_id, status=status, **fields)
        await session.commit()
    if task is None:
        raise NotFoundError("任务不存在", details={"task_id": task_id})
    return task
