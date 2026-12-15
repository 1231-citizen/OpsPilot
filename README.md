<div align="center">

# OpsPilot

**基于 LangGraph 的智能运维故障排查 Agent**

输入一句故障描述 → 自主制定排查计划 → 调用模拟运维工具 → 根据结果动态调整 → 需要重启时挂起等人工审批 → 输出结构化诊断报告

![python](https://img.shields.io/badge/python-3.11%2B-3776AB)
![tests](https://img.shields.io/badge/tests-131%20passed-brightgreen)
![coverage](https://img.shields.io/badge/coverage-84%25-yellowgreen)
![license](https://img.shields.io/badge/license-MIT-blue)

</div>

---

## 这是什么

OpsPilot 把"线上故障排查"建模成一个**由证据驱动的闭环控制问题**：

- **LLM 负责提议**：理解故障、制定计划、选择工具、更新假设；
- **代码负责裁决**：预算、去重、风险等级、证据是否充分；
- **人负责兜底**：高危操作必须人工批准，拒绝后不允许换个理由再问一次。

核心不是"能调大模型"，而是**让 LLM 的判断失误不会演变成线上事故**。

## 这不是什么

| 它看起来像 | 实际不是 |
| --- | --- |
| 一个会调函数的聊天机器人 | 控制流由工具返回结果决定，有环、有分支、有预算、有安全闸门 |
| 一个固定顺序的 Chain（查状态→查日志→出报告） | 证据不足会继续查、证据变了会改计划、重复调用会被拦、预算耗尽会收口 |
| 一个"弹窗假装暂停"的 demo | `interrupt()` + SQLite checkpointer，**进程退出后仍可恢复** |
| 一个 RAG 问答 | 没有向量库；失败模式是"调错工具/证据不足下结论"，不是"检索不准" |

### 与普通 RAG / ChatBot / 固定 Chain 的区别

| 维度 | 典型 RAG / Chain | OpsPilot |
| --- | --- | --- |
| 控制流 | 单向，一次前向 | 有环图：`execute → analyze → decide → execute` |
| 状态 | stateless | 跨节点、跨请求、**跨进程**存活 |
| 副作用 | 无 | 建单、重启；必须可审计、可拦截 |
| 何时结束 | 文本生成完 | 证据充分 / 预算耗尽 / 人工拒绝，**由规则判定** |
| 失败模式 | 答得不准 | 调错工具、重复调用、证据不足下结论、死循环 |
| 主要工程量 | 检索与 prompt | 状态机、工具契约、审批、可观测、测试 |

---

## 核心能力

- **动态决策**：七个节点的有环图；证据不足继续查，最高置信假设被证伪会自动重规划
- **工具系统**：6 个模拟运维工具，统一信封、参数校验、超时、风险分级、执行日志
- **人工审批**：重启类高危操作 `interrupt()` 真挂起，批准后才执行，执行后**必须再查一次状态验证**
- **预算与去重**：五层防护（指纹去重 / 单工具上限 / 全局上限 / 最大步数 / 无进展熔断）
- **可追溯**：`tasks / events / tool_calls / approvals / reports / incidents` 六张表，一条 `task_id` 追到底
- **离线可跑**：`LLM_PROVIDER=mock` 用规则替身，无网络无 Key 也能完整演示三个场景
- **可测试**：131 个用例、84% 覆盖率，核心决策逻辑不依赖真实模型

---

## 架构

```mermaid
flowchart LR
    U[用户 / 告警系统] -->|POST /agent/run| API[FastAPI]
    API --> TS[TaskService]
    TS --> DB[(SQLite<br/>tasks / events /<br/>tool_calls / approvals / reports)]
    TS -->|submit| RUN[AgentRunner]
    RUN --> G[LangGraph StateGraph]
    G --> TR[ToolRegistry<br/>6 个模拟工具]
    G --> CP[(checkpoints.sqlite)]
    RUN -->|每个节点产出| DB
    U -->|approve / reject| AP[ApprovalService]
    AP --> RUN
```

分层（依赖只能向下）：

```
api/          HTTP 协议层：路由、校验、状态码
services/     业务层：任务生命周期、运行器、审批（事务边界）
agent/        工作流：state / policy / routing / nodes / graph
tools/        工具契约 + 模拟环境 + 6 个实现
repositories/ 数据访问（唯一出现 ORM 查询的地方）
models/ schemas/ db/
core/         配置、日志、上下文、ID、异常、枚举
```

三条硬规则：依赖只能向下；只有 `repositories` 碰 ORM；`agent` 不 import FastAPI（所以 `python -m app.cli run` 能在无 HTTP 的情况下跑完整流程）。

---

## Agent 工作流

```mermaid
flowchart TD
    START([START]) --> U[understand<br/>抽取服务/症状/故障类型]
    U -->|无法识别服务| R0[report<br/>需补充信息]
    U --> P[plan<br/>制定排查计划]
    P --> E[execute<br/>选择并调用一个工具]
    E --> A[analyze<br/>工具结果 → 证据/假设]
    A --> D[decide<br/>证据是否充分]
    D -->|call_tool| E
    D -->|replan| P
    D -->|request_approval| H[approval<br/>interrupt 挂起]
    D -->|finish / 预算耗尽 / 无进展| R[report<br/>结构化诊断报告]
    H -->|approved| X[执行高危工具] --> A
    H -->|rejected| A
    R --> END([END])
    R0 --> END
```

**决策权分配**（这是可控性的来源）：

| 情形 | 谁来定 |
| --- | --- |
| 下一步调用哪个工具、参数是什么 | LLM 提议，代码校验参数与预算 |
| 目标工具是不是高危（要不要审批） | **代码**（工具注册表里的 `risk_level`） |
| 同工具同参数是否重复 | **代码**（参数指纹去重；动作后的复查例外） |
| 证据是否充分、能不能收口 | **代码**（R1 必需证据集 + R2 置信度 ≥ 0.6） |
| 被人工拒绝后能否再申请 | **代码**（拒绝即终局，不允许重提） |
| 预算耗尽 / 连续无进展 | **代码**（强制收口，报告里写明"未定位"） |

失败也是第一等公民：单次工具异常、模型超时、JSON 不合法都会降级（规则兜底 / 模板报告），只有"状态无法持久化"才让任务 FAILED。

---

## 一次真实排查（场景三）

| 步骤 | 发生的事 | 落库 |
| --- | --- | --- |
| 1 | understand：服务 `order-service`，故障 `UNAVAILABLE` | `node.end` |
| 2 | plan：查状态 → 查接口 → 查日志 | `node.end` |
| 3 | execute：`check_service_status` → `unhealthy`，CPU 3% | `tool_calls` |
| 4 | analyze：进程异常假设 0.75 | `node.end` |
| 5 | decide：缺接口/日志证据 → 继续 | `decision` |
| 6 | execute：`check_api_health` → 502，错误率 100% | `tool_calls` |
| 7 | execute：`query_service_logs` → 无有效线索 | `tool_calls` |
| 8 | decide：诊断证据齐全但仍不健康 → `request_approval` | `approval.requested` |
| 9 | **interrupt**：任务 `WAITING_APPROVAL`，进程可退出 | `approvals` |
| 10 | 人工批准 → `Command(resume=...)` 恢复 | `approval.decided` |
| 11 | approval：带授权凭证执行 `restart_service` | `tool_calls` |
| 12 | decide：动作后必须验证 → 再查状态 | `decision` |
| 13 | report：`mitigated`，写明"重启已下发，正在恢复" | `reports` |

> 第 12 步是"动作 → 验证"闭环：重启不是终点，确认恢复才是。

---

## 技术栈

| 层 | 选型 | 说明 |
| --- | --- | --- |
| Web | FastAPI + Pydantic v2 | 异步任务、OpenAPI、统一错误信封 |
| Agent | **LangGraph 1.x** | 显式图 + checkpointer 原生中断恢复 |
| 模型 | OpenAI 兼容 API（DeepSeek / Qwen / GPT / vLLM） | 只改环境变量即可切换 |
| 存储 | SQLAlchemy 2.0 async + SQLite（WAL） | 方言无关写法，保留 MySQL 迁移能力 |
| 测试 | pytest + pytest-asyncio + httpx | 131 用例，84% 覆盖率 |
| 部署 | Dockerfile + docker-compose | 非 root、健康检查、单 worker |

**为什么不用 `create_react_agent` 一行搞定**：它把控制流藏起来了，插不进预算、去重、审批，也测不了分支；而本项目的价值恰恰在控制流上。

---

## 快速开始

### 本地

```bash
git clone https://github.com/1231-citizen/OpsPilot.git && cd OpsPilot

python -m venv .venv
.venv/Scripts/python.exe -m pip install -e ".[dev]"    # Linux/macOS: .venv/bin/pip

cp .env.example .env          # 默认 LLM_PROVIDER=mock，不填 Key 也能跑

# 注意：用 venv 里的解释器，不要用系统/conda 的 python
.venv/Scripts/python.exe -m app.cli doctor
.venv/Scripts/python.exe -m uvicorn app.main:app --reload --port 8000
```

> **Python 版本必须是 3.11+**（用到 `datetime.UTC` / `StrEnum` / `asyncio.timeout`）。
> 如果直接敲 `python` 命中了 conda 的旧环境（例如 `bge_train` 是 3.10），会看到
> `ImportError: cannot import name 'UTC' from 'datetime'` —— 用上面的 `.venv/Scripts/python.exe` 即可。
> PowerShell 下中文输出已自动切到 UTF-8，无需手动 `chcp`。

打开 http://127.0.0.1:8000/docs 查看交互式 API 文档。

### Docker

```bash
cp .env.example .env
docker compose up --build
curl http://127.0.0.1:8000/healthz
```

> 本仓库的 Docker 配置按标准 `python:3.12-slim` 镜像编写；开发机上未安装 Docker，未做镜像构建验证。

---

## 配置

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `LLM_PROVIDER` | `mock` | `mock`（规则替身，离线可跑）/ `openai_compat` |
| `LLM_BASE_URL` | `https://api.deepseek.com/v1` | 任意 OpenAI 兼容端点 |
| `LLM_API_KEY` | 空 | 只允许写在 `.env`，日志自动脱敏 |
| `LLM_MODEL` | `deepseek-chat` | |
| `DATABASE_URL` | `sqlite+aiosqlite:///./data/app.sqlite` | 换 MySQL 只改这里 |
| `CHECKPOINT_DB_URL` | `./data/checkpoints.sqlite` | **必须与业务库分文件**，否则抢写锁 |
| `AGENT_MAX_STEPS` | `12` | 节点步数上限 |
| `AGENT_MAX_TOOL_CALLS` | `8` | 工具调用上限 |
| `AGENT_TASK_TIMEOUT_S` | `180` | 单任务总时限 |
| `APPROVAL_TTL_MINUTES` | `30` | 审批有效期，超时自动作废 |
| `TASK_CONCURRENCY` | `2` | 同时执行的 Agent 任务数 |
| `LOG_FORMAT` | `json` | `json` / `console` |

---

## API

| 方法 | 路径 | 成功 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/v1/agent/run` | **202** | 提交任务，立即返回 `task_id` |
| GET | `/api/v1/tasks/{id}` | 200 | 状态 + 报告摘要 + 待审批操作 |
| GET | `/api/v1/tasks/{id}/report` | 200 / 409 | 未结束返回 `REPORT_NOT_READY` |
| GET | `/api/v1/tasks/{id}/logs` | 200 | 游标分页：`after_id` + `limit` |
| POST | `/api/v1/tasks/{id}/approve` | 200 / 409 / 410 | 无待审批 409，已过期 410 |
| POST | `/api/v1/tasks/{id}/reject` | 200 / 409 / 410 | 拒绝后任务继续收口 |
| GET | `/api/v1/tasks` | 200 | `status` / `limit` / `cursor` |
| GET | `/api/v1/tools` | 200 | 工具清单与参数 schema |
| GET | `/healthz` | 200 / 503 | 含数据库连通性 |

任务状态机：

```
PENDING → RUNNING → COMPLETED
             │  ├→ FAILED / TIMEOUT
             │  └→ WAITING_APPROVAL ──approve──▶ RUNNING
             │            └────reject────▶ RUNNING → COMPLETED
             └→ INTERRUPTED（进程重启时发现的残留 RUNNING）
```

### 示例

```bash
# 1. 提交（202）
curl -X POST http://127.0.0.1:8000/api/v1/agent/run \
  -H "Content-Type: application/json" \
  -d '{"query":"订单服务最近请求经常超时","scenario":"s1_api_error"}'
# {"task_id":"01M9Q...","status":"PENDING","links":{...}}

# 2. 轮询
curl http://127.0.0.1:8000/api/v1/tasks/01M9Q...

# 3. 审批（当 status=WAITING_APPROVAL）
curl -X POST http://127.0.0.1:8000/api/v1/tasks/01M9Q.../approve \
  -H "Content-Type: application/json" -d '{"comment":"同意重启","decided_by":"oncall"}'

# 4. 报告
curl http://127.0.0.1:8000/api/v1/tasks/01M9Q.../report
```

> Windows 提示：CMD/PowerShell 直接传中文 JSON 容易变成 GBK 导致 `400 解析失败`。
> 把 body 存成 UTF-8 文件，用 `curl --data-binary @payload.json`。

---

## 三个演示场景

无需 API Key，`LLM_PROVIDER=mock` 即可复现：

```bash
# 场景一：服务正常，但接口大面积超时
python -m app.cli run "订单服务最近请求经常超时，帮我排查一下" --scenario s1_api_error

# 场景二：异常日志指向内存溢出
python -m app.cli run "order-service 频繁 500，内存看着很高" --scenario s2_oom

# 场景三：进程假死，需要重启 → 触发人工审批
python -m app.cli run "order-service 无法访问了" --scenario s3_unhealthy --approve
```

| 场景 | 现象 | Agent 行为 | 报告结论 |
| --- | --- | --- | --- |
| S1 | 服务 healthy，`/api/v1/orders` 503 | 不误判宕机；转向接口 + timeout 日志 | 下游连接池耗尽导致超时（置信 0.8） |
| S2 | 内存 94%，日志 `OutOfMemoryError` | 日志归因 + 资源证据 | OOM，建议查堆 dump / 扩容（置信 0.8） |
| S3 | 进程假死，接口 100% 502，日志无线索 | 证据齐全后申请**重启**，批准后执行并**复查状态** | 重启已下发，恢复中（`mitigated`） |

### 真机演示：真实服务 + 真实故障（不是预置数据）

`demo_shop/` 是两个真的会坏的 FastAPI 服务：payment 有 5 个连接，异常路径不归还；
连续 5 次失败后池子真实耗尽，order 真实超时并返回 503。

```bash
python scripts/demo_live.py            # 真实模型
python scripts/demo_live.py --model mock
```

脚本会：拉起两个真实服务（每次动态选空闲端口）→ 人为触发 5 次失败 → 让 OpsPilot
通过**真实 HTTP 探测、真实日志、真实进程重启**排查 → 按 Agent 建议重启并验证恢复。

实测输出（deepseek-flash）：

```
[fault] 连续 5 次支付失败后：pool_free=0/5，leaked=5（真实泄漏，非预置数据）
[fault] order-service /api/v1/orders -> 503（真实用户请求失败）

root_cause : payment-service 连接池已耗尽：pool_size=5、pool_free=0、leaked=5，
             order-service 调用它超时，/api/v1/orders 100% 503；order 自身资源正常
confidence : 0.85
suggestions: 滚动重启 payment 止损；检查失败分支是否缺少连接释放；加池监控与熔断
[verify] 应用建议后 order-service /api/v1/orders -> 200
```

对应开关：`--live`（CLI）或 `BACKEND=live`（服务/AgentRunner），工具的代码一行不用改——
换的是 `LiveEnvironment` 实现，不是 Agent。

### 跨进程演示 HITL（P5 验收项）

```bash
# 进程 A：跑到审批处退出
python -m app.cli agent start "order-service 无法访问了" --scenario s3_unhealthy
# → status: WAITING_APPROVAL，打印 task_id

# 进程 B：只读查看
python -m app.cli agent status <task_id>
python -m app.cli agent logs <task_id>

# 进程 C：批准并从断点恢复（checkpoint 在 SQLite 里）
python -m app.cli agent approve <task_id> --comment "同意重启"
# → status: COMPLETED
```

---

## 工程细节

**LLM 只提议，不执行。** 工具调用链路是：schema 进 prompt → 模型输出 `{tool, args}` → Pydantic 校验 → 注册表检查预算/去重/风险 → 执行 → 统一信封回灌。模型全程没有执行权限。

**审批绑定参数指纹。** `ApprovalGrant(tool, sha1(参数))`：批准的是"重启 order-service"，不是"重启任意服务"；换一个服务名，授权立刻失效。

**HITL 的三个坑**（都踩过）：
1. `interrupt()` 之前的节点代码会在恢复时**重放**，所以 `pending_action` 必须在 `decide` 节点写进 state，审批节点只做"读 state → interrupt → 执行"；
2. 审批单用确定性幂等键 `task_id + step + fingerprint`，重放不会弹出两张卡片；
3. checkpointer 与业务库**分文件**（`app.sqlite` / `checkpoints.sqlite`），都开 WAL，否则演示当天必现 `database is locked`。

**五层循环防护**：参数指纹去重 → 单工具上限 2 次 → 全局 `max_tool_calls` → `max_steps` + LangGraph `recursion_limit` → 连续无新增证据强制收口。

**记忆分层**：工作记忆（LangGraph state，摘要后进 prompt）/ 执行轨迹（events 表，不进 prompt）/ 任务档案（tasks/reports）/ 长期经验（路线图）。

**可观测**：每行日志带 `task_id` / `request_id` / `node` / `duration_ms`；敏感字段在 formatter 层递归脱敏；工具调用同时落 `tool_calls` 表便于算准确率与延迟。

---

## 测试

```bash
pytest                                  # 131 passed
pytest --cov=app --cov-report=term      # 84%
ruff check app tests
```

| 层 | 内容 | 是否需要模型 |
| --- | --- | --- |
| 单元 | 6 个工具（正常/参数非法/异常）、审批闸门、指纹、裁决规则、路由表 | 否 |
| 集成 | 图接线、批准/拒绝、模型全挂降级、预算收口、三个场景端到端 | 否（ScriptedLLM / 规则替身） |
| 持久化 | 任务生命周期、事件轨迹、跨实例恢复、审批过期、残留任务对账 | 否 |
| API | 202 轮询、409 语义、日志游标、幂等、422/404 | 否 |
| 异常 | 任务超时、未知场景、建图崩溃 | 否 |

真实模型联调：`.env` 设 `LLM_PROVIDER=openai_compat` + `LLM_API_KEY`，`python -m app.cli run "..." --real`。

### 真实模型实测（可选）

`LLM_PROVIDER` 支持 `deepseek / qwen / openai / vllm` 等别名，内部统一归一化为
`openai_compat`。用 `deepseek-flash` 实跑过一轮：

| 场景 | 工具调用 | 步数 | 耗时 | 结果 |
| --- | --- | --- | --- | --- |
| S1 接口超时 | 5 | 7 | ~48s | 自行加查 payment-service，定位连接池 198/200、CPU 91%，置信 0.8 |
| S2 OOM | 4 | 6 | ~52s | 归因 OOM，置信 0.85 |
| S3 假死 → 重启 | 6 | 8 | ~66s（含等待审批） | 审批 → 重启 → 复查 → `mitigated` |
| 跨进程 HITL | 6 | 8 | ~16s（恢复） | 新进程 approve 后从 checkpoint 恢复并完成 |

单任务约 15–24 次模型调用；JSON 解析失败 0–1 次/任务，均由"带错误原因重问一次"兜底。
模型行为有波动：S3 有时会先多查一轮日志，规则层会在"证据齐全但服务仍不可用"时升级审批。

---

## 目录结构

```
app/
├── api/            HTTP 层（路由、中间件、异常映射、v1 端点）
├── core/           配置、日志、上下文、ULID、异常、枚举
├── db/             引擎与会话（WAL、session 工厂）
├── models/         6 张表的 ORM
├── schemas/        Pydantic 契约（API + Agent 输出）
├── repositories/   数据访问
├── services/       任务生命周期、AgentRunner、审批、序列化
├── agent/          state / policy / routing / prompts / nodes / graph / llm
│   └── llm/        协议 + OpenAI 客户端 + 脚本化模型 + 规则替身
└── tools/          base / registry / mock_env / analyzer / impl×6 / data
tests/              122 个用例（unit / integration / e2e）
docs/               架构设计、工程笔记
Dockerfile · docker-compose.yml · pyproject.toml · .env.example
```

---

## 已知限制

- **单 worker**：任务注册表在进程内，`--workers > 1` 会重复执行；生产化需接 Redis Stream / Celery（接口已隔离在 `AgentRunner.submit`）。
- **模拟数据**：工具返回的是静态 fixture + 可变的内存环境，没有接真实监控/SSH。
- **进程重启后的工具副作用**：残留 RUNNING 任务标记为 `INTERRUPTED`，因为无法保证重启前最后一次工具调用是否已生效。
- **SQLite 写并发**：WAL 下够用，但不是高并发方案。
- **报告质量依赖模型**：`mock` 模式只能证明流程正确，不代表诊断能力。

## Roadmap

- [ ] Redis Stream 任务队列 + 多 worker
- [ ] 相似历史故障检索（向量库，仅在数据量足够时引入）
- [ ] SSE 实时推送执行轨迹
- [ ] 接入真实监控（Prometheus / Loki）适配器
- [ ] 评估集扩充到 20+ 场景，输出成功率/冗余率趋势

## 文档

- 架构设计：[docs/01-architecture-design.md](docs/01-architecture-design.md)
- 工程笔记（踩坑与决策）：[docs/03-engineering-notes.md](docs/03-engineering-notes.md)

## License

MIT
