"""注册表：schema 生成、参数校验、审批闸门、超时与异常兜底。

这些用例不碰数据库、不碰网络，是"核心逻辑不依赖大模型也能测"的直接体现。
"""

from __future__ import annotations

import asyncio

from app.core.enums import RiskLevel
from app.core.hashing import args_fingerprint
from app.tools.base import (
    BaseTool,
    EmptyArgs,
    ToolErrorCode,
    ToolInvokeError,
    ToolOutput,
    strip_titles,
)
from app.tools.context import ApprovalGrant, ToolContext
from app.tools.registry import ToolRegistry


class _SlowTool(BaseTool):
    name = "slow"
    description = "sleeps"
    args_model = EmptyArgs
    timeout_s = 0.05

    async def run(self, args, ctx):  # type: ignore[no-untyped-def]
        await asyncio.sleep(0.4)
        return ToolOutput("never", {})


class _BoomTool(BaseTool):
    name = "boom"
    description = "raises"
    args_model = EmptyArgs

    async def run(self, args, ctx):  # type: ignore[no-untyped-def]
        raise RuntimeError("kaboom")


class _BusinessErrorTool(BaseTool):
    name = "biz"
    description = "expected error"
    args_model = EmptyArgs

    async def run(self, args, ctx):  # type: ignore[no-untyped-def]
        raise ToolInvokeError(ToolErrorCode.NOT_FOUND, "对象不存在", details={"id": "x"})


class _DangerTool(BaseTool):
    name = "danger"
    description = "needs approval"
    args_model = EmptyArgs
    risk_level = RiskLevel.DESTRUCTIVE
    requires_approval = True

    async def run(self, args, ctx):  # type: ignore[no-untyped-def]
        return ToolOutput("danger done", {"done": True})


def _registry() -> ToolRegistry:
    return ToolRegistry([_SlowTool(), _BoomTool(), _BusinessErrorTool(), _DangerTool()])


def test_schema_matches_openai_function_shape(registry) -> None:
    schemas = registry.openai_schemas()
    assert len(schemas) == 6
    for schema in schemas:
        assert schema["type"] == "function"
        fn = schema["function"]
        assert fn["name"]
        assert fn["description"]
        assert fn["parameters"]["type"] == "object"
        # 根节点上的 title 是元数据，应被剥离（省 prompt）
        assert "title" not in fn["parameters"]
        # required 里的每个字段都必须仍在 properties 里，否则模型照 schema 传参必失败
        params = fn["parameters"]
        assert set(params.get("required", [])) <= set(params.get("properties", {}))


def test_schema_keeps_field_literally_named_title(registry) -> None:
    """回归：strip_titles 曾把 create_incident 的 title 参数删掉而 required 仍保留。"""
    schema = next(
        s for s in registry.openai_schemas() if s["function"]["name"] == "create_incident"
    )
    params = schema["function"]["parameters"]
    assert "title" in params["properties"]
    assert params["properties"]["title"]["description"] == "事件标题，一句话说清现象"
    # 字段自身的 title 元数据仍应被剥掉
    assert "title" not in params["properties"]["title"]


def test_strip_titles_handles_nested_objects() -> None:
    node = {
        "type": "object",
        "title": "Outer",
        "properties": {
            "title": {"type": "string", "title": "Title"},
            "addr": {
                "type": "object",
                "title": "Addr",
                "properties": {
                    "title": {"type": "string", "title": "Title"},
                    "zip": {"type": "string", "title": "Zip"},
                },
            },
        },
    }
    out = strip_titles(node)
    assert "title" not in out
    assert out["properties"]["title"] == {"type": "string"}
    addr = out["properties"]["addr"]
    assert "title" not in addr
    assert set(addr["properties"]) == {"title", "zip"}
    assert addr["properties"]["title"] == {"type": "string"}


def test_real_tool_schema_marks_enum(registry) -> None:
    schema = next(
        s for s in registry.openai_schemas() if s["function"]["name"] == "create_incident"
    )
    severity = schema["function"]["parameters"]["properties"]["severity"]
    assert severity["enum"] == ["P0", "P1", "P2", "P3"]


async def test_unknown_tool_returns_not_found(tool_ctx: ToolContext) -> None:
    result = await _registry().invoke("nope", {}, tool_ctx)
    assert result.ok is False
    assert result.error is not None
    assert result.error.code == ToolErrorCode.NOT_FOUND
    assert "slow" in result.error.details["available_tools"]


async def test_invalid_args_are_structured(tool_ctx: ToolContext, registry) -> None:
    result = await registry.invoke("check_service_status", {"service": 123}, tool_ctx)
    assert result.ok is False
    assert result.error.code == ToolErrorCode.INVALID_ARGUMENT
    assert result.error.details["errors"]


async def test_timeout_is_wrapped(tool_ctx: ToolContext) -> None:
    result = await _registry().invoke("slow", {}, tool_ctx)
    assert result.ok is False
    assert result.error.code == ToolErrorCode.UPSTREAM_TIMEOUT
    assert result.error.retryable is True


async def test_internal_error_is_swallowed(tool_ctx: ToolContext) -> None:
    result = await _registry().invoke("boom", {}, tool_ctx)
    assert result.ok is False
    assert result.error.code == ToolErrorCode.INTERNAL
    assert "kaboom" not in (result.summary or "")


async def test_business_error_keeps_details(tool_ctx: ToolContext) -> None:
    result = await _registry().invoke("biz", {}, tool_ctx)
    assert result.error.code == ToolErrorCode.NOT_FOUND
    assert result.error.details == {"id": "x"}


async def test_destructive_tool_rejected_without_approval(tool_ctx: ToolContext) -> None:
    result = await _registry().invoke("danger", {}, tool_ctx)
    assert result.ok is False
    assert result.error.code == ToolErrorCode.REJECTED
    assert result.error.details["requires_approval"] is True
    assert result.risk_level == RiskLevel.DESTRUCTIVE


async def test_destructive_tool_runs_with_matching_grant(tool_ctx: ToolContext) -> None:
    grant = ApprovalGrant(
        approval_id="ap_test",
        tool="danger",
        args_fingerprint=args_fingerprint("danger", {}),
    )
    result = await _registry().invoke("danger", {}, tool_ctx.with_approval(grant))
    assert result.ok is True
    assert result.data == {"done": True}


async def test_grant_for_other_args_is_rejected(tool_ctx: ToolContext) -> None:
    grant = ApprovalGrant(
        approval_id="ap_test",
        tool="danger",
        args_fingerprint=args_fingerprint("danger", {"service": "another"}),
    )
    result = await _registry().invoke("danger", {}, tool_ctx.with_approval(grant))
    assert result.error.code == ToolErrorCode.REJECTED


async def test_grant_for_other_tool_is_rejected(tool_ctx: ToolContext) -> None:
    grant = ApprovalGrant(
        approval_id="ap_test",
        tool="restart_service",
        args_fingerprint=args_fingerprint("danger", {}),
    )
    result = await _registry().invoke("danger", {}, tool_ctx.with_approval(grant))
    assert result.error.code == ToolErrorCode.REJECTED


def test_fingerprint_ignores_none_and_order() -> None:
    first = args_fingerprint("t", {"a": 1, "b": None, "c": "x"})
    second = args_fingerprint("t", {"c": "x", "a": 1})
    assert first == second


def test_fingerprint_for_validates_and_normalizes(registry) -> None:
    fp_explicit = registry.fingerprint_for("query_service_logs", {"service": "order-service"})
    fp_defaults = registry.fingerprint_for(
        "query_service_logs", {"service": "order-service", "limit": 20}
    )
    assert fp_explicit == fp_defaults
