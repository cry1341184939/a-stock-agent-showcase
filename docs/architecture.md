# 架构说明

## 设计目标

系统不是“用户提问后一次模型回答”的聊天 Demo，而是围绕目标完成多步骤工作的本地 Agent。设计优先级依次为：

1. 任何权威写入都不能由模型猜测成功。
2. 长任务必须能够暂停、恢复、重试和取消。
3. 上下文必须有预算，记忆必须有来源和信任级别。
4. 结论必须能够通过测试、轨迹和回放验证。
5. 自动化必须根据风险分级，而不是全自动或全手动。

## 执行链

```mermaid
flowchart LR
    Goal[目标] --> Contract[TaskContract]
    Contract --> Graph[DAG]
    Graph --> Node[TaskNode]
    Node --> ContractCheck[能力 / 工具 / Schema 校验]
    ContractCheck --> Tool[ToolBroker]
    Tool --> Policy[Policy]
    Policy -->|只读| Execute[执行]
    Policy -->|需审批| HITL[HITL]
    Policy -->|高风险写入| Writer[SingleWriterQueue]
    HITL --> Execute
    Writer --> Execute
    Execute --> Observe[ObservationEvent]
    Observe --> Artifact[Artifact / Trace]
    Artifact --> Verify[验收与回归]
```

## 运行状态

- `plan -> execute -> verify -> done`
- 异常可进入 `reconcile`、`cancelled` 或 `failed`
- Run 保存 lease、heartbeat、checkpoint 序号和恢复来源
- 节点保存依赖、尝试次数、执行状态、工作流阶段和结果

## 工具安全

ToolManifest 至少声明：

- 工具名称、版本和能力
- 资源域
- 是否只读、是否幂等
- 是否支持 dry-run
- 写入是否有 checkpoint
- 输入和输出 Schema
- 超时、重试和退避参数

ToolBroker 在工具注册、合同匹配、Schema、策略和结果阶段均执行校验。

## 上下文与记忆

上下文四区：

- Constraints
- Task State
- Recent Trajectory
- Retrieved Evidence

记忆分三层：

- 工作记忆：任务、Run、checkpoint、待确认动作
- 情景记忆：只追加事件、来源、信任级和幂等键
- 结构化记忆：实体、候选事实和关系

模型生成的候选事实不会自动变成权威事实。

## Coding 与发布

```mermaid
flowchart LR
    Mission[Coding Mission] --> Sandbox[隔离 Worktree]
    Sandbox --> Read[读取/搜索]
    Sandbox --> Edit[结构化编辑]
    Sandbox --> Test[登记测试]
    Edit --> Diff[Diff]
    Test --> Review[独立 Reviewer]
    Diff --> Review
    Review --> Bundle[ReleaseBundle]
    Bundle --> Approval[一次性动作 ID]
    Approval --> Deploy[单写部署]
    Deploy --> Health[文件哈希 + 连续健康]
    Health -->|失败| Rollback[自动回滚]
```

发布目标文件发生漂移、审批过期或 Bundle 被复用时，执行会失败关闭。
