"""OpenAI 兼容协议的客户端（DeepSeek / Qwen / vLLM / GPT 均可）。

只做一件事：把 messages 发出去，把文本拿回来。结构化解码、重试、降级
在 `base.complete_json` 和节点里做——换模型不该影响 Agent 逻辑。
"""

from __future__ import annotations

import time
from typing import Any

from openai import AsyncOpenAI

from app.agent.llm.base import LLMError, LLMResponse


class OpenAICompatClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float = 30.0,
        max_retries: int = 2,
    ) -> None:
        self.model_name = model
        self._client = AsyncOpenAI(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout_s,
            max_retries=max_retries,
        )

    async def complete(
        self,
        *,
        node: str,
        messages: list[dict[str, str]],
        context: dict[str, Any] | None = None,
    ) -> LLMResponse:
        started = time.perf_counter()
        try:
            result = await self._client.chat.completions.create(
                model=self.model_name,
                messages=messages,  # type: ignore[arg-type]
                temperature=0,
                response_format={"type": "json_object"},
            )
        except Exception as exc:  # SDK 异常类型太多，统一收口
            raise LLMError(f"模型调用失败（{node}）：{type(exc).__name__}: {exc}") from exc

        choice = result.choices[0] if result.choices else None
        content = (choice.message.content if choice else "") or ""
        usage = result.usage
        return LLMResponse(
            content=content,
            model=result.model or self.model_name,
            prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
            completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
