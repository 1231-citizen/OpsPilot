"""数据访问层：唯一允许出现 ORM 查询的地方。

约定：
- 只做 CRUD 与查询，不含业务规则（状态机在 services 里）；
- 接收外部传入的 `AsyncSession`，不自己开事务——事务边界由 service 决定。
"""
