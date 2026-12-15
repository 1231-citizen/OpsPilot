# 工程笔记：踩过的坑与决策理由

> 用途：面试前复习"为什么这么写"，也防止同一个坑踩第二次。
> 环境相关的坑（沙箱、venv、pip）记在 `project/环境笔记.md`，这里只记代码层面的。

## 1. `logging` 的 `extra` 里不能出现 `args` / `message` 这类保留字段

- 症状：写工具审计日志时 `logger.info("tool.call", extra={"args": {...}})` 抛
  `KeyError: "Attempt to overwrite 'args' in LogRecord"`。
- 根因：`LogRecord` 自带 `args`（格式化参数）、`message`、`asctime` 等属性，
  `makeRecord` 会拒绝覆盖。
- 修法：业务字段一律加前缀或换名，本项目统一用 `tool_args`。
- 教训：日志字段名是**全局契约**，定契约时先避开 `LogRecord.__dict__` 的键。

## 2. Pydantic 生成的 JSON Schema 带 `$ref`，直接喂给模型会丢信息

- 症状：`create_incident` 的 `severity` 在 schema 里是
  `{"$ref": "#/$defs/Severity"}`，枚举值在 `$defs` 里。
- 根因：Pydantic 生成的是标准 JSON Schema，复用类型用 `$defs` + `$ref`；
  但主流模型厂商的 function calling 大多**不解析** `$ref`，模型看到的
  `severity` 就是"一个对象"，不知道只能填 P0–P3。
- 修法：`app/tools/base.py::inline_refs()` 把 `$ref` 就地展开，并顺手去掉
  `title`（省 token）；测试断言 `properties.severity.enum == ["P0","P1","P2","P3"]`。
- 教训：**给模型看的 schema 和给人看的 schema 不是一回事**，中间要做一层转换。

## 3. 审批要绑参数指纹，而不是绑"一次点击"

- 设计：`ApprovalGrant(tool, args_fingerprint)`，registry 里逐字段比对。
- 原因：如果只记"用户批准过 restart"，模型下一轮把 `service` 换成另一个服务
  也能直接执行——审批就形同虚设。
- 指纹归一化：去掉值为 `None` 的键 + 键排序 + 字符串 trim，
  保证"省略字段"与"传 null"是同一个授权。
- 测试覆盖：指纹不匹配 → REJECTED；工具名不匹配 → REJECTED；匹配 → 执行。

## 4. 工具测试不需要 sleep

- `MockEnvironment(clock=...)` 注入假时钟，重启窗口 3 秒在测试里
  `clock.advance(4)` 一步跳过。
- 好处：全量 67 个用例 1.6 秒跑完，CI 里不会因为"等 3 秒"变慢，
  也不会因为机器慢而 flaky。

## 5. 异常边界只有一处

- 工具实现里出现 `try/except` 视为 code smell：超时、参数校验、审批、
  异常兜底、计时、审计日志全部收敛在 `ToolRegistry.invoke()`。
- 收益：新增工具只要写 `run()`；行为一致性由注册表的测试覆盖一次即可。


## 6. decide 与 execute 的"双重决策"冲突

- 现象：S3 场景里 decide 说"调 A"，execute 却选了 B，轨迹看起来像精神分裂。
- 根因：两个节点都让模型独立做了一次"选工具"，而路由只用了 decide 的 `next_action`。
- 修法：decide 把 `pending_tool / pending_args` 写进 state，execute 的 prompt 带上
  `decision_hint`，模型没给工具时优先采用决策建议。**策略与战术可以分开，但不能各说各话。**

## 7. 去重规则会误杀"动作后的复查"

- 现象：重启后复查 `check_service_status`，参数与重启前完全相同，被指纹去重拦下，
  触发 replan，最后误调 `analyze_error` 把预算烧光。
- 根因：去重只看了 `(tool, args)`，没看"环境是否已经因为动作而变化"。
- 修法：`_is_reverification()` —— 该工具最近一次调用早于最近一次动作（重启）时，允许再调一次。
  规则要表达的是"不要原地打转"，不是"同一个工具不许调两次"。

## 8. 被拒绝的审批不能"换个理由再问一次"

- 现象：拒绝重启后，decide 又提议重启，产生第二张审批单，任务永远停在等待。
- 修法：policy 里加硬规则——`approval.decision == rejected` 且工具相同 → 直接 finish 并说明。
  拒绝是终局，不是"这次不算"。

## 9. 事件落库的粒度

- `astream(stream_mode="updates")` 每个节点产出一个 chunk，正好对应一条 `node.end` 事件；
- 工具调用单独写 `tool_calls`（不是从 events 的 JSON 里抠），否则算"冗余率/延迟"要写正则；
- 节点 chunk 里没有 budget 时（analyze/decide），步数沿用最近一次 execute 的 `steps_used`，
  否则事件表里的 step 全是 0，按步骤回放就没法看了。


## 10. 接真实模型后暴露的四个问题

- **服务名不归一**：模型把 `order-service` 写成「订单服务」，白名单校验直接判空，
  任务走到"需要补充信息"。修法：`signals.resolve_service()` 做中文/简称到 id 的映射。
- **args 返回成字符串**：模型偶尔输出 `"args": "{\"service\": \"order-service\"}"`，
  Pydantic 校验失败 → policy 直接收口。修法：`coerce_args()` 先尝试 JSON 解析。
- **"参数不合法"不该直接结束**：应走统一收口逻辑（补证据 → 升级审批 → 否则如实收口），
  否则一次格式失误就让整条链路放弃排查。
- **模型会在"证据齐了但服务还挂着"时直接给一份没动作的报告**。修法：`_conclude()` 里
  加一条硬规则——目标服务不可用且未执行任何动作时，收口前必须请人工决定是否重启。

## 11. 演示数据必须自洽

S3 最初只有"服务状态"会在重启后恢复，接口指标和日志仍是坏的，导致真实模型复查后
诚实地报 `unresolved`。修法：重启完成后同步"治愈"该服务的 API 指标、清空日志视图
（模拟日志轮转），让"重启 → 验证 → 恢复"闭环成立。**模拟数据自相矛盾，比没有数据更糟。**


## 12. 解释器版本与控制台编码（Windows）

- **症状**：`python -m app.cli ...` 报 `cannot import name 'UTC' from 'datetime'`。
  根因是 PowerShell 里 `python` 命中了 conda 的 `bge_train`（Python 3.10），
  而项目用了 3.11+ 的 `datetime.UTC` / `StrEnum` / `asyncio.timeout`。
  处理：`requires-python = ">=3.11"` + `app/__init__.py` 启动期检查（给出可执行提示），
  README 明确要求用 `.venv/Scripts/python.exe`。
- **症状**：PowerShell 里中文变成 `[����]`。根因是 PS7 按 UTF-8 解码原生程序输出，
  而 Python 在 `chcp 936` 下用 gbk 写 stdout。
  处理：`app/core/console.py::ensure_utf8_console()` —— 切控制台代码页到 65001 并
  重设 stdout/stderr 为 UTF-8；CLI 与服务入口都会调用。
- 顺带：本项目**不需要** `PYTHONPATH` 补丁就能跑（`.devtools` 只解决本机 DSH 沙箱下
  pip/pytest 的临时目录 ACL 问题，正常机器无关）。


## 13. 接真实服务后暴露的问题（真机演示）

- **工具摘要必须带领域指标**：`check_service_status` 原来只拼 state/CPU/内存，
  payment 返回的 `pool_free=0 / pool_size=5 / leaked=5` 被丢在 data 里，模型看不到，
  结论就停在"下游超时"。修法：把非标准字段（池/队列/泄漏计数）拼进 summary。
- **"依赖没查就收口"必须被拦住**：接口已经 5xx、依赖一次都没探测过，模型仍可能
  直接给结论。修法：`_unprobed_dependency()` —— 目标接口 5xx 且有未探测依赖时强制先查依赖。
- **依赖暴露额度耗尽时必须看日志**：`pool_free < pool_size` 是硬信号，
  但还要日志确认是"泄漏"还是"正常排队"。修法：`_pool_gap_dependency()` 强制补日志。
- **沙箱下 taskkill 被拒（Access denied）**：旧进程杀不死、端口不释放，重启静默失败。
  修法：给 demo 服务加 `/admin/shutdown` 优雅停机端点，重启 = 停机 → 等端口释放 → 拉起。
- **残留进程会污染下一次演示**：改端口容易冲突。修法：每次动态选空闲端口，
  通过 `DEMO_*_URL` 环境变量传给服务和 LiveEnvironment。
- **模拟数据 vs 真实数据的分界**：mock 场景用于测试与离线演示；真机演示用于证明
  "工具换实现、Agent 不用改"，两者共用同一张图和同一套 policy。
