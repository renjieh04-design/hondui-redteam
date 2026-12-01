# Plan 组开发说明

## 目标与接口

Plan 将用户配置和武器库用例转换成确定、完整、可保存的 `TestPlan`。Execute 接到计划后不再读取原始 YAML 或用例库。

当前仅实现了支撑 Demo v1 的最简单版本。本文说明当前状态和必须保持的外部契约，不规定 Plan 组后续内部如何设计。Plan 组可自行重构、拆分和优化，只要输出及行为语义保持兼容。

```python
class PlanBuilder(Protocol):
    def build(self, config_path: Path, cases_path: Path) -> TestPlan: ...
```

当前实现位于 `redteam/plan/`，包入口 `__init__.py` 导出 `YamlPlanBuilder` 和 `build_plan`。

## 输入与输出

输入包括用户 YAML、用例 YAML 和配置引用的环境变量。输出必须包含系统生成的 `run_id`、UTC 创建时间、补齐默认值的 `RunConfig`，以及按配置顺序展开的完整 `TestCase` 快照。只保存密钥环境变量名，不保存密钥值。

## 必须校验

- 配置和用例符合数据模型。
- 用户选择的用例存在且不重复。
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
