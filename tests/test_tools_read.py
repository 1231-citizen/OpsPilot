"""只读工具：服务状态 / 日志 / 接口健康。"""

from __future__ import annotations

from datetime import timedelta

from app.core.clock import to_iso
from app.tools.context import ToolContext
from app.tools.mock_env import MockEnvironment


async def test_service_status_ok(registry, tool_ctx: ToolContext) -> None:
    result = await registry.invoke("check_service_status", {"service": "order-service"}, tool_ctx)
    assert result.ok is True
    assert result.data["cpu"] == 42
    assert result.data["healthy"] is True
    assert "order-service" in result.summary
    assert result.latency_ms >= 0


async def test_service_status_unknown_service(registry, tool_ctx: ToolContext) -> None:
    result = await registry.invoke("check_service_status", {"service": "mysql"}, tool_ctx)
    assert result.ok is False
    assert result.error.code.value == "INVALID_ARGUMENT"
    assert "gateway" in result.error.details["valid_services"]


async def test_logs_filter_by_keyword(registry, tool_ctx: ToolContext) -> None:
    result = await registry.invoke(
        "query_service_logs", {"service": "order-service", "keyword": "payment"}, tool_ctx
    )
    assert result.ok is True
    assert result.data["total_matched"] >= 3
    assert all("payment" in item["message"].lower() for item in result.data["entries"])


async def test_logs_limit_and_truncation(registry, tool_ctx: ToolContext) -> None:
    result = await registry.invoke(
        "query_service_logs", {"service": "order-service", "limit": 2}, tool_ctx
    )
    assert result.data["total_matched"] == 7
    assert len(result.data["entries"]) == 2
    assert result.truncated is True
    # 返回的是"最新"的：按时间倒序
    timestamps = [item["ts"] for item in result.data["entries"]]
    assert timestamps == sorted(timestamps, reverse=True)


async def test_logs_time_window(registry, mock_env: MockEnvironment, tool_ctx: ToolContext) -> None:
    start = to_iso(mock_env.now() - timedelta(seconds=100))
    result = await registry.invoke(
        "query_service_logs",
        {"service": "order-service", "start": start},
        tool_ctx,
    )
    assert result.ok is True
    assert result.data["total_matched"] == 2  # offset 40 / 55 两条


async def test_logs_reject_bad_time(registry, tool_ctx: ToolContext) -> None:
    result = await registry.invoke(
        "query_service_logs", {"service": "order-service", "start": "昨天下午"}, tool_ctx
    )
    assert result.ok is False
    assert result.error.code.value == "INVALID_ARGUMENT"
    assert "ISO8601" in result.error.message


async def test_api_health_single_endpoint(registry, tool_ctx: ToolContext) -> None:
    result = await registry.invoke(
        "check_api_health",
        {"service": "order-service", "endpoint": "/api/v1/orders"},
        tool_ctx,
    )
    assert result.data["endpoints"][0]["status"] == 503
    assert "503" in result.summary


async def test_api_health_all_endpoints(registry, tool_ctx: ToolContext) -> None:
    result = await registry.invoke("check_api_health", {"service": "order-service"}, tool_ctx)
    assert len(result.data["endpoints"]) == 2
    assert "最差" in result.summary


async def test_api_health_unknown_endpoint(registry, tool_ctx: ToolContext) -> None:
    result = await registry.invoke(
        "check_api_health", {"service": "order-service", "endpoint": "/nope"}, tool_ctx
    )
    assert result.ok is False
    assert result.error.code.value == "NOT_FOUND"
    assert "/api/v1/orders" in result.error.details["valid_endpoints"]


async def test_api_health_service_without_metrics(registry, tool_ctx: ToolContext) -> None:
    result = await registry.invoke("check_api_health", {"service": "inventory-service"}, tool_ctx)
    assert result.ok is False
    assert result.error.code.value == "NOT_FOUND"
