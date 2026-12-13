# SimLab — 智慧零售仿真实验编排与观测平台

软件工程课程大作业。把现有智慧零售 MuJoCo 仿真中的 **Client 当作虚拟机器人控制器黑盒**，
在 Ubuntu 宿主机上构建一套「实验编排 + 实时监控 + 结果判定 + 数据沉淀 + 批量压测」的
桌面系统。

- **不改** MuJoCo 场景、Client 主控算法、镜像内代码；只通过 ROS2 话题与被测系统交互；
- 交付形态：**PyQt5 GUI + 无头 CLI + SQLite + `runs/` 归档**；
- 重点是用软件工程方法把「实验」变成可一键发起、全程可观测、结果可判定、数据可追溯的工程对象。

## 功能概览

| 模块 | 说明 |
|------|------|
| Live 页 | 2D 场地、机器人位姿与轨迹、任务进度、事件流、连接状态 |
| 一键起停 | `EpisodeRunner` 编排 Client→Server→Running→判定→落库→清理，桥跨局复用 |
| Results 页 | 逐局结果表格、outcome/seed 过滤、CSV 导出 |
| 批量压测 | Batch 页 / CLI 串行多局，失败重试，**卡死检测**（新 outcome `stuck`），统计摘要与 CSV |
| 离线回放 | `--fake` 用 `tests/fixtures/` 回放，无需 ROS/GPU |
| 数据层 | SQLite（runs/tasks/telemetry/events）+ `runs/<run_id>/` 归档 |
| 测试 | 单元/契约/冒烟，**171 项单测** |

## 目录结构

```
simlab/
├── main.py                # GUI 入口（默认控制模式；--attach / --fake）
├── run_simlab.sh          # 快捷启动（source ROS + xhost + 自动选卡）
├── compose.yaml           # 单局容器编排
├── CLAUDE.md              # 项目权威说明（环境事实、接口语义、坑）
├── README.md
├── docs/                  # 过程记录（交接/指南/回顾/可行性/交付/操作）
│   └── reference/         # 仿真的参考文档（启动配方、诊断系统架构）
├── core/                  # ros_bridge / replay_source / episode / judge /
│                          # recorder / runner / batch / batch_stats / stuck / orders
├── ui/                    # live / results / run_panel / batch_page / main_window
├── storage/               # schema.sql / dao.py
├── launcher/              # compose / ros_probe
├── tools/                 # 采集 / 冒烟 / batch_smoke / ui_batch_smoke
├── tests/                 # 单测 + fixtures（契约样本）
└── data/                  # product_catalog.json（body↔品类目录）
```

## 快速开始

环境：Ubuntu 22.04、ROS2 Humble（`/opt/ros/humble`）、`/usr/bin/python3`、PyQt5、Docker；
**禁止 conda**。宿主默认 RMW（FastRTPS）+ `ROS_DOMAIN_ID=99` 即可与容器互通。

```bash
cd simlab
/usr/bin/python3 -m pytest -q          # 期望 171 passed

# GUI 控制模式（双击桌面图标等价）：左侧设 seed/订单，一键起停
./run_simlab.sh

# 离线回放（无仿真/GPU），任务面板数据来自 fixtures
/usr/bin/python3 main.py --fake --speed 10

# 批量压测 CLI（串行；失败重试 1 次；--auto-gpu 自动选空闲卡；--csv 导出明细）
source /opt/ros/humble/setup.bash && unset RMW_IMPLEMENTATION
ROS_DOMAIN_ID=99 /usr/bin/python3 tools/batch_smoke.py \
    --seeds 11-13 --tasks product_001 --auto-gpu --csv runs/batch.csv --display :2
```

GUI 控制模式下，顶部 **Batch** 标签页可可视化配置种子范围/订单/超时/重试并运行批量，
实时进度、日志与结果表；与单局运行控制面板互斥。

## 文档

过程记录见 [`docs/`](docs/README.md)，首要阅读顺序：
`docs/SimLab新会话启动指南.md` → `docs/SimLab项目交接文档.md` → `CLAUDE.md`。

## 备份

- 私有仓库：`git@github.com:rayneharper/SimLab.git`（2026-12-13 首次全量备份）
- 分支：`master`（主线）、`step4-live-page` / `step5-episode`（历史里程碑）；tag `v0.1-pass`
- `runs/`、`*.db` 等大/派生文件不入库；仓库跟踪体积约 2.9M

## 边界与说明

- `/work/wuyuxuan/baseline` 为**只读参考**，未纳入本仓库；
- `runs/`、`*.db`、`__pycache__` 等派生/大文件由 `.gitignore` 排除，仓库仅含源码、测试样本与文档；
- 接口是特定 Client 构建的私有契约，镜像更新后可能需要更新 `tests/fixtures/` 与契约测试。
