# Execute 组开发说明

## 目标与依赖

Execute 执行 `TestPlan`，管理多轮循环、会话、超时、停止条件和调用顺序。核心为 `redteam/execute/` 的 `Runner`
（包入口同时导出目标适配器 `HttpTargetClient` 与 `OpenAIChatTargetClient`）：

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

当前实现支持串行多轮执行、HTTP 目标调用、会话隔离、请求与用例超时以及停止判断。Execute 不读取原始用例、不实现攻击策略、不自行评分。并发、流式响应、更多目标适配器及内部调度方式，由 Execute 组根据实际目标自行设计优化。

运行编排（`run_plan`）和默认实现的组装位于 `redteam/bootstrap.py`，不属于 Execute 组；
`redteam/execute/` 提供 `Runner`、`HttpTargetClient` 和 `OpenAIChatTargetClient`，不 import 其他组的任何具体实现，
其他组替换实现不需要修改 Execute 的代码。

非流式聊天适配器的构造方式与离线验收见 Execute 组内部接入说明（不随仓库发布）。
总体入口 `bootstrap.make_runner` 已按 `target.protocol` 选择适配器。

## 验收标准

- 历史与评估反馈正确传入下一轮。
- 用户轮数和默认 3 轮均生效。
- 所有停止路径结论正确。
- 每轮先保存观测，再保存评估。
- 替换四个依赖时不需要修改 Runner。
