"""Agent 节点工厂。

每个节点是一个闭包：把模型/注册表/环境依赖注入进去，返回 `state -> partial state`。
好处：
- 节点不依赖全局单例，测试可以注入 ScriptedLLM；
- 依赖在 `build_agent_graph` 一处装配，改工具/改模型不影响节点代码。
"""

from app.agent.nodes.analyze import make_analyze_node
from app.agent.nodes.approval import make_approval_node
from app.agent.nodes.decide import make_decide_node
from app.agent.nodes.execute import make_execute_node
from app.agent.nodes.plan import make_plan_node
from app.agent.nodes.report import make_report_node
from app.agent.nodes.understand import make_understand_node

__all__ = [
    "make_analyze_node",
    "make_approval_node",
    "make_decide_node",
    "make_execute_node",
    "make_plan_node",
    "make_report_node",
    "make_understand_node",
]
