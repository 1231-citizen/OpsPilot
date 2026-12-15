"""工具注册表与统一调用包装。

**所有横切关注点都在这里，工具实现里不许出现**：
- 参数校验（Pydantic）
- 审批策略（无匹配授权 → REJECTED，且不执行）
- 超时（asyncio.wait_for）
- 异常兜底（ToolInvokeError / 任意异常 → 错误信封）
- 计时与审计日志

`invoke()` 保证**永不抛异常**，永远返回 ToolResult。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from pydantic import ValidationError

from app.core.enums import RiskLevel
from app.core.hashing import args_fingerprint
from app.core.ids import new_id
from app.core.logging import get_logger
from app.tools.base import (
    BaseTool,
    ToolError,
    ToolErrorCode,
    ToolInvokeError,
    ToolResult,
)
from app.tools.context import ToolContext

logger = get_logger(__name__)


class ToolRegistry:
    def __init__(self, tools: list[BaseTool] | None = None) -> None:
        self._tools: dict[str, BaseTool] = {}
        for tool in tools or []:
            self.register(tool)

    # ---- 注册与查询 ----
    def register(self, tool: BaseTool) -> None:
        if not tool.name:
            raise ValueError("工具必须定义 name")
        if tool.name in self._tools:
            raise ValueError(f"工具重复注册：{tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> BaseTool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def describe(self) -> list[dict[str, Any]]:
        return [self._tools[name].describe() for name in self.names()]

    def openai_schemas(self) -> list[dict[str, Any]]:
        return [self._tools[name].schema() for name in self.names()]

    def fingerprint_for(self, name: str, raw_args: dict[str, Any] | None) -> str:
        """按"校验后的参数"算指纹，保证 CLI/审批接口与 invoke 内部一致。"""
        tool = self._tools.get(name)
        if tool is None:
            raise KeyError(f"未知工具：{name}")
        args = tool.args_model.model_validate(raw_args or {})
        return args_fingerprint(name, args.model_dump(mode="json", exclude_none=True))

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    # ---- 统一调用 ----
    async def invoke(
        self,
        name: str,
        raw_args: dict[str, Any] | None,
        ctx: ToolContext,
        *,
        tool_call_id: str | None = None,
    ) -> ToolResult:
        tcid = tool_call_id or new_id("tc")
        started = time.perf_counter()
        tool = self._tools.get(name)
        if tool is None:
            return self._fail(
                name,
                tcid,
                started,
                ToolErrorCode.NOT_FOUND,
                f"未知工具 {name!r}，可用工具：{', '.join(self.names())}",
                details={"available_tools": self.names()},
            )

        try:
            args = tool.args_model.model_validate(raw_args or {})
        except ValidationError as exc:
            errors = [
                {
                    "loc": list(err.get("loc", [])),
                    "msg": err.get("msg", ""),
                    "type": err.get("type", ""),
                }
                for err in exc.errors()[:10]
            ]
            first = errors[0] if errors else {"loc": [], "msg": "参数不合法"}
            return self._fail(
                name,
                tcid,
                started,
                ToolErrorCode.INVALID_ARGUMENT,
                f"参数校验失败：{'.'.join(map(str, first['loc'])) or 'args'} {first['msg']}",
                details={"errors": errors},
                risk=tool.risk_level,
            )

        dumped = args.model_dump(mode="json", exclude_none=True)
        fingerprint = args_fingerprint(name, dumped)

        # 审批闸门：没有与 (tool, 指纹) 完全匹配的授权，一律不执行
        if tool.requires_approval:
            grant = ctx.approval
            matched = (
                grant is not None
                and grant.tool == name
                and grant.args_fingerprint == fingerprint
            )
            if not matched:
                logger.warning(
                    "tool.rejected",
                    extra={
                        "event": "tool.rejected",
                        "tool": name,
                        "reason": "missing_or_mismatched_approval",
                        "fingerprint": fingerprint,
                        "risk_level": tool.risk_level.value,
                    },
                )
                return self._fail(
                    name,
                    tcid,
                    started,
                    ToolErrorCode.REJECTED,
                    "该操作需要人工审批，当前没有匹配的授权，未执行",
                    details={
                        "requires_approval": True,
                        "risk_level": tool.risk_level.value,
                        "args_fingerprint": fingerprint,
                    },
                    risk=tool.risk_level,
                )

        logger.info(
            "tool.call",
            extra={
                "event": "tool.call",
                "tool": name,
                "tool_args": dumped,
                "fingerprint": fingerprint,
                "risk_level": tool.risk_level.value,
                "tool_call_id": tcid,
            },
        )

        try:
            output = await asyncio.wait_for(tool.run(args, ctx), timeout=tool.timeout_s)
        except TimeoutError:
            return self._fail(
                name,
                tcid,
                started,
                ToolErrorCode.UPSTREAM_TIMEOUT,
                f"工具执行超时（>{tool.timeout_s:.0f}s），可重试一次或换用其它工具",
                retryable=True,
                risk=tool.risk_level,
            )
        except ToolInvokeError as exc:
            return self._fail(
                name,
                tcid,
                started,
                exc.code,
                exc.message,
                retryable=exc.retryable,
                details=exc.details,
                risk=tool.risk_level,
            )
        except Exception:
            logger.exception(
                "tool.error",
                extra={"event": "tool.error", "tool": name, "tool_call_id": tcid},
            )
            return self._fail(
                name,
                tcid,
                started,
                ToolErrorCode.INTERNAL,
                "工具内部错误，已记录日志，请换用其它工具或稍后重试",
                risk=tool.risk_level,
            )

        latency_ms = int((time.perf_counter() - started) * 1000)
        logger.info(
            "tool.result",
            extra={
                "event": "tool.result",
                "tool": name,
                "ok": True,
                "latency_ms": latency_ms,
                "tool_call_id": tcid,
                "truncated": output.truncated,
            },
        )
        return ToolResult(
            ok=True,
            tool=name,
            tool_call_id=tcid,
            summary=output.summary,
            data=output.data,
            latency_ms=latency_ms,
            truncated=output.truncated,
            risk_level=tool.risk_level,
        )

    # ---- 内部 ----
    def _fail(
        self,
        tool_name: str,
        tcid: str,
        started: float,
        code: ToolErrorCode,
        message: str,
        *,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
        risk: RiskLevel = RiskLevel.SAFE,
    ) -> ToolResult:
        latency_ms = int((time.perf_counter() - started) * 1000)
        level = (
            logging.WARNING
            if code in {ToolErrorCode.REJECTED, ToolErrorCode.INVALID_ARGUMENT}
            else logging.ERROR
        )
        logger.log(
            level,
            "tool.result",
            extra={
                "event": "tool.result",
                "tool": tool_name,
                "ok": False,
                "code": code.value,
                "latency_ms": latency_ms,
                "tool_call_id": tcid,
            },
        )
        return ToolResult(
            ok=False,
            tool=tool_name,
            tool_call_id=tcid,
            summary=message,
            error=ToolError(
                code=code, message=message, retryable=retryable, details=details
            ),
            latency_ms=latency_ms,
            risk_level=risk,
        )
