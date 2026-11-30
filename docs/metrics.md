# 指标与证据

## 公开可复现

在展示仓根目录执行：

```powershell
.\run_tests.ps1
```

当前结果：

- Python 3.10
- 215 项测试通过
- 离线三节点 DAG 演示成功

测试命令、源码和合成场景都在仓库内，可独立复现。

## 生产观测口径

简历中的部分数据来自私有生产仓，公开仓只保留脱敏证据：

| 指标 | 口径 | 公开证据 |
|---|---|---|
| 上下文 133,944 → 22,637 字符 | 单次真实工作台上下文字符数，压缩率 83.1% | [evidence/context-compression.md](../evidence/context-compression.md) |
| 1,930 项 unittest | 私有生产仓全量测试，不等于本仓 215 项公开测试 | [evidence/test-summary.md](../evidence/test-summary.md) |
| 10 类轨迹回归 | 冻结失败场景数量 | [regressions/v1.json](../agent-workspace/harness/supervisor/evaluation/regressions/v1.json) |
| 38 项门禁测试 | 10 类回归对应 6 个测试模块的测试数 | [evidence/release-gate.json](../evidence/release-gate.json) |
| 发布与回滚演练 | 脱敏后的 Mission/Bundle 结果摘要 | [evidence/rollback-drill.md](../evidence/rollback-drill.md) |

## 不应宣称

- 不能把 215 项公开测试说成 1,930 项生产测试。
- 不能把单次 83.1% 压缩率说成所有任务平均值。
- 没有线上流量样本时，不能宣称生产成功率、越权拦截率或误操作率为某个百分比。
