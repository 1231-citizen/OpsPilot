from __future__ import annotations

from pydantic import BaseModel, Field

from app.core.enums import RiskLevel
from app.tools.analyzer import ErrorAnalyzer, RuleErrorAnalyzer
from app.tools.base import BaseTool, ToolErrorCode, ToolInvokeError, ToolOutput
from app.tools.context import ToolContext

ERROR_LEVELS = {"ERROR", "FATAL", "WARN"}


class AnalyzeErrorArgs(BaseModel):
    service: str | None = Field(default=None, description="服务名；配合日志自动提取错误行时使用")
    error_text: str | None = Field(
        default=None,
        max_length=4000,
        description="直接给出要分析的错误文本；与 service 二选一，优先使用本字段",
    )
    keyword: str | None = Field(default=None, description="从日志提取错误行时的过滤关键词")
    limit_logs: int = Field(default=10, ge=1, le=30, description="最多取多少条错误日志参与归因")


class AnalyzeErrorTool(BaseTool):
    name = "analyze_error"
    description = (
        "对错误信息做结构化归因：判断错误类别（OOM/下游超时/连接池耗尽/磁盘…）、"
        "最可能的故障层与处置建议。可分析给定文本，也可自动抓取服务最近的错误日志。"
    )
    args_model = AnalyzeErrorArgs
    risk_level = RiskLevel.SAFE
    timeout_s = 20.0

    async def run(self, args: AnalyzeErrorArgs, ctx: ToolContext) -> ToolOutput:
        text = (args.error_text or "").strip()
        if not text:
            if not args.service:
                raise ToolInvokeError(
                    ToolErrorCode.INVALID_ARGUMENT,
                    "请提供 error_text，或提供 service 以便从日志中提取错误行",
                )
            logs = ctx.env.logs(args.service, keyword=args.keyword, limit=args.limit_logs)
            lines = [
                f"[{item['level']}] {item['message']}"
                for item in logs["entries"]
                if item["level"] in ERROR_LEVELS
            ]
            if not lines:
                return ToolOutput(
                    summary=(
                        f"{args.service} 最近日志中没有 ERROR/WARN，无法从日志归因；"
                        "建议改用接口健康检查或人工提供错误文本"
                    ),
                    data={
                        "service": args.service,
                        "category": "INSUFFICIENT_EVIDENCE",
                        "fault_type": "UNKNOWN",
                        "confidence": 0.0,
                        "suggestion": (
                            "日志无错误线索，需换一个证据维度"
                            "（接口指标 / 进程状态 / 最近变更）"
                        ),
                    },
                )
            text = "\n".join(lines)

        analyzer: ErrorAnalyzer = ctx.analyzer or RuleErrorAnalyzer()
        result = await analyzer.analyze(service=args.service, text=text)
        result.setdefault("source", "rule")
        result["sample_lines"] = text.splitlines()[:3]

        summary = (
            f"归因结果：{result['category']}（{result['fault_type']}），"
            f"最可能层：{result['layer']}，置信度 {float(result['confidence']):.0%}。"
            f"建议：{result['suggestion']}"
        )
        return ToolOutput(summary=summary, data=result)
