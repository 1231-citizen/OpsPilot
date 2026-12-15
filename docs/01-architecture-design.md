# OpsPilot 架构设计方案（Phase 1）

> 版本：v1.0 · 状态：待评审 · 本阶段只做设计，不含实现代码
> 目标读者：项目作者（大三，AI 应用 / 后端 / Agent 方向实习）

---

## 0. 一句话定义

**OpsPilot 是一个有状态、有预算、有安全闸门的故障排查 Agent。**

它把"运维排查"建模成一个**由证据驱动的闭环控制问题**：LLM 负责**提议**（提出假设、选择下一步动作），代码负责**裁决**（预算、去重、风险评估、证据是否充分），最终产出可追溯的结构化诊断报告。

这个定义决定了三件事，也是本项目在面试中的全部卖点：

1. **控制流由工具返回结果动态决定**，不是写死的 pipeline，也不是"把 6 个工具按顺序调一遍"。
2. **危险动作是真的挂起**：走 LangGraph 的 `interrupt()` + checkpointer，进程退出后还能从断点恢复，而不是"前端弹个窗假装暂停"。
3. **决策权分层**：LLM 提议、规则裁决。因此核心逻辑可以在**完全无网络、无 API Key** 的情况下被 Mock 全量测试。

---

## 1. 与普通 RAG 问答系统的本质区别

这一节必须先讲清楚，因为它是"Agent 工程能力"和"套壳聊天机器人"的分界线。

| 维度 | 典型 RAG 问答 | OpsPilot |
| --- | --- | --- |
| 输入 | 一个问句 | 一个故障现象 + 环境上下文 |
| 核心动作 | 检索 → 拼上下文 → 生成 | 观察 → 假设 → 选工具 → 执行 → 再观察（循环） |
| 控制流 | 单向（retrieve → generate），一次前向 | 有环图：分支 + 回边 + 提前终止 |
| 是否有副作用 | 无（只输出文本） | 有（创建事件、重启服务），必须可审计、可拦截 |
| 状态 | stateless，请求结束即销毁 | 有状态：跨节点、跨请求、跨进程存活 |
| 何时算"完成" | 生成结束 | 证据充分 / 预算耗尽 / 人工拒绝，由规则判定 |
| 失败模式 | 检索不准、幻觉 | 调错工具、重复调用、证据不足就下结论、执行危险命令、死循环 |
| 主要优化对象 | 召回率、上下文质量 | 控制正确性、安全边界、可观测性、可测试性 |
| 工程量分布 | 60% 在检索与 prompt | 70% 在状态机、工具契约、审批、日志、测试 |

**关键认知**：RAG 的失败是"答得不好"，Agent 的失败是"做错事"。前者可以靠换模型缓解，后者只能靠工程约束解决。所以本项目的重点不是"让 LLM 更聪明"，而是"让 LLM 即使判断失误，系统也不会失控"。

> **学习锚点 1：Agent 与 LLM Chain 的区别**
> Chain 是**函数组合**：`f(g(h(x)))`，顺序在编码时就固定了，每次运行路径相同。
> Agent 是**控制器**：`while not done: action = policy(state); state = env.step(action)`，路径在运行时才确定。
> 判断一个系统是不是 Agent，只看一个问题：**它的下一步动作，是不是由上一步的观察结果决定的？** 如果不是，那它只是"会调用工具的 Chain"。

---

## 2. 技术选型及理由

| 层面 | 选择 | 为什么选它 | 考虑过但放弃的 |
| --- | --- | --- | --- |
| Web 框架 | FastAPI | 原生 async、自动 OpenAPI、与 Pydantic 一体 | Flask（无 async / 无类型契约） |
| 数据校验 | Pydantic v2 | 一份 schema 同时用于：HTTP 入参、工具参数、LLM function schema。**单一事实源** | 手写 dict 校验（易漂移） |
| ORM | SQLAlchemy 2.0（async + aiosqlite） | 类型化 ORM；`JSON` 泛型类型 + 方言无关写法，为 MySQL 留迁移路径 | 裸 sqlite3（无迁移能力）、Tortoise（生态小） |
| Agent 编排 | **LangGraph** | ① 显式图：节点/边可画、可测、可导出 mermaid；② checkpointer 原生支持"中断—持久化—恢复"；③ 循环与条件边是一等公民 | ① LangChain `AgentExecutor`：隐式 ReAct 循环，难插预算/去重/审批；② 手写 while 循环：HITL 恢复、状态持久化全要自己造，且面试官看不出你懂图；③ AutoGen / CrewAI：多智能体对单 Agent 排查任务是纯负担 |
| 模型接入 | OpenAI 兼容 API（`/v1/chat/completions`） | 一套代码可切 DeepSeek / Qwen / GPT / 本地 vLLM，只改环境变量 | 绑定某家 SDK |
| 缓存/队列 | 先不用；Redis 列为 P2 | v1 的数据量不足以证明引入 Redis 的必要性；先留 `TaskQueue` 接口，后接 Redis Stream | Celery（重，且需要 broker） |
| 存储 | SQLite（WAL 模式） | 零部署、单文件、可进 Docker volume | Postgres（v1 过重，但 schema 保持方言无关） |
| 测试 | pytest + pytest-asyncio + httpx AsyncClient | 业界标准 | unittest |
| 部署 | Docker + docker-compose | 一条命令起服务，面试可现场演示 | k8s（无意义） |
| 向量库 | **v1 不引入** | 本项目没有"检索非结构化知识"的需求；硬加 Chroma 属于技术炫技 | 历史相似故障检索（列 P9，有明确价值再说） |

**依赖清单（v1 拟定，安装时锁版本）**：`fastapi` `uvicorn[standard]` `pydantic` `pydantic-settings` `sqlalchemy[asyncio]` `aiosqlite` `langgraph` `langgraph-checkpoint-sqlite` `openai` `httpx` `python-json-logger` `pytest` `pytest-asyncio` `pytest-cov` `ruff` `mypy`。

> 只保留 13 个直接依赖。每加一个依赖都要回答"它替我省掉的代码，是否多于它带来的维护成本"。

---

## 3. 整体架构

### 3.1 分层与依赖方向

```
┌──────────────────────────────────────────────────────────────┐
│  api/            HTTP 层：路由、鉴权、参数校验、状态码        │
│                  （只做协议转换，不含业务判断）               │
├──────────────────────────────────────────────────────────────┤
│  services/       业务层：任务生命周期、后台执行器、审批、报告  │
│                  （事务边界在这一层）                         │
├───────────────────────────┬──────────────────────────────────┤
│  agent/  工作流与决策      │  tools/  工具契约与模拟实现       │
│  graph / state / nodes     │  registry / implementations      │
├───────────────────────────┴──────────────────────────────────┤
│  repositories/   数据访问：唯一允许出现 ORM 查询的地方        │
├──────────────────────────────────────────────────────────────┤
│  models/ (ORM)      schemas/ (Pydantic)      db/ (session)    │
├──────────────────────────────────────────────────────────────┤
│  core/   配置、日志、异常、ID、时间（被所有层依赖，不反向依赖）│
└──────────────────────────────────────────────────────────────┘
```

三条硬规则，写进 `CONTRIBUTING` 里：

1. **依赖只能向下**。`agent` 不 import `api`；`tools` 不 import `agent`（否则工具会知道自己被谁调用，无法单测）。
2. **只有 `repositories` 能碰 ORM**。Agent 节点不直接写数据库——它只能通过 `EventEmitter` 发事件，由 service 落库。这样 Agent 逻辑可以脱离数据库单测。
3. **Agent 节点不 import FastAPI**。这样 `python -m app.cli run "..."` 能在没有 HTTP 的情况下跑完整工作流，调试效率高一个量级。

### 3.2 运行时视图

```
Client ──POST /agent/run──▶ API ──▶ TaskService ──INSERT task(PENDING)──▶ SQLite
                                      │
                                      └─▶ TaskRunner.submit(task_id)
                                             │ asyncio.create_task（受 Semaphore 限流）
                                             ▼
                                        AgentRunner
                                             │ graph.ainvoke(state, {"configurable": {"thread_id": task_id}})
                                             ▼
                     ┌──────────── LangGraph StateGraph ────────────┐
                     │ understand → plan → execute → analyze → decide│
                     │        ▲              │            │        │
                     │        └── replan ────┘      approval ──────┘
                     └──────────────────────┬───────────────────────┘
                                            │ 每次状态变更
                                            ▼
                              EventEmitter ──▶ events 表（可按 task_id 追溯）
                              Checkpointer ──▶ checkpoints.sqlite（可恢复）
```

---

## 4. 核心模块之间的关系

| 模块 | 依赖 | 被谁依赖 | 一句话职责 |
| --- | --- | --- | --- |
| `core` | 无 | 全部 | 配置、结构化日志、异常体系、ID/时间工具 |
| `models` | core | repositories | 7 张表的 ORM 定义 |
| `schemas` | core | api, services, agent, tools | 对外/对内数据契约 |
| `repositories` | models | services | CRUD + 查询，不含业务规则 |
| `tools` | core, schemas | agent | 工具注册表 + 6 个模拟工具 + 模拟数据 |
| `agent` | core, schemas, tools（只通过注册表） | services | 建图、跑节点、发事件、返回决策 |
| `services` | repositories, agent, tools | api, cli | 编排：谁在什么时候调用谁；事务边界 |
| `api` | services, schemas | — | HTTP 协议层 |

**关键解耦点**：`agent` 通过注入的 `ToolRegistry` 和 `LLMClient` 工作，而不是直接 `from app.tools.impl.restart_service import restart_service`。这让"换一套工具"和"换一个模型"都变成构造参数的事，测试时注入 Mock 即可。

---

## 5. Agent 工作流设计

### 5.1 工作流图

```mermaid
flowchart TD
    START([START]) --> U[understand<br/>抽取服务/症状/故障类型]
    U -->|信息不足且无法推断| R0[report<br/>输出「需要补充信息」]
    U --> P[plan<br/>生成排查计划 + 预期证据]
    P --> E[execute<br/>按决策调用一个工具]
    E --> A[analyze<br/>结果→证据/假设更新]
    A --> D[decide<br/>判断证据是否充分]
    D -->|next_action = call_tool| E
    D -->|next_action = replan| P
    D -->|next_action = request_approval| H[approval<br/>interrupt 挂起]
    D -->|next_action = finish| R[report<br/>结构化诊断报告]
    D -->|预算耗尽 / 无进展| R
    H -->|approved| X[approved_execute<br/>执行危险工具]
    H -->|rejected| A
    X --> A
    R --> END([END])
    R0 --> END
```

图里有两个环（`E→A→D→E` 和 `P→E→A→D→P`），这是"Agent"与"Chain"的结构性区别。

### 5.2 State 设计（LangGraph 的"白板"）

State 是**唯一**在节点间传递的数据，必须是 **JSON 可序列化**的（checkpointer 要用它落盘），所以**不放 ORM 对象、不放 datetime 原始对象、不放 Pydantic 实例**。

| 字段 | 类型 | Reducer | 说明 |
| --- | --- | --- | --- |
| `task_id` | str | 覆盖 | 同时也是 checkpoint 的 `thread_id` |
| `user_query` / `context` | str / dict | 覆盖 | 原始输入，永不修改 |
| `understanding` | dict | 覆盖 | `{service, symptoms[], fault_type, severity_hint, missing_info[]}` |
| `plan` | dict | 覆盖 | `{goal, revision, steps:[{step_id, intent, tool_hint, status}]}` |
| `observations` | list[dict] | **append** | 每个工具结果的标准信封（已裁剪） |
| `evidence` | list[dict] | **append** | `{evidence_id, tool_call_id, claim, polarity, weight}` |
| `hypotheses` | dict[str, dict] | 合并 | 假设 → `{confidence, support[], contradict[], status}` |
| `called_fingerprints` | dict[str, int] | 合并 | `fingerprint → 调用次数`，去重依据 |
| `budget` | dict | 覆盖 | `{steps_used, max_steps, tool_calls_used, max_tool_calls}` |
| `pending_action` | dict \| None | 覆盖 | 待审批动作 `{tool, args, reason, risk_level}` |
| `approval` | dict \| None | 覆盖 | `{approval_id, decision, comment}` |
| `next_action` | str | 覆盖 | `call_tool / replan / request_approval / finish` |
| `report` | dict \| None | 覆盖 | 最终报告（同时落 reports 表） |
| `errors` | list[dict] | append | 非致命错误（工具失败、LLM 重试） |

**为什么 `evidence` 用 append 而不是覆盖**：证据是单调累积的，覆盖会丢失审计链；而 `hypotheses` 用 dict 合并，因为同一个假设会被反复修正置信度。
**踩坑预警**：append reducer 意味着**不能删除元素**。如果 replan 要"作废旧计划"，就改 `plan.revision` 并把旧计划历史记到 events 表，而不是从 list 里 pop。

> **学习锚点 2：State / Node / Edge**
> - **State** = 一块白板，每个节点读它、在上面写增量（返回 partial dict）。
> - **Node** = 一轮工作（调一次 LLM，或调一个工具），必须是**纯函数式的**：给定相同 state 得到相同输出（工具副作用除外）。
> - **Edge** = 交接规则。普通边表示"做完 A 就做 B"；**条件边**表示"看 state 里的某个字段决定去哪"，这正是动态决策的落点。
> - **Checkpointer** = 每走一步给白板拍张照（存 thread_id → snapshot）。HITL 恢复、崩溃续跑都靠它。

### 5.3 节点职责

| 节点 | 输入 | 输出（写入 state） | 调用 LLM | 主要失败点 |
| --- | --- | --- | --- | --- |
| `understand` | user_query, context | understanding | 是（结构化 JSON） | JSON 解析失败、服务名不在白名单 |
| `plan` | understanding, 历史 | plan（首次）/ plan(revision+1)（重规划） | 是 | 计划为空、步骤超上限 |
| `execute` | top plan step, evidence, called | observations, budget, called_fingerprints | 是（选工具 + 填参数） | 参数非法、工具异常、超时 |
| `analyze` | 最新 observation | evidence, hypotheses | 是 | 编造证据、置信度越界 |
| `decide` | evidence, hypotheses, budget | next_action, pending_action | 是 | 与规则冲突（以规则为准） |
| `approval` | pending_action | approval | 否（只 `interrupt`） | 审批过期、状态异常 |
| `report` | 全部 | report | 是（最后兜底模板） | schema 校验失败 |

**设计要点：`analyze` 只允许"认领"证据，不允许"发明"证据。** 它输出的每条 evidence 必须带 `tool_call_id`，且该 id 必须存在于 `observations` 里；否则丢弃并记一条 `evidence_rejected` 事件。这是防幻觉的硬约束，不是靠 prompt 求它别编。

### 5.4 条件边规则（`decide` 之后的路由）

| 条件（按优先级） | 去向 | 谁决定 |
| --- | --- | --- |
| `next_action = request_approval` 且 `pending_action.risk == destructive` | `approval` | LLM 提议，代码校验风险等级 |
| `next_action = call_tool` 且未见过的 fingerprint 且预算充足 | `execute` | LLM 提议，代码校验预算/去重 |
| `next_action = call_tool` 但 fingerprint 已调过 | `decide` 重试一次，第二次强制 `finish` | **代码**（LLM 无权覆盖） |
| `next_action = replan` 且 `plan.revision < 2` | `plan` | LLM 提议，代码限制重规划次数 |
| `next_action = finish` 且证据充分性规则通过 | `report` | **代码**校验，不通过则打回 `execute` |
| `steps_used >= max_steps - 2` | `report`（带"未完成排查"说明） | **代码** |
| 连续 2 轮 `analyze` 无新增证据（无进展检测） | `report`（带不确定性说明） | **代码** |

最后两行是**兜底**：即使 LLM 想继续，系统也会收口，并向用户诚实说明"证据不足，未定位根因"。这比编一个答案有价值得多。

### 5.5 一次真实执行的样子（场景一：服务正常但 API 异常）

| 步 | 节点 | state 的变化（人话版） |
| --- | --- | --- |
| 1 | understand | 服务=`order-service`（从"订单服务"映射），症状=`请求超时 + 5xx`，类型=`LATENCY`，严重度=`P1 候选` |
| 2 | plan | 计划 4 步：查服务状态 → 查 API 健康 → 查日志（含 timeout 关键词）→ 若指向下游则查下游 |
| 3 | execute | 调 `check_service_status(order-service)` → CPU 42%、内存 38%、pod Running |
| 4 | analyze | 证据 E1：服务层健康（支持"非进程崩溃"假设）；无矛盾 |
| 5 | decide | 证据不足（缺接口维度），`call_tool: check_api_health` |
| 6 | execute | `check_api_health(order-service, "/api/v1/orders")` → 503，p99 3.8s，错误率 31% |
| 7 | analyze | 新增假设 H2：**网关/下游依赖超时**，置信 0.7；与 H1「服务宕机」冲突，H1 置信降到 0.05 |
| 8 | decide | 需要日志佐证，且计划第 4 步尚未覆盖 → `call_tool: query_service_logs(keyword="timeout", window=30m)` |
| 9 | execute | 12 条日志，9 条含 `dial tcp payment-svc:8080: i/o timeout` |
| 10 | analyze | H2 置信 0.92，证据 E4/E5 直接指向 payment-svc 连接池耗尽 |
| 11 | decide | **规则判定证据充分**（覆盖 LATENCY 类型必需证据集）→ `finish` |
| 12 | report | 根因、证据链、影响面、建议（扩连接池 / 加熔断）、置信 0.92 |

注意第 5 步：**它没有按计划顺序去查日志**，而是因为"服务状态正常但 API 失败"这个观察，跳到了接口维度。这就是动态决策。

### 5.6 循环防护（五层，缺一不可）

| 层 | 机制 | 拦截什么 |
| --- | --- | --- |
| L1 | `fingerprint = sha1(tool_name + 归一化 args)` 去重表 | 同参数同工具重复调用 |
| L2 | 单工具上限（默认 2 次），超限视为"无进展" | 换着参数刷同一个工具 |
| L3 | 全局 `max_tool_calls`（默认 8） | 工具调用爆炸 |
| L4 | `max_steps`（默认 12）+ LangGraph `recursion_limit` | 节点间空转 |
| L5 | 无进展检测：连续 2 轮无新 evidence → 强制出报告 | 语义上的死循环 |

> LangGraph 的 `recursion_limit` 是**熔断器**（抛 `GraphRecursionError`），不是业务预算；业务预算必须自己算，因为要写进报告和日志。

---

## 6. Tool Calling 工具系统设计

> **学习锚点 3：Tool Calling 的真实机制**
> 不是"LLM 执行了代码"。真实链路是四步：
> ① 我们把工具名 + 描述 + JSON Schema 放进请求的 `tools` 字段；
> ② 模型**只输出一段 JSON**：`{"name": "check_api_health", "arguments": "{...}"}`（finish_reason = `tool_calls`）；
> ③ **我们的代码**解析、用 Pydantic 校验、再调用真实函数；
> ④ 把结果作为 `role="tool"` 的消息追加进对话，模型下一轮才"看到"结果。
> 关键：**模型全程没有执行权限，它只是提议了一次函数调用**。所有安全边界都在这第 ③ 步。

### 6.1 统一输入输出契约

每个工具返回同一个信封（`ToolResult`），LLM 和日志都读它：

```json
{
  "ok": true,
  "tool": "check_api_health",
  "summary": "order-service /api/v1/orders 返回 503，p99=3800ms，错误率 31%",
  "data": { "...": "结构化原始数据（按预算裁剪）" },
  "error": null,
  "latency_ms": 18,
  "truncated": false
}
```

- `summary` 给 LLM 看（≤300 字，人话），`data` 给分析和报告用。**日志量大时只回摘要 + 前 N 条**，这是控制上下文膨胀的关键。
- 失败也返回信封（`ok=false` + `error.code`），**不抛异常给模型**。模型看到结构化错误才能自我修正（比如服务名写错）。
- 错误码分级：`INVALID_ARGUMENT`（模型可修正）、`NOT_FOUND`（需换对象）、`UPSTREAM_TIMEOUT`（可重试一次）、`INTERNAL`（不可重试）。

### 6.2 工具清单

| 工具 | 关键参数 | 风险级 | 超时 | 幂等 | 数据来源 |
| --- | --- | --- | --- | --- | --- |
| `check_service_status` | service | safe | 5s | 是 | `mock_data/services.json` + 运行时覆盖 |
| `query_service_logs` | service, keyword?, start?, end?, limit≤50 | safe | 5s | 是 | `mock_data/logs/*.jsonl` |
| `check_api_health` | service, endpoint, window? | safe | 5s | 是 | `mock_data/api_health.json` |
| `analyze_error` | error_text 或 log_ids, service | safe | 20s（内含 LLM） | 是 | 调 LLM 做结构化归因 |
| `create_incident` | title, severity, scope, description | caution | 5s | 否（写库） | `incidents` 表 |
| `restart_service` | service, reason | **destructive** | 30s | 否 | 改运行时状态 → 必须审批 |

**`analyze_error` 的定位要讲清楚**：它不是一个"假装是工具"的东西，而是**把一次 LLM 归因封装成工具**，好处是：归因结果进入统一信封、被记入 tool_calls、可被测试、可被替换成规则版。如果面试官问"为什么不用 analyze 节点直接做"，答案是：**它是可被 Agent 显式选择的能力，而不是隐式流程的一环**，这给了 Agent"要不要做深度归因"的决策权。

**`restart_service` 的模拟语义**：它真的会修改进程内的模拟环境（该服务状态 → `Restarting` → 3 秒后 `Running`，并清空错误日志窗口）。这样 Agent 重启后必须**再查一次状态来验证**，形成"动作 → 验证"的闭环（这一点很多同类项目没有，是加分项）。

### 6.3 参数安全（这是"不让 LLM 执行任意代码"的落点）

1. **Schema 约束**：Pydantic 模型 → `model_json_schema()` → 直接作为 function schema，唯一事实源。
2. **枚举白名单**：`service` 只能是注册表里的 5 个服务；`severity` 只能是 P0–P3；越界直接 `INVALID_ARGUMENT`。
3. **不接收任何自由文本命令**：没有 `command: str` 这种参数，`restart_service` 只会重启白名单内的服务。
4. **无 shell / 无 eval / 无动态 import**：工具是静态注册的函数，LLM 无法新增工具。
5. **参数快照入库**：`tool_calls.args` 存归一化后的 JSON，事后可复现。

### 6.4 模拟数据设计（决定演示效果）

- 5 个服务（gateway / order / payment / user / inventory）的元数据、依赖拓扑、最近变更（"payment 昨天扩容过连接池"这类线索）。
- 日志按 `(service, scenario, time_window)` 组织成 jsonl，**确定性**（固定种子），保证测试可重复。
- 场景切换：任务提交时可选 `scenario` 参数（默认 `auto`，由 query 关键词选），这样 3 个演示场景可一键复现，也方便写 E2E 测试。
- 每个场景预置"**期望证据集**"（expected_evidence_set），供评估脚本计算工具覆盖率和冗余率。

---

## 7. 动态决策机制（项目最核心的部分）

### 7.1 证据板（Evidence Board）——把"我觉得"变成"我有"

```json
{
  "evidence_id": "E4",
  "tool_call_id": "tc_7f3a",
  "claim": "payment-svc:8080 连接超时，30 分钟内 9 次",
  "polarity": "supports",
  "target": "H2",
  "weight": 0.9
}
```

每个假设是一个可被证据加/减分的对象：

```json
{
  "H2": {
    "cause": "下游 payment-svc 连接池耗尽导致请求堆积超时",
    "confidence": 0.92,
    "support": ["E4", "E5"],
    "contradict": [],
    "required_evidence": ["service_status", "api_health", "logs(timeout)"]
  }
}
```

### 7.2 裁决规则（代码，不是 prompt）

`decide` 节点里，LLM 的输出只是**建议**，最终 `next_action` 由 `policy.evaluate(state)` 修正：

| 规则 | 内容 | 作用 |
| --- | --- | --- |
| R1 | 证据充分性：故障类型对应的**必需证据集**全部覆盖（或明确记为 `unavailable` 并附原因） | 防止"只看了一个指标就下结论" |
| R2 | 一致性：最高置信假设 ≥ 0.6 且无未解决的反证 | 防止自相矛盾的报告 |
| R3 | 预算：`tool_calls_used >= max_tool_calls - 1` → 只能 `finish` | 防止预算外调用 |
| R4 | 去重：目标 fingerprint 已存在 → 拒绝，并要求 LLM 换方向或收口 | 防止重复调用 |
| R5 | 无进展：连续 2 轮无新证据 → 强制 `finish`，报告必须写"未定位" | 防止语义死循环 |
| R6 | 风险：`pending_action.risk == destructive` 且未审批 → 只能走 `approval`，**且工具不会被执行** | 安全兜底 |

**必需证据集按故障类型定义**（这是"识别故障类型"的真正用途）：

| 故障类型 | 必需证据 | 典型工具序列 |
| --- | --- | --- |
| `LATENCY` | 服务状态 + API 健康 + 含超时关键词的日志 | status → api_health → logs |
| `ERROR_5XX` | API 健康 + 错误日志 + 下游依赖状态 | api_health → logs → status(下游) |
| `UNAVAILABLE` | 服务状态 + 进程/端口信息 + 最近变更 | status → logs → incidents |
| `RESOURCE_PRESSURE` | 服务状态 + 资源趋势日志 | status → logs(OOM/GC) |
| `UNKNOWN` | ≥2 个不同维度工具 + 一次 `analyze_error` | 自由探索 |

### 7.3 什么时候重规划（`replan`）

只在这三种情况允许重规划，且最多 2 次：

1. 当前计划剩余步骤**全部指向已被证伪的假设**（例如计划去查 payment 日志，但 payment 刚被证明健康）；
2. 新证据指向一个**计划里完全没有的服务**（跨服务故障扩散）；
3. 工具连续失败，原路径不可达（如日志服务不可用）。

重规划不是"重新想一遍"，而是**带上已有证据和失败原因**重新生成计划，旧计划保留在 events 里，`plan.revision` 自增。

> **学习锚点 4：LLM 怎么根据工具结果决定下一步？**
> 它"看到"的内容是三个东西的拼接：①当前计划及每步状态；②证据板摘要（不是全部原始日志）；③上一步观察结果 + 剩余预算 + 已调用过的工具清单。然后它输出一个结构化决策 `{next_action, tool, args, reason}`。
> 所以"动态决策"不是玄学：**它是把状态压缩成一段可读上下文，再让它选一个枚举值**。可控性来自：枚举有限、参数有 schema、结果被规则二次校验。

---

## 8. Memory 设计

> **学习锚点 5：Memory 与上下文窗口的区别**
> 上下文窗口是**一次模型调用的物理容量**（比如 32k token），用完就丢；Memory 是**跨调用的持久化机制**，必须由我们主动决定"读什么、写什么、什么时候压缩"。把全部历史塞进 prompt 不是 Memory，是偷懒，而且必然崩。

四层设计：

| 层 | 载体 | 生命周期 | 用途 | 进 prompt 吗 |
| --- | --- | --- | --- | --- |
| L1 工作记忆 | LangGraph State | 单次任务 | 当前假设、证据、预算 | 是（摘要后） |
| L2 任务轨迹 | `events` 表 | 永久 | 审计、调试、日志 API | **否**（只用于 UI 与排障） |
| L3 任务档案 | `tasks` / `reports` / `incidents` | 永久 | 历史查询、复盘 | 否（按需摘要） |
| L4 长期经验 | 历史报告摘要（P2 可选向量检索） | 永久 | "上次类似故障怎么解的" | 仅 Top-1 摘要，≤200 字 |

Prompt 组装预算（每次 LLM 调用的硬上限，约 4k token）：

| 内容 | 预算 | 压缩策略 |
| --- | --- | --- |
| system prompt | 400 | 按节点拆成不同 prompt，不共用巨型 prompt |
| 用户输入 | 300 | 原样 |
| 理解 + 计划 | 500 | 只给未完成步骤 |
| 证据板 | 800 | 每条 ≤60 字，最多 8 条，低权重的折叠成计数 |
| 最近 3 次工具结果 | 1200 | logs 只留前 10 条 + 计数；超长 `data` 截断并标 `truncated` |
| 决策指令 + 输出 schema | 400 | 固定 |

超出预算时按"最旧的 observation → 最低权重的 evidence → 计划细节"顺序裁剪，**永不裁掉输出 schema**。

---

## 9. Human-in-the-loop 设计

> **学习锚点 6：HITL 如何暂停与恢复**
> `interrupt(value)` 不是在内存里"挂起一个协程"，它的实际动作是：**把当前 checkpoint 落盘 → 抛出中断信号 → 本次 `ainvoke` 结束返回**。此时进程可以退出、可以重启。
> 恢复时用 `Command(resume=decision)` + 同一个 `thread_id` 再调一次，LangGraph 从 checkpoint 恢复，**被中断的节点从函数开头重新执行**。
> 最后一句决定了实现方式：**`interrupt()` 之前的节点内不能有不可重复的副作用**（见 9.3）。

### 9.1 时序

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API
    participant S as TaskService
    participant G as LangGraph
    participant D as DB
    C->>A: POST /agent/run
    A->>S: create_task()
    S->>D: INSERT task(PENDING)
    A-->>C: 202 {task_id}
    S->>G: ainvoke(state, thread_id=task_id)
    G->>G: ... execute → analyze → decide
    G->>D: approval(PENDING) + event(WAITING_APPROVAL)  ← 幂等 upsert
    G->>G: interrupt({action, args, reason, risk})
    G-->>S: {__interrupt__: [...]}（本轮结束，图暂停）
    S->>D: UPDATE task SET status=WAITING_APPROVAL
    C->>A: GET /tasks/{id} → status=WAITING_APPROVAL + pending_approval
    C->>A: POST /tasks/{id}/approve
    A->>S: approve(approval_id)
    S->>D: UPDATE approval=APPROVED, task=RUNNING
    S->>G: ainvoke(Command(resume={"approved": true, "comment": ...}), 同 thread_id)
    G->>G: 节点重放 → 执行 restart_service → 再查状态验证
    G->>G: analyze → decide → report
    G-->>S: 最终 state
    S->>D: UPDATE task=COMPLETED + INSERT report
    C->>A: GET /tasks/{id}/report → 200
```

### 9.2 状态机

```
PENDING → RUNNING → COMPLETED
             │  ├→ FAILED（不可恢复错误）
             │  ├→ TIMEOUT（超过任务总时限）
             │  └→ WAITING_APPROVAL ──approve──▶ RUNNING
             │            └────reject────▶ RUNNING（继续，但该动作作废）
             │            └────expired───▶ COMPLETED（报告写"未执行危险动作"）
             └→ INTERRUPTED（进程重启时发现残留 RUNNING）
```

`WAITING_APPROVAL` 是**一等状态**，不是布尔字段。客户端靠轮询它来决定是否渲染审批卡片。

### 9.3 三个必须讲清楚的实现细节（面试高频追问）

1. **`pending_action` 必须在 `decide` 节点写进 state，而不是 `approval` 节点。**
   因为 `interrupt()` 所在节点的 state 更新不会被提交（节点没跑完）。所以 `approval` 节点里只能：读 `pending_action` → `interrupt()` → 恢复后读 `approval` 决定执行或跳过。恢复时节点从头重放，此时函数前部**没有任何副作用**，天然安全。
2. **`approval` 记录用确定性主键 + upsert。**
   `approval_id = hash(task_id + step_no + fingerprint)`。即使节点重放，也只会命中同一条记录，不会产生重复审批单。
3. **checkpoint 与业务库分文件。**
   `data/app.sqlite`（业务表）与 `data/checkpoints.sqlite`（LangGraph）分开，都用 WAL + `busy_timeout=5000`。否则图状态写入和业务写入会抢同一个写锁，偶发 `database is locked`——这是最容易在演示当天炸的坑。

### 9.4 审批的另外三条规则

- **超时**：`expires_at` 默认 30 分钟。后台 janitor 每 60 秒扫一次，过期的审批置 `EXPIRED`，任务恢复执行但**跳过危险动作**，报告里明确写"因审批超时未执行重启"。
- **拒绝不是失败**：拒绝后回到 `analyze`，把"人工拒绝"作为一条负向证据（`polarity=refutes`, `target=该动作`），Agent 必须换一条排查路径或收口。
- **审批即记录**：谁批的、什么时候、什么理由、当时的风险级，全部落 `approvals` 表，可审计。

---

## 10. 数据库设计

7 张表。所有时间用 UTC ISO8601 字符串（SQLite 友好、MySQL 可转 `DATETIME`），主键用 ULID（`char(26)`，按时间有序，便于分页）。

### 10.1 `tasks`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | char(26) PK | ULID = thread_id |
| `status` | varchar(20), idx | 见状态机 |
| `query` | text | 用户原始描述 |
| `scenario` | varchar(32) | 演示场景，默认 auto |
| `service` / `fault_type` / `severity` | varchar | understand 的结果（冗余存储便于筛选） |
| `plan` | JSON | 最终计划快照 |
| `root_cause` / `confidence` | text / float | 报告摘要字段（便于历史搜索） |
| `steps_used` / `tool_calls_used` | int | 预算消耗 |
| `error_code` / `error_message` | varchar / text | 失败原因 |
| `idempotency_key` | varchar(64) UNIQUE NULL | 防重复提交 |
| `version` | int | 乐观锁，防 runner 与 approve 并发覆盖 |
| `created_at` / `started_at` / `finished_at` / `updated_at` | varchar(32) | |

索引：`(status, created_at DESC)`、`(created_at DESC)`。

### 10.2 `events`（Agent 执行日志 / 可追溯性的核心）

| 列 | 说明 |
| --- | --- |
| `id` INTEGER PK AUTOINCREMENT | 全局单调，直接做分页游标 |
| `task_id` idx | |
| `step_no` | 第几步 |
| `node` | understand / plan / execute / … |
| `event_type` | `node.start` `node.end` `llm.call` `tool.call` `tool.result` `evidence.added` `approval.requested` `error` |
| `level` | INFO / WARNING / ERROR |
| `message` | 一句话摘要 |
| `data` JSON | 结构化详情（**已脱敏**） |
| `duration_ms` | 节点耗时 |

索引：`(task_id, id)`。这张表就是 `GET /tasks/{id}/logs` 的数据源，也是排障时唯一的真相来源。

### 10.3 `tool_calls`

`id, task_id(idx), step_no, tool_name, args JSON, status(success|error|rejected|timeout), result JSON, error_code, error_message, latency_ms, fingerprint, approval_id NULL, created_at`

独立于 events 的理由：要能算"工具调用准确率 / 冗余率 / 平均延迟"这类指标，从 events 的 JSON 里抠太痛苦。

### 10.4 `approvals`

`id, task_id(idx), step_no, action, args JSON, reason, risk_level, status(pending|approved|rejected|expired), created_at, expires_at, decided_at, decided_by, comment, idempotency_key UNIQUE`

索引：`(status, expires_at)` 给 janitor 用。

### 10.5 `reports`

`id, task_id UNIQUE FK, summary, root_cause, severity, confidence, evidence JSON, actions_taken JSON, recommendations JSON, uncertainties JSON, schema_version, model, created_at`

独立成表而不是塞进 `tasks`：报告是有版本的对外契约（`schema_version`），将来加字段/改结构不影响任务生命周期表；历史搜索也主要查这张表。

### 10.6 `incidents`

`id, task_id, title, severity, scope, description, status(open|acknowledged|resolved), created_at`

### 10.7 MySQL 迁移预案（写进注释，不写代码）

- 不使用 SQLite 专有语法（`INSERT OR REPLACE`、`AUTOINCREMENT`、`PRAGMA`）。
- JSON 列用 SQLAlchemy 通用 `JSON` 类型，MySQL 侧由方言映射到 `JSON`。
- 所有字符串字段给长度；`text` 只用于明确的长文本。
- 时间统一 UTC + `timezone=True` 的语义约定（SQLite 存字符串）。
- 换库只改 `DATABASE_URL`；表结构用 Alembic 管理（P7 引入，v1 先用 `create_all` + 幂等初始化）。

---

## 11. API 设计

统一前缀 `/api/v1`。统一错误信封：

```json
{"error": {"code": "APPROVAL_NOT_PENDING", "message": "该任务当前没有待审批操作", "details": {"task_id": "01J..."}, "request_id": "req_..."}}
```

| 方法 | 路径 | 成功码 | 说明 |
| --- | --- | --- | --- |
| POST | `/agent/run` | **202** | 提交任务，立即返回 `task_id`（不阻塞） |
| GET | `/tasks/{id}` | 200 | 状态 + 当前节点 + 进度 + 待审批摘要 |
| GET | `/tasks/{id}/report` | 200 / **409** | 未完成时 409 `REPORT_NOT_READY` |
| GET | `/tasks/{id}/logs` | 200 | 游标分页 `?after_id=&limit=&level=&node=` |
| POST | `/tasks/{id}/approve` | 200 / **409** / **410** | 无待审批 409；已过期 410 |
| POST | `/tasks/{id}/reject` | 200 / 409 / 410 | 同上 |
| GET | `/tasks` | 200 | `?status=&limit=&cursor=`，返回 `next_cursor` |
| GET | `/tools` | 200 | 列出工具及 JSON Schema（演示/调试用） |
| GET | `/healthz` | 200 | 存活 + DB 连通 |

**`POST /agent/run` 请求**：

```json
{"query": "订单服务突然无法访问，最近请求经常超时", "service": null, "scenario": "auto", "idempotency_key": "demo-001"}
```

**202 响应**：

```json
{"task_id": "01J9Z...", "status": "PENDING", "links": {"self": "/api/v1/tasks/01J9Z...", "report": "/api/v1/tasks/01J9Z.../report"}}
```

**为什么是 202 而不是 200**：202 的语义就是"已受理，尚未完成"。同时避免把 5–30 秒的 Agent 执行塞进 HTTP 请求生命周期（超时、连接复用、浏览器取消，全是坑）。

**长任务方案（v1）**：进程内 `asyncio.create_task` + `Semaphore(2)` 限流 + 任务总时限 180s。
**必须告知的约束**：内存中的 `TaskRunner` 只在单 worker 有效，所以 v1 用 `uvicorn --workers 1` 启动；多 worker 方案留接口（`TaskQueue` 协议，P9 接 Redis Stream）。这条写进 README 的"已知限制"，不是藏着。

**幂等**：`idempotency_key` 相同则返回已有 task_id（201→200 语义），防止用户连点两次生成两条任务。

**轮询 vs SSE**：v1 用轮询（简单、面试现场不会因为反代缓冲翻车）；`GET /tasks/{id}/logs?after_id=` 天然支持增量拉取。SSE 列 P2。

---

## 12. 配置与可观测性

### 12.1 配置（pydantic-settings，`.env` 驱动）

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `APP_ENV` / `APP_PORT` | dev / 8000 | |
| `DATABASE_URL` | `sqlite+aiosqlite:///./data/app.sqlite` | |
| `CHECKPOINT_DB_URL` | `./data/checkpoints.sqlite` | |
| `LLM_PROVIDER` | `openai_compat` | `mock` 用于测试/离线演示 |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | — / — / — | 三者全部走环境变量 |
| `LLM_TIMEOUT_S` / `LLM_MAX_RETRIES` | 30 / 2 | |
| `AGENT_MAX_STEPS` / `AGENT_MAX_TOOL_CALLS` / `AGENT_TASK_TIMEOUT_S` | 12 / 8 / 180 | |
| `APPROVAL_TTL_MINUTES` | 30 | |
| `TASK_CONCURRENCY` | 2 | |
| `LOG_LEVEL` / `LOG_FORMAT` | INFO / json | |

启动时 `Settings` 校验：缺 key 且 `LLM_PROVIDER != mock` 直接 fail-fast，并打印"缺哪个变量"（不打印值）。

### 12.2 日志

标准库 logging + JSON formatter + `contextvars` 注入 `task_id` / `request_id`，保证任何一行日志都能定位到任务。

每条事件字段：`ts, level, event, task_id, step_no, node, tool, duration_ms, message, data, request_id`。

**脱敏**（在 formatter 里做，不靠人记）：键名匹配 `api_key|authorization|token|secret|password|cookie` → 值替换为 `***`；`base_url` 只记 host。LLM 的完整 prompt 只允许在 `LOG_LEVEL=DEBUG` 且显式 `LOG_LLM_PROMPT=true` 时记录。

### 12.3 指标（写进 `/docs/metrics.md`，P7 接 Prometheus 可选）

`agent_task_total{status}`、`agent_steps_per_task`、`tool_call_total{tool,status}`、`tool_latency_ms{tool}`、`llm_tokens_total{node}`、`approval_total{decision}`、`agent_task_duration_s`。

---

## 13. 异常处理矩阵

| 场景 | 检测点 | 处理 | 任务终态 | 用户看到 |
| --- | --- | --- | --- | --- |
| LLM 超时 / 5xx | `LLMClient` | 指数退避重试 2 次；仍失败 → 该节点降级为规则版（understand 用关键词、decide 用 R1–R6） | 继续 | 无感（日志记 `llm.degraded`） |
| LLM 返回非 JSON | 解析层 | 修复提示重问 1 次 → 仍失败用降级值 | 继续 | 无感 |
| 工具参数非法 | Pydantic | 返回 `INVALID_ARGUMENT` 信封给模型；同工具连续 2 次非法 → 记 `tool.blocked`，强制换路 | 继续 | 无感 |
| 工具内部异常 | 注册表包装 | 捕获为 `INTERNAL` 信封，**不中断图**；计入无进展计数 | 继续 | 无感 |
| 工具超时 | `asyncio.wait_for` | `UPSTREAM_TIMEOUT`，可重试 1 次 | 继续 | 无感 |
| 审批超时 | janitor | 审批置 `EXPIRED`，跳过动作继续 | COMPLETED | 报告注明"未执行" |
| 审批状态异常（重复 approve） | 乐观锁 + 状态校验 | 409 `APPROVAL_ALREADY_DECIDED` | 不变 | 明确报错 |
| 任务超时（>180s） | runner | 取消 asyncio task，写 `TIMEOUT` + 部分报告 | TIMEOUT | 已有证据 + 说明 |
| 进程重启时残留 RUNNING | 启动对账 | 置 `INTERRUPTED`，提供 `POST /tasks/{id}/resume`（P2） | INTERRUPTED | 可续跑 |
| DB 写失败 | service 层 | 重试 1 次 → 500 + `request_id` | 保持上一状态 | 可凭 request_id 排障 |
| 报告 schema 校验失败 | report 节点 | 重生成 1 次 → 模板兜底（用已有证据拼装） | COMPLETED | 结构完整的降级报告 |

设计原则：**单个工具/单次模型调用的失败，不应该让整个任务失败**。只有"无法持久化状态"这种基础设施故障才让任务 FAILED。

---

## 14. 项目目录结构

```
OpsPilot/
├── app/
│   ├── main.py                  # create_app()，注册路由/中间件/生命周期
│   ├── cli.py                   # 离线跑一次任务（无 HTTP，调试用）
│   ├── api/
│   │   ├── deps.py              # 依赖注入（session、services）
│   │   ├── middleware.py        # request_id、异常→HTTP 映射、耗时日志
│   │   └── v1/
│   │       ├── router.py
│   │       └── endpoints/{tasks.py, approvals.py, tools.py, health.py}
│   ├── core/
│   │   ├── config.py            # Settings
│   │   ├── logging.py           # JSON formatter + 脱敏 + contextvar
│   │   ├── exceptions.py        # AppError 体系 + code
│   │   ├── ids.py               # ULID
│   │   └── clock.py
│   ├── db/
│   │   ├── session.py           # engine / session factory / WAL 设置
│   │   └── init_db.py           # 建表 + 幂等种子
│   ├── models/                  # task.py tool_call.py event.py approval.py report.py incident.py
│   ├── schemas/                 # task.py agent.py tool.py approval.py report.py common.py
│   ├── repositories/            # task_repo.py event_repo.py tool_call_repo.py approval_repo.py report_repo.py
│   ├── services/
│   │   ├── task_service.py      # 创建/查询/状态迁移（唯一改 status 的地方）
│   │   ├── runner.py            # TaskRunner：create_task + Semaphore + 对账 + janitor
│   │   ├── agent_runner.py      # 把 graph 的产出映射成 DB 写入
│   │   ├── approval_service.py
│   │   └── report_service.py
│   ├── agent/
│   │   ├── graph.py             # 建图、条件边、compile(checkpointer)
│   │   ├── state.py             # TypedDict + reducer
│   │   ├── routing.py           # 纯函数路由（可单测，不调 LLM）
│   │   ├── policy.py            # R1–R6 裁决 + 预算/去重
│   │   ├── prompts/{understand,plan,execute,analyze,decide,report}.py
│   │   ├── nodes/{understand,plan,execute,analyze,decide,approval,report}.py
│   │   └── llm/{base.py, openai_client.py, mock_client.py, schema_repair.py}
│   ├── tools/
│   │   ├── base.py              # BaseTool / ToolResult / 风险级
│   │   ├── registry.py          # 注册、schema 导出、统一调用包装（超时/异常/计时）
│   │   ├── mock_env.py          # 可变的模拟环境（重启后状态会变）
│   │   └── impl/{service_status.py, service_logs.py, api_health.py, analyze_error.py, create_incident.py, restart_service.py}
│   │       └── data/{services.json, api_health.json, logs/*.jsonl, scenarios.json}
│   └── observability/emitter.py # 事件发射器（唯一写 events 的入口）
├── tests/
│   ├── unit/{test_tools_*.py, test_policy.py, test_routing.py, test_llm_client.py}
│   ├── integration/{test_graph_scenarios.py, test_hitl.py, test_runner.py}
│   ├── e2e/{test_api.py, test_three_scenarios.py}
│   ├── fixtures/{mock_responses/*.json, scenarios/*.json}
│   └── conftest.py
├── scripts/{seed_demo.py, run_scenario.py, eval.py, export_graph.py}
├── docs/{01-architecture-design.md, 02-workflow.md, adr/0001-*.md}
├── deploy/{Dockerfile, docker-compose.yml}
├── pyproject.toml · .env.example · Makefile · README.md · LICENSE · .gitignore
```

（约 45 个 Python 文件。看起来多，但每个文件 50–200 行，比一个 1500 行的 `main.py` 好维护得多，也更能体现"工程组织"。）

---

## 15. 开发阶段划分与验收标准

| 阶段 | 交付物 | 验收标准（可执行） | 预计 |
| --- | --- | --- | --- |
| **P1 设计** | 本文档 | 3 个演示场景的期望证据集写死；表结构/API 冻结 | 0.5 天 |
| **P2 基础工程** | 配置/日志/DB/路由骨架 | `uvicorn app.main:app` 起服务；`curl /healthz` → 200；`/docs` 可打开；日志是 JSON 且带 `request_id`；`pytest` 有 1 个通过；建表脚本幂等跑两次不报错 | 2 天 |
| **P3 工具系统** | 6 个工具 + 模拟数据 + 注册表 | `python -m app.cli tools` 打印 6 个工具的 JSON Schema；每个工具 3 类单测（正常/参数非法/内部异常）；工具信封字段齐全；`restart_service` 硬编码拒绝无审批调用 | 3 天 |
| **P4 Agent 工作流** | 图、7 节点、条件边、预算 | `python -m app.cli run "订单服务..." --mock` 跑通场景一并输出报告；`export_graph.py` 导出 mermaid；单测覆盖：证据不足→继续、证据充分→收口、重复调用被拦、max_steps 触发收口 | 5 天 |
| **P5 记忆与审批** | 持久化 + HITL | **杀手级验收**：触发审批 → 杀掉进程 → 重启服务 → `approve` → 图恢复并完成（证明 checkpointer 真的生效）；拒绝路径正常收口；审批过期被 janitor 处理 | 3 天 |
| **P6 API** | 7+2 个端点 | `POST /run` 返回 202；轮询到 `COMPLETED`；审批期间 `GET /tasks/{id}` 显示 `WAITING_APPROVAL`；重复 approve 返回 409；未完成取报告返回 409 | 2 天 |
| **P7 测试/可观测/部署** | 覆盖率、异常矩阵、Docker | 核心模块覆盖率 ≥75%；异常矩阵每条有对应测试；`docker compose up` 后同样能跑通三个场景；`GET /logs?after_id=` 能增量拉取 | 3 天 |
| **P8 交付** | README + 演示 | README 含架构图/工作流图/三步启动/curl 示例/截图或动图；3 个场景一键复现（`make demo1/2/3`）；GitHub Actions 跑 pytest | 2 天 |

合计约 **20.5 人天**（大三课余 4–6 周）。**每个阶段结束都要能跑起来**，不允许"先写完再一起调"。

---

## 16. 测试与评估策略

### 16.1 三层测试

1. **纯逻辑层（不碰 LLM / DB）**：`policy.py`、`routing.py`、工具参数校验。这些是纯函数，覆盖率高、跑得飞快，是"核心业务不依赖大模型"的落点。
2. **图集成层（Mock LLM）**：`MockLLM` 按"节点 → 第 n 次调用"返回预置 JSON（存 `tests/fixtures/mock_responses/*.json`）。跑完整图，断言最终 state 和 DB 记录。
3. **API 层**：`httpx.AsyncClient` + 临时 SQLite + Mock LLM，覆盖 202→轮询→审批→报告全链路，以及 404/409/410/422。

**真实 LLM 测试**打 `@pytest.mark.llm`，默认 skip，CI 不跑（防止偶发失败和烧钱）。

### 16.2 三个演示场景 = 三个 E2E 用例

| 场景 | 故障设计 | 期望 Agent 行为 | 断言 |
| --- | --- | --- | --- |
| S1 API 异常但服务正常 | order 服务 Running/CPU 正常；`/api/v1/orders` 503；日志有 `payment-svc timeout` | 不误判为宕机；转向 API + 日志；定位下游连接池 | 必调 `check_api_health`；最终 root_cause 含 `payment`；**不得**调 `restart_service` |
| S2 异常日志需深挖 | 日志有大量 `OutOfMemoryError` + GC 长停顿；状态显示内存 94% | 从日志关键词触发 `analyze_error`，再看资源趋势 | 调用 `analyze_error`；置信度 ≥0.7；报告含证据引用 |
| S3 需要重启 | order 进程假死，日志无有效信息，状态 `unhealthy` | 判断需 `restart_service` → 触发审批 → 批准后执行 → 再查状态验证 | 任务进入 `WAITING_APPROVAL`；未审批前无 tool_call 记录；批准后 `tool_calls` 有 restart 且随后有 status 复查 |

### 16.3 评估指标（`scripts/eval.py`）

| 指标 | 定义 | 目标 |
| --- | --- | --- |
| 任务成功率 | 根因命中 expected_label | ≥ 90%（Mock）/ ≥ 75%（真实模型 5 次取多数） |
| 证据覆盖率 | 实际调用 ∩ 期望证据集 / 期望证据集 | ≥ 0.8 |
| 冗余调用率 | 重复 fingerprint 次数 / 总调用 | 0（被拦截即算 0） |
| 平均步数 | steps_used | ≤ 8 |
| 报告合法性 | Pydantic 校验通过 | 100% |
| 审批触发正确率 | 该审批时审批、不该审批时不审批 | 100%（规则保证） |

---

## 17. 设计自审：我主动修正的 5 个问题

1. **进程内 TaskRunner 与多 worker 冲突** → 原方案在 `--workers 4` 下会重复执行同一任务。改为：v1 强制 `--workers 1` + 启动对账 + `TaskQueue` 接口预留。
2. **checkpointer 与业务库同文件** → 高并发写入时 `database is locked`。改为双 SQLite 文件 + WAL + `busy_timeout`。
3. **在 `interrupt()` 前写审批记录** → 恢复时节点重放，产生重复审批单。改为：`pending_action` 提前写进 state，审批单用确定性 ID upsert。
4. **让 LLM 自己判断"证据够了"** → 不可测、爱编造。改为 R1–R6 规则裁决，LLM 只提议；证据必须带真实 `tool_call_id`。
5. **报告直接存 `tasks.report_json`** → 报告结构一改就要动任务表，且历史搜索困难。改为独立 `reports` 表 + `schema_version`。

还有一个**主动砍掉的设计**：原计划做"历史相似故障向量检索"。砍掉的理由是：v1 只有十几次历史任务，检索质量无法验证，引入 embedding + 向量库只会增加部署复杂度，却讲不出可信的效果。放到 P9，等真有数据量再说。

---

## 18. 非目标与已知限制

**明确不做**：真实 SSH/SSH 批量执行、真实监控接入（Prometheus API）、多租户与 RBAC、前端 SPA（只提供 `/docs` + 一个极简 HTML demo）、K8s 部署、消息队列。

**已知限制（写进 README，面试时主动说，反而加分）**：单进程执行器；SQLite 写并发有限；模拟数据是静态 fixture；`analyze_error` 的归因质量取决于模型；没有对工具副作用做分布式事务。

---

## 19. 面试叙事（怎么讲这个项目）

**30 秒版**：这是一个基于 LangGraph 的运维排查 Agent，核心不是"能调大模型"，而是"用证据板 + 规则裁决 + 预算控制，把不可控的 LLM 变成可控的排查流程"。它能根据工具返回结果动态改计划，危险操作走真中断审批，全流程可按 task_id 追溯，核心逻辑用 Mock 在离线环境下全量测试。

**三个可深挖的技术点**：
1. **决策权分层**：LLM 提议、代码裁决，因此可测、可复现、有安全边界。
2. **HITL 的工程实现**：`interrupt()` + checkpointer + 跨进程恢复，以及"节点重放不能有副作用"这个坑。
3. **Agent 评估**：证据覆盖率、冗余调用率、步数，而不是"看起来答得对"。

**大概率被追问的问题**（提前准备）：
- 为什么不用 `create_react_agent` 一行搞定？→ 因为它把控制流藏起来了，我要插预算、去重、审批，而且它测不了分支。
- LLM 判断错了怎么办？→ 规则兜底 + 预算收口 + 报告如实写"未定位"。
- 怎么保证不重复调用工具？→ fingerprint 去重 + 单工具上限 + 无进展检测（五层）。
- 并发怎么处理？→ 单 worker + 信号量，接口预留队列；并说明为什么这是权衡不是缺陷。
- 怎么评估效果？→ 三个 golden 场景 + 六个指标 + Mock/真实双跑。

---

**下一阶段入口**：P2 基础工程。我会先给"目录 + 配置 + 日志 + DB + healthz"的具体文件清单和逐个文件的设计讲解，确认能跑起来后再进 P3。
