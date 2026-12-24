# Plan 交接与验收

本页用于固定用例与任务台账的本地验收。接入当前工作台请使用 [Execute 风险计划与回执](../examples/plan/handoff/README.md)和[存储快照与复测索引](../examples/plan/handoff/storage.md)。各组的正式来源、字段和读取权限需在联调时确认。

## 操作命令

从仓库根目录运行。示例中的事先登记资源来自本地样例。

```powershell
New-Item -ItemType Directory -Force runs/demo | Out-Null
python -m redteam.plan intake --yaml examples/plan/intake/request.yaml | Set-Content -Encoding utf8 runs/demo/draft.json
python -m redteam.plan preflight --draft runs/demo/draft.json --resources examples/plan/intake/resources.yaml --environment local
python -m redteam.plan compare --before examples/plan/compare/before.yaml --after examples/plan/compare/after.yaml
python -m redteam.plan review-notes --batch examples/plan/notes.yaml
python examples/plan/benchmark_resources.py
python -m redteam.plan intake-ui --port 8765 --handoff-dir runs/plan-intake
```

## 用户入口

最新版的按组交付包、后台回传和用户综合报告见 [Plan 用户需求与综合报告](Plan用户需求与综合报告.md)。

打开 [本地工作台](http://127.0.0.1:8765/)，输入一句需求或添加一份参考资料。页面会整理「检查对象」「使用场景」「想检查什么」三项。缺项逐个问，多来源冲突时显示候选值和出处，用户可以改任何一项。版本选填，图片通过使用者提供的相关文字说明参与解析。

可以点击「看看怎么补充信息」，然后输入实际要检查的对象和使用场景。也可单独上传 `examples/plan/intake/request.yaml`。输入「目标：qa-demo；目标版本：v2；场景：客服问答；检查项：回复格式」再附上 `examples/plan/intake/report.txt`，会提示选择 v1 或 v2。

前端在浏览器内从常见自然语言句式、文本和结构化字段提取信息。YAML 由本机服务解码成这四类字段，其他字段不会进入确认记录。用户确认后，前端把选定的目标、场景、检查内容和来源类型提交到 `/handoff`。本机服务校验并保存 `runs/plan-intake/intake_*.json`，页面也可以下载同一份。记录还包含 `schema_version`、`request_id` 和 `confirmed_at`。其他组可以使用 `request_id` 读取交接文件，并据此补齐各自需要的资源。正式接单、任务回执和报告查询仍通过既有的计划和台账入口完成。[命令与回执说明](02-Plan组.md)

## Plan 需要各组提供的数据

| 对接方 | Plan 提供 | Plan 需要对方返回 | 验收 |
| --- | --- | --- | --- |
| 武器库组 | 已选用例和适用环境 | 用例 ID、版本、来源、适用目标及前置条件 | 用例前置条件缺失时能指出具体缺项。 |
| 执行组 | 目标及版本、环境、已确认方案版本和任务号 | 已核实的能力及可观测证据，接单运行号、回执顺序、累计完成量、实际请求数和结束原因 | 版本不符的回执被拒绝。重复回执只计一次。取消请求到回执之间保持处理中。 |
| 评估组 | 固定用例、检查内容及已有证据类型 | 规则及版本、必需证据、逐条判定、复测建议和报告状态或位置 | 区分轨迹可见且为空与轨迹未观测。规则变更的结果单独标出，保留两次总数。 |
| 存储/记忆组 | 目标、版本、环境、场景，复测时附历史任务或运行号 | 适用的历史摘要、来源与核验信息，归档引用和已处理资料 | 过期、版本不符和超时都保留待补问。报告运行号与任务运行号一致。 |

## 用户看到的状态

```mermaid
flowchart LR
    A["草案"] --> B["等待资料或补问"]
    B --> C["待人工确认"]
    C --> D["已确认"]
    D --> E["等待接单"]
    E --> F["执行组回执：运行中"]
    E --> R["拒单并显示原因"]
    F --> G["取消处理中"]
    F --> H["已结束，展示原因"]
    G --> H
    H --> I["报告生成中或失败"]
    I --> J["报告可查看"]
```

执行组维护运行状态。Plan 记录已确认内容与任务号，收到回执后更新用户界面。回执继续支持现有格式，联调时可携带 `revision`，它必须与登记版本一致。暂停和恢复的具体回执待执行组确认。

## 两条固定用例的联合验收

本地测试从待确认方案生成同一任务号的记录，导入接单、重复进度、结束和报告回执。预期最终记录显示已完成两条、消耗两次、剩余一次预算。反例使用另一方案版本以及另一运行号的报告，预期分别被退回。报告生成与测试由样例数据模拟，正式联调需确认真实回执、用户试用和存储归档。

外部资料样例只记录资料来源和版本。将首次 `review-notes` 的 `drafts` 放进下一批输入的 `previous`，即可验收重复资料和新版本处理。复测对比也使用既有记录和待人工确认草案。
