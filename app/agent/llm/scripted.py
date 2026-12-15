"""脚本化模型：逐条回放预置响应。

用途：确定性地测"分支/异常/预算"——不依赖网络、不烧 token、结果可复现。
同一节点的队列用尽后**复用最后一条**（方便测循环），但脚本写错会立刻暴露
（例如只给了一条 execute 响应，却期望它两次调用不同工具）。
"""

from __future__ import annotations

import json
from typing import Any

from app.agent.llm.base import LLMError, LLMResponse


class ScriptedLLM:
    model_name = "scripted"

    def __init__(self, script: dict[str, Any]) -> None:
        self._queues: dict[str, list[str]] = {}
        for node, items in script.items():
            if not isinstance(items, list):
                items = [items]
            self._queues[node] = [
                item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
                for item in items
            ]
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        *,
        node: str,
        messages: list[dict[str, str]],
        context: dict[str, Any] | None = None,
    ) -> LLMResponse:
        self.calls.append({"node": node, "messages": messages})
        queue = self._queues.get(node)
        if not queue:
            raise LLMError(f"脚本没有为节点 {node!r} 准备响应")
        content = queue.pop(0) if len(queue) > 1 else queue[0]
        return LLMResponse(content=content, model="scripted")

    def calls_for(self, node: str) -> int:
        return sum(1 for call in self.calls if call["node"] == node)
