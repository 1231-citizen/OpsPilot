from __future__ import annotations

from pydantic import BaseModel, Field

from app.core.enums import RiskLevel
from app.tools.base import BaseTool, ToolOutput
from app.tools.context import ToolContext

SERVICES_HINT = "gateway / order-service / payment-service / user-service / inventory-service"


class CheckServiceStatusArgs(BaseModel):
    service: str = Field(description=f"服务名，可选：{SERVICES_HINT}")


class CheckServiceStatusTool(BaseTool):
    name = "check_service_status"
    description = (
        "查询服务的运行状态：state、Pod 状态、CPU、内存、重启次数、依赖拓扑。"
        "只读、开销小，通常作为排查的第一步。"
    )
    args_model = CheckServiceStatusArgs
    risk_level = RiskLevel.SAFE
    timeout_s = 5.0

    async def run(self, args: CheckServiceStatusArgs, ctx: ToolContext) -> ToolOutput:
        state = ctx.env.service_state(args.service)
        deps = "、".join(state["dependencies"]) or "无"
        summary = (
            f"{state['service']} 当前 {state['state']}（Pod {state['pod_status']}），"
            f"CPU {state['cpu']}%，内存 {state['mem']}%，重启 {state['restarts']} 次，"
            f"依赖：{deps}"
        )
        remaining = state.get("restart_remaining_s")
        if remaining:
            summary += f"；正在重启，约 {remaining}s 后完成"
        if state.get("note"):
            summary += f"；备注：{state['note']}"

        # 领域指标（连接池、泄漏计数、队列长度…）必须进摘要，
        # 否则模型只能看到 "running"，会漏掉真正的异常信号
        standard = {
            "service",
            "display",
            "dependencies",
            "healthy",
            "state",
            "pod_status",
            "cpu",
            "mem",
            "restarts",
            "uptime_s",
            "note",
            "restart_remaining_s",
        }
        extras = [
            f"{key}={value}"
            for key, value in state.items()
            if (
                key not in standard
                and isinstance(value, int | float | str)
                and value not in ("", None)
            )
        ]
        if extras:
            summary += "；指标：" + "，".join(extras)
        return ToolOutput(summary=summary, data=state)
