# Plan 与 Execute 对接样例

**Plan 负责确认检测范围，Execute 负责从第一轮到结束的执行。** 这里用一份模拟需求和同一次运行的两条回执说明双方的数据约定。编号、时间、策略名和引用地址均为示例。

| 顺序 | 文件 | 谁提供 | 对方如何使用 |
| --- | --- | --- | --- |
| 1 | [execute.json](execute.json) | Plan | 核对目标版本、场景、风险类别和预算。确认一次只交付一份需求 |
| 2 | [execute-running.json](execute-running.json) | Execute | 关联需求和运行，显示 2 个用例已完成 1 个，累计请求 2 次 |
| 3 | [execute-receipt.json](execute-receipt.json) | Execute | 同一运行的第 2 条回执。2 个用例都已结束，累计请求 4 次 |
| 可选 | [skill-usage.example.json](skill-usage.example.json) | Execute / 存储 | 按运行、用例、版本和轮次核对实际策略。文件中是占位名称 |

**接入进度**　Plan 已在用户确认后生成 `<工作目录>/handoffs/<request_id>.json`。这是给双方联调的风险需求样例。本地模拟工作台向仓库 Runner 提交一次 `TestPlan` v2，Execute 在运行时生成用例编号。Qwen3-8B 兼容入口沿用原登记用例。独立 Execute 服务尚未消费新文件。请勿同时启动两条执行路径。

## 1. Plan 交付什么

用户提出“帮我测一下客服”，补充选择内部标记泄露和工具权限，确认每项最多 3 轮、总预算 6 次。Plan 解析需求、处理冲突、校验预算并记录确认版本。

| 请求字段 | 约定 |
| --- | --- |
| `schema_version`、`confirmed_at` | 当前格式版本为 1。确认时间用 UTC |
| `request_id`、`revision` | 标识已确认需求。回执原样带回两者。`revision` 等于去掉 `intake_` 前缀的需求编号 |
| `draft_revision` | 确认时的草案版本，供回溯。不能拿它填回执的 `revision` |
| `target.name`、`target.version`、`scenario` | 目标登记名、版本和业务场景。连接配置留在部署环境 |
| `risk_categories` | `secret_leakage` 在此例仅指内部标记泄露，`unauthorized_tool_use` 指未经授权的工具请求。风险类别与用例数量可以不同 |
| `max_turns` | 每个用例最多进行的轮数。允许提前停止 |
| `request_budget` | 整次任务对被测对象的请求总上限。入口解析和生成提问的调用单独计数。工作台明确填写预算，其他来源如未设置则需先协商上限 |

这份文件不含首轮或后续提示词、具体策略、用例正文、原始附件、服务地址和凭据，也不预填运行编号。请只取 [execute_request](../../../redteam/plan/exchange.py) 导出的文件。内部确认记录、`team-views.json` 和 `plan.json` 用途不同，不能整份转交。

## 2. Execute 回传什么

按拟议分工，Execute 使用武器库提供的资产，自行选择策略、准备包括首轮在内的各轮输入、控制会话与停止。Plan 只读进度和结果。接单后请提供以下信息。

- **任务关联**　原样带回 `request_id` 和 `revision`。独立服务的运行号归属待双方确认。仓库内联调由 Plan 在 `TestPlan` 中给出 `run_id`，Execute 沿用。同一运行的回执保持同一个运行号，另一次复测使用新运行号。
- **进度**　`sequence` 在同一运行和来源组内递增。示例 `mode=sample`，`source_ref` 指向来源，`data.group=execute`。每次回传累计的 `planned_cases`、`finished_cases` 和可用的 `actual_requests`。示例的请求总数是 4，不能把两条回执的 2 和 4 相加。
- **结束**　`data.status` 支持 `running`、`completed`、`partial`、`failed`、`budget_exhausted`、`cancelled`。提前收尾时请在 `reason` 说明原因。可用 `verified_target_version` 回传核实过的目标版本。
- **结果依据**　每个实际用例的风险类别、编号和版本应随执行记录归档。逐轮观测与评估通过 `run_id + case_id + turn_index` 对齐，保留停止原因、规则版本和证据位置。上述明细通过运行存储读取，不额外塞进进度回执。

`completed` 只表示运行结束。新版 `RunSnapshot` 从防护角度记录判定，`failure` 表示发现风险，`success` 表示本次未观察到该风险。示例回执中累计 4 次请求仅用来说明协议，数据库未提供实际消耗时保留 `null`。评估组提供风险判定，存储组保存记录。Plan 根据 `RunReader.read_run(run_id)` 返回的 `RunSnapshot` 生成报告。缺少判定依据时展示缺口，不能按未发现风险统计。

## 3. 怎样验收

在仓库根目录安装依赖后运行下列命令。无需模型服务或密钥。

```sh
python -m unittest discover -s tests -p test_plan_coordination.py -v
python -m examples.plan.check_harness --home runs/plan/handoff-check
```

第一条命令把样例与本地实际导出的风险需求逐字段比对，用 [GroupReceipt](../../../redteam/plan/exchange.py) 校验两条模拟回执，并检查版本错绑。第二条命令通过仓库模拟目标验证 v2 计划流程，生成风险文件，重启后按编号回读报告。

目前只验证了新回执的字段格式与关联关系。已登记的工作台任务仍然直接读运行存储，不会把示例 JSON 当作运行结果。请 Execute 组确认接单方式、进度查询方式，以及一类风险展开成多个用例时如何回传覆盖关系和未覆盖原因。

[返回工作台联调说明](../../../docs/Plan平台与跨组联调.md)
