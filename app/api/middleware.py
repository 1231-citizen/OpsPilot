"""请求上下文中间件：request_id 注入 + 访问日志 + 耗时统计。

为什么用 `BaseHTTPMiddleware` 而不是裸 ASGI：
本项目是 IO 型服务，中间件的几微秒开销无关紧要，可读性优先。
（如果之后要做 SSE 流式响应，再换成裸 ASGI 实现，因为 BaseHTTPMiddleware
 会缓冲响应体，破坏流式。）
"""

from __future__ import annotations

import time

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from app.core.context import request_id_var
from app.core.ids import new_request_id
from app.core.logging import get_logger

logger = get_logger(__name__)


class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        # 上游（网关/前端）传了 request_id 就复用，方便全链路串联
        rid = request.headers.get("X-Request-ID") or new_request_id()
        token = request_id_var.set(rid)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception(
                "http.request.error",
                extra={
                    "event": "http.request.error",
                    "method": request.method,
                    "path": request.url.path,
                },
            )
            raise
        else:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            response.headers["X-Request-ID"] = rid
            logger.log(
                _level_for(response.status_code),
                "http.request",
                extra={
                    "event": "http.request",
                    "method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "duration_ms": duration_ms,
                    "request_id": rid,
                },
            )
            return response
        finally:
            request_id_var.reset(token)


def _level_for(status_code: int) -> int:
    import logging

    if status_code >= 500:
        return logging.ERROR
    if status_code >= 400:
        return logging.WARNING
    return logging.INFO
