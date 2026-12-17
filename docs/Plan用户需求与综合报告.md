# Plan 工作台

## 离线验收工具

- `python -m redteam.plan intake` 用于从描述、YAML 和带转写的附件生成草案。多来源发生冲突时，先补问再确认。
- `python -m examples.plan.agent_demo` 启动独立的离线需求原型，使用仓库里的虚构客服场景。仅用于检查确认流程和历史回读。
- `python -m examples.plan.exchange_demo --help` 说明如何生成按组核对的交接材料。按组材料用于明确字段归属，执行任务只交接一次。
- 安装可选的 MCP Python SDK 后，`python -m examples.plan.agent_demo --mcp` 通过标准输入输出提供建议、预览和结果读取工具。确认操作保留在工作台。

配置校验、登记与存储回执样例见 [Plan 交接验收](Plan交接验收.md)。
