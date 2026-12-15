"""时间工具。

全项目统一 **UTC + ISO8601(毫秒) 字符串** 入库：
- SQLite 没有原生 datetime 类型，字符串最不容易出错；
- 迁移 MySQL 时同一列可直接映射 DATETIME；
- 前端拿到带 Z 的字符串可直接解析。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


def utcnow() -> datetime:
    return datetime.now(UTC)


def to_iso(dt: datetime) -> str:
    """UTC datetime -> '2026-12-13T08:00:00.000Z'。"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def now_iso() -> str:
    return to_iso(utcnow())


def parse_iso(value: str) -> datetime:
    """解析 ISO8601（兼容结尾 Z）。"""
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def iso_after(seconds: float) -> str:
    return to_iso(utcnow() + timedelta(seconds=seconds))
