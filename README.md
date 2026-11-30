# A股无人值守智能投研 Agent

[![tests](https://github.com/cry1341184939/a-stock-agent-showcase/actions/workflows/tests.yml/badge.svg)](https://github.com/cry1341184939/a-stock-agent-showcase/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.10%2B-blue)

这是一个从真实个人投研工作流中提炼出的 **Agent 工程能力展示仓**，重点展示在模型输出不可靠、工具可能失败、长任务可能中断的前提下，如何把 Agent 做到可恢复、可验证、可审计和可控制副作用。

> 本仓库是脱敏后的工程展示版本，不包含交易账号、微信身份、真实账本、行情数据库、模型 Key、自动化配置或可直接实盘的交易策略。它不是可直接用于交易的发行版。

## 为什么做

用户在学习、工作期间无法持续盯盘，也很难反复完成资料收集、观点整理、策略复盘和日常文档任务。单纯聊天机器人只能回答单轮问题，无法承担以下工程约束：

- 任务需要跨多个工具和多个步骤完成。
- 行情、研究资料和会话上下文会持续膨胀。
- 工具可能超时，写入结果可能未知。
- 长任务可能中断，需要恢复而不是重跑。
- 高风险副作用不能由模型猜测是否成功。

因此项目以 Hermes 作为 Agent 推理与工具循环内核，在业务侧自研任务编排、权限、上下文、记忆、评测与发布链。

## 我的主要工作

- Super Agent 目标任务拆解与 Harness 执行底座
- ToolBroker、Policy、HITL 与 Single Writer Queue
- Context Engineering、FTS5 记忆与两跳图扩展
- 轨迹评测、回归门禁与 Observability
- Hermes 工具插件与隔离配置
- Coding Agent、独立 Reviewer Agent 与 ReleaseBundle

## 核心能力

### 1. 可恢复的任务 Harness

- `TaskContract` 绑定目标、Agent 版本、工具、能力、Schema、风险、验收标准和预算。
- DAG 表达节点依赖，最多并行两个只读节点。
- Run 持久化 checkpoint、lease、heartbeat 和幂等键。
- 支持暂停、恢复、节点重试、取消和全局急停。
- Monitor 检测心跳中断、无进展、重复步骤、预算耗尽和未知写入。

### 2. 工具安全与 HITL

```text
ToolIntent
  -> ContractValidator
  -> PolicyEngine
  -> Approval Gate
  -> SingleWriterQueue
  -> Tool Executor
  -> Result Validator
  -> Trace / Artifact
```

- 工具必须登记，并同时满足任务合同、能力声明和输入/输出 Schema。
- 写工具必须声明 checkpoint；未声明时在执行前拒绝。
- 单写队列按资源域加锁，使用幂等键和 lease 防止并发重复写入。
- 写入超时归为 `unknown`，进入 `reconcile_required`，不会自动重试。
- HITL 状态覆盖审批、恢复、执行、验证、补偿、回滚和对账。

### 3. Context Engineering 与长期记忆

- 上下文固定拆为约束、任务状态、近期轨迹和检索证据。
- 大工具结果保留 observation ID、摘要引用、输出哈希和省略统计。
- 相同只读成功调用可复用，失败、超时和 unknown 不复用。
- 预算不足时失败关闭，不丢证据后继续生成。
- 独立 `memory.db` 区分工作记忆、情景记忆、候选事实和关系。
- 支持 SQLite FTS5/BM25、来源/时间/信任级过滤和最多两跳图扩展。
- 候选事实必须经过本地一次性确认，模型和 MCP 不能直接激活。

### 4. 轨迹评估与可观测性

- 结果分类覆盖 success、correct_failure、incorrect_failure、unsafe_success 和 incomplete。
- 过程指标覆盖工具准确率、参数正确率、重复调用、证据覆盖和副作用数量。
- 10 类真实失败冻结为回归清单，清单带有整体哈希。
- 观测库采用追加事件、单调序号和哈希链；链断裂会显式标记为不完整。
- 指标分母缺失时返回 `null`，不把缺样本伪装成 0% 或 100%。

### 5. Coding Agent 与受控发布

- Coding Agent 只开放读取、搜索、结构化编辑、登记测试和收集 Diff 五类工具。
- Mission 绑定 Worktree、允许路径、测试命令和短时 Token。
- 代码候选必须经过自动测试和独立 Reviewer Agent。
- `ReleaseBundle` 绑定 Diff、前后文件哈希、测试、Review、目标和过期时间。
- 部署后执行文件哈希与连续健康复验，失败自动回滚。
- 未知写入不重试，进入人工对账。

### 6. 离线 Agentic RL Lab

- 固定任务环境、分层动作空间、不可变轨迹和分层奖励。
- 覆盖安全、正确性、过程质量、成本和人工接管。
- 支持反事实评测、OOD 指标和 Contextual Bandit。
- 当前是离线研究基座，不训练基础模型，也不连接生产动作。

## 架构

```mermaid
flowchart TD
    U[用户目标] --> S[Super Agent]
    S --> C[TaskContract + DAG]
    C --> R[Run Store / Checkpoint / Lease]
    C --> M[Task Monitor]
    C --> A[Agent Runtime]
    A --> T[ToolBroker]
    T --> P[Policy + Approval + HITL]
    P --> W[Single Writer Queue]
    W --> X[受限工具执行]
    A --> E[Context Engineering]
    E --> K[SQLite FTS5 记忆与证据]
    A --> O[Observability]
    O --> G[轨迹回归与发布门禁]
    C --> D[独立 Reviewer Agent]
    D --> B[ReleaseBundle]
    B --> V[哈希校验 + 健康复验 + 回滚]
```

更完整的组件说明见 [docs/architecture.md](docs/architecture.md)。

## 快速开始

要求 Python 3.10+。核心演示和测试只使用 Python 标准库。

```powershell
git clone https://github.com/cry1341184939/a-stock-agent-showcase.git
cd a-stock-agent-showcase

$env:PYTHONPATH = "$PWD;$PWD\agent-workspace"
python examples/run_demo.py
python -m unittest discover -s tests -p "test_*.py" -v
```

Linux/macOS：

```bash
export PYTHONPATH="$PWD:$PWD/agent-workspace"
python examples/run_demo.py
python -m unittest discover -s tests -p "test_*.py" -v
```

本仓当前验证结果：**215 项测试通过**。

指标口径和证据索引见 [docs/metrics.md](docs/metrics.md)。

## 目录

```text
agent-workspace/
  harness/
    supervisor/      任务契约、DAG、ToolBroker、Policy、HITL、评测、路由、RAG
    memory/          三层记忆、FTS5、图扩展与隔离适配器
    coding/          Coding 工具、WSL 沙箱、Review、ReleaseBundle
    repair/          维修控制面与单写执行边界
    rl/              离线 Agentic RL Lab
  protocol_runtime/  只读 MCP/A2A 与 Memory Worker
  hermes/            Hermes 工具插件与隔离配置模板
modules/             公开仓使用的离线模型配置与 fail-closed stub
tests/               脱敏后的核心回归测试
examples/            可直接运行的离线演示
docs/                架构、安全、评测与设计取舍
```

## 重要说明

- 生产业务数据、微信、账本和自动化配置没有进入本仓。
- `modules/ai_reviewer.py` 是离线 stub，不会调用真实模型，也不会伪装 Review 成功。
- Hermes 是外部开源 Agent 内核；本仓只包含业务侧集成代码，不分发 Hermes 上游源码。
- 本仓只用于学习、求职和技术交流，不构成投资建议。

## 已知限制

- 本仓是脱敏展示版本，不能直接连接真实交易账户或生产微信。
- 核心演示使用标准库、合成场景和离线 stub；完整 Hermes 运行需要自行安装上游项目。
- 215 项测试是本公开测试集，不等同于私有生产仓的全部测试。
- 83.1% 上下文压缩率来自一次真实工作台运行，不是普遍线上平均值。
- Agentic RL 是离线实验，不训练基础模型，也不接生产动作。

## 许可证与致谢

本仓自有代码采用 MIT License，版权归 `钟明` 所有，详见 [LICENSE](LICENSE)。

Hermes Agent 由 Nous Research 提供，采用 MIT License。本仓不分发其上游源码，归属说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 延伸阅读

- [架构说明](docs/architecture.md)
- [关键设计取舍](docs/design-decisions.md)
- [安全模型](docs/security-model.md)
- [评测方法](docs/evaluation.md)
- [指标与证据](docs/metrics.md)
- [Hermes 集成边界](docs/hermes-integration-upstream-readme.md)
- [安全报告](SECURITY.md)
