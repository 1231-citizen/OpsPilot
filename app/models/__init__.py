"""ORM 模型包。

导入本包即把所有表注册到 `Base.metadata`，
`Database.create_all()` 依赖这一点（所以那里写了 `import app.models`）。
"""

from app.models.approval import Approval
from app.models.event import Event
from app.models.incident import Incident
from app.models.report import Report
from app.models.task import Task
from app.models.tool_call import ToolCall

__all__ = ["Approval", "Event", "Incident", "Report", "Task", "ToolCall"]
