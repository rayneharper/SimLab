# 文档索引（过程记录）

本目录归档 SimLab 项目的开发过程与交接材料。代码与环境事实的权威来源是仓库根
[`CLAUDE.md`](../CLAUDE.md)，本目录主要用于回顾与交接。

> 远程备份（私有）：`git@github.com:rayneharper/SimLab.git`；分支 `master`
> （主线）/ `step4-live-page` / `step5-episode`；tag `v0.1-pass`。

## 项目主线

| 文档 | 内容 |
|------|------|
| [SimLab项目交接文档.md](SimLab项目交接文档.md) | 完整交接：背景、接口语义、Step 1–8b 实现与实测、批量压测/卡死检测、已知限制 |
| [SimLab新会话启动指南.md](SimLab新会话启动指南.md) | 新会话开工入口：状态自检、常用命令、已知坑（编号清单） |
| [SimLab开发过程回顾_20261207.txt](SimLab开发过程回顾_20261207.txt) | 按阶段的开发回顾（阶段 0–9） |
| [SimLab开发操作指南.md](SimLab开发操作指南.md) | 12 步开发路线与每步验收标准 |
| [SimLab项目可行性分析.md](SimLab项目可行性分析.md) | 环境实测、接口风险、排期评估 |
| [SimLab项目最终交付形态.md](SimLab项目最终交付形态.md) | 最终交付目标、分层验收、演示脚本 |

## 参考文档（被测仿真的只读资料）

| 文档 | 内容 |
|------|------|
| [reference/新仿真启动步骤.md](reference/新仿真启动步骤.md) | 手工启动 Client/Server 的配方与参数 |
| [reference/诊断系统架构文档.md](reference/诊断系统架构文档.md) | 现有 `/diag/*` 系统的订阅、落盘与分析器说明 |

> 这些参考文档描述的是被测仿真（baseline）本身；本项目只读消费其 ROS2 话题，
> 不修改 baseline 与镜像内代码。
