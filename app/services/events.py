"""事件落库：Agent 执行轨迹的唯一写入入口。"""

from __future__ import annotations

from typing import Any

from app.db.session import Database
from app.repositories import event_repo


async def emit(
    db: Database,
    *,
    task_id: str,
    event_type: str,
    node: str = "-",
    step_no: int = 0,
    message: str = "",
    data: dict[str, Any] | None = None,
    duration_ms: int | None = None,
    level: str = "INFO",
) -> None:
    async with db.session() as session:
        await event_repo.add(
            session,
            task_id=task_id,
            event_type=event_type,
            node=node,
            step_no=step_no,
            message=message,
            data=data,
            duration_ms=duration_ms,
            level=level,
        )
        await session.commit()
