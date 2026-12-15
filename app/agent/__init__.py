"""Agent 包：状态、策略、路由、节点与图。

刻意**不在 `__init__` 里 import graph**：避免
`prompts -> app.agent -> graph -> nodes -> prompts` 的循环导入。
使用方请直接 `from app.agent.graph import build_agent_graph`。
"""
