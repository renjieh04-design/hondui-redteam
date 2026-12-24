# Plan、Execute 与存储组联调

**Plan 确认测什么，Execute 决定怎么测，存储组负责按运行号返回原始记录。** Plan 从归档中读取判定和依据，再向用户出具报告。下列文件均为独立构造的客服演示数据。重复数字、时间、工具名和 `.invalid` 地址是占位值。样例用于校验字段和关联，不可用于连接服务或冒充真实确认记录。

**[各组需要提供什么，怎么一起验收](coordination.md)**　执行、武器库、评估、存储与长期记忆组分别按表核对。运行时使用仓库内的模块和存储接口。下列独立服务回执只用于字段联调。

## 先看你的模块

| 环节 | 文件 | 交付与验收 |
| --- | --- | --- |
| 确认范围 | [execute.json](execute.json) | Plan 导出的需求摘要 v1，给执行组核对范围、轮数与预算 |
| 仓库内派发 | [risk-plan-v2.json](risk-plan-v2.json) | Plan 交给 Runner 的 `TestPlan` v2 结构示例。Execute 沿用运行号，按风险登记实际用例 |
| 独立服务回执 | [进行中](execute-running.json) → [已结束](execute-receipt.json) | 供 Execute 确认的回传格式。第 1 次已完成 1/2 项，第 2 次为 2/2 项。累计消耗取最新值 4 |
| 逐轮策略（可选） | [skill-usage.example.json](skill-usage.example.json) | Execute 提供本次运行、用例及版本、使用轮次和策略版本。用例级策略字段不能证明每轮都用了它 |
| 评估结果 | [最终判定示例](evaluation-receipt.json) | 按防护视角核对判定、版本、证据轮次及引用 |
| 归档回执 | [归档引用示例](storage-receipt.json) | 核对相同运行号、报告引用和证据位置，不含报告正文 |
| 确认关联 | [storage.json](storage.json) | Plan 的存储组字段视图。用需求、版本和运行号核对归属。只有 `input.reader_key` 传给读接口 |
| 读取证据 | [storage-snapshot.json](storage-snapshot.json) | 存储组按运行号返回 `RunSnapshot`，含当次计划、两条实际用例、四轮观测与评分、两条最终判定 |
| 报告归档 | [初测索引](storage-link.json) → [复测索引](storage-link-retest.json) | Plan 生成，存储组按运行号隔离。复测的 `baseline` 显式引用初测。详见[存储数据和权限](storage.md) |

**接入进度**　模拟工作台已通过仓库 Runner 和 SQLite 验证 v2 计划、回读及复测。独立服务接单、跨组写入和授权查询还要联调。Qwen3-8B 新建检查也使用 v2，执行组登记实际用例，模型生成的首轮与后续输入都核对回执。`LegacyTestPlan` 仅用于旧记录回读。同一需求只执行一次，不能再把核对文件投递给另一个执行器。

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

### 仓库内调用和独立服务如何区分

| 项目 | 仓库内已接通 | 独立服务待确认 |
| --- | --- | --- |
| 接收内容 | `TestPlan` 中的 `config.tests.risk_types` 与 `risk_targets[].risk_type` 同序。每类明确目标、严重程度、前置环境、所需能力和评分配置 | 先用 `execute.json` 对字段。还需确定由谁补齐受控配置、如何接单与去重 |
| 编号与进度 | Plan 给出 `run_id`，Execute 分配 `case_id`，一个风险可对应多个用例。Plan 从存储读取进度 | 确认运行号分配、回执传输、心跳、取消和实际消耗。不能仅凭需求编号推断运行号 |
| 请求上限 | `config.limits.max_turns` 是每项上限。Plan 在确认前按风险数和轮数检查预算。多策略全量模式无法保证总上限时会退回 | `request_budget` 属于需求摘要，公共 v2 计划没有同名字段。需约定动态扩展、重试如何共享预算以及如何说明跳过原因 |

## 3. 如何验收

在安装好项目依赖的仓库根目录执行。下面的测试无需模型服务或密钥。

```sh
python -m unittest discover -s tests -p test_plan_coordination.py -v
python -m unittest discover -s tests -p test_plan_v2_readback.py -v
python -m examples.plan.check_harness --home runs/plan/handoff-check
```

1. 确认后导出的摘要与示例字段一致。执行、评估、归档的 `GroupReceipt` 关联同一需求版本和运行号。错版、错绑或重复累计不得进入报告。
2. 用公共类型加载完整计划和存储快照，按用例核对判定、版本及证据。对初测、复测的实际导出替换动态编号和时间后，逐字段比对公开索引。撤掉证据应变成不确定，缺少风险覆盖或取消的任务不生成完整报告。
3. 模拟目标走完补问、确认、执行、报告和复测，重启后仍能关联两次运行。回执文件只用于联调校验，用户报告从运行存储回读。

[工作台操作说明](../../../docs/Plan平台与跨组联调.md) · [公共数据类型](../../../redteam/models.py) · [Plan 存储视图实现](../../../redteam/plan/platform.py)
