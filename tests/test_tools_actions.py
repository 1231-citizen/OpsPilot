"""归因、建单、重启（含审批闸门与"动作 → 验证"闭环）。"""

from __future__ import annotations

from app.tools.context import ApprovalGrant, ToolContext
from app.tools.mock_env import MockEnvironment


async def test_analyze_oom(registry, mock_env: MockEnvironment, tool_ctx: ToolContext) -> None:
    mock_env.reset("s2_oom")
    result = await registry.invoke("analyze_error", {"service": "order-service"}, tool_ctx)
    assert result.ok is True
    assert result.data["category"] == "OOM"
    assert result.data["fault_type"] == "RESOURCE_PRESSURE"
    assert result.data["confidence"] >= 0.8
    assert result.data["source"] == "rule"


async def test_analyze_connection_pool(registry, tool_ctx: ToolContext) -> None:
    result = await registry.invoke("analyze_error", {"service": "payment-service"}, tool_ctx)
    assert result.data["category"] == "CONNECTION_POOL"


async def test_analyze_unknown_text(
    registry, mock_env: MockEnvironment, tool_ctx: ToolContext
) -> None:
    mock_env.reset("s3_unhealthy")
    result = await registry.invoke("analyze_error", {"service": "order-service"}, tool_ctx)
    assert result.data["category"] == "UNKNOWN"
    assert result.data["confidence"] == 0.2


async def test_analyze_without_any_source(registry, tool_ctx: ToolContext) -> None:
    result = await registry.invoke("analyze_error", {}, tool_ctx)
    assert result.ok is False
    assert result.error.code.value == "INVALID_ARGUMENT"


async def test_analyze_service_without_error_logs(registry, tool_ctx: ToolContext) -> None:
    result = await registry.invoke("analyze_error", {"service": "user-service"}, tool_ctx)
    assert result.ok is True
    assert result.data["category"] == "INSUFFICIENT_EVIDENCE"


async def test_analyze_explicit_text(registry, tool_ctx: ToolContext) -> None:
    result = await registry.invoke(
        "analyze_error",
        {"error_text": "curl: (7) Failed to connect: connection refused"},
        tool_ctx,
    )
    assert result.data["category"] == "CONNECTION_REFUSED"


async def test_create_incident(registry, tool_ctx: ToolContext) -> None:
    result = await registry.invoke(
        "create_incident",
        {
            "title": "订单接口 503 大面积失败",
            "severity": "P1",
            "scope": "订单下单链路，全部用户",
            "description": "payment-service 连接池耗尽导致 order-service 调用超时",
            "service": "order-service",
        },
        tool_ctx,
    )
    assert result.ok is True
    assert result.data["code"].startswith("INC-")
    assert result.data["severity"] == "P1"
    assert result.data["status"] == "open"
    assert len(await tool_ctx.incidents.list_recent()) == 1


async def test_create_incident_rejects_bad_severity(registry, tool_ctx: ToolContext) -> None:
    result = await registry.invoke(
        "create_incident",
        {
            "title": "订单接口失败",
            "severity": "紧急",
            "scope": "订单链路",
            "description": "描述足够长的一句话",
        },
        tool_ctx,
    )
    assert result.ok is False
    assert result.error.code.value == "INVALID_ARGUMENT"


async def test_restart_refused_without_approval(registry, tool_ctx: ToolContext) -> None:
    result = await registry.invoke(
        "restart_service", {"service": "order-service", "reason": "健康检查连续失败"}, tool_ctx
    )
    assert result.ok is False
    assert result.error.code.value == "REJECTED"
    # 关键断言：环境状态没变，说明"没执行"
    assert tool_ctx.env.service_state("order-service")["state"] == "running"


async def test_restart_executes_with_approval_and_verifies(
    registry, tool_ctx: ToolContext, clock
) -> None:
    payload = {"service": "order-service", "reason": "进程假死，健康检查连续超时"}
    grant = ApprovalGrant(
        approval_id="ap_1",
        tool="restart_service",
        args_fingerprint=registry.fingerprint_for("restart_service", payload),
    )
    result = await registry.invoke(
        "restart_service", payload, tool_ctx.with_approval(grant)
    )
    assert result.ok is True
    assert result.data["current_state"] == "restarting"
    assert result.data["next_step"] == "verify_with_check_service_status"

    # 重启窗口内：状态是 restarting
    status = await registry.invoke(
        "check_service_status", {"service": "order-service"}, tool_ctx
    )
    assert status.data["state"] == "restarting"
    assert status.data["restart_remaining_s"] > 0

    # 窗口结束：running，重启计数 +1（"动作 → 验证"闭环）
    clock.advance(4)
    after = await registry.invoke("check_service_status", {"service": "order-service"}, tool_ctx)
    assert after.data["state"] == "running"
    assert after.data["restarts"] == 1
    assert after.data["healthy"] is True


async def test_restart_conflict_while_restarting(
    registry, tool_ctx: ToolContext
) -> None:
    payload = {"service": "order-service", "reason": "进程假死，健康检查连续超时"}
    grant = ApprovalGrant(
        approval_id="ap_1",
        tool="restart_service",
        args_fingerprint=registry.fingerprint_for("restart_service", payload),
    )
    ctx = tool_ctx.with_approval(grant)
    first = await registry.invoke("restart_service", payload, ctx)
    assert first.ok is True

    second = await registry.invoke("restart_service", payload, ctx)
    assert second.ok is False
    assert second.error.code.value == "CONFLICT"
