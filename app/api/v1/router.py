"""v1 路由注册。

`/healthz` 与 `/meta` 之外，这里挂业务接口：
agent/run、tasks、approvals、tools。
"""

from fastapi import APIRouter

from app.api.v1.endpoints import agent, approvals, meta, tasks, tools

router = APIRouter()
router.include_router(meta.router)
router.include_router(agent.router)
router.include_router(tasks.router)
router.include_router(approvals.router)
router.include_router(tools.router)
