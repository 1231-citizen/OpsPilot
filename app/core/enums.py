"""领域枚举：全项目共用的状态词汇表。

放在 core 而不是 models，是为了让 schemas / api / agent 都能引用，
又不会出现「API 层 import ORM」的尴尬依赖。
"""

from __future__ import annotations

from enum import StrEnum


class TaskStatus(StrEnum):
    PENDING = "PENDING"                  # 已受理，排队中
    RUNNING = "RUNNING"                  # Agent 正在执行
    WAITING_APPROVAL = "WAITING_APPROVAL"  # 挂起，等人工审批（一等状态）
    COMPLETED = "COMPLETED"              # 正常结束（含"证据不足"的报告）
    FAILED = "FAILED"                    # 不可恢复错误
    TIMEOUT = "TIMEOUT"                  # 超过任务总时限
    CANCELLED = "CANCELLED"              # 人工取消
    INTERRUPTED = "INTERRUPTED"          # 进程重启时发现的残留 RUNNING


class ToolCallStatus(StrEnum):
    SUCCESS = "success"
    ERROR = "error"
    REJECTED = "rejected"    # 被策略/审批拒绝，未真正执行
    TIMEOUT = "timeout"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


class Severity(StrEnum):
    P0 = "P0"  # 全站不可用
    P1 = "P1"  # 核心功能不可用
    P2 = "P2"  # 部分降级
    P3 = "P3"  # 轻微/观察


class FaultType(StrEnum):
    LATENCY = "LATENCY"
    ERROR_5XX = "ERROR_5XX"
    UNAVAILABLE = "UNAVAILABLE"
    RESOURCE_PRESSURE = "RESOURCE_PRESSURE"
    UNKNOWN = "UNKNOWN"


class RiskLevel(StrEnum):
    """工具风险分级决定要不要人工审批。"""

    SAFE = "safe"            # 只读
    CAUTION = "caution"      # 有副作用但可逆（建单、改标记）
    DESTRUCTIVE = "destructive"  # 影响线上（重启、扩容、回滚），必须审批


TERMINAL_STATUSES: frozenset[TaskStatus] = frozenset(
    {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.TIMEOUT, TaskStatus.CANCELLED}
)
