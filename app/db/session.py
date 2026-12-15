"""数据库会话管理。

为什么做成 `Database` 对象而不是模块级全局 engine：
- 测试里每个用例要一个独立的临时库，全局 engine 会让用例互相污染；
- 将来若要做读写分离/多租户，只要多实例化几个 Database 即可。

SQLite 生产级配置（WAL）：
- `journal_mode=WAL`：读写不互相阻塞（否则 Agent 边跑边查状态必然 locked）；
- `busy_timeout=5000`：拿不到写锁时等 5 秒而不是立刻报错；
- `synchronous=NORMAL`：WAL 下的安全/性能平衡点；
- `foreign_keys=ON`：SQLite 默认不开外键约束，必须手动开。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.logging import get_logger
from app.db.base import Base

logger = get_logger(__name__)


class Database:
    def __init__(self, url: str, *, echo: bool = False) -> None:
        self.url = url
        parsed = make_url(url)
        is_sqlite = parsed.get_backend_name().startswith("sqlite")

        if is_sqlite and parsed.database and parsed.database != ":memory:":
            Path(parsed.database).expanduser().parent.mkdir(parents=True, exist_ok=True)

        connect_args = {"check_same_thread": False, "timeout": 5} if is_sqlite else {}
        self.engine: AsyncEngine = create_async_engine(
            url,
            echo=echo,
            pool_pre_ping=True,
            connect_args=connect_args,
        )
        if is_sqlite:
            event.listen(self.engine.sync_engine, "connect", self._apply_sqlite_pragmas)

        self.session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            self.engine, expire_on_commit=False, autoflush=False
        )

    @staticmethod
    def _apply_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        try:
            for pragma in (
                "journal_mode=WAL",
                "synchronous=NORMAL",
                "busy_timeout=5000",
                "foreign_keys=ON",
            ):
                cursor.execute(f"PRAGMA {pragma}")
        finally:
            cursor.close()

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """一个事务边界。异常自动回滚；正常退出由调用方决定 commit。"""
        async with self.session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    async def create_all(self) -> None:
        import app.models  # noqa: F401  导入即注册到 Base.metadata

        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.info(
            "db.schema.ready",
            extra={"event": "db.schema.ready", "tables": len(Base.metadata.tables)},
        )

    async def table_names(self) -> list[str]:
        async with self.engine.connect() as conn:
            return await conn.run_sync(
                lambda sync_conn: sorted(inspect(sync_conn).get_table_names())
            )

    async def ping(self) -> bool:
        try:
            async with self.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            logger.exception("db.ping.failed", extra={"event": "db.ping.failed"})
            return False

    async def dispose(self) -> None:
        await self.engine.dispose()
