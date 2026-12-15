"""Agent 执行日志表（审计与排障的唯一真相来源）。

为什么不用文件日志代替：
- 要按 task_id + 游标增量拉取（`GET /tasks/{id}/logs?after_id=`）；
- 要能被测试断言（"这一步有没有产生 evidence.added 事件"）；
- 文件日志无法在 Docker 里安全地按任务查询。

`id` 用自增整数而不是 UUID：它就是分页游标，天然单调。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import JSON, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.clock import now_iso
from app.db.base import Base


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (Index("ix_events_task_id_id", "task_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(26))

    step_no: Mapped[int] = mapped_column(Integer, default=0)
    node: Mapped[str] = mapped_column(String(32), default="-")
    event_type: Mapped[str] = mapped_column(String(40))
    level: Mapped[str] = mapped_column(String(10), default="INFO")

    message: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    duration_ms: Mapped[int | None] = mapped_column(Integer, default=None)

    created_at: Mapped[str] = mapped_column(String(32), default=now_iso)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Event {self.id} {self.task_id} {self.event_type}>"
