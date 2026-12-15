"""异常 → HTTP 契约的测试。

价值：这是后面所有业务接口的"错误格式地基"，
一旦这里变了，前端和测试都要跟着改，所以必须锁死。
"""

from __future__ import annotations

from httpx import AsyncClient
from pydantic import BaseModel

from app.core.exceptions import ConflictError, NotFoundError


async def test_app_error_envelope(app, client: AsyncClient) -> None:
    @app.get("/_test/not-found")
    async def _not_found() -> None:
        raise NotFoundError("查无此任务", details={"task_id": "01JTEST"})

    resp = await client.get("/_test/not-found")
    assert resp.status_code == 404
    error = resp.json()["error"]
    assert error["code"] == "NOT_FOUND"
    assert error["message"] == "查无此任务"
    assert error["details"] == {"task_id": "01JTEST"}
    assert error["request_id"]


async def test_conflict_error_status(app, client: AsyncClient) -> None:
    @app.post("/_test/conflict")
    async def _conflict() -> None:
        raise ConflictError("该任务没有待审批操作")

    resp = await client.post("/_test/conflict")
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "CONFLICT"


async def test_validation_error_is_422(app, client: AsyncClient) -> None:
    class Payload(BaseModel):
        query: str

    @app.post("/_test/echo")
    async def _echo(payload: Payload) -> dict[str, str]:
        return {"query": payload.query}

    resp = await client.post("/_test/echo", json={"wrong": 1})
    assert resp.status_code == 422
    error = resp.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["details"]["errors"]
    assert "query" in str(error["details"]["errors"][0]["loc"])


async def test_unhandled_exception_is_500_without_traceback(app, client: AsyncClient) -> None:
    @app.get("/_test/explode")
    async def _explode() -> None:
        raise RuntimeError("数据库密码是 test-xxx")  # 敏感信息不能出现在响应里

    resp = await client.get("/_test/explode")
    assert resp.status_code == 500
    body = resp.text
    assert "test-xxx" not in body
    assert "RuntimeError" not in body
    assert resp.json()["error"]["code"] == "INTERNAL_ERROR"
