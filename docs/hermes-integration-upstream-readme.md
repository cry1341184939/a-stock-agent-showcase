# Hermes 集成边界

Hermes Agent 由 [Nous Research](https://nousresearch.com) 开发，采用 MIT License。
本仓不复制或重新分发 Hermes 上游源码。

本项目使用 Hermes 承担：

- Agent 主循环
- 工具选择
- 模型调用
- 流式回答

业务侧自研：

- A 股场景与数据接口
- Super Agent / Harness
- 工具插件与权限
- Context Engineering
- LLM Wiki 与记忆
- 评测、审批、Coding 和 ReleaseBundle

## 隔离原则

- 主聊天与 Coding 使用独立 profile。
- API 只监听回环地址。
- 工具集按用途固定，不使用默认全量工具。
- 安装版本、commit 和插件哈希必须固定。
- 上游更新不绕过本项目发布流程。

## 公开仓范围

本仓只包含脱敏后的 Hermes 工具插件、配置模板和业务集成说明。运行完整 Hermes 需要自行安装上游项目并遵守其许可证。

## 上游信息

- 项目：Hermes Agent
- 版权：Copyright (c) 2025 Nous Research
- 许可证：MIT
- 上游仓库：https://github.com/NousResearch/hermes-agent
- 本仓使用版本：`v0.23.5`
