from __future__ import annotations

from datetime import timedelta

from pydantic import BaseModel, Field

from app.core.clock import parse_iso
from app.core.enums import RiskLevel
from app.tools.base import BaseTool, ToolErrorCode, ToolInvokeError, ToolOutput
from app.tools.context import ToolContext

DEFAULT_WINDOW_MINUTES = 30


class QueryServiceLogsArgs(BaseModel):
    service: str = Field(description="服务名，如 order-service")
    keyword: str | None = Field(
        default=None,
        description="关键词，子串匹配、忽略大小写，例如 timeout / OutOfMemory / connection refused",
    )
    start: str | None = Field(
        default=None,
        description="起始时间，ISO8601（如 2026-12-13T08:00:00Z）；不填表示最近 30 分钟",
    )
    end: str | None = Field(default=None, description="结束时间，ISO8601；不填表示到当前时刻")
    limit: int = Field(default=20, ge=1, le=50, description="最多返回多少条（1-50）")


def _parse_optional_iso(value: str | None, field: str) -> object:
    if value is None:
        return None
    try:
        return parse_iso(value)
    except ValueError as exc:
        raise ToolInvokeError(
            ToolErrorCode.INVALID_ARGUMENT,
            f"{field} 不是合法的 ISO8601 时间：{value!r}（示例：2026-12-13T08:00:00Z）",
        ) from exc


class QueryServiceLogsTool(BaseTool):
    name = "query_service_logs"
    description = (
        "查询服务日志，支持关键词与时间范围过滤，返回最新的若干条。"
        "适合在状态检查之后定位具体错误信息（如 timeout、OOM、连接拒绝）。"
    )
    args_model = QueryServiceLogsArgs
    risk_level = RiskLevel.SAFE
    timeout_s = 5.0

    async def run(self, args: QueryServiceLogsArgs, ctx: ToolContext) -> ToolOutput:
        now = ctx.env.now()
        start = _parse_optional_iso(args.start, "start") or (
            now - timedelta(minutes=DEFAULT_WINDOW_MINUTES)
        )
        end = _parse_optional_iso(args.end, "end") or now
        if start > end:  # type: ignore[operator]
            raise ToolInvokeError(
                ToolErrorCode.INVALID_ARGUMENT, "start 不能晚于 end"
            )

        result = ctx.env.logs(
            args.service,
            keyword=args.keyword,
            start=start,  # type: ignore[arg-type]
            end=end,  # type: ignore[arg-type]
            limit=args.limit,
        )
        entries = result["entries"]
        error_count = sum(1 for item in entries if item["level"] in {"ERROR", "FATAL"})
        window_minutes = int((end - start).total_seconds() // 60)  # type: ignore[operator]
        kw_text = f"关键词 {args.keyword!r} " if args.keyword else ""
        if result["total_matched"] == 0:
            summary = (
                f"{args.service} 最近 {window_minutes} 分钟内{kw_text}没有匹配的日志"
            )
        else:
            summary = (
                f"{args.service} 最近 {window_minutes} 分钟内{kw_text}匹配 "
                f"{result['total_matched']} 条，返回最新 {len(entries)} 条，"
                f"其中 ERROR {error_count} 条"
            )
        return ToolOutput(
            summary=summary,
            data={
                "service": args.service,
                "keyword": args.keyword,
                "window_minutes": window_minutes,
                "total_matched": result["total_matched"],
                "error_count": error_count,
                "entries": entries,
            },
            truncated=bool(result["truncated"]),
        )
