"""模型调用层：协议 + 响应结构 + JSON 解析与修复重试。

为什么不用 `create_react_agent` 或 LangChain 的聊天封装：
本项目需要自己掌控"节点调用模型"的每一次往返（超时、重试、结构化校验、
降级兜底），所以只保留一个极薄协议：`complete(node, messages) -> text`。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ValidationError

from app.core.logging import get_logger

logger = get_logger(__name__)


@dataclass(slots=True)
class LLMResponse:
    content: str
    model: str = "unknown"
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0


class LLMError(Exception):
    """模型不可用（超时 / 连接失败 / 5xx）。"""


class LLMFormatError(LLMError):
    """模型有返回，但不是可用的 JSON。"""


@runtime_checkable
class LLMClient(Protocol):
    model_name: str

    async def complete(
        self,
        *,
        node: str,
        messages: list[dict[str, str]],
        context: dict[str, Any] | None = None,
    ) -> LLMResponse:
        """context 是给 Mock/规则替身用的状态快照；真实模型实现忽略它。"""
        ...


def parse_json_content(text: str) -> dict[str, Any]:
    """从模型输出里抠出 JSON 对象（容忍 ```json 包裹与前后废话）。"""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        raise LLMFormatError(f"响应中没有 JSON 对象：{text[:120]!r}")
    try:
        data = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMFormatError(f"JSON 解析失败：{exc}") from exc
    if not isinstance(data, dict):
        raise LLMFormatError("JSON 顶层必须是对象")
    return data


async def complete_json(
    llm: LLMClient,
    *,
    node: str,
    messages: list[dict[str, str]],
    context: dict[str, Any] | None = None,
    schema: type[BaseModel] | None = None,
    retries: int = 1,
) -> dict[str, Any]:
    """调用模型并拿到合法 JSON；格式错误时附带错误原因重问一次。"""
    last_error = ""
    for attempt in range(retries + 1):
        payload = messages
        if attempt:
            payload = [
                *messages,
                {
                    "role": "user",
                    "content": (
                        f"上一次输出无法使用：{last_error}。"
                        "请只输出一个 JSON 对象，不要解释、不要代码块标记。"
                    ),
                },
            ]
        started = time.perf_counter()
        response = await llm.complete(node=node, messages=payload, context=context)
        logger.info(
            "llm.call",
            extra={
                "event": "llm.call",
                "node": node,
                "model": response.model,
                "attempt": attempt,
                "prompt_tokens": response.prompt_tokens,
                "completion_tokens": response.completion_tokens,
                "latency_ms": response.latency_ms
                or int((time.perf_counter() - started) * 1000),
            },
        )
        try:
            data = parse_json_content(response.content)
            if schema is not None:
                data = schema.model_validate(data).model_dump(mode="json")
            return data
        except ValidationError as exc:
            last_error = f"字段校验失败：{exc.errors()[:2]}"
        except LLMFormatError as exc:
            last_error = str(exc)
        logger.warning(
            "llm.format_error",
            extra={"event": "llm.format_error", "node": node, "detail": last_error[:200]},
        )
    raise LLMFormatError(f"节点 {node} 连续 {retries + 1} 次输出不合法：{last_error}")
