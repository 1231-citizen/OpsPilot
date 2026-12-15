"""工具实现包：每个工具一个文件，只写业务逻辑。

失败请抛 `ToolInvokeError`（预期内），其它异常交给 registry 兜底成 INTERNAL。
"""

from app.tools.base import BaseTool, ToolErrorCode, ToolInvokeError, ToolOutput
from app.tools.registry import ToolRegistry

__all__ = [
    "BaseTool",
    "ToolErrorCode",
    "ToolInvokeError",
    "ToolOutput",
    "ToolRegistry",
]
