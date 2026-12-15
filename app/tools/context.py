"""审批授权凭证。

`restart_service` 不是"看到 requires_approval 就放行"，
而是要求 registry 拿到的 grant 与本次调用的 `(tool, args_fingerprint)` 完全匹配。
这样即使有人伪造一个"已批准"的布尔值，也过不了指纹校验。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.core.clock import now_iso

from .analyzer import ErrorAnalyzer
from .mock_env import MockEnvironment
from .stores import IncidentStore


@dataclass(slots=True)
class ApprovalGrant:
    approval_id: str
    tool: str
    args_fingerprint: str
    granted_by: str = "user"
    granted_at: str = field(default_factory=now_iso)


@dataclass(slots=True)
class ToolContext:
    """一次工具调用需要的全部依赖，显式传入而不是全局单例。"""

    env: MockEnvironment
    incidents: IncidentStore
    analyzer: ErrorAnalyzer | None = None
    approval: ApprovalGrant | None = None
    task_id: str = "-"
    step_no: int = 0

    def with_approval(self, grant: ApprovalGrant | None) -> ToolContext:
        return ToolContext(
            env=self.env,
            incidents=self.incidents,
            analyzer=self.analyzer,
            approval=grant,
            task_id=self.task_id,
            step_no=self.step_no,
        )
