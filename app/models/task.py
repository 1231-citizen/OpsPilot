"""任务表。

设计取舍：
- 主键用 ULID（26 字符），`ORDER BY id` 即按时间排序，分页游标就是 id；
- 时间存 ISO8601 字符串（SQLite 无 datetime 类型，且迁移 MySQL 可直接映射）；
- `plan`/`root_cause` 这类大字段放本表是为了「列表页不 join 也能展示」；
- `version` 乐观锁：runner 与 approve 可能同时改同一行，用来发现并发覆盖。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import JSON, Float, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.clock import now_iso
from app.core.enums import TaskStatus
from app.db.base import Base


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        Index("ix_tasks_status_created", "status", "created_at"),
        Index("ix_tasks_created", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    status: Mapped[str] = mapped_column(String(20), default=TaskStatus.PENDING, index=True)

    query: Mapped[str] = mapped_column(Text)
    scenario: Mapped[str] = mapped_column(String(32), default="auto")

    # understand 节点的产出（冗余存储，列表页可直接筛选）
    service: Mapped[str | None] = mapped_column(String(64), default=None)
    fault_type: Mapped[str | None] = mapped_column(String(32), default=None)
    severity: Mapped[str | None] = mapped_column(String(8), default=None)

    plan: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    root_cause: Mapped[str | None] = mapped_column(Text, default=None)
    confidence: Mapped[float | None] = mapped_column(Float, default=None)

    # 预算消耗（报告里要展示"用了几步、调了几次工具"）
    steps_used: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls_used: Mapped[int] = mapped_column(Integer, default=0)

    error_code: Mapped[str | None] = mapped_column(String(40), default=None)
    error_message: Mapped[str | None] = mapped_column(Text, default=None)

    idempotency_key: Mapped[str | None] = mapped_column(String(64), unique=True, default=None)
    version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_at: Mapped[str] = mapped_column(String(32), default=now_iso)
    updated_at: Mapped[str] = mapped_column(String(32), default=now_iso, onupdate=now_iso)
    started_at: Mapped[str | None] = mapped_column(String(32), default=None)
    finished_at: Mapped[str | None] = mapped_column(String(32), default=None)

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"<Task {self.id} {self.status} {self.service or '-'}>"
