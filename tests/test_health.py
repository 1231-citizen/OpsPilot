from __future__ import annotations

import pytest
from httpx import AsyncClient


async def test_healthz_ok(client: AsyncClient) -> None:
    resp = await client.get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert body["env"] == "test"
    assert body["app"] == "OpsPilot"


async def test_healthz_returns_request_id(client: AsyncClient) -> None:
    resp = await client.get("/healthz")
    assert resp.headers["X-Request-ID"].startswith("req_")


async def test_request_id_is_propagated(client: AsyncClient) -> None:
    resp = await client.get("/healthz", headers={"X-Request-ID": "req_from_gateway"})
    assert resp.headers["X-Request-ID"] == "req_from_gateway"


async def test_meta_exposes_limits(client: AsyncClient) -> None:
    resp = await client.get("/api/v1/meta")
    assert resp.status_code == 200
    body = resp.json()
    assert body["llm_provider"] == "mock"
    assert body["limits"]["agent_max_steps"] == 12


async def test_openapi_is_generated(client: AsyncClient) -> None:
    resp = await client.get("/openapi.json")
    assert resp.status_code == 200
    paths = resp.json()["paths"]
    assert "/healthz" in paths
    assert "/api/v1/meta" in paths


@pytest.mark.parametrize("path", ["/docs", "/"])
async def test_docs_and_root(client: AsyncClient, path: str) -> None:
    resp = await client.get(path, follow_redirects=False)
    assert resp.status_code in (200, 307)
