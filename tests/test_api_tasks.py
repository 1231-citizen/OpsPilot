"""P6：HTTP API 端到端测试。

覆盖异步任务模型（202 + 轮询）、报告就绪语义（409）、审批恢复、
日志游标分页、历史列表、幂等与 404。
"""

from __future__ import annotations

import asyncio
import time

from httpx import AsyncClient

TERMINAL = {"COMPLETED", "FAILED", "TIMEOUT", "CANCELLED"}


async def _wait_for(
    client: AsyncClient, task_id: str, statuses: set[str], timeout: float = 15.0
) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        response = await client.get(f"/api/v1/tasks/{task_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["task"]["status"] in statuses:
            return last
        await asyncio.sleep(0.05)
    raise AssertionError(f"等待状态 {statuses} 超时，最后一次：{last['task']['status']}")


async def _start(client: AsyncClient, query: str, scenario: str) -> str:
    response = await client.post(
        "/api/v1/agent/run", json={"query": query, "scenario": scenario}
    )
    assert response.status_code == 202, response.text
    return response.json()["task_id"]


async def test_run_task_returns_202_and_completes(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/agent/run",
        json={"query": "订单服务最近请求经常超时", "scenario": "s1_api_error"},
    )
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "PENDING"
    assert body["links"]["report"].endswith("/report")

    detail = await _wait_for(client, body["task_id"], TERMINAL)
    assert detail["task"]["status"] == "COMPLETED"
    assert detail["task"]["tool_calls_used"] >= 5  # 含依赖探测
    assert "DOWNSTREAM_TIMEOUT" in detail["report"]["root_cause"]

    report = await client.get(f"/api/v1/tasks/{body['task_id']}/report")
    assert report.status_code == 200
    assert report.json()["confidence"] >= 0.6


async def test_report_before_ready_is_409(client: AsyncClient) -> None:
    task_id = await _start(client, "order-service 无法访问了", "s3_unhealthy")
    await _wait_for(client, task_id, {"WAITING_APPROVAL"})

    response = await client.get(f"/api/v1/tasks/{task_id}/report")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "REPORT_NOT_READY"


async def test_approve_resumes_task(client: AsyncClient) -> None:
    task_id = await _start(client, "order-service 无法访问了", "s3_unhealthy")
    detail = await _wait_for(client, task_id, {"WAITING_APPROVAL"})
    pending = detail["pending_approval"]
    assert pending is not None
    assert pending["tool"] == "restart_service"
    assert pending["status"] == "pending"

    approve = await client.post(
        f"/api/v1/tasks/{task_id}/approve", json={"comment": "同意", "decided_by": "oncall"}
    )
    assert approve.status_code == 200
    assert approve.json()["decision"] == "approved"

    done = await _wait_for(client, task_id, TERMINAL)
    assert done["task"]["status"] == "COMPLETED"
    assert done["pending_approval"] is None
    assert "下发重启" in str(done["report"]["actions_taken"])
    assert done["report"]["status"] in {"mitigated", "resolved"}


async def test_reject_completes_without_executing(client: AsyncClient) -> None:
    task_id = await _start(client, "order-service 无法访问了", "s3_unhealthy")
    await _wait_for(client, task_id, {"WAITING_APPROVAL"})

    reject = await client.post(
        f"/api/v1/tasks/{task_id}/reject", json={"comment": "先别动线上"}
    )
    assert reject.status_code == 200
    assert reject.json()["decision"] == "rejected"

    done = await _wait_for(client, task_id, TERMINAL)
    assert done["task"]["status"] == "COMPLETED"
    assert done["report"]["status"] == "unresolved"
    assert done["report"]["actions_taken"] == []
    assert any("人工拒绝" in item for item in done["report"]["uncertainties"])


async def test_approve_without_pending_is_409(client: AsyncClient) -> None:
    task_id = await _start(client, "订单服务最近请求经常超时", "s1_api_error")
    await _wait_for(client, task_id, TERMINAL)
    response = await client.post(f"/api/v1/tasks/{task_id}/approve", json={})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "APPROVAL_NOT_PENDING"


async def test_logs_cursor_pagination(client: AsyncClient) -> None:
    task_id = await _start(client, "订单服务最近请求经常超时", "s1_api_error")
    await _wait_for(client, task_id, TERMINAL)

    first = await client.get(f"/api/v1/tasks/{task_id}/logs", params={"limit": 5})
    assert first.status_code == 200
    page1 = first.json()
    assert len(page1["items"]) == 5
    assert page1["next_after_id"] == page1["items"][-1]["id"]

    second = await client.get(
        f"/api/v1/tasks/{task_id}/logs",
        params={"after_id": page1["next_after_id"], "limit": 5},
    )
    page2 = second.json()
    assert page2["items"]
    assert all(item["id"] > page1["next_after_id"] for item in page2["items"])
    # 游标分页不重复、不遗漏
    first_ids = {item["id"] for item in page1["items"]}
    assert not first_ids & {item["id"] for item in page2["items"]}


async def test_list_tasks_with_status_filter(client: AsyncClient) -> None:
    task_id = await _start(client, "订单服务最近请求经常超时", "s1_api_error")
    await _wait_for(client, task_id, TERMINAL)

    response = await client.get("/api/v1/tasks", params={"limit": 10})
    assert response.status_code == 200
    assert any(item["task_id"] == task_id for item in response.json()["items"])

    filtered = await client.get("/api/v1/tasks", params={"status": "COMPLETED"})
    assert all(item["status"] == "COMPLETED" for item in filtered.json()["items"])


async def test_unknown_task_returns_404(client: AsyncClient) -> None:
    for path in (
        "/api/v1/tasks/01NOTEXIST",
        "/api/v1/tasks/01NOTEXIST/report",
        "/api/v1/tasks/01NOTEXIST/logs",
    ):
        response = await client.get(path)
        assert response.status_code == 404, path
        assert response.json()["error"]["code"] == "NOT_FOUND"


async def test_idempotency_key_returns_same_task(client: AsyncClient) -> None:
    payload = {
        "query": "订单服务最近请求经常超时",
        "scenario": "s1_api_error",
        "idempotency_key": "demo-abc",
    }
    first = await client.post("/api/v1/agent/run", json=payload)
    second = await client.post("/api/v1/agent/run", json=payload)
    assert first.json()["task_id"] == second.json()["task_id"]


async def test_tools_endpoint_lists_schemas(client: AsyncClient) -> None:
    response = await client.get("/api/v1/tools")
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 6
    restart = next(item for item in items if item["name"] == "restart_service")
    assert restart["requires_approval"] is True
    assert restart["risk_level"] == "destructive"


async def test_validation_error_on_empty_query(client: AsyncClient) -> None:
    response = await client.post("/api/v1/agent/run", json={"query": ""})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
