# SimLab 项目交接文档（新会话必读）

> 面向对象：一个对项目**完全不了解**的新 Claude Code 会话 / 新协作者
> 编写日期：2026-10-30（2026-12-11 更新至 Step 8b；2026-12-13 更新 GPU/计时/订单解析）
> 项目路径：`/work/wuyuxuan/simlab`
> 当前状态：**Step 1–8b + 2026-12-13 修复 + 批量压测/卡死检测已完成，171 项单测通过。
> tag `v0.1-pass` 已打（`d0b3a2f`），HEAD `4fd5cc5`（功能 `cae9b37` core/tests /
> `759f44e` ui/tools/docs）。**
> 首要动作：先读项目根目录的 `CLAUDE.md`，它包含每次会话自动加载的环境事实与约束

---

## 0. 5 分钟快速进入状态

```bash
cd /work/wuyuxuan/simlab
cat CLAUDE.md
source /opt/ros/humble/setup.bash
/usr/bin/python3 -m pytest -q                         # 应为 127 passed
git log --oneline -3                                  # 期望 HEAD 501462c (docs 同步)
./run_simlab.sh                                       # GUI 控制模式：设 seed/订单，一键起停
/usr/bin/python3 main.py --fake --speed 10            # 无仿真离线回放 Live 页
ls tests/fixtures/                                    # 已采集的接口契约样本
```

当前环境按需：平时**没有仿真容器在运行**可随时 `--fake` 离线开发；
GUI 控制模式下点「启动仿真」会自动起 Client/Server，结束时自动清理。

---

## 1. 任务是什么

### 1.1 一句话

把现有智慧零售仿真中的 Client 当作**虚拟机器人控制器黑盒**，在 Ubuntu 宿主机上构建一套
**"实验编排 + 实时监控 + 结果判定 + 数据沉淀 + 批量压测"** 的桌面系统 —— SimLab。

这是软件工程课程大作业。重点不是让机器人更聪明，而是用软件工程方法把"实验"变成
**可一键发起、全程可观测、结果可判定、数据可追溯、结论可对比**的工程对象。

### 1.2 边界（明确不做）

- 不修改 MuJoCo 场景、不修改 Client 主控算法、不修改镜像内代码
- 不做实时 reset、不读取 Server 内部真值、不做多机/分布式
- 不订阅图像话题（宿主机 GPU 资源受限）
- 不重新实现已有诊断系统 `diag/` 的落盘与统计，只复用其思路与数据格式

### 1.3 及格线（第一个里程碑，目标 v0.1-pass）

1. GUI 能连上正在运行的仿真，实时显示地图、轨迹、状态；
2. 一键启动/停止一局，失败/超时能干净回收；
3. 每局结果写入 SQLite，并能导出 CSV。

### 1.4 最终目标（及格线之后）

- Live 页：2D 地图 + 轨迹 + 速度 + 17 关节 + 雷达 + 相位时间线 + 事件流
- Batch 页：种子队列、串行批量、超时/重试、进度与日志
- Results 页：成功率、耗时、路径长度、重试统计、明细表、CSV 导出
- 编排器：Client 就绪 → Server 启动 → Running → 判定 → 落库 → 归档 → 销毁
- 回放模式：不依赖容器/GPU，离线重看任意一局
- 工程化：单元/契约/冒烟/回归测试、CI、文档、演示视频

---

## 2. 原仿真环境（背景）

### 2.1 组成

| 组件 | 说明 |
|------|------|
| Server 镜像 `supermarket_sorting:server`（18.7GB） | MuJoCo 物理仿真、3DGS 渲染、随机商品/障碍、发布订单与传感器 |
| Client 镜像 `challengecup_submit:client`（12.1GB） | 客户端主控代码；**其 `supermarket_sorting_client.py` 与宿主 `/work/wuyuxuan/baseline` 下的文件 md5 完全相同** |
| ROS2 | Humble；容器内 CycloneDDS，`ROS_DOMAIN_ID=99` |
| 通信 | `--network host --ipc host --gpus all`；宿主默认 FastRTPS 已验证可看到全部容器话题 |

### 2.2 关键话题（被测系统发布）

| 话题 | 类型 | 频率 | 说明 |
|------|------|------|------|
| `/diag/status` | String(JSON) | 5 Hz | 主状态源；**只在收到任务后才开始发布** |
| `/diag/event` | String(JSON) | 事件 | 抓取/掉落/锁定/IK/跳过货架等；**原始消息不带时间戳** |
| `/diag/vfh` | String(JSON) | ~10 Hz | VFH 遥测（Step 1 本局为空，未确认何时发布） |
| `/diag/nav` | String(JSON) | 事件 | A* 导航遥测（Step 1 本局为空） |
| `/supermarket_sorting/task` | String(JSON) | 事件 | 本局订单；发布端 RELIABLE + TRANSIENT_LOCAL |
| `/supermarket_sorting/global_map` | String(JSON) | 事件 | 全局盘点结果（货架→品类→商品列表） |
| `/scan` | LaserScan | 12 Hz | 雷达 |
| `/joint_states` | JointState | 高频 | 关节（需降采样） |
| `/cmd_vel` | Twist | 高频 | 速度指令（可选） |

### 2.3 必须记住的接口语义（踩过坑，已验证）

1. **启动顺序**：Client 的任务订阅是默认 VOLATILE，必须**先订阅、后发布**。
   正确顺序：起 Client → 用 `ros2 topic info -v /supermarket_sorting/task` 确认出现订阅者
   → 再起 Server。注意：`[TaskScheduler] 等待任务下发` 日志只在 Client 收到 odom/joint
   数据后才可能打印，Server 未启动时不会出现，不能作为唯一门闩。
2. **`/diag/status` 接单前不存在**，不能用它判断 Client 是否就绪。
3. **`task_progress` 有两种格式**：`"3/5"` 与有失败时的 `"OK:3 Fail:1 All:5"`。
4. **失败任务也会标记 completed 并让进度递增**；单件成败必须依据 `/diag/event`
   （`grasp_success` / `grasp_failed_empty_gripper` / `drop_detected` / `direct_target_timeout`）。
5. **`done` 可以在存在失败任务时到达**；单局成功还需 `OK == All`。
6. **原始 `/diag/event` 没有 `t`/`tick`**（诊断节点落盘时才补），桥用接收时间 `rx_mono`。
7. **订单用 body 名**（`product_001` 等）才是"每品类 1 件"；写品类名会带出整类 5 件。
8. **Server 每次重启会重置场景**；不能只重启 Server 复用正在运行的 Client 做完一局。
9. **Server 启动命令里的 `source` 必须和后台拷贝 XML 的循环分组**：
   `bash -lc "cd ... && source /opt/ros/humble/setup.bash && { (while ...; do sleep 2; done; cp ...) & python3 examples/.../server.py; }"`
   —— 直接把 `&` 放在 `source` 后面会把 source 一起放进后台子 shell，导致 `ModuleNotFoundError: rclpy`。

### 2.4 实测运行节奏与资源

- 1 件订单完整一局：**约 5 分钟（313 秒）**，其中开局全场扫描约 2.5 分钟；
- 5 件订单（seed=23）实测约 **40 分钟**；规划时按 50–70 分钟留余量；
- 单局 Server 约占 4GB 显存；机器 4×RTX3090，但多数被其他用户（vLLM/ComfyUI）占用，
  **批量必须串行**，耗时指标会受共享 GPU 影响；
- 可视化窗口：演示局保留 `SUPERMARKET_HEADLESS=0 + DISPLAY=:1 + /tmp/.X11-unix` 挂载，
  需 `xhost +local:docker`；批量计划用 `SUPERMARKET_HEADLESS=1 + MUJOCO_GL=egl`，
  但 **`SUPERMARKET_ENABLE_RENDER=1` 必须保留**（Client 感知依赖相机图像）。EGL 离屏渲染尚未实测。

### 2.5 参考文档（只读）

| 路径 | 内容 |
|------|------|
| `/home/wuyuxuan/桌面/新建文件夹/新仿真启动步骤.md` | 手工启动仿真的完整配方 |
| `/home/wuyuxuan/桌面/新建文件夹/诊断系统架构文档.md` | 现有 diag 系统（话题、落盘、分析器） |
| `/home/wuyuxuan/桌面/项目描述_简化版.md` | 课程项目原始描述 |
| `/home/wuyuxuan/桌面/SimLab项目可行性分析.md` | 环境实测与风险分析 |
| `/home/wuyuxuan/桌面/SimLab项目最终交付形态.md` | 最终交付目标与分层验收 |
| `/home/wuyuxuan/桌面/SimLab开发操作指南.md` | 12 步开发路线（每步验证标准） |
| `/work/wuyuxuan/baseline/` | baseline 代码，**禁止修改**；可读参考 |

`/work/wuyuxuan/baseline/scripts/run_ROOT_noaruco.sh` 是此前手工添加的启动脚本
（启动 `perception/product_detect.py` + 根目录 `supermarket_sorting_client.py`，不含 ArUco），
用于人工起局，不属于本项目代码。

---

## 3. 项目架构

```
┌────────────── PyQt5 GUI（宿主 /usr/bin/python3）──────────────┐
│ Live 页 | Batch 页 | Results 页/Replay                        │
└──────────────────────────────┬────────────────────────────────┘
                               │ QTimer 拉取不可变快照
┌──────────────────────────────┴────────────────────────────────┐
│ Application Core                                              │
│  RosBridge | Telemetry | Judge | Metrics | EpisodeOrchestrator│
└───────────┬──────────────────────────────────┬────────────────┘
            │ ROS2 / DDS（domain 99）          │ SQLite + runs/ 归档
┌───────────┴──────────────┐      ┌────────────┴─────────────┐
│ Client 容器（黑盒）       │      │ Server 容器（官方镜像）   │
│ 发布 diag/scan/joint/task│      │ 物理仿真 + 订单 + 传感器  │
└──────────────────────────┘      └──────────────────────────┘
```

目录结构（截至 2026-12-13）：

```
simlab/
├── main.py                  # GUI 入口（默认控制模式；--attach / --fake）
├── run_simlab.sh            # 快捷启动（source ROS + xhost + IBus）
├── compose.yaml             # 每局容器编排（Step 5 完成）
├── CLAUDE.md
├── ui/                      # Live / Results / 运行控制面板；Batch 页未写
├── core/                    # ros_bridge / replay_source / episode / judge /
│                            # recorder / run_episode / batch / runner / orders
├── data/                    # product_catalog.json（body↔品类目录）
├── storage/                 # schema.sql + dao.py（含脏记录清理）
├── launcher/                # compose.py + ros_probe.py（含动态阈值）
├── tools/                   # 采集/冒烟/episode_smoke/batch_smoke/ui_run_smoke
├── tests/                   # 127 项单测 + fixtures
└── runs/                    # 归档（已创建，git 忽略）
```

---

## 4. 已验证的环境事实（重要，勿重复踩坑）

| 事实 | 结论 |
|------|------|
| 宿主系统 | Ubuntu 22.04.5，64 核，251GB 内存，4×RTX3090（共享） |
| ROS2 | Humble 在 `/opt/ros/humble`；**必须 source 后**才能 import rclpy |
| 宿主 RMW | **未安装 `rmw_cyclonedds_cpp`**；默认 FastRTPS 与容器 CycloneDDS 互通（已实测可见全部话题）。不要 export cyclonedds，否则 rclpy 直接崩溃 |
| Python | 一律 `/usr/bin/python3`（3.10.12）；PyQt5 已装；**禁止 conda** |
| 宿主看话题 | `ROS_DOMAIN_ID=99 ros2 topic list` 可见全部容器话题 |
| Docker | 有 `docker compose` v5.1.4（无旧版 docker-compose） |
| 镜像 | `supermarket_sorting:server`、`challengecup_submit:client` 均已加载 |
| Client 入口 | entrypoint 会 source ROS，CMD=`sleep infinity`，启动命令用 `bash -lc '...'` |
| `/diag/status` | 实测 5.001Hz（采样中平均约 4.3Hz，受负载影响） |
| 任务 QoS | Server 发布端 RELIABLE+TRANSIENT_LOCAL；Client 订阅 VOLATILE → 晚订阅收不到 |
| 全局地图 | 采集当局 45 件（早前一局 46 件，以实测为准） |

---

## 5. 仓库现状

- 路径：`/work/wuyuxuan/simlab`
- Git：`master` HEAD `501462c`（代码里程碑 `2dd3412`）；tag `v0.1-pass`=`d0b3a2f`；`step5-episode` /
  `step4-live-page` 为历史分支；工作区干净
- 以下为 **Step 5 时**的文件清单（当前完整结构见 §3；后续新增
  `judge/recorder/run_episode/batch/runner/orders`、`data/` 等）：

```
CLAUDE.md                    项目指令（权威，先读）
compose.yaml                 单局容器编排（Step 5）
.gitignore                   __pycache__/ runs/ *.sqlite* *.db* .pytest_cache/ 等
core/__init__.py
core/ros_bridge.py           ROS 桥（Step 2）
core/replay_source.py        离线回放数据源（Step 4）
core/episode.py              编排状态机（Step 5）
launcher/__init__.py
launcher/compose.py          docker compose 封装（Step 5）
launcher/ros_probe.py        就绪探针（Step 5）
storage/__init__.py
storage/schema.sql           SQLite 结构 v1
storage/dao.py               存储 DAO（Step 3）
ui/__init__.py
ui/scene.py                  场地与坐标变换（Step 4）
ui/live_page.py              Live 页（Step 4）
ui/main_window.py            主窗口（Step 4）
main.py                      GUI 入口（Step 4）
tools/capture_samples.py     契约样本采集（Step 1）
tools/bridge_smoke.py        桥接冒烟
tools/fake_publisher.py      无 GPU 模拟发布器
tools/ui_smoke.py            离屏截图冒烟（Step 4）
tools/live_smoke.py          实时观测（Step 4）
tools/episode_smoke.py       编排冒烟（Step 5）
tests/conftest.py
tests/test_ros_bridge.py     13 项
tests/test_dao.py            14 项
tests/test_replay_source.py  Step 4
tests/test_scene.py          Step 4
tests/test_compose_launcher.py  6 项（Step 5）
tests/test_ros_probe.py      8 项（Step 5）
tests/test_episode.py        6 项（Step 5）
tests/fixtures/              契约样本 + README + MANIFEST
```

- 2026-11-26 完成 Step 4 并提交 `226b345`，新增 `ui/`、`main.py`、
  `core/replay_source.py`、`tools/ui_smoke.py`、`tools/live_smoke.py`、
  `tests/test_replay_source.py`、`tests/test_scene.py`；单测共 42 项。

- 2026-12-07 完成 Step 5 并提交 `17817d8`（`master` 快进），新增
  `compose.yaml`、`launcher/`、`core/episode.py`、`tools/episode_smoke.py`
  与 3 个测试文件；当时单测共 62 项。

- 2026-12-09 完成 Step 6（提交 `5ce802f`）：新增 `core/judge.py`、
  `core/recorder.py`、`tests/test_judge.py`、`tests/test_recorder.py`，
  `tools/episode_smoke.py` 接入采集/判定/写库；单测共 **83 项**；
  `simlab.db` 已产生 success/crashed/aborted 三条真实记录。

- 2026-12-09 完成 Step 7 并提交 `d0b3a2f`、打 tag `v0.1-pass`：新增
  `ui/results_page.py`、`tools/ui_results_smoke.py`、`tests/test_results.py`；
  主窗口改为 Live/Results 两个 Tab，`main.py` 增加 `--db`；单测共 88 项。

- 2026-12-11 完成 Step 8（提交 `92e2abb`）：`core/run_episode.py`（抽取单局
  链路）、`core/batch.py`（BatchRunner 串行/重试）、`tools/batch_smoke.py`、
  `tests/test_batch.py`；单测共 103 项。真实批量：seed 11 success（700.9s），
  seed 12 卡死人工打断 → aborted 正常落库清理，seed 13 未跑。

- 2026-12-11 完成 Step 8b（提交 `c83cb38`）：`core/runner.py`（EpisodeRunner，
  GUI/CLI 共用编排）、`ui/run_panel.py`（左停靠控制面板）、`main.py` 默认
  控制模式 + `--attach`、`run_simlab.sh`、桌面 `SimLab.desktop`、
  `tools/ui_run_smoke.py`、`tests/test_runner.py`；单测共 **112 项**。
  真实 GUI 起停验收通过，并修复了 5 个问题（见 6.9）。

- 2026-12-13 三项修复/增强（提交 `6e0769c` / `c080efe` / `2dd3412`）：
  ① `run_simlab.sh` 自动选空闲显存最多的 GPU，`EpisodeRunner.start()` 预检
  <6GB 直接中文报错；② 局结束冻结「时长」并显示「仿真已结束」；③ `core/orders.py`
  + `data/product_catalog.json`（`tools/dump_product_catalog.py` 从镜像导出）把
  GUI 订单每个逗号词解析成一件具体 body。单测共 **127 项**。

- `tests/fixtures/` 说明（2026-10-30 采集，seed=23，1 件订单 `product_001`）：
  - `status.jsonl` 1340 条，覆盖 global-nav→scan→direct-target→deploy→close→lift→retreat→nav->table→place→done
  - `event.jsonl` 36 条（含 1 次 `grasp_success`、2 次 `target_locked`、2 次 `ik_success` 等）
  - `task.jsonl` 1 条（本局）；`task_5items_sample.jsonl` 1 条（上一局 5 件订单）
  - `global_map.jsonl` 1 条（45 件）
  - `vfh.jsonl` / `nav.jsonl` 为空（本局未发布）
  - 当局：`0/1 → 1/1`，`done`，路径长 20.46 m，时长 312.63 s

---

## 6. 已完成的步骤（Step 1–8b + 2026-12-13）

### Step 1：契约样本采集 ✅

**做了什么**

- 编写 `tools/capture_samples.py`：订阅 6 个 JSON 话题，原始 payload 逐行写 JSONL；
  任务话题用 TRANSIENT_LOCAL；`--stop-on-done` 在 `phase=done` 后 8 秒自动停止。
- 手工起一局 1 件订单（seed=23、随机障碍、`product_001`），完整采集 312.6 秒。
- 整理：`task.jsonl` 只保留本局，上一局 5 件订单另存；写 `MANIFEST.json` 与 `README.md`。

**验证结果**

- status 1340 条（约 4.3Hz）、事件 36 条、task 1 条、global_map 1 条（45 件）
- 相位覆盖完整，任务进度 `0/1 → 1/1`，最终 `done`，有 1 次抓取成功
- 路径长 20.46 m；文件共 2.3MB

**发现**

- 原始 `/diag/event` 不带时间戳（已写入 CLAUDE.md）
- `/diag/vfh`、`/diag/nav` 本局没有消息，后续按需补采

### Step 2：ROS Bridge ✅

**做了什么**

- `core/ros_bridge.py`：
  - 后台线程 + rclpy，订阅 status / event / task / global_map / scan / joint_states；
  - 对外只暴露 `snapshot()`（不可变、线程安全）与 `events_since(seq)`；
  - 轨迹按 3cm 去重、上限 2 万点；雷达极坐标转世界系；高频关节只存最新值；
  - 连接状态：超过 2 秒无 status 视为断线；未接单时显示"等待任务"；
  - **导入模块不依赖 rclpy/PyQt**（延迟导入），解析逻辑可在无 ROS 环境单测。
- `tools/bridge_smoke.py`：每秒打印连接/相位/轨迹/事件/雷达/关节的冒烟脚本。
- `tools/fake_publisher.py`：无 GPU 模拟发布器，可模拟断线与重连。

**验证结果**

- 单测 13 项全绿；
- 集成冒烟：`connected=1`、task=1 件、events=3、traj 持续增长、scan=180 点、joints=17、`errors=0`；
- 发布器静默 >2 秒 → `connected=0`；重新启动 → **自动重连成功**（同名节点 + 2 秒间隔场景已验证）；
- 发现：同名节点"刚退出立即重启"会短暂对不上，真实容器重建有数秒间隔，不受影响；
  编排器应确保旧容器完全消失再起新局。

### Step 3：数据层 ✅

**做了什么**

- `storage/schema.sql`：runs / tasks / telemetry / events 四表 + 5 个索引，`user_version=1`；
- `storage/dao.py`：`Storage` 类（线程安全、WAL、外键、批量 telemetry）；
  - `create_run` / `update_run_result` / `get_run` / `query_runs` / `run_count`
  - `add_task(s)` / `update_task` / `query_tasks`
  - `add_telemetry`（批量缓冲）/ `flush` / `query_telemetry`
  - `add_event` / `query_events`
  - `export_runs_csv`
- `tests/test_dao.py`：14 项单测。

**设计决策**

- telemetry 主键 `(run_id, tick)`，避免浮点时间戳碰撞；
- `run_id` 重复插入报错（防覆盖历史）；telemetry/events 用 OR REPLACE（重放幂等）；
- 外键 `ON DELETE CASCADE`；WAL + `synchronous=NORMAL`；
- 可重入锁支持 UI 查询与写入线程共存。

**验证结果**

- 全部测试 **27 passed**；
- 用 Step 1 真实样本灌库：1340 条 telemetry、36 条事件（1 次 grasp_success）、1 个任务、
  outcome=success、path=20.46m；CSV 导出 1 行；DB 约 258KB；
- 关闭并重新打开数据库数据仍在；WAL、外键、重复 tick 幂等均验证；
- **2 万条 telemetry 批量写入 0.089 秒**（要求 <1 秒）。

### Step 4：最小 Live 页 + 离线回放 ✅

**做了什么**

- `core/replay_source.py`：读 `tests/fixtures/`，按 4.29Hz（`--speed` 倍速）产出与
  `RosBridge.snapshot()` 同构的快照；事件按 status 时间轴均匀插值；
- `ui/scene.py`：场地常量、世界→屏幕变换、运行时 XML 障碍物解析；
- `ui/live_page.py` + `ui/main_window.py` + `main.py`：2D 地图、位姿、轨迹、
  状态栏、任务面板、事件流、连接状态；30Hz QTimer 拉快照；
- `tools/ui_smoke.py`（离屏截图）、`tools/live_smoke.py`（真实联调观测）。

**验证结果**

- 42 项单测全绿；`--fake` 回放轨迹与终局正确；
- 真实 1 件局（seed=23, `product_001`）：status 5.0Hz、`done` + `1/1`、36 事件、
  轨迹 349 点、0 解析错误；停止 Client 后 2.1s 显示断线且不崩溃；
- 证据归档：`runs/live_smoke_20261126/`（summary.json + 29 张截图 + README）；
  另做了一次可见窗口演示（`DISPLAY=:2`，MuJoCo 与 SimLab 并排），确认实时对照效果，
  该次未另存截图。

### 6.5 Step 5：编排器 MVP ✅（2026-12-07）

**新增文件**

| 文件 | 作用 |
|------|------|
| `compose.yaml` | client/server 两服务：host 网络/IPC、GPU 预留、domain 99、X11、缓存卷；Server XML 拷贝用 `{ ...; }` 分组 |
| `launcher/compose.py` | `docker compose -p <project>` 子进程封装（up/down/logs/is_running），不用 Docker SDK |
| `launcher/ros_probe.py` | 就绪探针：rclpy `count_subscribers`，回退 `ros2 topic info -v` 解析；断言订阅数 ≥1 |
| `core/episode.py` | 状态机 `Idle→Starting→ClientReady→ServerStarting→Running→Finishing→Archived/Failed/Aborted`；finally 必清理；归档日志/XML |
| `tools/episode_smoke.py` | CLI 一局跑通；`DoneWatcher` 用子进程 `ros2 topic echo` 等 `phase=done` |
| `tests/test_compose_launcher.py`、`test_ros_probe.py`、`test_episode.py` | 20 项新单测，全部假 launcher/探针，不碰 Docker/ROS |

**实测结果**

- 真实 1 件局（seed=23、`product_001`、GPU 3）：0s Starting → 5.5s ClientReady →
  5.5s ServerStarting → 6.6s Running → 340.8s 检测 `done` → 352.1s Archived；
  归档 `runs/20261207_205336_23/`（client.log / server.log / runtime.xml /
  episode.json / episode.log），容器全部清理。
- 失败路径：运行中 `docker rm -f` Server → 28.2s 判 `Failed(server exited)` 并清理；
  运行中 Ctrl+C → `Aborted` 并清理；连续起停无残留容器。
- 单测 **62 passed**。

**本步踩到的坑（已写入 CLAUDE.md）**

1. compose `device_ids: ["3"]` 后容器内编号恒为 0，`CUDA_VISIBLE_DEVICES` 必须写 `"0"`。
2. Client 启动脚本把输出重定向到 `baseline/logs/root_client.log`，
   `docker compose logs client` 为空，归档需从宿主回填。
3. `ros2 topic echo` 遇到不存在的话题立即退出，等待 `/diag/status` 必须重试。
4. `Thread.join()` 被 Ctrl+C 打断后 `is_alive()` 误报 False；改用独立
   `_finished` 事件判断收尾，并在超时后兜底 `force_cleanup()`。
5. SIGINT 时 rclpy 信号处理器可能已关闭上下文，`probe.close()` 需幂等。

### 6.6 Step 6：判定 + 归档 + 落库 ✅（2026-12-09）

**新增/修改文件**

| 文件 | 作用 |
|------|------|
| `core/judge.py` | 纯逻辑判定：单件按 `/diag/event`；单局 success/partial/timeout/crashed/aborted；双格式 progress；同品类 FIFO |
| `core/recorder.py` | 0.1s 轮询快照 → SQLite + `runs/<id>/{status,event}.jsonl`、`tasks.json`、`summary.json` |
| `tools/episode_smoke.py` | 接入 RosBridge + Recorder；ClientReady 后启动 bridge；终态后判定并落库（`--db`） |
| `tests/test_judge.py`（15 项）、`tests/test_recorder.py`（6 项） | 新增 21 项，总计 **83 passed** |

**实测结果（seed=23、product_001）**

- `runs/20261209_134445_23`：**success**，1/1，465.9s，路径 16.41m；
- `runs/20261209_134326_23`：**crashed**（运行中外部 down），60.5s；
- `runs/20261209_135250_23`：**aborted**（Ctrl+C），24.4s；
- `simlab.db` 三行，telemetry/events/tasks 均已写入；三次均无残留容器。

**本步踩坑**

1. **RosBridge 启动时序**：bridge 自身订阅 task 话题，若在 ClientReady 前
   启动，就绪探针会把它当成 Client（实测 1.3s 误判），Server 提前启动。
   必须 ClientReady 后再启动 bridge；其 task QoS 是 TRANSIENT_LOCAL，
   晚订阅仍能收到任务。
2. **Ctrl+C 要发给 Python 进程**：`kill -INT` 用
   `pgrep -f '^/usr/bin/python3 -u tools/episode_smoke.py'`，打到 bash
   包装进程不会触发 Aborted 清理。

### 6.7 Step 7：Results 页 + CSV 导出 ✅（2026-12-09）

| 文件 | 作用 |
|------|------|
| `ui/results_page.py` | `QTableView + RunTableModel`；outcome/seed 过滤；CSV 导出；双击打开 `runs/<id>` |
| `ui/main_window.py` | 顶层 `QTabWidget`（Live / Results），切到 Results 时刷新 |
| `main.py` | 新增 `--db`（默认 `simlab.db`），创建/关闭 `Storage` |
| `tools/ui_results_smoke.py` | 临时 DB 三行，离屏截图 + 过滤验证 |
| `tests/test_results.py` | 5 项单测；总计 **88 passed** |

**验收结果**

- 真实 `simlab.db` 三行（success/crashed/aborted）正常显示；
- outcome=success 过滤后 1 行；`export_runs_csv` 导出 3 行；
- Live 页回归正常（`tools/ui_smoke.py`）；
- 证据：`runs/ui_results_smoke_20261209/`（截图 + CSV + README）；
- 已提交 `d0b3a2f` 并打 tag **`v0.1-pass`**。

### 6.8 Step 8：批量 CLI ✅（2026-12-11，提交 `92e2abb`）

**新增/改动文件**

| 文件 | 作用 |
|------|------|
| `core/run_episode.py` | 从 episode_smoke 抽取单局链路 → `run_one_episode()` 返回 `EpisodeResult` |
| `core/batch.py` | `BatchRunner` 串行队列：crashed/timeout/failed 重试 1 次；aborted 停批；`parse_seeds` |
| `tools/batch_smoke.py` | `--seeds 11-13 --tasks product_001 --gpu N` |
| `core/recorder.py` | 新增 `duration_s` 只读属性 |
| `tests/test_batch.py` | 15 项单测；总计 103 passed |

**真实批量结果**

- seed 11：**success**，1/1，700.9s，路径 19.56m（GPU 共享下偏慢），已归档；
- seed 12：运行中机器人卡在障碍物，人工 Ctrl+C → **aborted**，382s，正常归档清理；
  注意：不打断的话要等 **40 分钟**单局超时才退出，且会**自动重试一次**；
- seed 13：未跑（中断即停批，设计如此）；
- 共新增 2 行记录，容器清零。

**已知局限**：没有"卡死检测"（位置长时间不变就提前判 stuck），见 §10。

### 6.9 Step 8b：GUI 一键起停 ✅（2026-12-11，提交 `c83cb38`）

**目标形态**：双击桌面 **SimLab** 图标 → 左侧面板填 seed / 订单（支持中文）
→ 点「启动仿真」→ 自动起容器 → Live 页实时显示地图/轨迹/任务/事件 →
结束自动判定、落库、刷新 Results 并清理容器。

| 文件 | 作用 |
|------|------|
| `core/runner.py` | `EpisodeRunner`：线程化单局执行器（GUI/CLI 共用）；桥跨局复用；外层守门超时强制收尾 |
| `ui/run_panel.py` | 左停靠「运行控制」：seed + 订单（中文/拼音、逗号分隔）+ 启动/停止 + 状态行 |
| `ui/main_window.py` | 挂面板；运行期重载障碍物；结束刷新 Results；运行中关闭先停后退出 |
| `main.py` | 默认**控制模式**；`--attach` 旧"只观察"；`--fake` 回放；**单实例锁** |
| `core/ros_bridge.py` | `reset()` / `started`：桥跨局复用，开局清空上局残留 |
| `launcher/ros_probe.py` | `min_subscribers`：桥常驻后阈值动态为 2 |
| `storage/dao.py` | `mark_stale_runs_aborted()`：清理崩溃遗留的 running 记录 |
| `run_simlab.sh` / `桌面/SimLab.desktop` | 快捷启动（source ROS + xhost + IBus） |
| `tools/ui_run_smoke.py` | 控制模式离屏截图冒烟 |
| `tests/test_runner.py` | 7+2 项单测（状态机/时序/停止/落库/清场/脏记录/中文归一）；112 passed |

**本次修复的 5 个问题（真实验收中发现，务必保持）**

1. **障碍物显示滞后**：地图原只读一次运行时 XML（是**上一局**的布局）。
   现在控制模式启动即清空，运行期按 `(mtime_ns, size)` 变化实时重载
   （Server 开局 2–3s 后写入新布局）。
2. **点停止后第二局无数据**（根因）：`RclpyProbe.close()` 无条件
   `rclpy.shutdown()`，把 GUI 中**常驻共享**的 rclpy 上下文连桥一起杀死
   （日志特征 `RosBridge error: spin: ExternalShutdownException()`）。
   现已改为探针只按需 `rclpy.init()`、close 仅 destroy_node，**永不 shutdown**。
3. **残留容器导致 1 秒误判 ClientReady**：上个进程异常退出留下的 Client
   容器仍是合法订阅者 → 探针提前满足 → Server 抢先发布 → Client VOLATILE
   订阅丢任务 → 无数据。现在每局开局前 `docker rm -f` 所有 `simlab_*`
   残留容器，并轮询等 DDS 残留订阅者消失（最多 20s）。
4. **数据库脏记录**：进程被杀会留下 `outcome='running'` 记录；下一局开局
   自动标记为 aborted（`Storage.mark_stale_runs_aborted()`）。
5. **多开实例互相踩**：新增 QLockFile 单实例锁（`<db目录>/.simlab.lock`），
   重复双击图标提示"已在运行"。

**验收过程**：真实界面连续多轮起停；中途发现上述问题并逐项修复，
每轮 `pytest` 保持全绿；离屏截图确认面板/中文输入/空闲"未连接"文案。

### 6.10 2026-12-13：GPU 选卡/预检、计时冻结、订单按词解析

| 提交 | 内容 |
|------|------|
| `6e0769c` | GPU 自动选卡 + 启动前显存预检 |
| `c080efe` | 一局结束后冻结时长/断线计时 |
| `2dd3412` | 订单按词解析成单件（中文/拼音/body） |

1. **GPU OOM**：GPU 0 常被他人 ComfyUI/VLLM 占满，Server 加载 3DGS 时
   `CUDA out of memory`，约 20–30 秒后只显示 `crashed / server exited`。
   `run_simlab.sh` 现在自动选空闲显存最多的卡；`EpisodeRunner.start()` 预检
   <6000MB 直接抛中文错误；手动固定 `SIMLAB_GPU=N`。CLI/批量不自动选卡。
2. **计时不停止**：桥跨局常驻，结束后最后一条 status 仍在快照。现在
   `ui/main_window.py` 在结束（含异常/中止）后定格「时长」并显示
   「仿真已结束」，下一局 `_on_run_started` 重置。
3. **订单展开成整类**：Server 的 `SUPERMARKET_TASKS` 写品类名=整类 5 件、
   写 body 名=1 件、中文品类会报错。新增 `core/orders.py` +
   `data/product_catalog.json`：GUI 每个逗号词=1 件，支持中文/拼音/`product_xxx`；
   同品类重复取不同 body；未知项面板中文提示。目录由
   `tools/dump_product_catalog.py` 从 `supermarket_sorting:server` 镜像导出，
   镜像更新后重跑即可。

**测试**：新增 15 项（GPU 2 + 订单 13），总计 **127 passed**；
工作区干净，仓库仍无 remote。

### 6.11 批量压测 + 卡死检测（2026-12-13，提交 cae9b37 / 759f44e）

| 文件 | 作用 |
|------|------|
| `core/batch_stats.py` | 纯逻辑统计：尝试级 + 按局最终级 outcome、成功率、耗时 min/中位/max、路径中位、重试/卡死数；`write_attempts_csv` 导出 |
| `core/stuck.py` | `StuckDetector`：应移动相位内连续 180s 位移 <0.15m 且进度未变 → 卡死；开局全扫/操作期豁免 |
| `core/judge.py` / `recorder.py` / `runner.py` | 新 outcome `stuck`；EpisodeRunner 起 2s 监控线程，命中 `request_stop()`；`interrupted=False` |
| `core/batch.py` | `stuck` 纳入可重试（重试 1 次），aborted 仍停批 |
| `ui/batch_page.py` | Batch Tab：种子范围/订单/超时/尝试/卡死开关，QThread 跑 BatchRunner，复用同一 EpisodeRunner，进度/日志/结果表 |
| `ui/run_panel.py` / `main_window.py` | 单局↔批量互斥（`set_locked`）；关窗先停批量 |
| `tools/batch_smoke.py` | `--auto-gpu`（`core.runner.pick_free_gpu`）、`--csv`、结尾统计摘要 |
| `tools/ui_batch_smoke.py` | 假 runner 离屏冒烟 |
| 测试 | `test_batch_stats.py`(12)、`test_stuck.py`(23)、judge +2、batch +1、runner 接线 +2、GPU 选卡 +4 → **171 passed** |

**卡死口径**：只判 `nav->*` / `global-nav->shelf` / `creep-in`；豁免
`global-scan-*`（开局全扫约 2.5min）、`deploy*`、`close/lift/place/retreat/done`。
真实 seed=23 成功局离线回放**零误判**，导航相位最长静止约 10s（阈值 180s 余量充足）。
卡死是基础设施型失败：批量重试 1 次，不触发停批（`interrupted=False`）。

**真实验收**：用户已于 2026-12-13 真机试跑批量压测，未发现大问题。
headless/EGL 仍未验证。

---

## 7. 接下来做什么（整体路线）

### 7.1 及格线剩余步骤（建议顺序）

**Step 4：最小 Live 页 ✅（已完成，见 6.4）**

- 新增 `core/replay_source.py`：读取 `tests/fixtures/`，产出与 `RosBridge.snapshot()` 同构的快照，
  用于 `main.py --fake` 离线开发；
- `ui/main_window.py` + `ui/live_page.py`：QPainter 画场地（复用
  `/work/wuyuxuan/baseline/plot_trajectory.py` 的 ARENA/SHELVES/ZONE/配送台/起点常量），
  画机器人位姿、轨迹、状态栏、任务面板、连接状态；QTimer 30Hz 拉快照；
- 验收：窗口 3 秒内出现；连续 2 分钟无冻结；关掉仿真 2 秒内显示断线且不崩溃；
  轨迹与 status 坐标一致；`--fake` 可离线运行。

**Step 5：编排器 MVP ✅（2026-12-07 完成，见 6.5）**

**Step 6：判定 + 归档 + 落库 ✅（2026-12-09 完成，见 6.6）**

**Step 7：最小 Results 页 + 导出 ✅（2026-12-09，提交 `d0b3a2f`，tag `v0.1-pass`）**

**Step 8：批量 CLI ✅（2026-12-11，提交 `92e2abb`，见 6.8）**

**Step 8b：GUI 一键起停 ✅（2026-12-11，提交 `c83cb38`，见 6.9）**

**2026-12-13：GPU 选卡/预检、结束冻结计时、订单按词解析 ✅（见 6.10）**

### 7.2 及格线之后

| 步骤 | 内容 | 关键验收 |
|------|------|---------|
| Step 8 ✅ | 批量 CLI（`core/batch.py` + `tools/batch_smoke.py`） | 串行 + 重试 + 中断回收已实测；Batch **GUI 页**仍未做 |
| Step 8b ✅ | GUI 控制模式：面板起停 + 实时轨迹 + 桌面图标 | 真实界面多轮起停验收通过 |
| Step 9 | 回放模式 `--replay runs/<id>` | 关掉仿真与容器仍可完整回放；现状：`--fake` 直接指向归档目录可放 status/events，任务面板为空（归档存 `tasks.json` 而回放读 `task.jsonl`） |
| Step 10 | UI 增强：关节曲线、雷达、相位甘特图、事件流 | 数据全部来自真实话题，长局内存稳定 |
| Step 11 | 契约测试、端到端冒烟、固定 seed 回归、CI | 改坏 status 字段名契约测试必须失败 |
| Step 12 | README、架构图、用户手册、测试报告、实验报告、演示视频 | 新人照 README 能跑起来 |

### 7.3 可用于报告的三组实验

1. 同 seed，1 件 vs 2 件 vs 3 件 → 单局/单件耗时、扫描摊销；
2. 固定 vs 随机障碍 → 成功率、路径长度、VFH 后退/卡住次数；
3. 同 seed 重复 3 次 → 结果分布（说明共享 GPU + 实时控制器带来的不确定性）。

---

## 8. 与新 Claude 会话的协作约定

1. **先读 `CLAUDE.md`**，再读本文件；环境事实以二者为准。
2. **先计划后编码**：每个 Step 先给 5–10 行方案，不改代码，确认后再动手。
3. **一次一个模块**；Step 之间可 `/clear` 开新会话。
4. **禁止修改** `/work/wuyuxuan/baseline` 与镜像内代码；只读参考。
5. **提交前必须** `/usr/bin/python3 -m pytest -q` 全绿；**git commit 仅在用户明确要求时执行**。
6. **长仿真不要用 sleep 等**：用后台运行 + 轮询日志条件（如 `等待任务下发`、`task published`、`phase=done`）。
7. **优先用 fixtures 离线开发**；真实仿真只用于集成验证，且用 1 件订单。
8. **所有通信以话题为准**，不要依赖 Client 内部状态或修改其代码。
9. 环境命令一律：

```bash
source /opt/ros/humble/setup.bash
export ROS_DOMAIN_ID=99
unset RMW_IMPLEMENTATION
```

10. 新增的持久化文件（db、runs）已被 `.gitignore` 忽略，不要提交。

---

## 9. 常用命令速查

```bash
# 测试
cd /work/wuyuxuan/simlab && /usr/bin/python3 -m pytest -q

# 桥接冒烟（需仿真或 fake_publisher）
source /opt/ros/humble/setup.bash
ROS_DOMAIN_ID=99 /usr/bin/python3 tools/bridge_smoke.py --duration 60

# 无 GPU 集成冒烟
ROS_DOMAIN_ID=99 /usr/bin/python3 tools/fake_publisher.py --duration 15 --silence-after 8

# 采集新样本（需一局仿真在跑）
ROS_DOMAIN_ID=99 /usr/bin/python3 tools/capture_samples.py \
    --out tests/fixtures --duration 900 --stop-on-done

# 宿主查看话题
source /opt/ros/humble/setup.bash
ROS_DOMAIN_ID=99 ros2 topic list

# 手工起一局（Client 容器已存在时）
docker exec supermarket_sorting_client bash -c "pkill -9 -f python3"
docker exec -d supermarket_sorting_client bash -lc \
  'cd /workspace/baseline && ./scripts/run_ROOT_noaruco.sh > /workspace/baseline/logs/root_client.log 2>&1'
# 等日志出现 “等待任务下发” 后再启动 Server（命令见 新仿真启动步骤.md，
# 注意 source 与后台循环必须用 { ...; } 分组）
```

---

## 10. 已知限制与待决事项

- **Git 状态**：`master` HEAD 依次为 `226b345`(Step1–4) → `17817d8`(Step5) →
  `5ce802f`(Step6) → `d0b3a2f`(Step7, tag `v0.1-pass`) → `92e2abb`(Step8) →
  `c83cb38`(Step8b) → `6e0769c`(GPU 选卡/预检) → `c080efe`(冻结计时) →
  `2dd3412`(订单解析) → `501462c`(docs 同步)。**仓库仍无 remote，请考虑备份。**
- **headless/EGL 未实测**：批量方案依赖 `MUJOCO_GL=egl`，需第一天验证；失败则退化为
  在现有显示上串行跑。GUI 高级选项里的 headless 勾选**未经真实验证**。
- **GPU 共享**：GPU 0 常被他人 ComfyUI/VLLM 占满，Server 加载 3DGS 会 OOM。
  GUI/`run_simlab.sh` 已自动选空闲显存最多的卡并在启动前预检；CLI/批量需显式
  `--gpu N`（不自动选卡）。
- **订单语义**：Server 的 `SUPERMARKET_TASKS` 写品类名=整类 5 件、写 body 名=1 件、
  中文品类会启动失败。GUI 已按词解析成单件；CLI/批量不解析，需写 `product_xxx`。
- ~~无卡死检测~~（2026-12-13 已完成）：`core/stuck.py` 在导航相位内位置长时间
  停滞即提前中止，判新 outcome `stuck`，批量重试 1 次，不再干等 40min。
- **vfh/nav 样本缺失**：本局为空；需要时补采。
- ~~真实仿真的桥接冒烟尚未做~~：2026-11-26 已完成真实 1 件局联调（见 6.4）。
- **单局时长**：1 件约 5 分钟，5 件约 40 分钟；批量与演示必须按此规划，演示建议 1–2 件 + 回放。
- **共享 GPU**：3/4 张卡被其他用户占用，耗时指标抖动；固定 seed 回归只能断言语义区间，
  不能断言耗时精确相等。
- **接口是特定 Client 构建的私有契约**：Client 镜像更新后可能变化，必须靠契约测试兜底。

---

## 11. 一页速览

| 项 | 值 |
|----|----|
| 项目根 | `/work/wuyuxuan/simlab` |
| 权威指令 | `CLAUDE.md` |
| 已完成 | Step 1–8b + GPU 选卡/预检、结束冻结计时、订单按词解析 + 批量压测/卡死检测 |
| 测试 | 171 passed |
| 里程碑 | `v0.1-pass`（Step 7）；Step 8 `92e2abb`；Step 8b `c83cb38`；12-13 `2dd3412`；docs `501462c`；本轮批量/卡死 `cae9b37` / `759f44e` |
| 下一步 | Step 9 回放 / 批量真实验收 / headless 实测（按需） |
| 最大风险 | headless 离屏渲染未验证、单局耗时（卡死 40min）、仓库无 remote、共享 GPU 可能被占满 |
| 当前环境 | 按需起容器；GUI 控制模式自动起停；可 `--fake` 离线开发 |
