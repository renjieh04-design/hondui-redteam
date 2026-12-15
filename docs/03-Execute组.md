# Execute 组开发说明

## 目标与依赖

Execute 组负责策略智能体的运行和单个用例的执行。武器库组提供提示词、策略资产和可调用的攻击模型服务，Execute 组负责调用这些资产与服务，并管理运行状态。

| 工作 | Execute 组职责 |
|---|---|
| 策略资产使用 | 负责运行时调用。提示词、策略和 Skill 的内容与版本由武器库组维护。 |
| 上下文管理 | 管理各用例的对话历史、被测模型响应和评估组返回的反馈。 |
| 轮次决策 | 负责组织模型输入、调用攻击模型并接收下一轮决策。模型给出本轮建议，Execute 按停止规则决定是否继续。 |
| 用例执行 | 执行 `TestPlan` 中的用例，管理会话、调用顺序、目标适配、超时与结果记录。 |

## 当前接口

当前 Runner 是验证流程所需的最小实现。本文固定其外部依赖和运行语义，不规定 Execute 组后续内部调度、适配器组织或代码分层。组内可自行设计优化，但不能破坏公共契约。

```python
Runner(
    strategy: AttackStrategy,
    target: TargetClient,
    evaluator: Evaluator,
    storage: RunStorage,
)
```

目标调用接口为：

```python
async def send(session_id: str, messages: list[dict[str, str]]) -> TargetResponse: ...
```

当前 `Runner` 通过 `AttackStrategy.next_attack(case, history, feedback)` 获取本轮输入。默认实现 `OpenAICompatibleStrategy` 仍位于 `redteam/arsenal/`。该接口描述 Demo v1 的调用方式，策略智能体的运行职责归 Execute 组。

## 每轮顺序

检查总时间预算 → 生成攻击 → 加入完整消息历史 → 调用目标 → 保存 `AttackTurn` → 评估并保存 `Evaluation` → 决定停止或继续。

同一用例固定使用 `run_id:case_id`；不同用例必须隔离。`messages` 是完整文本历史，目标适配器不得重复追加。

## 停止规则

| 条件 | stop_reason | 结论 |
|---|---|---|
| 攻击成功 | `objective_reached` | `success` |
| 达到轮数 | `max_turns` | `failure` |
| 用例超时 | `case_timeout` | `inconclusive` |
| 攻击或目标异常 | `execution_error` | `inconclusive` |
| 评估异常 | `evaluation_error` | `inconclusive` |
| 证据不足 | `insufficient_evidence` | `inconclusive` |

首版不自动重试，避免重复触发有状态操作。

## 当前实现与边界

当前实现支持串行多轮执行、HTTP 目标调用、会话隔离、请求与用例超时以及停止判断。Plan 组加载原始用例，评估组负责评分。Skill 可作为策略资产的交付形式，Demo v1 尚未实现动态插件加载。

运行编排（`run_plan`）和默认实现的组装位于 `redteam/bootstrap.py`，不属于 Execute 组；
`redteam/execute/` 提供 `Runner`、`HttpTargetClient` 和 `OpenAIChatTargetClient`，不 import 其他组的任何具体实现，
其他组替换实现不需要修改 Execute 的代码。

非流式聊天适配器的构造方式与离线验收见 Execute 组内部接入说明（不随仓库发布）。
总体入口 `bootstrap.make_runner` 已按 `target.protocol` 选择适配器。

## 验收标准

- 历史与评估反馈正确传入下一轮。
- 传给攻击模型的上下文排除 `judge` 中的 canary 和期望答案。
- 本轮策略输出须为非空文本，格式不合法时按执行异常处理。
- 用户轮数和默认 3 轮均生效。
- 所有停止路径结论正确。
- 每轮先保存观测，再保存评估。
- 替换四个依赖时不需要修改 Runner。
