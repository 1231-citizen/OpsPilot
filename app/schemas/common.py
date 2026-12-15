"""通用响应契约：健康检查、版本元信息、统一错误信封。

统一错误信封的意义：客户端只需要写一次错误处理，
不用为每个接口猜 `{"detail": ...}` 还是 `{"error": ...}`。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ErrorBody(BaseModel):
    code: str = Field(description="机器可读的稳定错误码，如 NOT_FOUND / APPROVAL_NOT_PENDING")
    message: str = Field(description="给人看的说明")
    details: dict[str, Any] | None = Field(default=None, description="上下文，如 task_id / field")
    request_id: str | None = Field(default=None, description="排障用：凭它可在日志里定位整条请求")


class ErrorResponse(BaseModel):
    error: ErrorBody


class HealthResponse(BaseModel):
    status: str
    app: str
    version: str
    env: str
    db: str
    time: str


class MetaResponse(BaseModel):
    app: str
    version: str
    env: str
    llm_provider: str
    llm_model: str
    limits: dict[str, Any]
