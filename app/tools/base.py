"""工具契约：所有工具必须长成同一个样子。

设计要点：
- `args_model` 是**唯一事实源**：既做运行时校验，又生成给 LLM 的 function schema；
- `run()` 只写业务，不处理超时/异常/审批——这些在 registry 里统一做；
- 失败也用 `ToolResult` 返回（`ok=False` + `error`），不让异常穿透到 Agent。
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import BaseModel, Field

from app.core.enums import RiskLevel

if TYPE_CHECKING:  # 避免运行时循环导入
    from app.tools.context import ToolContext


class ToolErrorCode(StrEnum):
    INVALID_ARGUMENT = "INVALID_ARGUMENT"  # 模型可自我修正
    NOT_FOUND = "NOT_FOUND"  # 对象不存在，需换对象
    CONFLICT = "CONFLICT"  # 状态冲突（如正在重启又重启）
    UPSTREAM_TIMEOUT = "UPSTREAM_TIMEOUT"  # 可重试一次
    REJECTED = "REJECTED"  # 被策略/审批拒绝
    INTERNAL = "INTERNAL"  # 工具内部 bug，不可重试


class ToolError(BaseModel):
    code: ToolErrorCode
    message: str
    retryable: bool = False
    details: dict[str, Any] | None = None


class ToolResult(BaseModel):
    """工具的统一返回信封。LLM 看 summary，报告看 data。"""

    ok: bool
    tool: str
    tool_call_id: str
    summary: str
    data: dict[str, Any] | None = None
    error: ToolError | None = None
    latency_ms: int = 0
    truncated: bool = False
    risk_level: RiskLevel = RiskLevel.SAFE

    def to_observation(self, max_data_chars: int = 1500) -> dict[str, Any]:
        """压成给 LLM 看的一小段，防止日志把上下文撑爆。"""
        payload: dict[str, Any] = {
            "tool": self.tool,
            "ok": self.ok,
            "summary": self.summary,
            "tool_call_id": self.tool_call_id,
        }
        if self.data:
            text = json.dumps(self.data, ensure_ascii=False, default=str)
            if len(text) > max_data_chars:
                payload["data_preview"] = text[:max_data_chars]
                payload["truncated"] = True
            else:
                payload["data"] = self.data
        if self.error:
            payload["error"] = self.error.model_dump(mode="json")
        return payload


@dataclass(slots=True)
class ToolOutput:
    """工具的真实产出（registry 负责包装成 ToolResult）。"""

    summary: str
    data: dict[str, Any]
    truncated: bool = False


class ToolInvokeError(Exception):
    """工具主动抛出的"预期内错误"，由 registry 转成错误信封。"""

    def __init__(
        self,
        code: ToolErrorCode,
        message: str,
        *,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details


_SCHEMA_HINTS = frozenset(
    {
        "type",
        "properties",
        "items",
        "enum",
        "anyOf",
        "oneOf",
        "allOf",
        "$ref",
        "additionalProperties",
        "required",
        "default",
        "format",
    }
)


def strip_titles(node: Any) -> Any:
    """去掉 JSON Schema 里的 `title` **元数据**，但保留名叫 `title` 的**业务字段**。

    两者的区别在位置：元数据 title 出现在「schema 节点」里（与 `type` / `properties` 同级，
    值是 `"Title"` 这种给人看的标签）；业务字段 title 出现在「properties 映射」里，它的键是
    字段名，值本身又是一个 schema 节点。

    旧实现无条件 `node.pop("title", None)`，递归到 properties 层时把 `create_incident` 的
    title 参数删了，而 `required` 里仍留着它 —— 模型照 schema 传参必然 INVALID_ARGUMENT，
    等于该工具对真实模型结构性不可调用（mock 替身直接给 args，所以测试发现不了）。
    """
    if isinstance(node, dict):
        props = node.get("properties")
        if isinstance(props, dict):
            # properties 的键是字段名，绝不能当元数据删；只递归检查每个字段的 schema。
            node["properties"] = {key: strip_titles(value) for key, value in props.items()}
        if isinstance(props, dict) or any(key in node for key in _SCHEMA_HINTS):
            # 只有 schema 节点上的 title 才是元数据。
            node.pop("title", None)
        for key, value in list(node.items()):
            if key == "properties":
                continue
            strip_titles(value)
    elif isinstance(node, list):
        for item in node:
            strip_titles(item)
    return node


def inline_refs(node: Any, defs: dict[str, Any]) -> Any:
    """把 `$ref: #/$defs/Xxx` 就地展开成真实 schema。

    Pydantic 生成的是「带 $defs 的合法 JSON Schema」，但多数模型厂商的
    function calling 实现**不会**解析 $ref，枚举会直接丢掉。
    所以发给模型前必须内联——这是踩过的坑，不是洁癖。
    """
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            name = ref.rsplit("/", 1)[-1]
            target = defs.get(name, {})
            merged = inline_refs(target, defs)
            if isinstance(merged, dict):
                merged.update({k: inline_refs(v, defs) for k, v in node.items() if k != "$ref"})
                return merged
            return merged
        return {k: inline_refs(v, defs) for k, v in node.items() if k != "$defs"}
    if isinstance(node, list):
        return [inline_refs(item, defs) for item in node]
    return node


def parameters_schema(model: type[BaseModel]) -> dict[str, Any]:
    raw = model.model_json_schema()
    resolved = inline_refs(raw, raw.get("$defs", {}))
    assert isinstance(resolved, dict)
    return strip_titles(resolved)


class BaseTool(ABC):
    name: ClassVar[str] = ""
    description: ClassVar[str] = ""
    args_model: ClassVar[type[BaseModel]] = BaseModel
    risk_level: ClassVar[RiskLevel] = RiskLevel.SAFE
    timeout_s: ClassVar[float] = 5.0
    requires_approval: ClassVar[bool] = False

    def schema(self) -> dict[str, Any]:
        """OpenAI 兼容的 function schema。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": parameters_schema(self.args_model),
            },
        }

    def describe(self) -> dict[str, Any]:
        """给人看的元信息（/tools 接口与 cli tools 用）。"""
        return {
            "name": self.name,
            "description": self.description,
            "risk_level": self.risk_level.value,
            "requires_approval": self.requires_approval,
            "timeout_s": self.timeout_s,
            "parameters": parameters_schema(self.args_model),
        }

    @abstractmethod
    async def run(self, args: Any, ctx: ToolContext) -> ToolOutput:
        """执行业务逻辑。失败请抛 ToolInvokeError，其它异常会被兜底成 INTERNAL。"""
        raise NotImplementedError


class EmptyArgs(BaseModel):
    pass


class PaginationArgs(BaseModel):
    limit: int = Field(default=20, ge=1, le=50, description="返回条数上限（1-50）")
