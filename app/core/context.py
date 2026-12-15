"""请求/任务级上下文（contextvars）。

为什么用 contextvars 而不是把 request_id 一路当参数传：
1. 日志 formatter 能直接读到，不用改每个 logger 调用点；
2. asyncio 下天然按任务隔离，并发请求不会串号。

注意：`create_task` 会复制当前 context，所以后台任务里的 task_id
需要在创建任务前设置好，或在任务内部重新 set。
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")
task_id_var: ContextVar[str] = ContextVar("task_id", default="-")
node_var: ContextVar[str] = ContextVar("node", default="-")


def current_context() -> dict[str, Any]:
    """当前上下文的快照，用于在异步边界处传递。"""
    return {
        "request_id": request_id_var.get(),
        "task_id": task_id_var.get(),
        "node": node_var.get(),
    }
