"""日志：结构化 JSON + 上下文注入 + 敏感字段脱敏。

为什么手写 formatter（不引 python-json-logger）：
- 需要固定字段（ts/level/event/request_id/task_id/node/duration_ms）；
- 需要在**格式化这一层**做脱敏——任何走日志的 dict 都自动过滤，
  而不是指望每个调用点都记得别打 Key。
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

from app.core.context import node_var, request_id_var, task_id_var

# 标准 LogRecord 自带字段，不当作业务 extra 输出
_RESERVED = {
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
    "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
    "created", "msecs", "relativeCreated", "thread", "threadName",
    "processName", "process", "taskName", "message", "asctime",
    "request_id", "task_id", "node",
}

_SENSITIVE = re.compile(
    r"(api[-_]?key|authorization|bearer|token|secret|password|passwd|cookie|session|credential)",
    re.IGNORECASE,
)


def _redact(key: str | None, value: Any) -> Any:
    """递归脱敏：命中键名直接替换，不解析值内容。"""
    if key and _SENSITIVE.search(key):
        return "***"
    if isinstance(value, dict):
        return {str(k): _redact(str(k), v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_redact(None, v) for v in value]
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return repr(value)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        rid = getattr(record, "request_id", None) or request_id_var.get()
        tid = getattr(record, "task_id", None) or task_id_var.get()
        node = getattr(record, "node", None) or node_var.get()
        if rid and rid != "-":
            payload["request_id"] = rid
        if tid and tid != "-":
            payload["task_id"] = tid
        if node and node != "-":
            payload["node"] = node

        for key, value in record.__dict__.items():
            if key in _RESERVED or key.startswith("_") or key in payload:
                continue
            # uvicorn 自带的 ANSI 彩色字段，JSON 日志里没有意义
            if key == "color_message":
                continue
            payload[key] = _redact(key, value)

        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


class ConsoleFormatter(logging.Formatter):
    """本地开发用的单行可读格式。"""

    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)-7s %(name)s | %(message)s", "%H:%M:%S")

    def format(self, record: logging.LogRecord) -> str:
        record.request_id = getattr(record, "request_id", None) or request_id_var.get()
        return super().format(record)


def configure_logging(level: str = "INFO", fmt: str = "json", stream: object | None = None) -> None:
    """进程级一次性配置。重复调用是安全的（会先清掉旧 handler）。

    `stream` 默认 stdout；CLI 用 stderr，避免日志污染 JSON 结果。
    """
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)

    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter() if fmt == "json" else ConsoleFormatter())
    root.addHandler(handler)
    root.setLevel(level.upper())

    # uvicorn 默认自带 handler 且 propagate=False，这里接管，保证全局同一种格式
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv = logging.getLogger(name)
        uv.handlers = [handler]
        uv.propagate = False
        uv.setLevel(level.upper())
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)  # 访问日志由中间件记

    for noisy in ("httpx", "httpcore", "asyncio", "aiosqlite"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
