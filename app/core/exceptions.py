"""业务异常体系。

设计原则：
- 业务代码只抛 `AppError` 子类，**不知道也不关心** HTTP 状态码怎么落地；
- API 层用统一的 exception handler 把 `code/status_code/details` 映射成 JSON；
- `code` 是给机器看的稳定枚举（前端/测试断言用），`message` 是给人看的。
"""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    code: str = "INTERNAL_ERROR"
    status_code: int = 500

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.message = message or self.__class__.__doc__ or self.code
        if code:
            self.code = code
        if status_code:
            self.status_code = status_code
        self.details = details or {}
        super().__init__(self.message)


class BadRequestError(AppError):
    """请求参数不合法。"""

    code = "BAD_REQUEST"
    status_code = 400


class NotFoundError(AppError):
    """资源不存在。"""

    code = "NOT_FOUND"
    status_code = 404


class ConflictError(AppError):
    """状态冲突（如重复审批、重复提交）。"""

    code = "CONFLICT"
    status_code = 409


class GoneError(AppError):
    """资源已过期（如审批超时）。"""

    code = "GONE"
    status_code = 410


class NotReadyError(AppError):
    """资源尚未就绪（如报告还没生成）。"""

    code = "NOT_READY"
    status_code = 409


class UpstreamError(AppError):
    """下游依赖失败（模型、工具、外部 API）。"""

    code = "UPSTREAM_ERROR"
    status_code = 502


class ConfigError(AppError):
    """配置缺失或不合法（启动期 fail-fast）。"""

    code = "CONFIG_ERROR"
    status_code = 500
