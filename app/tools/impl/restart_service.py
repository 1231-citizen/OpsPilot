from __future__ import annotations

from pydantic import BaseModel, Field

from app.core.enums import RiskLevel
from app.tools.base import BaseTool, ToolOutput
from app.tools.context import ToolContext


class RestartServiceArgs(BaseModel):
    service: str = Field(description="要重启的服务名，如 order-service")
    reason: str = Field(
        min_length=5,
        max_length=300,
        description="为什么要重启（会展示给审批人）：现象 + 已排除的其他原因",
    )


class RestartServiceTool(BaseTool):
    name = "restart_service"
    description = (
        "重启指定服务。**高危操作，必须经人工审批**：未经审批调用会直接被拒绝（REJECTED），"
        "不会真正执行。重启后需要再次检查服务状态确认恢复。"
    )
    args_model = RestartServiceArgs
    risk_level = RiskLevel.DESTRUCTIVE
    requires_approval = True
    timeout_s = 30.0

    async def run(self, args: RestartServiceArgs, ctx: ToolContext) -> ToolOutput:
        info = ctx.env.restart(args.service)
        state = ctx.env.service_state(args.service)
        summary = (
            f"已对 {args.service} 下发重启（重启前 {info['previous_state']}），"
            f"当前 {state['state']}；约 {info['verify_after_s']:.0f}s 后请再次调用 "
            "check_service_status 复查是否恢复"
        )
        return ToolOutput(
            summary=summary,
            data={
                **info,
                "current_state": state["state"],
                "next_step": "verify_with_check_service_status",
            },
        )
