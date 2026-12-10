# Plan 用户需求与综合报告

测试人员使用一个前端。可以用自然语言描述想检查的大模型、知识库或智能体，也可以同时添加几份材料。页面整理对象、版本、使用场景、检查目的和用户填写的限制。信息有冲突时显示来源，逐项补问。确认后，测试人员拿到需求编号，用同一编号回来查看结果。

## 方案从哪里来

解析完成后，会根据检查目的、使用场景和对象类型展示已有的方案模板。首版覆盖隐私可见范围、知识库答复来源、工具权限记录三种核对任务。匹配到一个时可以直接核对推荐方案，匹配多个时由用户选择。范围不明确时，用户可以返回补充信息，或者选择人工核对。页面展示检查范围与所需资料。

`POST /plan-preview` 生成带版本的候选方案。`POST /plan-handoff` 根据确认时的输入、所选模板和草案版本保存交接记录。改过需求时会重新生成草案，已确认的版本仍可查询。LLM 负责入口字段提取，候选匹配、确认和交接使用确定的程序规则。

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

确认的总包保存模板编号、版本、草案版本和核对清单。每组视图携带同一份方案引用，`review_requests` 只列该组需要准备和核实的事项。回传可以附 `revision` 进行需求版本核对。

`POST /returns` 接收已有回传。回传包含 `request_id`、`run_id`、`sequence`、`mode`、`source_ref` 和各组的 `data`，`data.group` 指明组别。相同序号和内容可重复提交，冲突、旧序号和跨需求的运行号会被拒绝。同一次运行内样例和正式记录的类型必须一致。评估旧报告可通过 `POST /returns/run-report` 接收，外层给出 `request_id`、`sequence`、`mode`、`source_ref`、`report`。适配器只提取用于报告的结论与定位引用。

`GET /user-report?request_id=...` 返回综合报告，多次运行时由用户选一次查看。加 `run_id` 指定运行，加 `format=markdown` 下载 Markdown。报告展示实际完成范围、逐项风险、证据和待核对事项。评估引用须与同次运行的归档对上，目标或用例版本不符、规则版本缺失、证据不足时显示「不确定」。报告的风险含义沿用当前评估口径，`success` 表示发现风险，`failure` 仅表示本次未观察到该风险。

执行还在进行或评估回传标为 `final: false` 时，用户看到阶段汇总。终态下每条用例只保留最终判定；已有 `RunReport` 若含多轮过程记录，证据关联到最终判定对应的轮次。需要收齐回传且结束用例数与最终判定数一致，页面才标为最终报告。报告列出已确认方案与证据轮次。

## 三项 Plan 任务

| Issue | 对应功能 |
| --- | --- |
| [#94 前端界面](https://github.com/renjieh04-design/hondui-redteam/issues/94) | 输入、解析结果、方案核对、确认和报告查询在同一个工作台。 |
| [#91 入口](https://github.com/renjieh04-design/hondui-redteam/issues/91) | 入口 LLM 与规则提取、默认模板匹配、版本确认和分组交付。 |
| [#95 用户结果出口](https://github.com/renjieh04-design/hondui-redteam/issues/95) | 同一运行的各组回传、用例最终判定和 Markdown 下载。 |

### 原任务归并来源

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

样例会展示 1 项发现风险和 1 项不确定。数据为固定合成回传。交付、回传和报告由流程化代码处理。

## 可选的轻量入口模型

自然语言、TXT、Markdown 和图片说明可按来源交给模型提取四个字段。YAML、JSON 直接读取已声明的字段。模型值须能在原文找到，同名字段冲突时展示选择，缺项仍由现有流程补问。模型服务不可用或输入较长时，页面会提示转用规则。图片参与模型提取的是用户补写的说明。

以下命令在仓库根目录分两个终端运行。运行包和权重放在本机验收目录。使用其他兼容服务时，改 URL 和模型名。需要密钥的服务可用 `--intake-model-key-env` 指定保存密钥的环境变量名。

```powershell
.\runs\plan-model-runtime\llama-cpu\llama-server.exe -m .\runs\plan-model-runtime\Qwen3-0.6B-Q8_0.gguf --host 127.0.0.1 --port 18851 -t 6 -c 4096 -np 1 -ngl 0 --alias qwen3-0.6b --no-webui
```

```powershell
python -m redteam.plan intake-ui --port 8765 --handoff-dir runs/plan-intake --intake-model-url http://127.0.0.1:18851/v1/chat/completions --intake-model qwen3-0.6b --intake-llama-cpp
```

打开 [工作台本机入口](http://127.0.0.1:8765/)，看到本机模型名称后提交需求。使用远端模型时，页面显示远端模型，参与解析的文本由本机服务发给显式配置的端点。
