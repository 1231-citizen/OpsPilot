"""数据层：ORM Base 与命名约定。

命名约定（naming_convention）现在看起来是多余的，
但一旦 P7 引入 Alembic，没有它自动生成的迁移脚本会出现
`ix_tasks_status` / `ix_1` 这种随机名字，改一次就炸一次。
"""

from __future__ import annotations

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
