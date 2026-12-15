from __future__ import annotations

from typing import Any

from sqlalchemy import JSON, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.clock import now_iso
from app.db.base import Base


class ToolCall(Base):
    """一次工具调用（独立于 events，便于算准确率/冗余率/延迟）。"""

    __tablename__ = "tool_calls"

    id: Mapped[str] = mapped_column(String(28), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(26), index=True)
    step_no: Mapped[int] = mapped_column(Integer, default=0)

    tool: Mapped[str] = mapped_column(String(64))
    args: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    status: Mapped[str] = mapped_column(String(16), default="success")
    summary: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    error_code: Mapped[str | None] = mapped_column(String(32), default=None)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    fingerprint: Mapped[str | None] = mapped_column(String(40), default=None)

    created_at: Mapped[str] = mapped_column(String(32), default=now_iso)
