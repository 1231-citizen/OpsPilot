"""故障事件存储。

P3 的内存实现用于工具单测（不依赖数据库）；
P5 的 `DbIncidentStore` 用于真实运行。两个实现同一协议，
`create_incident` 工具不需要知道自己连的是哪一个。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from app.core.clock import now_iso
from app.core.ids import new_ulid

if TYPE_CHECKING:
    from app.db.session import Database


class IncidentStore(Protocol):
    async def create(
        self,
        *,
        title: str,
        severity: str,
        scope: str,
        description: str,
        service: str | None = None,
        task_id: str | None = None,
    ) -> dict[str, Any]: ...

    async def list_recent(self, limit: int = 20) -> list[dict[str, Any]]: ...


def _to_dict(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "code": row.code,
        "title": row.title,
        "severity": row.severity,
        "scope": row.scope,
        "description": row.description,
        "service": row.service,
        "task_id": row.task_id,
        "status": row.status,
        "created_at": row.created_at,
    }


class InMemoryIncidentStore:
    def __init__(self) -> None:
        self._items: list[dict[str, Any]] = []

    async def create(
        self,
        *,
        title: str,
        severity: str,
        scope: str,
        description: str,
        service: str | None = None,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        incident_id = new_ulid()
        incident = {
            "id": incident_id,
            "code": f"INC-{incident_id[:8].upper()}",
            "title": title,
            "severity": severity,
            "scope": scope,
            "description": description,
            "service": service,
            "task_id": task_id,
            "status": "open",
            "created_at": now_iso(),
        }
        self._items.insert(0, incident)
        return incident

    async def list_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        return self._items[:limit]


class DbIncidentStore:
    """写入 incidents 表；每次调用一个短事务，避免长事务锁库。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def create(
        self,
        *,
        title: str,
        severity: str,
        scope: str,
        description: str,
        service: str | None = None,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        from app.models import Incident

        incident_id = new_ulid()
        row = Incident(
            id=incident_id,
            code=f"INC-{incident_id[:8].upper()}",
            task_id=task_id,
            title=title,
            severity=severity,
            scope=scope,
            description=description,
            service=service,
            status="open",
            created_at=now_iso(),
        )
        async with self._db.session() as session:
            session.add(row)
            await session.commit()
        return _to_dict(row)

    async def list_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        from sqlalchemy import select

        from app.models import Incident

        async with self._db.session() as session:
            result = await session.execute(
                select(Incident).order_by(Incident.created_at.desc()).limit(limit)
            )
            return [_to_dict(row) for row in result.scalars().all()]
