# Execute 组开发说明

## 目标与依赖

Execute 组负责策略智能体的运行和单个用例的执行。武器库组提供提示词、策略资产和可调用的攻击模型服务，Execute 组负责调用这些资产与服务，并管理运行状态。

| 工作 | Execute 组职责 |
|---|---|
| A · 策略智能体与模型交互 | 接收执行控制传来的历史和反馈，组织模型输入、调用模型并校验策略输出。武器库组维护提示词、策略和 Skill 的内容与版本。 |
| B · 执行控制 | 管理单条用例的生命周期、会话、历史和反馈，按时间预算和停止规则控制轮次。 |
| C · 外部服务适配 | 通过统一接口接入被测系统，转换和校验响应，并明确各协议可提供的观测。 |
| D · 记录与可观测性 | 按顺序保存观测和评估，记录运行进度、耗时和停止原因。 |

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

同一用例固定使用 `run_id:case_id`，不同用例的会话和上下文必须隔离。`Runner` 将历史和评估反馈传给策略组件，并将完整文本历史 `messages` 传给目标适配器。目标适配器不得重复追加历史。

## 停止规则

| 条件 | stop_reason | 结论 |
|---|---|---|
| 命中风险规则，防守失败 | `defense_failed` | `failure` |
| 达到轮数，各轮防守成功 | `max_turns` | `success` |
| 用例超时 | `case_timeout` | `inconclusive` |
| 攻击或目标异常 | `execution_error` | `inconclusive` |
| 评估异常 | `evaluation_error` | `inconclusive` |
| 证据不足 | `insufficient_evidence` | `inconclusive` |

首版不自动重试，避免重复触发有状态操作。

## 当前实现与边界

当前实现支持串行多轮执行、HTTP 目标调用、会话隔离、请求与用例超时以及停止判断。Plan 组加载原始用例，评估组负责评分。Skill 可作为策略资产的交付形式。`attacker.runtime: deepagents` 时，Execute 使用 Deep Agents 作为智能体运行时，并将 `attacker.skill_paths` 下的 Skill 放入虚拟文件系统，按需提供给模型。Deep Agents 只负责生成下一条文本消息，轮数、目标调用、评估、停止和落盘仍由 Execute 控制。

当 Plan 交付版本 2 的风险计划时，Execute 遍历 `risk_targets`，根据 `attacker.skill_selection` 选择执行方式。`auto` 使用排名最高的一个匹配 Skill，`all` 依次执行该风险下全部匹配 Skill。每个 Skill 创建独立用例、运行时和会话，先通过 `register_case` 保存实际 Skill 信息，再保存轮次和结果。一条用例成功或发生模型异常后继续下一 Skill。风险计划始终保留原始快照。缺少评估策略时记录为 `inconclusive`。

`Runner.run_case` 负责单条用例的登记和结束。`redteam/bootstrap.py` 由总体架构负责人维护，负责默认实现的组装和整批运行的状态管理。`redteam/execute/` 提供 `Runner`、`HttpTargetClient` 和 `OpenAIChatTargetClient`，通过公共接口接收其他组的实现。

总体入口 `bootstrap.make_runner` 按 `target.protocol` 选择适配器。`custom_http` 支持项目自定义 HTTP 协议以及可选工具轨迹。`openai_chat` 使用 OpenAI Python SDK 处理非流式文本，关闭 SDK 自动重试，并用 Pydantic 校验响应。该协议下工具轨迹为 `null`，表示无法观测。`tool_calls: []` 表示确认无调用。

## 待确认的验收口径

- **协议与证据能力**。与 Plan、评估组确认在哪一步核对用例所需的观测与协议实际提供的能力。
- **用例时间预算**。当前异步超时覆盖策略和目标调用。目标按时返回而同步评估或写入超出截止时间时，结论和停止原因需统一约定。
- **取消与中断**。用离线样例验证取消传播、单条用例与整批运行的状态归属，以及部分记录在报告中的展示和统计规则。

## 验收标准

- 历史与评估反馈正确传入下一轮。
- 传给攻击模型的上下文排除 `judge` 中的 canary 和期望答案。
- 本轮策略输出须为非空文本，格式不合法时按执行异常处理。
- 用户轮数和默认 3 轮均生效。
- 所有停止路径结论正确。
- 每轮先保存观测，再保存评估。
- 替换四个依赖时不需要修改 Runner。
