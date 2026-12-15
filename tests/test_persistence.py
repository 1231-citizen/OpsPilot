"""P5：任务持久化、执行轨迹、审批与跨实例恢复。

这些用例是"真的落库"的验证：任务状态、工具调用、事件、审批、
报告都必须能从 SQLite 里读回来，而不是只存在于内存 state。
"""

from __future__ import annotations

import pytest
import pytest_asyncio

from app.core.clock import now_iso, parse_iso
from app.core.config import Settings
from app.core.enums import TaskStatus
from app.core.exceptions import ConflictError
from app.db.session import Database
from app.models import Approval
from app.repositories import approval_repo, tool_call_repo
from app.services.agent_runner import AgentRunner
from app.services.approval_service import decide
from app.services.task_service import create_task, get_task, list_tasks, set_status


@pytest.fixture
def p5_settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        log_level="WARNING",
        log_format="console",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'p5.sqlite').as_posix()}",
        checkpoint_db_url=(tmp_path / "checkpoints.sqlite").as_posix(),
    )


@pytest_asyncio.fixture
async def db(p5_settings: Settings):
    database = Database(p5_settings.database_url)
    await database.create_all()
    yield database
    await database.dispose()


@pytest_asyncio.fixture
async def runner(db: Database, p5_settings: Settings) -> AgentRunner:
    return AgentRunner(db, p5_settings)


async def _run_to_interrupt(db: Database, runner: AgentRunner, query: str) -> str:
    task = await create_task(db, query=query, scenario="s3_unhealthy")
    snapshot = await runner.run_task(task.id)
    assert snapshot["task"]["status"] == TaskStatus.WAITING_APPROVAL
    return task.id


async def test_full_lifecycle_with_cross_instance_resume(
    db: Database, runner: AgentRunner, p5_settings: Settings
) -> None:
    task_id = await _run_to_interrupt(db, runner, "order-service 无法访问了")

    snapshot = await runner.snapshot(task_id)
    assert snapshot["pending_approval"]["tool"] == "restart_service"
    assert snapshot["task"]["tool_calls_used"] == 3
    # understand 的结果要落到任务行上，而不是只在 state 里
    assert snapshot["task"]["service"] == "order-service"
    assert snapshot["task"]["fault_type"] == "UNAVAILABLE"

    decision = await decide(db, task_id=task_id, approved=True, comment="同意重启")
    # 换一个 Runner 实例（等价于换进程）：状态必须从 checkpoint 恢复
    fresh_runner = AgentRunner(db, p5_settings)
    resumed = await fresh_runner.run_task(task_id, resume=decision.resume)

    assert resumed["task"]["status"] == TaskStatus.COMPLETED
    assert resumed["report"]["status"] in {"mitigated", "resolved"}
    assert "order-service" in resumed["report"]["root_cause"]

    async with db.session() as session:
        calls = await tool_call_repo.list_by_task(session, task_id)
    tools = [call.tool for call in calls]
    assert tools[:3] == ["check_service_status", "check_api_health", "query_service_logs"]
    assert "restart_service" in tools
    # 动作 → 验证：重启后必须再查一次
    assert tools[-1] == "check_service_status"
    assert all(call.status == "success" for call in calls)


async def test_rejection_skips_dangerous_tool(db: Database, runner: AgentRunner) -> None:
    task_id = await _run_to_interrupt(db, runner, "order-service 无法访问了")
    decision = await decide(db, task_id=task_id, approved=False, comment="先别动线上")
    resumed = await runner.run_task(task_id, resume=decision.resume)

    assert resumed["task"]["status"] == TaskStatus.COMPLETED
    async with db.session() as session:
        calls = await tool_call_repo.list_by_task(session, task_id)
        approvals = await approval_repo.list_by_task(session, task_id)
    assert "restart_service" not in [call.tool for call in calls]
    assert approvals[-1].status == "rejected"
    assert approvals[-1].comment == "先别动线上"


async def test_second_approve_conflicts(db: Database, runner: AgentRunner) -> None:
    task_id = await _run_to_interrupt(db, runner, "order-service 无法访问了")
    await decide(db, task_id=task_id, approved=True, comment="ok")
    with pytest.raises(ConflictError):
        await decide(db, task_id=task_id, approved=True, comment="重复点击")


async def test_expired_approval_is_swept(db: Database, runner: AgentRunner) -> None:
    task_id = await _run_to_interrupt(db, runner, "order-service 无法访问了")

    async with db.session() as session:
        pending = await approval_repo.get_pending(session, task_id)
        assert pending is not None
        row = await session.get(Approval, pending.id)
        assert row is not None
        row.expires_at = "2020-01-01T00:00:00.000Z"
        await session.commit()

    swept = await runner.expire_stale_approvals()
    assert swept == 1

    snapshot = await runner.snapshot(task_id)
    assert snapshot["task"]["status"] == TaskStatus.COMPLETED
    async with db.session() as session:
        approvals = await approval_repo.list_by_task(session, task_id)
        calls = await tool_call_repo.list_by_task(session, task_id)
    assert approvals[-1].status == "expired"
    assert "restart_service" not in [call.tool for call in calls]


async def test_recover_marks_running_as_interrupted(db: Database, runner: AgentRunner) -> None:
    task = await create_task(db, query="订单服务超时", scenario="s1_api_error")
    await set_status(db, task.id, TaskStatus.RUNNING)

    count = await runner.recover_interrupted()
    assert count >= 1
    recovered = await get_task(db, task.id)
    assert recovered.status == TaskStatus.INTERRUPTED


async def test_task_listing_and_events(db: Database, runner: AgentRunner) -> None:
    first = await create_task(db, query="订单服务超时", scenario="s1_api_error")
    await runner.run_task(first.id)
    second = await create_task(db, query="order-service 挂了", scenario="s3_unhealthy")

    tasks = await list_tasks(db)
    assert {task.id for task in tasks} == {first.id, second.id}

    async with db.session() as session:
        from app.repositories import event_repo

        events = await event_repo.list_events(session, first.id, limit=100)
    types = {event.event_type for event in events}
    assert {"task.started", "node.end", "tool.result", "decision", "task.completed"} <= types
    # 事件按 id 单调递增，可直接做游标分页
    ids = [event.id for event in events]
    assert ids == sorted(ids)


async def test_idempotency_key_reuses_task(db: Database) -> None:
    first = await create_task(db, query="订单服务超时", idempotency_key="demo-001")
    second = await create_task(db, query="订单服务超时", idempotency_key="demo-001")
    assert first.id == second.id


def test_iso_time_ordering() -> None:
    """审批过期判断依赖字符串比较：ISO8601 UTC 必须字典序 == 时间序。"""
    assert parse_iso("2020-01-01T00:00:00.000Z") < parse_iso(now_iso())
