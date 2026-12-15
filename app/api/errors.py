"""把异常统一翻译成 HTTP 响应。

三层兜底：
1. `AppError`：业务语义异常（404/409/410/502…），code 稳定可断言；
2. `RequestValidationError`：Pydantic 入参校验失败 → 422；
3. `Exception`：未预期异常 → 500，**响应里不暴露堆栈**，只给 request_id，
   堆栈进日志。
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.context import request_id_var
from app.core.exceptions import AppError
from app.core.logging import get_logger

logger = get_logger(__name__)


def _envelope(code: str, message: str, details: dict | None, status_code: int) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": details or None,
                "request_id": request_id_var.get(),
            }
        },
    )


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        log = logger.error if exc.status_code >= 500 else logger.warning
        log(
            "app.error",
            extra={
                "event": "app.error",
                "code": exc.code,
                "status": exc.status_code,
                "path": request.url.path,
            },
        )
        return _envelope(exc.code, exc.message, exc.details, exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # 只保留可序列化的三要素：ctx 里可能是异常对象，直接透出会 500
        errors = [
            {
                "loc": list(err.get("loc", [])),
                "msg": err.get("msg", ""),
                "type": err.get("type", ""),
            }
            for err in exc.errors()[:10]
        ]
        logger.warning(
            "app.validation_error",
            extra={"event": "app.validation_error", "path": request.url.path, "errors": errors},
        )
        return _envelope("VALIDATION_ERROR", "请求参数校验失败", {"errors": errors}, 422)

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.exception(
            "app.unhandled",
            extra={"event": "app.unhandled", "path": request.url.path},
        )
        return _envelope("INTERNAL_ERROR", "服务内部错误，请凭 request_id 反馈", None, 500)
