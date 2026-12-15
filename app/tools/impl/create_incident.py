from __future__ import annotations

from pydantic import BaseModel, Field

from app.core.enums import RiskLevel, Severity
from app.tools.base import BaseTool, ToolOutput
from app.tools.context import ToolContext


class CreateIncidentArgs(BaseModel):
    title: str = Field(min_length=4, max_length=120, description="事件标题，一句话说清现象")
    severity: Severity = Field(
        description="定级：P0 全站不可用 / P1 核心功能不可用 / P2 部分降级 / P3 观察"
    )
    scope: str = Field(
        min_length=2, max_length=200, description="影响范围，如「订单下单链路，全部用户」"
    )
    description: str = Field(min_length=10, max_length=2000, description="现象、时间、已排查结论")
    service: str | None = Field(default=None, description="主要涉事服务")


class CreateIncidentTool(BaseTool):
    name = "create_incident"
    description = (
        "创建故障事件并入库（等级、影响范围、描述）。"
        "在定位到根因或确认影响面后调用；会写入持久化记录。"
    )
    args_model = CreateIncidentArgs
    risk_level = RiskLevel.CAUTION
    timeout_s = 5.0

    async def run(self, args: CreateIncidentArgs, ctx: ToolContext) -> ToolOutput:
        incident = await ctx.incidents.create(
            title=args.title,
            severity=args.severity.value,
            scope=args.scope,
            description=args.description,
            service=args.service,
            task_id=ctx.task_id if ctx.task_id != "-" else None,
        )
        summary = (
            f"已创建故障事件 {incident['code']}：{incident['severity']} / "
            f"影响范围「{incident['scope']}」/ 状态 {incident['status']}"
        )
        return ToolOutput(summary=summary, data=incident)
