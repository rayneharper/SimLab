# SimLab 项目说明

> 智慧零售仿真实验编排与观测平台（软件工程课程大作业）
> 本文件是 Claude Code 的项目级指令，每次会话开始时自动读取。

## 项目定位

把现有仿真 Client 当作**虚拟机器人控制器黑盒**，在 Ubuntu 宿主机上构建
"实验编排 + 实时监控 + 结果判定 + 数据沉淀 + 批量压测"的桌面系统。

- 不修改 MuJoCo、不修改 Client 主控算法、不修改镜像内代码
- 只通过 ROS2 话题与被测系统交互
- 交付形态：PyQt5 GUI（宿主）+ 无头 CLI + SQLite + 归档目录

## 环境事实（已实测）

- 宿主 Ubuntu 22.04，ROS2 Humble 位于 `/opt/ros/humble`
  - **必须 `source /opt/ros/humble/setup.bash` 后**才能 `import rclpy`
- 宿主**未安装** `rmw_cyclonedds_cpp`；宿主默认 RMW（FastRTPS）在
  `ROS_DOMAIN_ID=99` 下可与容器（CycloneDDS）互通，已验证可见全部话题
  - 不要 export `RMW_IMPLEMENTATION=rmw_cyclonedds_cpp`，会导致 rclpy 启动失败
- 一律使用 `/usr/bin/python3`（3.10）；**禁止使用 conda / 其他 Python**
- PyQt5 已安装（系统 Python）；GUI 在宿主运行
- 仿真镜像：
  - `supermarket_sorting:server`（MuJoCo 物理仿真 + 订单 + 传感器）
  - `challengecup_submit:client`（客户端代码；与宿主 baseline 的
    `supermarket_sorting_client.py` 内容一致）
- 资源：4×RTX3090，但多数被其他用户占用，批量必须**串行**；每局 Server 约 4GB 显存
- Client 镜像 entrypoint 会 source ROS，CMD 为 `sleep infinity`；启动时用
  `bash -lc '...'` 执行命令

## 关键接口（被测系统发布）

| 话题 | 类型 | 频率 | 说明 |
|------|------|------|------|
| `/diag/status` | String(JSON) | 5 Hz | 主状态源（**仅在收到任务后发布**） |
| `/diag/event` | String(JSON) | 事件 | 抓取/掉落/锁定/IK 等离散事件（判定主依据） |
| `/diag/vfh` | String(JSON) | ~10 Hz | VFH 遥测（可选） |
| `/diag/nav` | String(JSON) | 事件 | A* 导航遥测（可选） |
| `/supermarket_sorting/task` | String(JSON) | 事件 | 本局订单（发布端 RELIABLE + TRANSIENT_LOCAL） |
| `/supermarket_sorting/global_map` | String(JSON) | 事件 | 全局盘点结果 |
| `/scan` | LaserScan | 12 Hz | 雷达 |
| `/joint_states` | JointState | 高频 | 关节（UI 需降采样） |

### 必须遵守的接口语义

- **启动顺序**：Client 的任务订阅是 VOLATILE，必须先订阅、后由 Server 发布。
  编排器必须等 Client 订阅就绪再启动 Server；实测最可靠的判据是
  `ros2 topic info -v /supermarket_sorting/task` 出现 1 个订阅者。
  `[TaskScheduler] 等待任务下发` 日志只在 tick 收到 odom/joint 数据后才可能打印，
  Server 未启动时不会出现，不能作为唯一门闩。
- **`/diag/status` 在接单前不存在**，不能用它判断"Client 已就绪"。
- `task_progress` 有两种格式：`"3/5"` 与 `"OK:3 Fail:1 All:5"`（有失败时）。
- **失败任务也会标记 completed 并让进度递增**；单件成败必须依据
  `/diag/event` 的 `grasp_success` / `grasp_failed_empty_gripper` /
  `drop_detected` / `direct_target_timeout`。
- **原始 `/diag/event` 消息不带时间戳**（诊断节点落盘时才补 `t`/`tick`）；
  桥用接收时间 `rx_mono` 记录顺序，判定与 UI 不要依赖消息内的 `t`。
- `phase == "done"` 可以在存在失败任务时到达；单局成功还需 `OK == All`。

## 关键路径

- 只读参考代码：`/work/wuyuxuan/baseline/`（**禁止修改**）
  - `plot_trajectory.py`：场景几何常量（ARENA / SHELVES / ZONE / 配送台 / 起点）
  - `diag/diag_node.py`：话题订阅与落盘实现思路
  - `diag/analyzer.py`：指标与相位统计口径
  - `perception/`：检测节点（只读）
- 运行时 XML：`/work/wuyuxuan/baseline/runtime/retail_competition_ros2_runtime.xml`
  （Server 启动时写入，含本次随机障碍物位姿，可用于轨迹图）
- 仿真启动配方：`/home/wuyuxuan/桌面/新建文件夹/新仿真启动步骤.md`
- 诊断系统说明：`/home/wuyuxuan/桌面/新建文件夹/诊断系统架构文档.md`

## 启动仿真的关键参数

- `ROS_DOMAIN_ID=99`、`RMW_IMPLEMENTATION=rmw_cyclonedds_cpp`（仅容器内）
- Server 必须带 `--network host --ipc host --gpus all`
- 演示局：`SUPERMARKET_HEADLESS=0` + `DISPLAY` + `/tmp/.X11-unix` 挂载（需
  `xhost +local:docker`）
- 批量局：`SUPERMARKET_HEADLESS=1` + `MUJOCO_GL=egl`，但
  `SUPERMARKET_ENABLE_RENDER=1` 必须保留（Client 感知依赖相机图像）
- 订单用 body 名（`product_001` 等）才是"每品类 1 件"；写品类名会带出整类 5 件
- 3DGS 缓存卷：`supermarket_sorting_cache`

## 工程约束

- 不修改 `/work/wuyuxuan/baseline`、不修改镜像内代码
- 每局使用唯一 compose project 名，结束必须 `down` 并归档日志
- 批量必须串行（同一 DDS domain 并行会话题串线）
- ROS 回调不得直接操作 Qt 控件；UI 通过 `QTimer` 拉取线程安全快照
- 提交前必须通过 `pytest`
- 长仿真（真实单局 5–70 分钟）不要用 sleep 等待；使用后台运行 + 轮询日志条件

## Step 5 编排器事实（2026-12-07 实测）

- **GPU 映射**：compose 里 `device_ids: ["3"]` 选中的卡进入容器后编号恒为 0，
  因此 `CUDA_VISIBLE_DEVICES` 必须写 `"0"`；写物理编号会报
  `No CUDA GPUs are available`。
- **Client 日志位置**：启动脚本把输出重定向到
  `/workspace/baseline/logs/root_client.log`（宿主 `baseline/logs/`），
  所以 `docker compose logs client` 为空；归档时从宿主该文件回填。
- **完成信号**：`ros2 topic echo` 遇到不存在的话题会立即退出，必须重试等待
  `/diag/status` 出现；`phase=="done"` 仅用于结束本局，成败判定留给 Step 6。
- **SIGINT 的线程陷阱**：`Thread.join()` 被 Ctrl+C 打断后 `is_alive()` 会误报
  False、`join()` 立即返回；episode 用独立 `_finished` 事件等待收尾，
  不要用 join 语义判断线程是否结束。
- **compose 版本**：v5.1.4，`deploy.resources.reservations.devices` 在非 swarm
  的 `docker compose up` 下可用；每局唯一 project，结束 `down --remove-orphans`，
  保留缓存卷。
- `tools/episode_smoke.py` 是 Step 5 的验收入口，做完后归档到 `runs/<run_id>/`：
  `client.log` / `server.log` / `runtime.xml` / `episode.json` / `episode.log`。

## Step 6 判定/落库事实（2026-12-09 实测）

- `core/judge.py`：纯逻辑判定。单件以 `/diag/event` 为准；单局
  `Archived + phase=done + OK==All` → success，有失败件 → partial；
  `Failed(run timeout)` → timeout，`Failed(server exited)` → crashed；
  `Aborted` → aborted。同品类多件按 `order → xyz 最近 → 活跃件 → FIFO`
  归属（v1 约定）。
- `core/recorder.py`：按 0.1s 轮询快照；telemetry 以 `status_count` 去重、
  事件按 `seq` 增量写 SQLite；结束时写 `runs/<id>/status.jsonl`、
  `event.jsonl`、`tasks.json`、`summary.json`，并写 `simlab.db`（项目根，
  gitignore）。
- **启动时序（关键坑）**：RosBridge 自身会订阅 `/supermarket_sorting/task`，
  若在 Client 就绪前启动，就绪探针会把它当成 Client（实测 **1.3s 误判
  ClientReady**），导致 Server 先于 Client 订阅启动、任务可能丢失。
  **必须等 `ClientReady` 后再启动 RosBridge**；其 task QoS 是
  TRANSIENT_LOCAL，晚订阅仍能收到任务。
- 真实证据（seed=23、product_001）：
  - `runs/20261209_134445_23`：**success**，1/1，465.9s，路径 16.41m；
  - `runs/20261209_134326_23`：**crashed**（运行中外部 down），60.5s；
  - `runs/20261209_135250_23`：**aborted**（Ctrl+C），24.4s；
  - 三次均无残留容器；DB 位于 `simlab.db`。
- 单测 **83 passed**（judge 15 + recorder 6 + 原有 62）。

## Step 7 Results 页事实（2026-12-09）

- `ui/results_page.py`：`QTableView + RunTableModel`；按 outcome/seed 过滤；
  `Storage.export_runs_csv` 导出；双击行打开 `runs/<run_id>/`。
- `ui/main_window.py` 改为 `QTabWidget`（Live / Results），切到 Results 时刷新；
  `main.py` 新增 `--db`（默认项目根 `simlab.db`），退出时关闭 Storage。
- `tools/ui_results_smoke.py` 离屏截图；`tests/test_results.py` 5 项；
  单测共 **88 passed**。
- 验收：真实 `simlab.db` 三行正常显示；过滤/导出正确；Live 页回归正常。
  证据在 `runs/ui_results_smoke_20261209/`。tag `v0.1-pass` 待确认。

## Step 8 批量 CLI 事实（2026-12-11 实测）

- **单一执行链**：`core/runner.py::EpisodeRunner` 是唯一编排实现；
  `core/run_episode.py::run_one_episode()` 是其阻塞式包装（CLI 用），
  `core/batch.py::BatchRunner` 在其上串行跑 `(seed, tasks)` 队列。
- 重试口径：`crashed / timeout / failed` 重试 1 次（`--max-attempts` 默认 2）；
  `success / partial / aborted` 视为有效结果不重试；`aborted`（中断）直接停批。
- `--seeds` 支持 `11-13`、`11,13,15`；订单对所有 seed 相同，多件用逗号分隔。
- 真实批量：seed 11 success（700.9s，GPU 共享下偏慢）；seed 12 卡死障碍物，
  人工 Ctrl+C → aborted 正常归档清理；卡死一局要等 40min `--timeout` 才自动退出。

## Step 8b GUI 一键起停事实（2026-12-11 实测 + 修复）

- `main.py` 默认**控制模式**：左侧「运行控制」停靠面板（seed + 订单），
  点击启动由 `EpisodeRunner` 后台编排，Live 页实时显示；`--attach` 为旧
  "只观察"模式，`--fake` 为离线回放。
- 订单框支持**中文/拼音**输入（Qt+IBus），中文逗号自动归一；输入不做字符集校验。
- **启动入口**：`run_simlab.sh`（source ROS + unset RMW + xhost + QT_IM_MODULE=ibus）
  与桌面 `SimLab.desktop`（双击）。直接裸跑 `python3 main.py` 也能开界面，
  但起仿真前必须已 source ROS，否则桥启动失败。
- **单实例锁**：`<db 目录>/.simlab.lock`（QLockFile）；多开图标会提示已在运行。
- **障碍物布局**：运行时 XML 是**上一局**的；控制模式启动时清空，运行中按
  `(mtime_ns, size)` 变化实时重载（Server 开局 2–3s 后写入），结束后保留。
- **三个已修复的坑（务必别改回去）**：
  1. `RclpyProbe.close()` **绝不能** `rclpy.shutdown()`：GUI 里桥常驻、共享
     同一 rclpy 上下文，关掉探针会把桥一起杀死（现象：第二局仿真在跑但
     Live 页无轨迹/进度，日志见 `ExternalShutdownException`）。探针只按需
     `rclpy.init()`（`rclpy.ok()` 判断），close 只 destroy_node。
  2. **开局前清场**（`EpisodeRunner._default_preflight`）：`docker rm -f`
     所有 `simlab_*` 残留容器，并轮询等 DDS 里残留订阅者消失（基线=桥是否
     常驻，0/1；最多 20s）。否则上个进程留下的 Client 会让探针 1s 误判
     ClientReady → Server 抢先发布 → Client VOLATILE 订阅丢任务 → 无数据。
  3. 桥常驻后探针阈值动态为 **2**（Client + 桥自己），首局为 1；
     `TaskSubscriptionProbe(min_subscribers=...)` 控制。
- 应用/进程异常退出会留下 `runs` 表里 `outcome='running'` 的脏记录：
  下一局开局时自动标记为 aborted（`Storage.mark_stale_runs_aborted()`）。
- 窗口运行中关闭：先停止当前局并等清理（最多 65s）再退出。
- 单测 `tests/test_runner.py` 用假 launcher/probe/bridge + `preflight=lambda: None`，
  不碰 docker/DDS；离屏 UI 冒烟 `tools/ui_run_smoke.py`。

## 2026-12-13 修复/增强事实（提交 6e0769c / c080efe / 2dd3412）

- **GPU 自动选卡 + 显存预检**：`run_simlab.sh` 未指定 `SIMLAB_GPU` 时，用
  `nvidia-smi` 选当前空闲显存最多的 GPU；`EpisodeRunner.start()` 在启动前预检，
  空闲不足 6000MB 直接抛中文 `RuntimeError`（面板显示原因）。
  背景：GPU 0 常被其他用户（ComfyUI/VLLM）占满，Server 加载 3DGS 时
  `CUDA out of memory`，约 20–30 秒后才表现为 `crashed / server exited`。
  手动指定：`SIMLAB_GPU=N ./run_simlab.sh`。
- **结束冻结计时**：桥跨局常驻，局结束后最后一条 status 仍在快照里，原「时长」
  与「断线 Xs」会持续增长。`ui/main_window.py` 现在在本局结束（含异常/中止）后
  定格时长并显示「仿真已结束」，下一局 `_on_run_started` 重置。
- **订单按词解析成单件**：`core/orders.py` + `data/product_catalog.json`
  （由 `tools/dump_product_catalog.py` 从 `supermarket_sorting:server` 镜像导出）。
  GUI 每个逗号词 = 一件具体 body；支持中文（可乐/荷味道/薯片…）、拼音
  （kele…）、以及 `product_xxx`；同品类重复自动取不同 body；未知项在面板
  给中文提示。**Server 语义**：`SUPERMARKET_TASKS` 写 body 名 = 1 件，
  写品类名 = 整类 5 件；中文品类 Server 不认识会启动失败。镜像更新后重跑
  `tools/dump_product_catalog.py` 刷新目录。单测 **127 passed**。

## 批量压测 / 卡死检测事实（2026-12-13，提交 cae9b37 / 759f44e）

- **结果统计** `core/batch_stats.py`（纯逻辑）：`compute_stats(BatchSummary|records)`
  → `BatchStats`（尝试级 + 按局最终级 outcome、成功率、耗时 min/中位/max、路径中位、
  重试/卡死数）；`attempt_rows()` / `write_attempts_csv()` 导出尝试级 CSV。
- **卡死检测** `core/stuck.py`：`StuckDetector(min_static_s=180, eps_m=0.15)` 只在
  应移动相位（`nav->*` / `global-nav->shelf` / `creep-in`）判定，豁免
  `global-scan-*`（开局全扫，约 2.5min 底盘不动）、`deploy*`、`close/lift/place/retreat/done`；
  位置连续 180s 位移 <0.15m 且 `task_progress` 未变即触发。`EpisodeRunner` 起
  2s 监控线程读桥快照，命中即 `request_stop()`，判定为新 outcome **`stuck`**
  （`judge_run(..., stuck=)`），`EpisodeResult.interrupted=False`，批量按基础设施
  失败**重试 1 次**（`RETRYABLE_OUTCOMES` 含 stuck）。
- **批量 GUI** `ui/batch_page.py` + 主窗口 **Batch** Tab：种子范围/订单/超时/尝试/卡死开关；
  `BatchWorker(QThread)` 驱动 `BatchRunner`，**复用同一 `EpisodeRunner`**（Live 页实时显示）；
  进度/日志/结果表；与单局面板互斥（`RunPanel.set_locked`），关窗先停批量。
- **CLI** `tools/batch_smoke.py`：`--auto-gpu`（`core.runner.pick_free_gpu`）、
  `--csv` 导出、结尾 `BatchStats` 摘要。
- **冒烟** `tools/ui_batch_smoke.py`（假 runner 离屏，不碰 docker/ROS）。
- 真实 fixture 标定：seed=23 成功局**零误判**，导航相位最长静止约 10s（180s 阈值余量大）。
- 单测 **171 passed**（新增 batch_stats 12、stuck 23、judge 2、batch 1、runner 接线 2、GPU 选卡 4）。
- 用户 2026-12-13 真机试跑批量压测，未发现大问题。

## 远程备份（2026-12-13）

- 私有仓库：`git@github.com:rayneharper/SimLab.git`
  （网页 https://github.com/rayneharper/SimLab）
- 分支：`master`（主线）+ 历史 `step4-live-page` / `step5-episode`；tag `v0.1-pass`
- `runs/`、`*.db`、`__pycache__` 等由 `.gitignore` 排除；跟踪体积约 2.9M
- 日常同步：`cd /work/wuyuxuan/simlab && git push origin master`；
  新 tag 用 `git push origin --tags`
- 过程记录在 `docs/`（+ `docs/reference/`），代码与环境事实以本文件为准

## 判定口径（写入文档与代码）

- 单局：`done` 且 `OK == All` → success；`done` 但有失败 → partial；
  超时 → timeout；容器退出 → crashed；用户停止 → aborted
- 单件：以 `/diag/event` 事件为准，不以 `task_progress` 递增为准
- 回归测试断言"结果与路径长度区间"，不断言耗时精确相等

## 目录结构（目标）

```
simlab/
├── main.py
├── compose.yaml
├── CLAUDE.md
├── ui/            # PyQt5 页面（live / results / run_panel / batch_page）
├── core/          # ros_bridge / replay_source / episode / judge /
│                  # recorder / runner / batch / batch_stats / stuck / orders
├── data/          # product_catalog.json（镜像导出的 body↔品类目录）
├── storage/       # schema.sql / dao.py
├── launcher/      # docker compose 封装
├── tools/         # capture_samples / smoke / batch_smoke / ui_batch_smoke
├── tests/         # 单元 / 契约 / 冒烟 / 回归
└── runs/          # 归档（git 忽略）
```

## 当前进度

- [x] 项目目录与 git 初始化
- [x] Step 1：契约样本采集（`tools/capture_samples.py` + `tests/fixtures/`，
      含一局完整 1 件订单：status/event/task/global_map）
- [x] Step 2：ROS Bridge（`core/ros_bridge.py`，13 项单测 + 无 GPU 集成冒烟
      `tools/fake_publisher.py`，已验证连接/断线/重连）
- [x] Step 3：数据层（`storage/schema.sql` + `dao.py`，14 项单测；用 Step 1
      真实样本灌库验证：1340 条 telemetry / 36 条事件 / 1 任务 / CSV 导出）
- [x] Step 4：最小 Live 页（`ui/scene.py` + `ui/live_page.py` + `ui/main_window.py`
      + `main.py`；`--fake` 由 `core/replay_source.py` 离线回放；42 项单测全绿，
      `tools/ui_smoke.py` 离屏截图验证）
- [x] 真实 1 件局联调（`tools/live_smoke.py`）：status 5.0Hz、`done` + `1/1`、
      36 事件、轨迹 349 点、0 解析错误；停止 Client 后 2.1s 显示断线且不崩溃。
      证据归档：`runs/live_smoke_20261126/`（summary.json + 全程截图）
- [x] Step 5：编排器 MVP（`compose.yaml` + `launcher/compose.py` +
      `launcher/ros_probe.py` + `core/episode.py` + `tools/episode_smoke.py`；
      真实 1 件局 `Running→Archived`，日志/运行时 XML 归档 `runs/<run_id>/`；
      失败路径已验证：删 Server→Failed、Ctrl+C→Aborted，均无残留容器；62 项单测）
- [x] Step 6：判定 + 归档 + 落库（`core/judge.py` + `core/recorder.py`；
      `episode_smoke.py` 接入采集/判定/写库；真实 success/crashed/aborted
      三路径验证，`simlab.db` 三行；83 项单测）
- [x] Step 7：Results 页 + CSV 导出（`ui/results_page.py`、主窗口 Tabs、
      `main.py --db`；`tests/test_results.py` 5 项，共 88 passed；
      真实 `simlab.db` 三行显示正常；**已提交 `d0b3a2f` 并打 tag `v0.1-pass`**）
- [x] Step 8：批量 CLI（`core/run_episode.py` + `core/batch.py` +
      `tools/batch_smoke.py` + `tests/test_batch.py` 15 项，共 103 passed；
      提交 `92e2abb`）。真实批量：seed 11 success（700.9s），seed 12 卡死
      人工打断 → aborted 正常落库并清理；seed 13 未跑
- [x] Step 8b：GUI 一键起停（`core/runner.py` EpisodeRunner +
      `ui/run_panel.py` 左停靠面板 + `main.py` 默认控制模式/`--attach` +
      `run_simlab.sh` + 桌面 `SimLab.desktop`；真实 GUI 起停已验收；
      修复：探针误关共享 rclpy、残留容器污染就绪判据、脏 running 记录、
      障碍物布局滞后、单实例锁；单测共 **112 passed**）
- [x] 2026-12-13：GPU 自动选卡/显存预检、一局结束冻结计时、订单按词解析成
      单件（提交 `6e0769c` / `c080efe` / `2dd3412`；单测 **127 passed**）
- [x] 2026-12-13 本轮（提交 `cae9b37` / `759f44e`）：批量压测 + 卡死检测——`core/batch_stats.py`、
      `core/stuck.py`、`ui/batch_page.py`（Batch Tab）、CLI `--auto-gpu/--csv`；
      新 outcome=stuck + 批量重试；单测 **171 passed**
