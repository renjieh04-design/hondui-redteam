# Plan 组开发说明

用户入口和报告查阅见 [Plan 工作台](Plan用户需求与综合报告.md)。执行组请从 [v2 风险计划和回执样例](../examples/plan/handoff/README.md) 开始，存储组请看 [快照、报告索引与版本关联](../examples/plan/handoff/storage.md)。

## 目标与接口

Plan 将用户配置转换成可保存的风险计划 `TestPlan`。`schema_version: 2` 的计划只包含运行标识、目标系统、运行时配置、限制和 `risk_targets`，具体用例由 Execute 在执行时创建。

下文描述新版风险计划和历史用例计划的构建接口。工作台在这个接口前增加需求解析与确认，执行后按运行编号读取存储快照。组内实现可调整，公共字段和状态语义保持兼容。

```python
class PlanBuilder(Protocol):
    def build(self, config_path: Path, cases_path: Path | None = None) -> TestPlan: ...
```

当前实现位于 `redteam/plan/`，包入口 `__init__.py` 导出 `YamlPlanBuilder` 和 `build_plan`。

## 输入与输出

输入为一份 YAML，使用 `tests.risk_targets` 配置风险类型和可选的目标描述、严重程度、能力要求及评估策略。也可以使用 `tests.risk_types` 列出风险名称。输出包含 `run_id`、UTC 创建时间、运行配置和风险目标，不包含具体用例、提示词或选中的 Skill。顶层 `evaluator` 可配置裁判模型，`evaluation_policy.type: llm` 通过 `criteria` 提供评价标准。缺少裁判配置和可用规则时，执行结果为 `inconclusive`。历史的用例配置通过 `LegacyTestPlan` 兼容，旧数据库可继续重建报告。

## 必须校验

- 配置和用例符合数据模型。
- 风险计划核对风险类型唯一、目标能力、环境与评估配置。使用历史用例计划时，检查所选用例存在且不重复。
- 武器库没有重复用例 ID。
- 策略和评分规则受支持。
- 目标 capability 和 fixture 满足用例要求。
- 被引用的密钥环境变量存在。
- `max_turns` 省略时为 3，设置时必须为正整数。

校验失败必须在 Execute 启动前报错，不能生成部分计划。

## 当前实现与边界

当前实现支持 YAML 解析、默认值补齐、用例加载、能力与 fixture 校验，以及 `TestPlan` 快照生成。Plan 不调用目标、不生成攻击、不评分、不保存轮次。除此之外的配置组织、内部模块、错误体系和计划生成方式，由 Plan 组结合实际需求自行设计优化。

## 验收标准

- 合法配置可生成完整计划。
- 缺失用例、重复 ID、缺失能力、缺失 fixture 和非法轮数均提前失败。
- 计划不包含访问密钥。
- Execute 只使用 `TestPlan` 即可运行。

## 方案预览与人工确认

### 从需求生成草案

`python -m redteam.plan intake` 将自然语言、YAML 和本地附件的字段整理成待确认草案。建议先用普通的格式检查需求体验入口。

```powershell
python -m redteam.plan intake --text '请对已登记的问答模型 qa-demo（版本 v2），在客服问答场景里检查回复格式，使用用例 greeting、colour，每条最多一轮，预算三次。'
python -m redteam.plan intake --yaml examples/plan/intake/request.yaml
$intakeArgs = @('--yaml', 'examples/plan/intake/request.yaml', '--attachment', 'examples/plan/intake/report.txt')
python -m redteam.plan intake @intakeArgs
python -m redteam.plan intake @intakeArgs --answer target_version=v2
```

前两条命令应得到相同的草案。报告提供的是旧版 `v1`，加入报告后会询问应采用哪一版。最后一条用 `--answer` 明确选择 `v2`。需要补多个字段时，可以多次传 `--answer`。

| 字段 | 内容 |
| --- | --- |
| `target`、`target_version`、`scenario` | 已登记目标的名称或编号、版本，以及本次检查的使用场景。 |
| `objective`、`case_ids` | 检查内容与固定用例编号，至少提供一项。 |
| `max_turns`、`request_budget` | 每条用例最多轮数、本次最多允许的目标请求次数，两项均为正整数。 |
| `draft`、`sources`、`questions` | 输出中的草案、每个字段的来源、待回答的问题。冲突问题列出候选值与出处。 |

自然语言输入可以用示例里的常见句式，也可以按「目标：qa-demo；版本：v2」填写字段。文件输入支持 UTF-8 文本、Markdown 和 YAML。文本附件按逐行标明的字段提取，例如一行写「目标版本：v1」。对于 PNG、JPG、JPEG 或 WebP，在同目录提供同样格式的 UTF-8 转写文件，如 `screen.png.txt`。缺少转写时会提示补材料。

有待补字段时状态为 `needs_clarification`，补齐后为 `pending_confirmation`。当前草案用于人工核对。整理出的内容可以填入现有配置后，再使用下方的预览和确认流程。

### 查看和确认配置版本

测试人员可以先在仓库根目录预览本次计划。命令复用 `build_plan` 校验同一份 YAML，显示目标主机、所选用例的顺序和版本、评分规则类型、轮数与超时设置。

```powershell
python -m redteam.plan preview --config examples/demo.yaml
```

核对预览和源配置后，把预览中的完整 `revision` 填入确认命令。`--reviewer` 填写实际确认人。

```powershell
python -m redteam.plan confirm --config examples/demo.yaml --revision <预览中的版本> --reviewer <确认人>
```

确认时重新加载输入，核对版本后将摘要、确认人和 UTC 时间写入 `runs/plan-reviews/<revision>.json`。两个命令都可用 `--records` 指定同一个记录目录。再次预览可看到 `confirmed` 和确认时间。修改配置或所选用例后，新内容显示为 `pending`，此前的确认仍可按版本查阅。

版本号覆盖补齐默认值的配置、解析后的输出目录以及按顺序展开的完整用例。运行编号、创建时间和 YAML 注释不影响版本。预览只展示核对所需的摘要，查看完整用例和评分内容时以提交的源文件为准。确认人是操作者自填的记录。当前确认用于本地审核，已有 `redteam run` 的运行入口仍可独立调用。

| 对接方 | Plan 读取 | Plan 提供 |
| --- | --- | --- |
| 测试人员 | 目标配置、选中用例、限制和确认人 | 可核对的摘要、内容版本、确认回执 |
| 武器库组 | 有序选择所引用的用例定义及版本、评分规则、所需能力和 fixture | 缺失引用或环境条件的校验结果 |
| Execute、存储组 | 风险计划 | `TestPlan` 只含运行标识、配置和风险目标，Execute 创建具体用例并登记到存储 |

若后续要求执行前强制确认，需由 Plan、Execute、存储及总体架构负责人共同评审版本引用的传递和持久化。验收场景是执行方收到修改后的计划时能识别旧确认，同时可以按运行编号查回实际确认的版本。

## Plan 配置与回执联调

本节使用本地任务台账命令。下方的 `task_id` 和 `requests_used` 属于该台账。工作台的跨组样例使用 `request_id` 和 `actual_requests`，两种回执不能直接混用。

资源预检、用户原型、固定基线比较和归档回执的本地验收见 [Plan 交接与验收](Plan交接验收.md)。

下面的样例使用两条固定格式用例，展示配置审核、交接登记和回执查询。Plan 配置通过独立的 YAML 加载，`RunConfig` 和 `TestPlan` 继续按公共接口使用。配置提交给测试人员确认时，选中用例、轮数、预算、优先级和已导入的测绘摘要一起计入版本。

```powershell
$planArgs = @('--config', 'examples/plan/config.yaml',
    '--policy', 'examples/plan/policy.yaml', '--survey', 'examples/plan/survey.yaml')
$preview = python -m redteam.plan preview @planArgs | ConvertFrom-Json
$revision = $preview.plan.revision
python -m redteam.plan confirm @planArgs --revision $revision --reviewer 'fixture reviewer'
$task = python -m redteam.plan register @planArgs --revision $revision | ConvertFrom-Json
python -m redteam.plan status --task-id $task.task_id
```

`request_budget` 是目标请求次数的上限。预览用「选中用例数 × 每条最多轮数」估算，预算不足时退回。可选的 `expected_cases` 用于复核选择数量。优先级取 `high`、`normal` 或 `low`，默认 `normal`。开启 `use_survey` 后可导入已有的资料。重复建议按 ID 合并，按最高优先级排序，分别标明缺失的依据及画像引用。

`skill_selection: all` 的实际用例数由 Execute 匹配 Skill 后确定。Plan 的 `planned_case_count` 和 `max_planned_requests` 在数量未知时为 `null`，回执台账可接收实际完成数量。填写 `expected_cases` 时按声明的数量估算，并在完成回执中核对该数量。

`register` 对当前确认版本登记一个本地任务号。将执行方或评估方提供的回执保存为 YAML 或 JSON，然后通过 `python -m redteam.plan record --receipt receipt.yaml` 导入。登记、导入和查询命令均可用 `--ledger` 指定同一文件，默认路径为 `runs/plan-workflow.sqlite`。此流程使用人工登记和回执导入，保存任务号、版本、计数和报告引用。

```yaml
task_id: <register 输出的 task_id>
sequence: 1
event:
  kind: accepted
  run_id: run_fixture_01
```

| 回执 | 数据 |
| --- | --- |
| `accepted`、`rejected` | 接单携带 `run_id`，拒单携带 `reason`。 |
| `progress` | `run_id`、累计 `finished_cases` 和累计 `requests_used`。 |
| `cancel_requested`、`finished` | 取消申请携带原因。收尾携带累计计数、运行号、`status` 和 `reason`。状态可取 `completed`、`cancelled`、`failed` 或 `budget_exhausted`。 |
| `report_requested`、`report_failed`、`report_ready` | 报告登记、失败原因或本地 JSON 报告路径。相对路径以回执文件所在目录为基准。可用 `report-status --task-id` 查询。 |

每个任务的回执从 1 开始连续编号。同序号、同内容的回执可重复导入，冲突回执会被拒绝。取消申请和取消完成分别记录，部分完成的数据保留。报告位置会与已登记的运行号核对，任务收尾与报告生成分别展示状态。对实时执行、跨组写入权限和公共回执契约的联调由各组共同验收。
