"""应用入口。

启动顺序（顺序很重要）：
1. 读配置（非法配置在这里 fail-fast）；
2. 配日志（后面所有日志才有统一格式）；
3. 建 DB 对象（SQLite 会顺手建 data/ 目录）；
4. lifespan 里建表 —— 建表放 lifespan 而不是 import 期，
   是为了让 `--reload` 热重载和测试都能拿到干净的启动路径。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from app.api.errors import register_exception_handlers
from app.api.health import router as health_router
from app.api.middleware import RequestContextMiddleware
from app.api.v1.router import router as v1_router
from app.core.config import Settings, ensure_data_dir, get_settings
from app.core.console import ensure_utf8_console
from app.core.logging import configure_logging, get_logger
from app.db.session import Database
from app.services.agent_runner import AgentRunner

logger = get_logger(__name__)

DESCRIPTION = """
OpsPilot —— 基于大语言模型的智能运维与故障排查 Agent。

提交一句故障描述，Agent 会自主制定排查计划、调用模拟运维工具、
根据返回结果动态调整下一步，并在需要重启服务时暂停等待人工审批。
"""


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    ensure_utf8_console()
    configure_logging(cfg.log_level, cfg.log_format)
    ensure_data_dir()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db: Database = app.state.db
        await db.create_all()
        runner = AgentRunner(db, cfg)
        app.state.runner = runner
        recovered = await runner.recover_interrupted()
        logger.info(
            "app.startup",
            extra={
                "event": "app.startup",
                "version": cfg.app_version,
                "env": cfg.app_env,
                "recovered_tasks": recovered,
            },
        )
        try:
            yield
        finally:
            for job in list(runner._jobs.values()):
                job.cancel()
            await db.dispose()
            logger.info("app.shutdown", extra={"event": "app.shutdown"})

    application = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        description=DESCRIPTION,
        lifespan=lifespan,
    )
    application.state.settings = cfg
    application.state.db = Database(cfg.database_url)

    application.add_middleware(RequestContextMiddleware)
    register_exception_handlers(application)

    application.include_router(health_router)
    application.include_router(v1_router, prefix="/api/v1")

    @application.get("/", include_in_schema=False)
    async def _root() -> RedirectResponse:
        return RedirectResponse(url="/docs")

    return application


app = create_app()
