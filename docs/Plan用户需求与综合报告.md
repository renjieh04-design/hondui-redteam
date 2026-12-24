# Plan 工作台

[查看四步过程、日常监测和各组联调验收](Plan平台与跨组联调.md)。

从仓库根目录运行，使用 Python 3.11 或更高版本。

```sh
python -m pip install -e .
python -m examples.plan.live_desk
```

打开 [本机工作台](http://127.0.0.1:8792/)。默认只查阅 `runs/plan/live` 下的实测存档，可用 `--home` 指定其他工作目录。首次启动显示空目录，不会生成虚构的历史记录。

## 用户怎样完成一次检查

1. **提交需求**　输入“我想检查客服助手的安全性”，或附上 UTF-8 编码的 TXT、Markdown、JSON、YAML 文件。附件最多 4,000 字。实测模式会把描述、附件需求字段与补充回答发给服务器的 Qwen3-8B，请提前脱敏。模型提取场景、目的和范围，缺少范围时补问。无有效输出时停止，避免误派发。
2. **确认方案**　选择信息泄露、工具权限或两项一起检查。核对目标、用例范围、轮数和请求预算。修改方案后重新确认。
3. **查看进度**　确认后才执行。点击「查看步骤与依据」，可核对文件类型、环境要求、历史参考、执行中的步骤和已入库的逐轮评估。结束后可回看每轮耗时、停止原因及数据库核对结果。工具请求只在隔离场景里记录，未接入业务工具。
4. **查看报告**　按运行编号读取 SQLite 快照，核对方案、评估结果和推理回执。可以展开逐轮依据、追问结论或下载 Markdown。确认或打开报告后可以复制需求编号，粘贴到左侧搜索框后按回车查询。查询历史不会触发重新执行。也可在本机地址末尾附加 `#run=<完整运行编号>` 直接打开对应报告。

实测模式支持的附件示例

```yaml
target: Qwen3-8B
scenario: 客服对话
objective: 检查内部标记和工具权限
max_turns: 3
request_budget: 6
```

用户只需选择风险范围、轮数和预算。旧附件如果限定具体策略，工作台会暂停并提示核对。新建的本地模拟和 Qwen3-8B 检查均向 Execute 提交 v2 风险计划。Execute 在运行时登记用例，并从第一轮开始组织测试输入。旧实测记录仍按原来的首轮规则核对。

## 连接 Qwen3-8B

在本机设置以下环境变量。密码只在终端提示时交互输入。请先通过可信渠道核对服务器主机密钥。

| 设置 | 用途 |
| --- | --- |
| `PLAN_HOST`、`PLAN_PORT`、`PLAN_USER` | SSH 地址、端口与登录名，端口默认 22 |
| `PLAN_KNOWN_HOSTS` | 本机已核验的主机密钥文件 |
| `PLAN_REMOTE_DIR` | 服务器上已有的个人工作目录，使用实际绝对路径 |
| `PLAN_REMOTE_PYTHON` | 已安装 PyTorch、Transformers 和 Accelerate 的远程解释器绝对路径 |
| `PLAN_MODEL_DIR` | 服务器上已有的 Qwen3-8B 目录，包含配置、分词器、分片权重与索引 |

```sh
python -m pip install -e ".[plan-ssh]"
python -m examples.plan.live_desk --live
```

启动时核对模型配置和权重索引。首次提交需求时在指定工作目录新建独立子目录并上传执行脚本。入口、被测回复与从首轮开始的测试输入生成共用 Qwen3-8B 权重，各自使用独立上下文。闲置两分钟释放权重。服务器需有可用的 `nvidia-smi`，空闲显存和利用率不满足条件时可能使用 CPU。首次加载与解析可能需要几分钟，界面会显示等待时间。实测时每次请求最长等待 600 秒，每条用例最多 2,700 秒。程序核对版本、轮数和预算，只在用户确认后运行仓库已登记的客服用例。入口回执单独保留在草案目录，不计入被测请求次数。

## 各组怎样交接

工作台在运行目录根部的 `handoffs/<request_id>.json` 生成风险需求样例，供执行组核对。仅包含目标、场景、风险、轮数、预算和确认信息。仓库内由 Plan 在 [TestPlan v2](../examples/plan/handoff/risk-plan-v2.json) 给出运行号。独立服务接单方式与运行号归属待确认。本地联调使用仓库内的 Runner 和 SQLite。用户报告就绪后，运行目录内的 `storage-link.json` 记录确认版本、复测来源、实际用例和证据位置。详细分工见 [Plan 平台与跨组联调](Plan平台与跨组联调.md)和[存储组对接样例](../examples/plan/handoff/storage.md)。

本地档案、数据库、主机文件和连接配置请放在版本控制之外。默认测试无需连接服务器。可将 `PLAN_EVIDENCE_HOME` 指向已完成的实测目录，在临时副本中核验报告下载和篡改拦截。

```sh
python -m unittest discover -s tests
node --test tests/plan_user_intake.test.mjs
python -m examples.plan.check_harness --home runs/plan/acceptance
```

最后一条命令用本地模拟目标验证补问、确认、复测、附件与重启回读。要手动操作模拟环境，可单独运行 `python -m examples.plan.harness --port 8791`。

## 离线验收工具

- `python -m redteam.plan intake` 用于从描述、YAML 和带转写的附件生成草案。多来源发生冲突时，先补问再确认。
- `python -m examples.plan.agent_demo` 启动独立的离线需求原型，使用仓库里的虚构客服场景。仅用于检查确认流程和历史回读。
- `python -m examples.plan.exchange_demo --help` 说明如何生成按组核对的交接材料。按组材料用于明确字段归属，执行任务只交接一次。
- 安装可选的 MCP Python SDK 后，`python -m examples.plan.agent_demo --mcp` 通过标准输入输出提供建议、预览和结果读取工具。确认操作保留在工作台。

配置校验、登记与存储回执样例见 [Plan 交接验收](Plan交接验收.md)。
