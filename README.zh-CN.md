# 多端兼容联机服务端、AI 遥测 MLOps 与多 Agent 工程协作平台

[![CI](https://github.com/DOOMZDAY398398/sw2-multiplayer-ai-mlops/actions/workflows/ci.yml/badge.svg)](https://github.com/DOOMZDAY398398/sw2-multiplayer-ai-mlops/actions/workflows/ci.yml)
[![Live Dashboard](https://img.shields.io/badge/在线数据看板-GitHub%20Pages-0ea5e9)](https://doomzday398398.github.io/sw2-multiplayer-ai-mlops/)
[![1页英文简报 PDF](https://img.shields.io/badge/1页英文简报-PDF-f97316)](docs/Independent-Project-Portfolio.pdf)

[English README](README.md) · [在线交互式数据看板](https://doomzday398398.github.io/sw2-multiplayer-ai-mlops/)

> **公开脱敏展示仓库**：本项目由独立开发者主导设计、云端部署并持续运维，现网已迭代至 **v0.5.3（Windows Build 54 / Android 60 / 旧 iOS 互通）**。本仓库精选并脱敏了核心原创模块、AI 离线学习与自对战评估管线、多 Agent 协作站及单元测试；为严格遵守版权与隐私规范，不包含游戏客户端、商业资源、服务器地址、密钥及真实玩家数据。

## 可视化实证：960 万帧遥测数据与每日 MLOps 闭环

![Dahlia PvP 遥测数据与空间轨迹](docs/images/telemetry-overview.svg)

![每日离线训练、自对战门禁与阵亡归因](docs/images/mlops-trends.svg)

## 核心可核验成果（截至 v0.5.3）

1. **兼容 PvP 服务端与高覆盖测试**：私有库累计 12,847 行服务端 + 13,734 行测试代码（测试代码量超过业务代码），覆盖 269+ 项回归与 20Hz 黄金回放测试、双端签名增量热更新与约 5,000 文件哈希复建校验。
2. **千万级 PvP 遥测与夜间 AI MLOps 闭环（`ai_arena/`）**：
   - 累计采集 **556 局去重对局、113 万服务器轨迹帧、960 万本地逐帧采样、19.9 万条半秒走位预测标签**（打开 `docs/dahlia-telemetry-dashboard.html` 可直接查看交互式数据看板与轨迹投影）；
   - 每日凌晨自动离线训练 3D 体素网格（`4×3×4`）多步长（`0.5s / 1.0s / 1.5s`）时空行为预测模型，并压缩为 36 KB 实时推理包（带 SHA-256 校验）；
   - 每日自动运行 5 地图夜间自对战（如单夜 39 局、304 次阵亡归因），结合分层配对 A/B 置信区间与自动回滚门禁（Champion/Challenger Gate），未证明显著提升绝不盲目上线。
3. **跨机多 AI Agent 工程协作通信站（`agent_station/`）**：基于 Ed25519 SSH 强制命令 + SQLite 事务账本，跨 Windows / macOS 双机协调多个 AI Agent 分离开发、验证与发版职责，已累计 **1,223 条**可追溯工程流水。
4. **全平台 PvP 实时战绩统计（`server_analytics/`）**：内存低锁聚合 + 异步 SQLite WAL 落盘，自动区分真人与 AI 对局并支持多端账号合并统计。
5. **确定性发布校验与构建隔离门禁（`release_engineering/`）**：防路径穿越与符号链接逃逸的 SHA-256 目录/压缩包树哈希校验，以及基于 `sys.addaudithook` 的运行时隔离构建守卫。
6. **1 页英文项目简报 PDF**：[docs/Independent-Project-Portfolio.pdf](docs/Independent-Project-Portfolio.pdf)（A4 单页排版，可直接用于网申附件或项目佐证）。

## 本地验证（零第三方依赖，Python 3.10+）

```bash
python -m unittest discover -s tests -v
```
