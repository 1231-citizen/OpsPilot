"""条件边：把 state 上的决策映射成下一个节点。

单独成文件的原因：
- 路由是**纯函数**，可以用一个参数化测试覆盖所有分支，不需要启动图；
- 图的结构（graph.py）和路由表（这里）分离，改路由不影响建图代码。
"""

from __future__ import annotations

from app.agent.state import AgentState

NODE_UNDERSTAND = "understand"
NODE_PLAN = "plan"
NODE_EXECUTE = "execute"
NODE_ANALYZE = "analyze"
NODE_DECIDE = "decide"
NODE_APPROVAL = "approval"
NODE_REPORT = "report"

_ROUTE_TABLE: dict[str, str] = {
    "call_tool": NODE_EXECUTE,
    "replan": NODE_PLAN,
    "request_approval": NODE_APPROVAL,
    "finish": NODE_REPORT,
}


def route_after_decide(state: AgentState) -> str:
    action = state.get("next_action", "")
    if action not in _ROUTE_TABLE:
        # 理论上不可达：decide 节点一定会写 next_action；兜底收口而不是崩
        return NODE_REPORT
    return _ROUTE_TABLE[action]


def route_after_understand(state: AgentState) -> str:
    """信息不足（连服务都识别不出）时直接出报告，别浪费预算。"""
    understanding = state.get("understanding", {})
    if not understanding.get("service"):
        return NODE_REPORT
    return NODE_PLAN
