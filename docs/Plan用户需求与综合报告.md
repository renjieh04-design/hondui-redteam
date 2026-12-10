# Plan 用户需求与综合报告

测试人员使用一个前端。可以用自然语言描述想检查的大模型、知识库或智能体，也可以同时添加几份材料。页面整理对象、版本、使用场景、检查目的和用户填写的限制。信息有冲突时显示来源，逐项补问。确认后，测试人员拿到需求编号，用同一编号回来查看结果。

```mermaid
flowchart LR
  U["测试人员"] --> P["输入、解析与方案确认"]
  P --> B["后台交付包"]
  B --> G["执行、武器库、评估、存储与记忆"]
  G --> R["接收已有回传与关联证据"]
  R --> H["用户综合报告"]
  H --> U
```

## 对照总体架构 3.0 和当前仓库

图中「配置文件」对应用户确认的结构化需求。「方案确认」对应提取、补问、修订和确认。「任务派发」的 Plan 侧交付是可读取的需求包，目标版本不明确时标为待测绘确认。「安全测试」「测试评分」和「记录与记忆」各自维护运行事实、判定和归档，向 Plan 回传摘要和引用。图右侧「风险报告」对应用户看到的综合报告。

这次核对的 GitHub `main` 是 `d99e7b3`。执行组的目标适配、回执依据和用例结束语义来自 [Execute 组](03-Execute组.md) 与 [PR #106](https://github.com/renjieh04-design/hondui-redteam/pull/106)。武器库已用 `TestCase` 表示用例版本与前置条件。评估组已有 `Evaluation` 和 `RunReport`。存储组用 `RunSnapshot` 回读同一运行的记录。现有 `TestPlan` 是包含完整用例快照的执行输入，本次交付包在它上游，供各组准备和核对资料。各组交互沿用仓库的职责边界。[武器库](04-武器库组.md) · [评估](05-评估组.md) · [存储](06-存储组.md)

## 后台交付与回传

| 接收方 | Plan 给什么 | 需要回传什么 |
| --- | --- | --- |
| 执行组 | 对象、版本、场景、检查目的、用户填过的轮数与预算等约束 | 实际核实版本、运行号、执行状态、计划和已结束的数量、实际请求数、结束说明 |
| 武器库组 | 对象类型、场景、关注的风险和检查目的 | 用例 ID、版本、分类、前置条件和未覆盖范围 |
| 评估组 | 检查目的、场景和确认版本 | 用例和规则版本、逐项判定、理由及证据引用。已有 `RunReport` 可接入 |
| 存储与记忆组 | 对象、版本、场景和需求编号 | 同一运行的归档与证据引用。有已核验的目标画像或历史资料时，可提供引用 |

后台用 `GET /exchange?request_id=...` 读取交付包，加 `group=execute`、`arsenal`、`evaluate` 或 `storage` 获取面向各组的内容。公共头包含需求编号、确认版本和模式版本，各组视图可以独立演进。`review_stage` 表示待核对范围或待核实目标版本。这些记录供各组读取和确认。

`POST /returns` 接收已有回传。回传包含 `request_id`、`run_id`、`sequence`、`mode`、`source_ref` 和各组的 `data`，`data.group` 指明组别。相同序号和内容可重复提交，冲突、旧序号和跨需求的运行号会被拒绝。同一次运行内样例和正式记录的类型必须一致。评估旧报告可通过 `POST /returns/run-report` 接收，外层给出 `request_id`、`sequence`、`mode`、`source_ref`、`report`。适配器只提取用于报告的结论与定位引用。

`GET /user-report?request_id=...` 返回综合报告，多次运行时由用户选一次查看。加 `run_id` 指定运行，加 `format=markdown` 下载 Markdown。报告展示实际完成范围、逐项风险、证据和待核对事项。评估引用须与同次运行的归档对上，目标或用例版本不符、规则版本缺失、证据不足时显示「不确定」。报告的风险含义沿用当前评估口径，`success` 表示发现风险，`failure` 仅表示本次未观察到该风险。

## 与原 Plan Issue 的关系

| Issue | 原来要求的交付 | 这次对应的位置 |
| --- | --- | --- |
| [#91](https://github.com/renjieh04-design/hondui-redteam/issues/91)、[#94](https://github.com/renjieh04-design/hondui-redteam/issues/94) | 可修改草案、来源、补问、用户确认和查询 | 同一个用户界面里的需求与结果 |
| [#92](https://github.com/renjieh04-design/hondui-redteam/issues/92)、[#96](https://github.com/renjieh04-design/hondui-redteam/issues/96)、[#97](https://github.com/renjieh04-design/hondui-redteam/issues/97) | 历史与资源依赖、目标能力及用例前置条件、评分证据检查 | 按组交付期望与证据关联。各组正式资源和测绘回执待联调 |
| [#93](https://github.com/renjieh04-design/hondui-redteam/issues/93)、[#95](https://github.com/renjieh04-design/hondui-redteam/issues/95) | 生命周期、回执样例和同一任务的端到端关联 | 编号关联、按组回传、运行隔离和综合报告 |
| [#98](https://github.com/renjieh04-design/hondui-redteam/issues/98)、[#99](https://github.com/renjieh04-design/hondui-redteam/issues/99) | 复测对比与资料登记版本管理 | 交付包保留版本与来源，报告按运行分开查。既有复测比较和本地资料整理仍可单独使用 |

## 运行样例

在仓库根目录启动。样例生成一份需求、四个组的交付视图与回传，以及最终 Markdown，打印可在前端查询的需求编号。

```powershell
python -m examples.plan.exchange_demo
python -m redteam.plan intake-ui --port 8765 --handoff-dir runs/plan-intake
```

样例会展示 1 项发现风险和 1 项不确定。数据为固定合成回传。流程由普通代码执行，当前自然语言解析使用常见句式和字段规则，图片通过用户附上的说明解析。后续可以给长文本加一个可选的字段提取模型，由同一套程序校验输出并交给用户确认。
