"""pytest 公共夹具。

关键设计：**每个用例一个独立 SQLite 文件**（tmp_path 下），
用 `app.router.lifespan_context` 手动跑生命周期，
这样 httpx 的 ASGITransport 也能完整走一遍 startup / shutdown。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.tools import build_default_registry
from app.tools.context import ToolContext
from app.tools.mock_env import MockEnvironment
from app.tools.stores import InMemoryIncidentStore


class FakeClock:
    """可推进的假时钟：重启窗口 3 秒，测试里瞬间跳过。"""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 12, 13, 8, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)


@pytest.fixture
def settings(tmp_path) -> Settings:
    # _env_file=None + 显式 mock：测试绝不读用户 .env，也绝不打真实模型
    return Settings(
        _env_file=None,
        llm_provider="mock",
        app_env="test",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'test.sqlite').as_posix()}",
        checkpoint_db_url=(tmp_path / "checkpoints.sqlite").as_posix(),
        log_level="WARNING",
        log_format="console",
    )


@pytest_asyncio.fixture
async def app(settings: Settings):
    from app.main import create_app

    application = create_app(settings)
    # raise_app_exceptions=False：让 500 走真实的异常处理链路，而不是在测试里直接抛
    async with application.router.lifespan_context(application):
        yield application


@pytest_asyncio.fixture
async def client(app):
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        yield async_client


# ---------------- 工具系统 ----------------
@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def mock_env(clock: FakeClock) -> MockEnvironment:
    return MockEnvironment("s1_api_error", clock=clock)


@pytest.fixture
def registry():
    return build_default_registry()


@pytest.fixture
def tool_ctx(mock_env: MockEnvironment) -> ToolContext:
    return ToolContext(env=mock_env, incidents=InMemoryIncidentStore())
