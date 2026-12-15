"""命令行入口：不启动 HTTP 也能自检、建表、直接调工具。

用法::

    python -m app.cli doctor
    python -m app.cli init-db
    python -m app.cli tools                 # 工具清单
    python -m app.cli tools --json          # 给 LLM 用的 function schema
    python -m app.cli tool check_service_status --args '{"service":"order-service"}'
    python -m app.cli tool restart_service --args '{...}' --approve
    python -m app.cli run "订单服务最近请求经常超时" --scenario s1_api_error
    python -m app.cli run "order-service 挂了" --scenario s3_unhealthy --approve

`doctor` 是 P2 的验收工具，`tools`/`tool` 是 P3 的验收工具。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from pydantic import ValidationError
from sqlalchemy.engine import make_url

from app.core.config import Settings, get_settings
from app.core.console import ensure_utf8_console
from app.core.logging import configure_logging
from app.db.session import Database


def _masked_url(url: str) -> str:
    try:
        return make_url(url).render_as_string(hide_password=True)
    except Exception:  # pragma: no cover
        return "<invalid-url>"


async def _doctor(settings: Settings) -> int:
    db = Database(settings.database_url)
    try:
        ok = await db.ping()
        tables = await db.table_names() if ok else []
    finally:
        await db.dispose()

    report = {
        "python": sys.version.split()[0],
        "app": settings.app_name,
        "version": settings.app_version,
        "env": settings.app_env,
        "llm": {
            "provider": settings.llm_provider,
            "model": settings.llm_model,
            "base_url": settings.llm_base_url,
            "api_key": "***" if settings.llm_api_key else "(unset)",
        },
        "database": {
            "url": _masked_url(settings.database_url),
            "connected": ok,
            "tables": tables,
        },
        "limits": {
            "max_steps": settings.agent_max_steps,
            "max_tool_calls": settings.agent_max_tool_calls,
            "task_timeout_s": settings.agent_task_timeout_s,
            "concurrency": settings.task_concurrency,
        },
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if ok else 1


async def _init_db(settings: Settings) -> int:
    db = Database(settings.database_url)
    try:
        await db.create_all()
        tables = await db.table_names()
    finally:
        await db.dispose()
    print(f"OK  tables={', '.join(tables) or '(none)'}")
    return 0


def _print_tools(as_json: bool) -> int:
    from app.tools import build_default_registry

    registry = build_default_registry()
    if as_json:
        print(json.dumps(registry.openai_schemas(), ensure_ascii=False, indent=2))
        return 0

    header = f"{'NAME':<22}{'RISK':<13}{'APPROVAL':<10}{'TIMEOUT':<9}DESCRIPTION"
    print(header)
    print("-" * len(header))
    for item in registry.describe():
        approval = "yes" if item["requires_approval"] else "no"
        print(
            f"{item['name']:<22}{item['risk_level']:<13}{approval:<10}"
            f"{item['timeout_s']:<9.0f}{item['description'][:60]}"
        )
    return 0


async def _run_tool(name: str, raw: dict, scenario: str, approve: bool) -> int:
    from app.tools import build_default_registry
    from app.tools.context import ApprovalGrant, ToolContext
    from app.tools.mock_env import MockEnvironment
    from app.tools.stores import InMemoryIncidentStore

    registry = build_default_registry()
    tool = registry.get(name)
    if tool is None:
        print(f"未知工具 {name!r}，可用：{', '.join(registry.names())}", file=sys.stderr)
        return 2

    ctx = ToolContext(env=MockEnvironment(scenario), incidents=InMemoryIncidentStore())
    if approve and tool.requires_approval:
        try:
            fingerprint = registry.fingerprint_for(name, raw)
        except ValidationError:
            fingerprint = ""
        if fingerprint:
            ctx = ctx.with_approval(
                ApprovalGrant(
                    approval_id="cli-auto-approval",
                    tool=name,
                    args_fingerprint=fingerprint,
                    granted_by="cli",
                )
            )

    result = await registry.invoke(name, raw, ctx)
    print(result.model_dump_json(indent=2))
    return 0 if result.ok else 1


async def _run_agent(
    query: str,
    *,
    scenario: str,
    force_mock: bool,
    approve: bool,
    reject: bool,
    max_steps: int,
    show_mermaid: bool,
    live: bool = False,
) -> int:
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command

    from app.agent.graph import build_agent_graph, graph_mermaid
    from app.agent.llm import build_llm
    from app.agent.state import initial_state
    from app.core.ids import new_ulid
    from app.tools import build_default_registry
    from app.tools.mock_env import MockEnvironment
    from app.tools.stores import InMemoryIncidentStore

    settings = get_settings()
    llm = build_llm(settings, force_mock=force_mock)
    if live:
        from app.tools.live_env import LiveEnvironment

        env = LiveEnvironment()  # type: ignore[assignment]
    else:
        env = MockEnvironment(scenario)
    graph = build_agent_graph(
        llm=llm,
        registry=build_default_registry(),
        env=env,
        incidents=InMemoryIncidentStore(),
        checkpointer=InMemorySaver(),
    )
    if show_mermaid:
        print(graph_mermaid(graph))

    task_id = new_ulid()
    config = {
        "configurable": {"thread_id": task_id},
        "recursion_limit": max_steps * 5 + 10,
    }
    state = initial_state(
        task_id=task_id,
        user_query=query,
        scenario=scenario,
        max_steps=max_steps,
        max_tool_calls=settings.agent_max_tool_calls,
    )

    result = await graph.ainvoke(state, config)
    interrupts = result.get("__interrupt__") or []

    if interrupts:
        payload = getattr(interrupts[0], "value", {})
        print("=== 等待人工审批 ===", file=sys.stderr)
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=sys.stderr)
        if approve or reject:
            resume = {
                "approved": approve,
                "comment": "CLI 自动批准" if approve else "CLI 拒绝",
                "decided_by": "cli",
            }
            print(f"=== 恢复工作流：approved={approve} ===", file=sys.stderr)
            result = await graph.ainvoke(Command(resume=resume), config)
            interrupts = result.get("__interrupt__") or []

    if interrupts:
        print("任务仍处于等待审批状态；请加 --approve 或 --reject 重新运行。", file=sys.stderr)
        return 3

    for observation in result.get("observations", []):
        print(
            f"[工具] {observation.get('tool')} ok={observation.get('ok')} "
            f"-> {observation.get('summary')}",
            file=sys.stderr,
        )

    output = {
        "task_id": task_id,
        "scenario": scenario,
        "llm": llm.model_name,
        "budget": result.get("budget"),
        "decision_reason": result.get("decision_reason"),
        "approval": result.get("approval"),
        "report": result.get("report"),
        "errors": result.get("errors"),
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0



async def _agent_start(query: str, scenario: str, live: bool = False) -> int:
    from app.core.config import get_settings
    from app.services.agent_runner import AgentRunner
    from app.services.task_service import create_task

    settings = get_settings()
    if live:
        settings = settings.model_copy(update={"backend": "live"})
    db = Database(settings.database_url)
    await db.create_all()
    try:
        task = await create_task(db, query=query, scenario=scenario)
        runner = AgentRunner(db, settings)
        await runner.recover_interrupted()
        snapshot = await runner.run_task(task.id)
    finally:
        await db.dispose()
    print(json.dumps(snapshot, ensure_ascii=False, indent=2, default=str))
    return 0


async def _agent_status(task_id: str) -> int:
    from app.core.config import get_settings
    from app.core.exceptions import AppError
    from app.repositories import event_repo
    from app.services.agent_runner import AgentRunner

    settings = get_settings()
    db = Database(settings.database_url)
    await db.create_all()
    try:
        snapshot = await AgentRunner(db, settings).snapshot(task_id)
        async with db.session() as session:
            events = await event_repo.list_events(session, task_id, limit=20)
        snapshot["events"] = [
            {
                "id": event.id,
                "type": event.event_type,
                "node": event.node,
                "level": event.level,
                "message": event.message,
                "duration_ms": event.duration_ms,
            }
            for event in events
        ]
    except AppError as exc:
        print(json.dumps({"error": {"code": exc.code, "message": exc.message}}, ensure_ascii=False))
        return 1
    finally:
        await db.dispose()
    print(json.dumps(snapshot, ensure_ascii=False, indent=2, default=str))
    return 0


async def _agent_logs(task_id: str, limit: int) -> int:
    from app.core.config import get_settings
    from app.repositories import event_repo

    settings = get_settings()
    db = Database(settings.database_url)
    await db.create_all()
    try:
        async with db.session() as session:
            events = await event_repo.list_events(session, task_id, limit=limit)
        if not events:
            print(f"任务 {task_id} 还没有执行日志", file=sys.stderr)
            return 0
        for event in events:
            print(
                json.dumps(
                    {
                        "id": event.id,
                        "step": event.step_no,
                        "node": event.node,
                        "type": event.event_type,
                        "level": event.level,
                        "message": event.message,
                        "duration_ms": event.duration_ms,
                    },
                    ensure_ascii=False,
                )
            )
    finally:
        await db.dispose()
    return 0


async def _agent_approve(task_id: str, approved: bool, comment: str) -> int:
    from app.core.config import get_settings
    from app.core.exceptions import AppError
    from app.services.agent_runner import AgentRunner
    from app.services.approval_service import decide

    settings = get_settings()
    db = Database(settings.database_url)
    await db.create_all()
    try:
        decision = await decide(
            db, task_id=task_id, approved=approved, comment=comment, decided_by="cli"
        )
        snapshot = await AgentRunner(db, settings).run_task(task_id, resume=decision.resume)
    except AppError as exc:
        print(
            json.dumps(
                {"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
                ensure_ascii=False,
            )
        )
        return 1
    finally:
        await db.dispose()
    print(json.dumps(snapshot, ensure_ascii=False, indent=2, default=str))
    return 0


def _dispatch_agent(args: argparse.Namespace) -> int:
    if args.agent_command == "start":
        return asyncio.run(_agent_start(args.query, args.scenario, args.live))
    if args.agent_command == "status":
        return asyncio.run(_agent_status(args.task_id))
    if args.agent_command == "logs":
        return asyncio.run(_agent_logs(args.task_id, args.limit))
    if args.agent_command == "approve":
        return asyncio.run(_agent_approve(args.task_id, not args.reject, args.comment))
    return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="opspilot", description="OpsPilot 开发工具")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="打印配置并检查数据库连通性")
    sub.add_parser("init-db", help="创建所有表（幂等）")

    tools_parser = sub.add_parser("tools", help="列出工具清单")
    tools_parser.add_argument("--json", action="store_true", help="输出 OpenAI function schema")

    tool_parser = sub.add_parser("tool", help="直接调用单个工具（绕过 Agent，用于调试）")
    tool_parser.add_argument("name", help="工具名")
    tool_parser.add_argument(
        "--args", default="{}", help='JSON 参数，如 \'{"service":"order-service"}\''
    )
    tool_parser.add_argument("--scenario", default="s1_api_error", help="模拟场景 id")
    tool_parser.add_argument(
        "--approve", action="store_true", help="为高危工具构造审批凭证（仅限本地调试）"
    )

    run_parser = sub.add_parser("run", help="端到端跑一次 Agent 任务（默认 mock 模型）")
    run_parser.add_argument("query", help="故障描述，如「订单服务最近请求经常超时」")
    run_parser.add_argument("--scenario", default="s1_api_error", help="模拟场景 id")
    run_parser.add_argument(
        "--real", action="store_true", help="使用真实模型（需配置 LLM_PROVIDER 与 API Key）"
    )
    run_parser.add_argument("--approve", action="store_true", help="遇到审批请求时自动批准")
    run_parser.add_argument("--reject", action="store_true", help="遇到审批请求时自动拒绝")
    run_parser.add_argument("--max-steps", type=int, default=12, help="最大步数（默认 12）")
    run_parser.add_argument(
        "--live", action="store_true", help="使用真实服务（demo_shop）而不是预置数据"
    )
    run_parser.add_argument("--mermaid", action="store_true", help="打印工作流 mermaid 图")

    agent_parser = sub.add_parser("agent", help="任务生命周期（落库）")
    agent_sub = agent_parser.add_subparsers(dest="agent_command", required=True)

    agent_start = agent_sub.add_parser("start", help="创建并运行一次排查任务")
    agent_start.add_argument("query", help="故障描述")
    agent_start.add_argument("--scenario", default="auto", help="场景 id 或 auto")
    agent_start.add_argument("--live", action="store_true", help="排查真实 demo_shop 服务")

    agent_status = agent_sub.add_parser("status", help="查看任务状态与报告")
    agent_status.add_argument("task_id")

    agent_logs = agent_sub.add_parser("logs", help="查看任务执行日志")
    agent_logs.add_argument("task_id")
    agent_logs.add_argument("--limit", type=int, default=50)

    agent_approve = agent_sub.add_parser("approve", help="批准/拒绝待执行操作并恢复工作流")
    agent_approve.add_argument("task_id")
    agent_approve.add_argument("--reject", action="store_true", help="拒绝而不是批准")
    agent_approve.add_argument("--comment", default="")

    args = parser.parse_args(argv)
    ensure_utf8_console()
    settings = get_settings()
    configure_logging(settings.log_level, "console", stream=sys.stderr)

    if args.command == "doctor":
        return asyncio.run(_doctor(settings))
    if args.command == "init-db":
        return asyncio.run(_init_db(settings))
    if args.command == "tools":
        return _print_tools(as_json=args.json)
    if args.command == "tool":
        try:
            raw_args = json.loads(args.args or "{}")
        except json.JSONDecodeError as exc:
            print(f"--args 不是合法 JSON：{exc}", file=sys.stderr)
            return 2
        if not isinstance(raw_args, dict):
            print("--args 必须是 JSON 对象", file=sys.stderr)
            return 2
        return asyncio.run(_run_tool(args.name, raw_args, args.scenario, args.approve))
    if args.command == "agent":
        return _dispatch_agent(args)
    if args.command == "run":
        return asyncio.run(
            _run_agent(
                args.query,
                scenario=args.scenario,
                force_mock=not args.real,
                approve=args.approve,
                reject=args.reject,
                max_steps=args.max_steps,
                show_mermaid=args.mermaid,
                live=args.live,
            )
        )

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
