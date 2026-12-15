from __future__ import annotations

from typing import Any

from sqlalchemy import JSON, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.clock import now_iso
from app.db.base import Base


class Report(Base):
    """诊断报告（对外契约，带 schema_version）。"""

    __tablename__ = "reports"

    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(26), unique=True, index=True)

    summary: Mapped[str] = mapped_column(Text)
    root_cause: Mapped[str] = mapped_column(Text)
    severity: Mapped[str | None] = mapped_column(String(8), default=None)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(16), default="unresolved")

    evidence: Mapped[list[Any] | None] = mapped_column(JSON, default=None)
    actions_taken: Mapped[list[Any] | None] = mapped_column(JSON, default=None)
    recommendations: Mapped[list[Any] | None] = mapped_column(JSON, default=None)
    uncertainties: Mapped[list[Any] | None] = mapped_column(JSON, default=None)

    model: Mapped[str] = mapped_column(String(64), default="unknown")
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[str] = mapped_column(String(32), default=now_iso)
