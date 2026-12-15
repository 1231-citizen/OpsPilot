from __future__ import annotations

from sqlalchemy import func, select

from app.core.config import Settings
from app.core.ids import new_ulid
from app.db.session import Database
from app.models import Task


async def test_create_all_is_idempotent(settings: Settings) -> None:
    db = Database(settings.database_url)
    try:
        await db.create_all()
        await db.create_all()  # 第二次不能报错（checkfirst）
        tables = await db.table_names()
        assert {"tasks", "events"} <= set(tables)
    finally:
        await db.dispose()


async def test_sqlite_pragmas_applied(settings: Settings) -> None:
    db = Database(settings.database_url)
    try:
        async with db.engine.connect() as conn:
            journal = (await conn.exec_driver_sql("PRAGMA journal_mode")).scalar()
            fk = (await conn.exec_driver_sql("PRAGMA foreign_keys")).scalar()
        assert str(journal).lower() == "wal"
        assert int(fk) == 1
    finally:
        await db.dispose()


async def test_session_rolls_back_on_error(settings: Settings) -> None:
    db = Database(settings.database_url)
    await db.create_all()
    try:
        try:
            async with db.session() as session:
                session.add(Task(id=new_ulid(), query="订单服务超时"))
                await session.flush()
                raise RuntimeError("boom")
        except RuntimeError:
            pass

        async with db.session() as session:
            count = (await session.execute(select(func.count()).select_from(Task))).scalar_one()
        assert count == 0
    finally:
        await db.dispose()
