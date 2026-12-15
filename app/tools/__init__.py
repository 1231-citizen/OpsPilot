"""工具系统入口：默认注册表。

`build_default_registry()` 是唯一"知道有哪些工具"的地方：
加一个工具 = 写一个类 + 在这里加一行，Agent 侧零改动。
"""

from __future__ import annotations

from app.tools.base import BaseTool
from app.tools.impl.analyze_error import AnalyzeErrorTool
from app.tools.impl.check_api_health import CheckApiHealthTool
from app.tools.impl.check_service_status import CheckServiceStatusTool
from app.tools.impl.create_incident import CreateIncidentTool
from app.tools.impl.query_service_logs import QueryServiceLogsTool
from app.tools.impl.restart_service import RestartServiceTool
from app.tools.registry import ToolRegistry

DEFAULT_TOOLS: tuple[BaseTool, ...] = (
    CheckServiceStatusTool(),
    QueryServiceLogsTool(),
    CheckApiHealthTool(),
    AnalyzeErrorTool(),
    CreateIncidentTool(),
    RestartServiceTool(),
)


def build_default_registry() -> ToolRegistry:
    return ToolRegistry(list(DEFAULT_TOOLS))


__all__ = ["DEFAULT_TOOLS", "ToolRegistry", "build_default_registry"]
