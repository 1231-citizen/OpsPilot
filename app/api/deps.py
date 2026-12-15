"""FastAPI 依赖注入。

`Database` 挂在 `app.state` 而不是模块全局：
测试里每个用例可以拿到一套独立的临时库，用例之间零污染。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.session import Database


def get_database(request: Request) -> Database:
    return request.app.state.db


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


async def get_session(db: Database = Depends(get_database)) -> AsyncIterator[AsyncSession]:
    """请求级事务边界。

    注意：这里不自动 commit。service 层显式 commit，避免"读请求也提交"的隐式行为。
    """
    async with db.session() as session:
        yield session
