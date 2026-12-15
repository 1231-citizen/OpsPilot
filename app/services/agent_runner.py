"""Agent 运行器：把 LangGraph 的一次执行映射成数据库里的任务轨迹。

职责边界：
- 建图（模型 + 工具注册表 + 模拟环境 + checkpointer）；
- 驱动 `astream(stream_mode="updates")`，把每个节点的产出落库（events / tool_calls）；
- 遇到 interrupt → 建审批单 + 任务置 WAITING_APPROVAL；
- 正常结束 → 存报告 + 任务置 COMPLETED；
- 启动对账（残留 RUNNING → INTERRUPTED）与审批超时清扫。

它**不关心 HTTP**：CLI 与 API 都只是它的调用者。
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from app.agent.graph import build_agent_graph
from app.agent.llm import build_llm
from app.agent.llm.base import LLMClient
from app.agent.state import initial_state
from app.core.clock import iso_after, now_iso
from app.core.config import Settings
from app.core.enums import TaskStatus
from app.core.exceptions import NotFoundError
from app.core.ids import new_id, new_ulid
from app.core.logging import get_logger
from app.db.session import Database
from app.models import Task
from app.repositories import (
    approval_repo,
    event_repo,
    report_repo,
    task_repo,
    tool_call_repo,
)
from app.services.events import emit
from app.services.serializers import (
    approval_view,
    report_view,
    task_view,
)
from app.services.task_service import get_task, set_status
from app.tools import build_default_registry
from app.tools.mock_env import MockEnvironment
from app.tools.stores import DbIncidentStore

logger = get_logger(__name__)


class AgentRunner:
    def __init__(
        self,
        db: Database,
        settings: Settings,
        *,
        llm: LLMClient | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.llm = llm or build_llm(settings)
        self.registry = build_default_registry()
        self._semaphore = asyncio.Semaphore(max(1, settings.task_concurrency))
        self._jobs: dict[str, asyncio.Task[Any]] = {}
        self._steps: dict[str, int] = {}
        Path(settings.checkpoint_db_url).expanduser().parent.mkdir(parents=True, exist_ok=True)

    # ---------------- 对外入口 ----------------
    async def run_task(
        self, task_id: str, *, resume: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        async with self._semaphore:
            return await self._run_locked(task_id, resume)

    def submit(self, task_id: str, *, resume: dict[str, Any] | None = None) -> None:
        """坏任务隔离：单个任务失败不影响其它任务，异常只落在自己的记录里。"""
        self._jobs[task_id] = asyncio.create_task(self._run_locked(task_id, resume))

    async def snapshot(self, task_id: str) -> dict[str, Any]:
        async with self.db.session() as session:
            task = await task_repo.get(session, task_id)
            if task is None:
                raise NotFoundError("任务不存在", details={"task_id": task_id})
            report = await report_repo.get_by_task(session, task_id)
            pending = await approval_repo.get_pending(session, task_id)
            return {
                "task": task_view(task),
                "report": report_view(report) if report else None,
                "pending_approval": approval_view(pending) if pending else None,
            }

    # ---------------- 启动对账 / 超时清扫 ----------------
    async def recover_interrupted(self) -> int:
        """进程重启后，残留 RUNNING 的任务无法保证工具副作用未发生，标记待人工确认。"""
        async with self.db.session() as session:
            from sqlalchemy import select

            result = await session.execute(select(Task).where(Task.status == TaskStatus.RUNNING))
            rows = list(result.scalars().all())
            for row in rows:
                await task_repo.update_fields(session, row.id, status=TaskStatus.INTERRUPTED)
            await session.commit()
        if rows:
            logger.warning(
                "runner.recovered",
                extra={"event": "runner.recovered", "count": len(rows)},
            )
        return len(rows)

    async def expire_stale_approvals(self) -> int:
        async with self.db.session() as session:
            task_ids = await approval_repo.expire_stale(session, now_iso())
            for task_id in task_ids:
                await task_repo.update_fields(session, task_id, status=TaskStatus.RUNNING)
            await session.commit()
        for task_id in task_ids:
            await emit(
                self.db,
                task_id=task_id,
                event_type="approval.expired",
                message="审批超时，自动放弃危险操作并继续收口",
                level="WARNING",
            )
            await self.run_task(
                task_id, resume={"approved": False, "comment": "审批超时", "decided_by": "system"}
            )
        return len(task_ids)

    # ---------------- 核心驱动 ----------------
    async def _run_locked(
        self, task_id: str, resume: dict[str, Any] | None
    ) -> dict[str, Any]:
        task = await get_task(self.db, task_id)
        await set_status(
            self.db,
            task_id,
            TaskStatus.RUNNING,
            started_at=task.started_at or now_iso(),
        )
        await emit(
            self.db,
            task_id=task_id,
            event_type="task.started" if resume is None else "task.resumed",
            message="开始排查" if resume is None else "恢复工作流",
            data={"scenario": task.scenario, "query": task.query},
        )

        env = self._make_env(task.scenario)
        try:
            async with AsyncSqliteSaver.from_conn_string(
                self.settings.checkpoint_db_url
            ) as saver:
                graph = build_agent_graph(
                    llm=self.llm,
                    registry=self.registry,
                    env=env,
                    incidents=DbIncidentStore(self.db),
                    checkpointer=saver,
                )
                config = {
                    "configurable": {"thread_id": task_id},
                    "recursion_limit": int(self.settings.agent_max_steps) * 5 + 10,
                }
                payload: Any = (
                    Command(resume=resume)
                    if resume is not None
                    else initial_state(
                        task_id=task_id,
                        user_query=task.query,
                        scenario=task.scenario,
                        max_steps=int(self.settings.agent_max_steps),
                        max_tool_calls=int(self.settings.agent_max_tool_calls),
                    )
                )
                await self._drive(graph, task_id, config, payload)
                snapshot = await graph.aget_state(config)
        except TimeoutError:
            await self._mark_failed(
                task_id, "TIMEOUT", "任务执行超时", status=TaskStatus.TIMEOUT
            )
            return await self.snapshot(task_id)
        except Exception as exc:  # noqa: BLE001 - 兜底到任务记录，不吞掉日志
            logger.exception("agent.run.failed", extra={"event": "agent.run.failed"})
            await self._mark_failed(task_id, "AGENT_ERROR", str(exc)[:500])
            return await self.snapshot(task_id)

        if snapshot.interrupts:
            await self._record_interrupt(task_id, snapshot.values)
            return await self.snapshot(task_id)

        await self._record_finish(task_id, snapshot.values)
        return await self.snapshot(task_id)

    async def _drive(
        self, graph: Any, task_id: str, config: dict[str, Any], payload: Any
    ) -> None:
        last = time.perf_counter()
        async with asyncio.timeout(self.settings.agent_task_timeout_s):
            async for chunk in graph.astream(payload, config, stream_mode="updates"):
                for node, update in chunk.items():
                    if node == "__interrupt__" or not isinstance(update, dict):
                        continue
                    duration = int((time.perf_counter() - last) * 1000)
                    last = time.perf_counter()
                    await self._record_chunk(task_id, node, update, duration)

    # ---------------- 落库细节 ----------------
    async def _record_chunk(
        self, task_id: str, node: str, update: dict[str, Any], duration_ms: int
    ) -> None:
        budget = update.get("budget") or {}
        if budget:
            self._steps[task_id] = int(budget.get("steps_used", 0))
        step_no = int(budget.get("steps_used", self._steps.get(task_id, 0)))

        understanding = update.get("understanding")
        if isinstance(understanding, dict) and understanding.get("service"):
            async with self.db.session() as session:
                await task_repo.update_fields(
                    session,
                    task_id,
                    service=understanding.get("service"),
                    fault_type=understanding.get("fault_type"),
                    severity=understanding.get("severity_hint"),
                )
                await session.commit()

        await emit(
            self.db,
            task_id=task_id,
            event_type="node.end",
            node=node,
            step_no=step_no,
            message=f"{node} 完成",
            data={"keys": sorted(update.keys())},
            duration_ms=duration_ms,
        )

        for observation in update.get("observations", []):
            error = observation.get("error") or {}
            status = "success" if observation.get("ok") else str(error.get("code", "error"))
            async with self.db.session() as session:
                await tool_call_repo.add(
                    session,
                    call_id=str(observation.get("tool_call_id") or new_id("tc")),
                    task_id=task_id,
                    step_no=int(observation.get("step", step_no)),
                    tool=str(observation.get("tool", "unknown")),
                    args=observation.get("args"),
                    status=status,
                    summary=str(observation.get("summary", "")),
                    result=observation.get("data"),
                    error_code=str(error.get("code")) if error else None,
                    latency_ms=int(observation.get("latency_ms", 0) or 0),
                )
                await event_repo.add(
                    session,
                    task_id=task_id,
                    event_type="tool.result",
                    node=node,
                    step_no=step_no,
                    message=str(observation.get("summary", "")),
                    data={
                        "tool": observation.get("tool"),
                        "ok": observation.get("ok"),
                        "status": status,
                    },
                    level="INFO" if observation.get("ok") else "WARNING",
                )
                await session.commit()

        if "next_action" in update:
            await emit(
                self.db,
                task_id=task_id,
                event_type="decision",
                node="decide",
                step_no=step_no,
                message=str(update.get("decision_reason", "")),
                data={"next_action": update.get("next_action")},
            )

    async def _record_interrupt(self, task_id: str, values: dict[str, Any]) -> None:
        pending = values.get("pending_action") or {}
        tool = str(pending.get("tool") or "")
        args = pending.get("args") or {}
        fingerprint = ""
        try:
            fingerprint = self.registry.fingerprint_for(tool, args)
        except Exception:  # noqa: BLE001 - 参数异常也要能建单给人看
            fingerprint = ""
        budget = values.get("budget") or {}
        step_no = int(budget.get("steps_used", 0))
        key = f"{task_id}:{step_no}:{fingerprint[:16]}"
        expires_at = iso_after(self.settings.approval_ttl_minutes * 60)

        async with self.db.session() as session:
            existing = await approval_repo.get_by_key(session, key)
            if existing is None:
                await approval_repo.create(
                    session,
                    approval_id=new_ulid(),
                    task_id=task_id,
                    step_no=step_no,
                    tool=tool,
                    args=args,
                    reason=str(pending.get("reason") or ""),
                    risk_level=str(pending.get("risk_level") or "destructive"),
                    args_fingerprint=fingerprint,
                    expires_at=expires_at,
                    idempotency_key=key,
                )
            await task_repo.update_fields(
                session,
                task_id,
                status=TaskStatus.WAITING_APPROVAL,
                steps_used=step_no,
                tool_calls_used=int(budget.get("tool_calls_used", 0)),
            )
            await session.commit()

        await emit(
            self.db,
            task_id=task_id,
            event_type="approval.requested",
            node="approval",
            step_no=step_no,
            message=f"等待人工审批：{tool}",
            data={"tool": tool, "args": args, "expires_at": expires_at},
            level="WARNING",
        )

    async def _record_finish(self, task_id: str, values: dict[str, Any]) -> None:
        report = values.get("report") or {}
        budget = values.get("budget") or {}
        async with self.db.session() as session:
            await report_repo.upsert(
                session, task_id=task_id, report=report, model=self.llm.model_name
            )
            await task_repo.update_fields(
                session,
                task_id,
                status=TaskStatus.COMPLETED,
                root_cause=str(report.get("root_cause") or ""),
                severity=report.get("severity"),
                confidence=float(report.get("confidence") or 0.0),
                steps_used=int(budget.get("steps_used", 0)),
                tool_calls_used=int(budget.get("tool_calls_used", 0)),
                finished_at=now_iso(),
            )
            await session.commit()
        await emit(
            self.db,
            task_id=task_id,
            event_type="task.completed",
            message=str(report.get("summary") or "排查完成"),
            data={
                "root_cause": report.get("root_cause"),
                "confidence": report.get("confidence"),
                "status": report.get("status"),
            },
        )

    async def _mark_failed(
        self,
        task_id: str,
        code: str,
        message: str,
        *,
        status: TaskStatus = TaskStatus.FAILED,
    ) -> None:
        await set_status(
            self.db,
            task_id,
            status,
            error_code=code,
            error_message=message,
            finished_at=now_iso(),
        )
        await emit(
            self.db,
            task_id=task_id,
            event_type="task.failed",
            message=f"任务失败：{code}",
            data={"error": message},
            level="ERROR",
        )

    def _make_env(self, scenario: str) -> MockEnvironment:
        if self.settings.backend == "live":
            from app.tools.live_env import LiveEnvironment

            return LiveEnvironment()  # type: ignore[return-value]
        try:
            return MockEnvironment(scenario)
        except ValueError:
            logger.warning(
                "env.scenario.unknown",
                extra={"event": "env.scenario.unknown", "scenario": scenario},
            )
            return MockEnvironment("s1_api_error")
