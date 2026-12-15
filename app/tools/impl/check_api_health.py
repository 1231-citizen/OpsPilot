from __future__ import annotations

from pydantic import BaseModel, Field

from app.core.enums import RiskLevel
from app.tools.base import BaseTool, ToolOutput
from app.tools.context import ToolContext


class CheckApiHealthArgs(BaseModel):
    service: str = Field(description="服务名，如 order-service")
    endpoint: str | None = Field(
        default=None,
        description="接口路径，如 /api/v1/orders；不填则返回该服务所有已注册接口",
    )
    window_minutes: int = Field(default=10, ge=1, le=60, description="统计窗口（分钟）")


class CheckApiHealthTool(BaseTool):
    name = "check_api_health"
    description = (
        "检查接口健康度：HTTP 状态码、p95/p99 延迟、错误率、RPS。"
        "用于区分「服务进程正常」与「接口不可用」。"
    )
    args_model = CheckApiHealthArgs
    risk_level = RiskLevel.SAFE
    timeout_s = 5.0

    async def run(self, args: CheckApiHealthArgs, ctx: ToolContext) -> ToolOutput:
        rows = ctx.env.api_health(args.service, args.endpoint)
        for row in rows:
            row["window_minutes"] = args.window_minutes

        worst = max(rows, key=lambda item: (item["error_rate"], item["p99_ms"]))
        if len(rows) == 1:
            summary = (
                f"{args.service} {rows[0]['endpoint']} 返回 {rows[0]['status']}，"
                f"p99 {rows[0]['p99_ms']}ms，错误率 {rows[0]['error_rate']:.0%}，"
                f"RPS {rows[0]['rps']}"
            )
        else:
            summary = (
                f"{args.service} 共 {len(rows)} 个接口；最差为 {worst['endpoint']}："
                f"状态 {worst['status']}，p99 {worst['p99_ms']}ms，"
                f"错误率 {worst['error_rate']:.0%}，RPS {worst['rps']}"
            )
            if worst["rps"] == 0:
                summary += "（当前无流量，疑似上游已熔断或流量归零）"
        return ToolOutput(
            summary=summary,
            data={
                "service": args.service,
                "window_minutes": args.window_minutes,
                "endpoints": rows,
            },
        )
