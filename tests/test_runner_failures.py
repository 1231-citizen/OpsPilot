"""异常路径：超时、未知场景、图构建崩溃。

这三条保证"任务失败也要留下可读记录"，而不是让进程或接口挂掉。
"""

from __future__ import annotations

import pytest
import pytest_asyncio

from app.core.config import Settings
from app.core.enums import TaskStatus
from app.db.session import Database
from app.repositories import event_repo
from app.services.agent_runner import AgentRunner
from app.services.task_service import create_task, get_task


def _settings(tmp_path, **overrides) -> Settings:
    base = {
        "_env_file": None,
        "app_env": "test",
        "log_level": "WARNING",
        "log_format": "console",
        "database_url": f"sqlite+aiosqlite:///{(tmp_path / 'fail.sqlite').as_posix()}",
        "checkpoint_db_url": (tmp_path / "cp.sqlite").as_posix(),
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


@pytest_asyncio.fixture
async def failure_db(tmp_path):
    settings = _settings(tmp_path)
    database = Database(settings.database_url)
    await database.create_all()
    yield database
    await database.dispose()


async def test_task_timeout_is_recorded(tmp_path, failure_db: Database) -> None:
    settings = _settings(tmp_path, agent_task_timeout_s=0.01)
    runner = AgentRunner(failure_db, settings)
    task = await create_task(failure_db, query="订单服务超时", scenario="s1_api_error")

    snapshot = await runner.run_task(task.id)
    assert snapshot["task"]["status"] == TaskStatus.TIMEOUT
    assert snapshot["task"]["error_code"] == "TIMEOUT"

    async with failure_db.session() as session:
        events = await event_repo.list_events(session, task.id, limit=200)
    assert any(event.event_type == "task.failed" for event in events)


async def test_unknown_scenario_falls_back(tmp_path, failure_db: Database) -> None:
    settings = _settings(tmp_path)
    runner = AgentRunner(failure_db, settings)
    task = await create_task(failure_db, query="订单服务超时", scenario="not_a_scenario")

    snapshot = await runner.run_task(task.id)
    assert snapshot["task"]["status"] == TaskStatus.COMPLETED
    assert snapshot["report"] is not None


async def test_graph_crash_marks_task_failed(
    tmp_path, failure_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    runner = AgentRunner(failure_db, settings)

    def _boom(**_kwargs):
        raise RuntimeError("建图失败：模拟依赖损坏")

    monkeypatch.setattr("app.services.agent_runner.build_agent_graph", _boom)
    task = await create_task(failure_db, query="订单服务超时", scenario="s1_api_error")

    snapshot = await runner.run_task(task.id)
    assert snapshot["task"]["status"] == TaskStatus.FAILED
    assert snapshot["task"]["error_code"] == "AGENT_ERROR"
    assert "模拟依赖损坏" in (snapshot["task"]["error_message"] or "")

    stored = await get_task(failure_db, task.id)
    assert stored.status == TaskStatus.FAILED
