"""健康检查。

`/healthz` 放在根路径而不是 /api/v1：
容器探针、负载均衡、`docker compose healthcheck` 都按约定打这个路径。
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.core.clock import now_iso
from app.schemas.common import HealthResponse

router = APIRouter(tags=["system"])


@router.get(
    "/healthz",
    response_model=HealthResponse,
    summary="健康检查（含数据库连通性）",
    responses={503: {"description": "数据库不可用"}},
)
async def healthz(request: Request) -> HealthResponse | JSONResponse:
    db = request.app.state.db
    cfg = request.app.state.settings
    db_ok = await db.ping()

    body = HealthResponse(
        status="ok" if db_ok else "degraded",
        app=cfg.app_name,
        version=cfg.app_version,
        env=cfg.app_env,
        db="ok" if db_ok else "error",
        time=now_iso(),
    )
    if not db_ok:
        return JSONResponse(status_code=503, content=body.model_dump())
    return body
