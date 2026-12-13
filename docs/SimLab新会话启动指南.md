# SimLab 新会话启动指南

> **用途**：下周新开终端 / 新开 Claude Code 会话时，先读这一份，再继续软工大作业。
> **项目**：智慧零售仿真实验编排与观测平台（软件工程课程大作业）
> **项目根**：`/work/wuyuxuan/simlab`
> **编写日期**：2026-11-28（2026-12-11 更新 Step 8/8b；2026-12-13 更新 GPU 选卡、
> 结束冻结计时、订单按词解析）
> **当前进度**：Step 1–8b + 2026-12-13 修复 + 批量压测/卡死检测已完成，**171 项单测通过**。
> `v0.1-pass` 已打（`d0b3a2f`）；HEAD `4fd5cc5`（功能 `cae9b37` core/tests /
> `759f44e` ui/tools/docs）。
> **下一步**：（可选）Step 9 回放 / headless 实测

---

## 0. 给新 Claude Code 会话的第一句话（直接复制）

```text
先读 /home/wuyuxuan/桌面/SimLab新会话启动指南.md 和 /work/wuyuxuan/simlab/CLAUDE.md，
确认环境和进度（期望 127 passed、HEAD 501462c）。当前 Step 1–8b 与 2026-12-13 修复已完成并提交。
按项目约定：先给 5–10 行方案，我确认后再改代码；一次只做一个模块；
提交前必须跑 pytest；git commit 需我明确同意。
```

---

## 1. 当前状态（2026-12-11 审计）

| 项 | 状态 |
|----|------|
| 项目路径 | `/work/wuyuxuan/simlab` |
| Git | HEAD `501462c`（docs；代码 `2dd3412`）；tag `v0.1-pass`=`d0b3a2f` |
| 工作区 | 干净 |
| 远端 | **没有 remote**，提交仅在本机 |
| 单测 | **171 passed**（Step 8 +15、8b +9、GPU +2、订单解析 +13、批量压测/卡死 +28） |
| Step 1 契约样本 | ✅ |
| Step 2 ROS Bridge | ✅ |
| Step 3 数据层（SQLite DAO） | ✅ |
| Step 4 最小 Live 页 + 离线回放 | ✅ |
| Step 5 编排器 MVP | ✅（真实 1 件局 340.8s 检测 done → Archived；删 Server→Failed；Ctrl+C→Aborted） |
| Step 6 判定 + 归档 + 落库 | ✅（success/crashed/aborted 三路径均落库） |
| Step 7 Results 页 + CSV | ✅（已提交 + tag `v0.1-pass`） |
| Step 8 批量 CLI | ✅（`core/batch.py` + `tools/batch_smoke.py`；真实 2 局：success / 卡死→aborted） |
| Step 8b GUI 一键起停 | ✅（`core/runner.py` + 左停靠面板 + 桌面图标；真实多轮起停验收） |
| Step 8b 修复 | ✅ rclpy 共享上下文、残留容器误判、脏 running 记录、障碍物滞后、单实例锁 |
| 本轮(12-13) | ✅ GPU 自动选卡/显存预检、结束冻结计时、订单按词解析成单件 |
| 批量/卡死(12-13) | ✅ `core/batch_stats.py` 统计 + `ui/batch_page.py` Batch 页 + CLI `--auto-gpu/--csv` + `core/stuck.py` 新 outcome=stuck（提交 `cae9b37`/`759f44e`） |
| 已知缺陷 | headless/EGL 未验证；仓库无 remote；GPU 共享卡可能被占满（已自动选卡+预检） |
| 下一步 | 按需 Step 9 回放 / 批量真实验收 / headless 实测 |

---

## 2. 开工自检（约 5 分钟）

```bash
cd /work/wuyuxuan/simlab
cat CLAUDE.md

/usr/bin/python3 -m pytest -q          # 期望：127 passed
git log --oneline -1                   # 期望：501462c docs: 同步 2026-12-13 进度 ...
git status --short                     # 期望：无输出

# 可选：确认 GUI 能跑（无仿真，读 fixtures 回放）
/usr/bin/python3 main.py --fake --speed 10

# 可选：GUI 控制模式离屏冒烟（不碰 docker/ROS）
QT_QPA_PLATFORM=offscreen /usr/bin/python3 tools/ui_run_smoke.py \
    --out /tmp/simlab_run_panel.png
```

三条都对上，再开始写代码；不对先查环境，不要直接改。

---

## 3. 项目一句话

把现有智慧零售仿真里的 **Client 当作虚拟机器人控制器黑盒**，在宿主机上构建
「实验编排 + 实时监控 + 结果判定 + 数据沉淀 + 批量压测」的桌面系统（SimLab）。

- **不改** MuJoCo 场景、Client 主控算法、镜像内代码；
- 只通过 ROS2 话题与被测系统交互；
- 交付形态：PyQt5 GUI + 无头 CLI + SQLite + `runs/` 归档。

---

## 4. 已完成内容

### 4.1 Step 1–3（前序会话）

- **Step 1**：`tests/fixtures/` 契约样本（seed=23、1 件订单；
  status 1340 条、event 36 条、task、global_map）。
- **Step 2**：`core/ros_bridge.py` 后台线程订阅 status/event/task/global_map/
  scan/joints，对外只暴露不可变 `Snapshot`；13 项单测 + `tools/fake_publisher.py`。
- **Step 3**：`storage/schema.sql` + `storage/dao.py`（runs/tasks/telemetry/events，
  WAL、批量写入、CSV 导出）；14 项单测。

### 4.2 Step 4（2026-11-26 完成）

| 文件 | 作用 |
|------|------|
| `core/replay_source.py` | 读 fixtures，按 4.29Hz（`--speed` 倍速）产出同构 `Snapshot`；事件按 status 时间轴均匀插值 |
| `ui/scene.py` | 场地常量、世界→屏幕变换、运行时 XML 障碍物解析 |
| `ui/live_page.py` | 2D 地图、轨迹、位姿、状态栏、任务面板、事件流、连接灯 |
| `ui/main_window.py` | 30Hz QTimer 拉快照；关闭时停数据源 |
| `main.py` | 入口：`--fake` / `--speed` / `--domain-id` / `--xml` |
| `tools/ui_smoke.py` | 离屏截图冒烟 |
| `tools/live_smoke.py` | 真实联调观测：定时摘要/截图、done 与断线检测 |
| `tests/test_replay_source.py`、`tests/test_scene.py` | 新增 15 项单测 |

**验证结果**

- 42 项单测全绿；
- 离线回放：1340 status / 36 event / 313s，终局 `done` + `1/1`；
- 真实 1 件局（seed=23、`product_001`）：
  status **5.0Hz**、盘点 46 件、轨迹 349 点、36 事件（含 `grasp_success`）、
  `done` + `1/1`（284.5s）、**0 解析错误**；
- 断线测试：停止 Client 后 **2.1s** 显示断线，数据保留、不崩溃；
- 另做了一次可见窗口演示（`DISPLAY=:2`，MuJoCo 与 SimLab 并排），确认实时对照效果。

### 4.3 Step 5（2026-12-07 完成）

| 文件 | 作用 |
|------|------|
| `compose.yaml` | client/server 两服务；host 网络/IPC、GPU、domain 99、X11、缓存卷 |
| `launcher/compose.py` | `docker compose -p <project>` 子进程封装（up/down/logs/is_running） |
| `launcher/ros_probe.py` | 就绪探针：rclpy `count_subscribers`，回退 `ros2 topic info -v` |
| `core/episode.py` | 状态机 + finally 清理 + 归档 `runs/<run_id>/` |
| `tools/episode_smoke.py` | CLI 跑一局；`DoneWatcher` 等 `phase=done` |
| `tests/test_compose_launcher.py` 等 | 新增 20 项单测，共 **62 passed** |

**验证结果**

- 真实 1 件局（GPU 3）：5.5s ClientReady → 5.5s ServerStarting → 6.6s Running →
  **340.8s 检测 done → 352.1s Archived**；归档 `runs/20261207_205336_23/`
  （client.log / server.log / runtime.xml / episode.json / episode.log）；容器清理干净；
- 失败路径：运行中删 Server → **28.2s Failed(server exited)**；Ctrl+C → **Aborted**；
  连续起停无残留容器；
- 踩坑：GPU 映射（容器内 `CUDA_VISIBLE_DEVICES=0`）、Client 日志重定向、
  `ros2 topic echo` 需重试、`Thread.join()` 被 SIGINT 打断误报。

---

### 4.4 Step 6（2026-12-09 完成）

| 文件 | 作用 |
|------|------|
| `core/judge.py` | 纯逻辑判定：单件按 `/diag/event`；单局 success/partial/timeout/crashed/aborted；双格式 progress；同品类 FIFO |
| `core/recorder.py` | 0.1s 轮询快照 → SQLite + `runs/<id>/{status,event}.jsonl`、`tasks.json`、`summary.json` |
| `tools/episode_smoke.py` | 接入 RosBridge + Recorder；ClientReady 后启动 bridge；终态后判定并落库 |
| `tests/test_judge.py`、`tests/test_recorder.py` | 21 项新单测，总计 **83 passed** |

**验证结果**

- **success**：`runs/20261209_134445_23`（1/1，465.9s，路径 16.41m），DB `outcome=success`；
- **crashed**：`runs/20261209_134326_23`（运行中外部 down，60.5s）；
- **aborted**：`runs/20261209_135250_23`（Ctrl+C，24.4s）；
- 三次均无残留容器；`simlab.db` 三行（runs/tasks/telemetry/events）。

**关键坑**：RosBridge 自身会订阅 `/supermarket_sorting/task`；若在
ClientReady 前启动，就绪探针会把它当成 Client（实测 **1.3s 误判**），
Server 会先于 Client 订阅启动。必须 **ClientReady 之后再启动 RosBridge**；
其 task QoS 是 TRANSIENT_LOCAL，晚订阅仍能收到任务。

---

### 4.5 Step 7（2026-12-09 完成）

| 文件 | 作用 |
|------|------|
| `ui/results_page.py` | `QTableView + RunTableModel`；outcome/seed 过滤；CSV 导出；双击打开 `runs/<id>` |
| `ui/main_window.py` | 顶层 `QTabWidget`（Live / Results），切页刷新 |
| `main.py` | 新增 `--db`（默认 `simlab.db`），创建/关闭 `Storage` |
| `tools/ui_results_smoke.py` | 临时 DB 三行，离屏截图并验证过滤 |
| `tests/test_results.py` | 5 项单测（模型、过滤、格式化、CSV） |

**验证结果**

- 真实 `simlab.db` 三行（success/crashed/aborted）正常显示；
- outcome=success 过滤后 1 行；`export_runs_csv` 导出 3 行；
- Live 页回归正常；单测 **88 passed**；
- 证据：`runs/ui_results_smoke_20261209/`（两张截图 + CSV + README）。

### 4.6 Step 8 批量 CLI（2026-12-11 完成，提交 `92e2abb`）

| 文件 | 作用 |
|------|------|
| `core/run_episode.py` | 抽取单局链路 `run_one_episode()` → `EpisodeResult` |
| `core/batch.py` | `BatchRunner` 串行队列；crashed/timeout/failed 重试 1 次；aborted 停批；`parse_seeds` |
| `tools/batch_smoke.py` | `--seeds 11-13 --tasks product_001` |
| `tests/test_batch.py` | 15 项；总计 103 passed |

**验证结果**：seed 11 success（1/1，700.9s，路径 19.56m）；seed 12 卡死障碍物，
人工 Ctrl+C → aborted（382s）正常落库清理；seed 13 未跑（中断停批）。

### 4.7 Step 8b GUI 一键起停（2026-12-11 完成，提交 `c83cb38`）

| 文件 | 作用 |
|------|------|
| `core/runner.py` | `EpisodeRunner`：线程化单局执行器（GUI/CLI 共用），桥跨局复用 |
| `ui/run_panel.py` | 左停靠「运行控制」：seed + 订单（**支持中文**、逗号分隔）+ 启动/停止 |
| `main.py` | 默认控制模式；`--attach` 旧"只观察"；`--fake` 回放；单实例锁 |
| `core/ros_bridge.py` | `reset()/started`：开局清空上局残留 |
| `launcher/ros_probe.py` | `min_subscribers`：桥常驻后阈值动态为 2 |
| `storage/dao.py` | `mark_stale_runs_aborted()`：清理崩溃遗留 running 记录 |
| `run_simlab.sh` / `桌面/SimLab.desktop` | 快捷启动 / 双击图标 |
| `tools/ui_run_smoke.py` / `tests/test_runner.py` | 离屏冒烟 / 9 项单测；总计 **112 passed** |

**真实验收中修复的 5 个问题**

1. 障碍物布局显示"上一局的"→ 启动即清空、运行期按 XML `(mtime,size)` 变化实时重载；
2. 点停止后第二局无数据 → 根因 `RclpyProbe.close()` 调用 `rclpy.shutdown()` 杀死
   常驻共享上下文（`ExternalShutdownException`）→ 探针永不 shutdown；
3. 残留 Client 容器让探针 1s 误判 ClientReady、任务丢失 → 开局前 `docker rm -f`
   所有 `simlab_*` 残留并等 DDS 残留订阅者消失（≤20s）；
4. 进程被杀遗留 `running` 记录 → 下一局开局自动标 aborted；
5. 多开实例互相踩 → QLockFile 单实例锁。

### 4.8 2026-12-13 三项修复（提交 `6e0769c` / `c080efe` / `2dd3412`）

1. **GPU 0 被他人占满 → Server 30 秒后 crashed**：GPU 0 常被 ComfyUI/VLLM 占满，
   Server 加载 3DGS 时 `CUDA out of memory`，GUI 只显示 `server exited`。
   - `run_simlab.sh`：未指定 `SIMLAB_GPU` 时自动选空闲显存最多的卡；
   - `EpisodeRunner.start()`：显存 <6GB 直接中文报错，不再等 30 秒；
   - 手动固定：`SIMLAB_GPU=N ./run_simlab.sh`。
2. **一局结束后「时长/断线」仍计时**：桥跨局常驻，最后一条 status 仍在快照里。
   - `ui/main_window.py`：结束（含异常/中止）后定格时长并显示「仿真已结束」，
     下一局开始重置。
3. **输入品类名会下发整类 5 件**：Server 的 `SUPERMARKET_TASKS` 写品类名 =
   整类 5 件、写 body 名 = 1 件；中文品类会让 Server 启动失败。
   - `core/orders.py` + `data/product_catalog.json`：每个逗号词解析成一件具体
     body，支持中文/拼音/`product_xxx`；同品类重复取不同 body；
   - `tools/dump_product_catalog.py`：镜像更新后刷新目录。

**文件与测试**：`core/orders.py`、`data/product_catalog.json`、
`tools/dump_product_catalog.py`、`tests/test_orders.py`、`ui/run_panel.py`；
新增测试 15 项，总计 **127 passed**。

---

## 5. Step 5 编排器 MVP（✅ 已完成，以下为原计划，保留备查）

### 5.1 目标与边界

一条命令完成：
`起 Client → 等订阅就绪 → 起 Server → 监控 → 停止 → 归档日志 → 清理容器`。

- **本步不做**：判定、落库、Results 页（Step 6–7）；
- **本步不做**：GUI 的启动/停止按钮（Step 7 再接）；
- 先保证 CLI（`tools/episode_smoke.py`）链路成立。

### 5.2 计划新增文件

| 文件 | 职责 |
|------|------|
| `compose.yaml` | client/server 两服务：host 网络/IPC、GPU 0、ROS_DOMAIN_ID=99、baseline/runtime/cache 卷、X11；Server 的 XML 拷贝循环必须用 `{ ...; }` 分组；headless/DISPLAY 用环境变量插值 |
| `launcher/compose.py` | 封装 `docker compose -p <project>` 子进程：`up -d client` / `up -d server` / `logs` / `down --remove-orphans`；不用 Docker SDK |
| `launcher/ros_probe.py` | 就绪探针：查询 `/supermarket_sorting/task` 订阅数 ≥1；优先 rclpy，若 API 语义不符则回退 `ros2 topic info -v` 解析 |
| `core/episode.py` | 后台线程 + 状态机：`Idle → Starting → ClientReady → ServerStarting → Running → Finishing → Archived / Failed / Aborted`；`start(config)` / `stop()` / 状态快照；`finally` 必清理 |
| `tools/episode_smoke.py` | CLI 跑一局并打印状态迁移 |
| `tests/test_episode.py` | 假 launcher / 探针 / 时钟：成功、就绪超时、Server 崩溃、用户停止、清理必执行 |

### 5.3 关键设计（已确认方向）

1. **两阶段启动**：先 `up -d client` → 探针确认订阅者 ≥1 → 再 `up -d server`。
   不要一次性 `up`。
2. **每局唯一 project**：`simlab_<时间戳>_<seed>`；日志与运行时 XML 归档到
   `runs/<run_id>/`，然后 `down --remove-orphans`。
3. **保留缓存卷** `supermarket_sorting_cache`，不要 `down -v`。
4. **默认超时 40 分钟**（1–2 件订单），可配置；停止/异常都在 `finally` 清理。
5. **GPU 固定 0 号卡**；批量必须串行（同一 DDS domain 并行会串线）。
6. 演示模式：`SUPERMARKET_HEADLESS=0 + MUJOCO_GL=glfw + DISPLAY`；
   批量参数（`HEADLESS=1 + EGL`）先预留，Step 8 再实测。

### 5.4 实施顺序（建议）

1. **5 分钟 spike**：验证 rclpy 能否稳定拿到任务话题订阅数；
   验证 compose 覆盖 Client 启动命令后容器能正常运行。
2. `compose.yaml` + `launcher/compose.py`：只起 Client、确认、`down`。
3. `launcher/ros_probe.py`：在 Client 就绪前/后各测一次。
4. `core/episode.py` + 单测（全部用 fake，不碰 Docker）。
5. `tools/episode_smoke.py`：真实 1 件局跑通。
6. 失败路径：中途 Ctrl+C、中途 `docker rm -f` Server、连续起停两次。
7. 更新 `CLAUDE.md` 与交接文档，征得同意后提交。

### 5.5 验收标准（来自开发指南）

- 日志依次出现 `ClientReady → ServerStarting → Running`，无任务丢失；
- 停止后 `docker ps -a` 中没有任何该 project 容器；
- 手动删掉 Server 后，编排器在超时内判 `Failed` 并完成清理；
- 连续起停两次成功；
- 全部单测通过（目标约 50 项）。

### 5.6 主要风险

- rclpy 订阅数 API 语义不确定 → 先 spike，备选 `ros2 topic info -v`；
- compose 覆盖 Client entrypoint 的行为 → 先只起 Client 验证；
- X11 权限、DISPLAY 编号下周可能不同 → 用 `echo $DISPLAY` 确认；
- EGL 离屏渲染未验证 → 本步不要依赖，留到批量阶段。

### 5.7 Step 6 判定 + 归档 + 落库（✅ 已完成，见 §4.4）

1. `core/judge.py`：单件依据 `/diag/event`（`grasp_success` 等）；单局
   `done` 且 `OK==All` → success，有失败 → partial；超时 → timeout；容器退出 → crashed。
2. 归档补充 outcome 与单件明细；写 SQLite（DAO 已就绪）并支持 CSV 导出。
3. `Episode` 终止信号仍是 `done`，终态交给 judge 决定；判定失败不得影响清理。
4. 验收：真实 1 件局 outcome=success 且落库；中途删 Server → crashed；
   Ctrl+C → aborted；pytest 全绿。
5. 仍遵守：先给 5–10 行方案，确认后再改代码；一次一个模块。

---

## 6. Step 5 之后（预告）

| 步骤 | 内容 | 关键验收 |
|------|------|---------|
| Step 6 ✅ | `core/judge.py` 判定 + 归档 + 落库（见 §4.4） | 真实 success/crashed/aborted 均落库 |
| Step 7 ✅ | Results 页 + CSV 导出（见 §4.5） | tag `v0.1-pass`（`d0b3a2f`）已打 |
| Step 8 ✅ | 批量 CLI（见 §4.6，提交 `92e2abb`） | 串行/重试/中断回收实测；Batch **GUI 页**未做 |
| Step 8b ✅ | GUI 一键起停 + 桌面图标（见 §4.7，`c83cb38`） | 真实界面多轮起停验收 |
| Step 9 | `--replay runs/<id>` 离线回放 | 无容器/GPU 可完整回放；现状：`--fake --fixtures runs/<id>` 可放 status/events，任务面板空 |
| Step 10 | UI 增强：关节曲线、雷达、甘特图、事件流 | 数据全部来自真实话题 |
| Step 11 | 契约测试、端到端冒烟、固定 seed 回归、CI | 改坏 status 字段必须报警 |
| Step 12 | README、架构图、用户手册、测试/实验报告、演示视频 | 新人照 README 能跑起来 |

**判定口径（Step 6 必须遵守）**

- 单局：`done` 且 `OK == All` → success；`done` 但有失败 → partial；
  超时 → timeout；容器退出 → crashed；用户停止 → aborted；
- 单件：以 `/diag/event` 为准（`grasp_success` / `grasp_failed_empty_gripper` /
  `drop_detected` / `direct_target_timeout`），**不要**用 `task_progress` 递增判断；
- `task_progress` 有 `"3/5"` 与 `"OK:3 Fail:1 All:5"` 两种格式。

---

## 7. 关键路径与文档索引

| 路径 | 内容 |
|------|------|
| `/work/wuyuxuan/simlab/CLAUDE.md` | **权威项目指令**，每次会话自动读 |
| `/home/wuyuxuan/桌面/SimLab项目交接文档.md` | 完整交接文档（长版） |
| `/home/wuyuxuan/桌面/SimLab开发操作指南.md` | 12 步开发路线与验收标准 |
| `/home/wuyuxuan/桌面/SimLab项目可行性分析.md` | 环境实测与风险分析 |
| `/home/wuyuxuan/桌面/SimLab项目最终交付形态.md` | 最终交付目标 |
| `/home/wuyuxuan/桌面/新建文件夹/新仿真启动步骤.md` | 手工启动配方（注意 XML 拷贝命令有 `&` 分组 bug，见附录 A） |
| `/home/wuyuxuan/桌面/新建文件夹/诊断系统架构文档.md` | 现有 diag 系统说明 |
| `/work/wuyuxuan/baseline/` | baseline 代码，**只读，禁止修改** |
| `/work/wuyuxuan/baseline/plot_trajectory.py` | 场地几何常量来源 |
| `/work/wuyuxuan/baseline/runtime/` | Server 写入的本局运行时 XML（障碍物位姿） |
| `/work/wuyuxuan/simlab/tests/fixtures/` | 契约样本 |
| `/work/wuyuxuan/simlab/runs/` | 归档（已 gitignore） |

---

## 8. 常用命令速查

```bash
# 测试（无需 source ROS）
cd /work/wuyuxuan/simlab
/usr/bin/python3 -m pytest -q

# GUI 控制模式（双击桌面 SimLab 图标等价；一键起停，seed/订单在界面里设）
# GPU 自动选空闲显存最多的一张；需要固定时：SIMLAB_GPU=N ./run_simlab.sh
# 订单每个逗号词 = 1 件：中文/拼音/body 均可，如 可乐,薯片 或 product_015
./run_simlab.sh
# 或只观察一个已在跑的仿真：
source /opt/ros/humble/setup.bash && unset RMW_IMPLEMENTATION
ROS_DOMAIN_ID=99 /usr/bin/python3 main.py --attach

# 批量压测（GUI）：双击图标 → 顶部 Batch 标签页 → 填种子范围/订单 → 启动批量
# （进度/日志/结果表；与单局面板互斥；结束出成功率统计）

# 批量 CLI（串行，失败(stuck/timeout/crashed/failed)重试 1 次）：
# --tasks 原样传给 Server（品类名=整类 5 件，单件请写 product_xxx）；
# --auto-gpu 自动选空闲卡；--csv 导出尝试级明细；结尾打印统计摘要
source /opt/ros/humble/setup.bash && unset RMW_IMPLEMENTATION
ROS_DOMAIN_ID=99 /usr/bin/python3 tools/batch_smoke.py \
    --seeds 11-13 --tasks product_001 --auto-gpu --csv runs/batch.csv --display :2

# 批量页离屏冒烟（假 runner，不碰 docker/ROS）
QT_QPA_PLATFORM=offscreen /usr/bin/python3 tools/ui_batch_smoke.py \
    --out /tmp/simlab_batch.png --seeds 11-13

# 控制模式离屏冒烟（不碰 docker/ROS）
QT_QPA_PLATFORM=offscreen /usr/bin/python3 tools/ui_run_smoke.py \
    --out /tmp/simlab_run_panel.png

# 离线回放 GUI（无仿真；也可指向归档目录，任务面板会为空）
/usr/bin/python3 main.py --fake --speed 10

# 编排一局（真实 1 件；自动起 Client/Server、检测 done、归档、清理）
# 首次：docker volume create supermarket_sorting_cache；xhost +local:docker
source /opt/ros/humble/setup.bash
unset RMW_IMPLEMENTATION
ROS_DOMAIN_ID=99 /usr/bin/python3 tools/episode_smoke.py --gpu 3 --display :2

# 实时 GUI（需先 source ROS；DISPLAY 按实际修改）
source /opt/ros/humble/setup.bash
unset RMW_IMPLEMENTATION
ROS_DOMAIN_ID=99 DISPLAY=:2 /usr/bin/python3 main.py

# 离屏 UI 截图冒烟
QT_QPA_PLATFORM=offscreen /usr/bin/python3 tools/ui_smoke.py \
    --seconds 3 --speed 20 --out /tmp/simlab_live.png

# Results 页离屏冒烟（临时 DB 三行）
QT_QPA_PLATFORM=offscreen /usr/bin/python3 tools/ui_results_smoke.py \
    --out /tmp/simlab_results.png

# GUI 的 Results 页默认读项目根 simlab.db，可用 --db 指定
/usr/bin/python3 main.py --fake --speed 10 [--db /path/to/simlab.db]

# 真实联调观测（无窗口，自动摘要/截图/断线检测）
QT_QPA_PLATFORM=offscreen /usr/bin/python3 tools/live_smoke.py \
    --out-dir /tmp/simlab_live --interval 10 --shot-every 60

# 查看话题 / 就绪状态
source /opt/ros/humble/setup.bash
unset RMW_IMPLEMENTATION
ROS_DOMAIN_ID=99 ros2 topic list
ROS_DOMAIN_ID=99 ros2 topic info -v /supermarket_sorting/task

# 清理仿真
docker rm -f supermarket_sorting_server supermarket_sorting_client
```

**注意**：一律用 `/usr/bin/python3`（3.10），禁止 conda。

---

## 9. 已知坑（务必先看）

1. **ROS 环境**：宿主必须 `source /opt/ros/humble/setup.bash` 才能 `import rclpy`；
   宿主没装 `rmw_cyclonedds_cpp`，**不要**设置 `RMW_IMPLEMENTATION=rmw_cyclonedds_cpp`，
   默认 FastRTPS + `ROS_DOMAIN_ID=99` 即可与容器互通。
2. **启动顺序**：Client 的任务订阅是 VOLATILE，必须先订阅、后发布。
   **就绪判据用 `ros2 topic info -v /supermarket_sorting/task` 看到订阅者**
   （有 GUI 时订阅数是 2，别写死等于 1）。
   `[TaskScheduler] 等待任务下发` 日志只在 Client 收到 odom/joint 后才可能打印，
   Server 未启动时不会出现，不能作为唯一门闩。
3. **`/diag/status` 由 Client 发布**：删 Server 不会让 UI 断线，**停 Client 才会**。
4. **`/diag/status` 接单前不存在**，不能用它判断 Client 是否就绪。
5. **`task_progress` 双格式**；失败任务也会 completed 并递增，单件成败看 `/diag/event`。
6. **原始 event 无时间戳**：桥用接收时间 `rx_mono`；回放时事件按时间轴均匀插值。
7. **订单用 body 名**（`product_001`）才是每件 1 个；写品类名会带出整类 5 件。
8. **Server 重启会重置场景**，不能只重启一端；断线后需双端重建。
9. **Server 启动命令的 `&` 分组**：必须让 `source` 在前台，后台循环放 `{ ...; }` 里，
   否则会 `ModuleNotFoundError: rclpy`（见附录 A）。
10. **GPU 共享**：4×RTX3090，多张被他人占用；每局 Server 约 4GB，批量必须串行；
    耗时指标会抖动，回归只断言语义区间。
11. **单局时长**：1 件约 5–8 分钟（开局全场扫描约 2.5 分钟）；5 件约 40–70 分钟。
    演示用 1–2 件 + 回放兜底。
12. **headless/EGL 未验证**：批量方案的第一未知数，Step 8 再打。
13. **GPU 映射**：compose `device_ids: ["N"]` 选卡后，容器内编号恒为 0；
    `CUDA_VISIBLE_DEVICES` 必须写 `"0"`，写物理编号会报 No CUDA GPUs。
14. **Client 日志**：启动脚本重定向到 `baseline/logs/root_client.log`，
    `docker compose logs client` 为空；`core/episode.py` 归档时会自动回填。
15. **完成信号**：`ros2 topic echo` 遇到不存在的话题会立即退出，
    `tools/episode_smoke.py` 的 DoneWatcher 会重试等到 `/diag/status` 出现。
16. **SIGINT 线程陷阱**：`Thread.join()` 被 Ctrl+C 打断后 `is_alive()` 误报 False；
    episode 用独立 `_finished` 事件等待收尾，超时还会 `force_cleanup()`。
17. **rclpy 重复关闭**：SIGINT 时 rclpy 信号处理器可能已关闭上下文，
    `RclpyProbe.close()` 已做幂等处理。
18. **RosBridge 启动时序**：bridge 自己会订阅 task 话题。若在 ClientReady
    前启动，就绪探针会把它当成 Client（实测 1.3s 误判），Server 提前启动。
    必须等 `ClientReady` 后再启动 bridge；bridge 的 task QoS 是
    TRANSIENT_LOCAL，晚订阅仍能收到任务。
19. **Ctrl+C 要发给 Python 进程**：`kill -INT` 时用
    `pgrep -f '^/usr/bin/python3 -u tools/episode_smoke.py'`，不要打到 bash
    包装进程，否则不会触发 `Aborted` 清理。
20. **探针绝不能 shutdown rclpy**（2026-12-11 修复）：GUI 中桥跨局常驻、
    共享同一 rclpy 上下文；`RclpyProbe.close()` 曾调用 `rclpy.shutdown()`，
    点停止后桥被连带杀死（现象：第二局无轨迹/进度，日志
    `ExternalShutdownException`）。探针现在只在 `rclpy.ok()` 为假时 init，
    close 仅 destroy_node。
21. **开局前必须清场**（`EpisodeRunner._default_preflight`）：残留的
    `simlab_*` Client 容器是合法订阅者，会让探针 1s 误判 ClientReady →
    Server 抢先发布 → Client VOLATILE 丢任务 → 全程无数据。先
    `docker rm -f` 残留容器，再等 DDS 残留订阅者消失（基线=桥是否常驻）。
22. **桥常驻后探针阈值是 2**（Client + 桥）；首局是 1。改大改小都会出
    误判，`min_subscribers` 由 `EpisodeRunner._expected_subscribers()` 算。
23. **运行时 XML 是上一局的**：障碍物要在 Server 写入后按
    `(mtime_ns, size)` 变化重载，不能在启动时直接读旧文件。
24. **单实例**：重复双击图标会提示"已在运行"（QLockFile）；调试时若进程
    被杀残留锁，QLockFile 30s 后自动失效，无需手动删。
25. **卡死没有检测**：机器人卡在障碍物时会一直跑到 40 分钟超时（批量还会
    自动重试一次）。演示前先小规模验证布局。
26. **GPU 被他人占满**（2026-12-13）：GPU 0 常被 ComfyUI/VLLM 占满，Server
    加载 3DGS 会 CUDA OOM，约 20–30s 后只显示 `crashed/server exited`。
    `run_simlab.sh` 现在自动选空闲显存最多的卡，`start()` 前预检 <6GB 中文报错；
    手动固定用 `SIMLAB_GPU=N`。CLI/批量不自动选卡，需显式 `--gpu N`。
27. **结束后计时不再增长**（2026-12-13）：桥跨局常驻，原来「时长/断线」会一直涨；
    现在局结束（含异常/中止）后定格时长并显示「仿真已结束」，下局重置。
28. **订单品类名会展开 5 件**（2026-12-13）：Server 的 `SUPERMARKET_TASKS`
    写品类名 = 整类 5 件、写 `product_xxx` = 1 件，中文品类会直接报错。
    GUI 已把每个逗号词解析成一个 body（`core/orders.py` + `data/product_catalog.json`），
    CLI/批量不解析。镜像更新后重跑 `tools/dump_product_catalog.py`。
29. **卡死检测会误杀吗？**（2026-12-13）`core/stuck.py` 只在应移动相位
    （`nav->*` / `global-nav->shelf` / `creep-in`）判定，开局全场扫描
    `global-scan-*` 与 `deploy/close/lift/place/retreat/done` 一律豁免；
    阈值默认静止 180s/位移 0.15m，真实成功局最长静止约 10s，余量充足。
    命中判定为新 outcome **`stuck`**（不是 aborted，`interrupted=False`），批量会重试 1 次。
30. **批量 GUI 与单局互斥**（2026-12-13）：批量运行中单局面板被 `set_locked`
    锁定并暂停轮询；单局运行中 Batch 页禁用启动。批量复用同一个
    `EpisodeRunner`（Live 页实时），关窗先停批量再清理。

---

## 10. 协作约定

1. **先计划后编码**：每个 Step 先给 5–10 行方案，不改代码，确认后再动手。
2. **一次一个模块**；Step 之间可以 `/clear` 开新会话。
3. **禁止修改** `/work/wuyuxuan/baseline` 与镜像内代码。
4. **提交前必须** `/usr/bin/python3 -m pytest -q` 全绿。
5. **git commit 仅在用户明确要求时执行**；小步提交，里程碑打 tag。
6. 长仿真不要用 `sleep` 等；用后台运行 + 轮询条件（话题/日志/文件）。
7. 优先用 fixtures 离线开发；真实仿真只用于集成验证，且用 1 件订单。
8. 所有通信以话题为准，不依赖 Client 内部状态。

---

## 11. 已归档的证据

| 目录 | 内容 |
|------|------|
| `runs/live_smoke_20261126/` | 真实联调 `summary.json` + 29 张截图 + README |
| `runs/fake_replay_20261126/` | 离线回放验收截图 + README |
| `runs/20261207_205336_23/` | Step 5 真实 1 件局：日志 + runtime.xml + episode.json（Archived） |
| `runs/20261207_215114_23/` | 失败路径：删 Server → Failed(server exited) |
| `runs/20261207_215203_23/` | 失败路径：Ctrl+C → Aborted |
| `runs/20261209_134445_23/` | Step 6 成功局：summary + status/event JSONL，outcome=success |
| `runs/20261209_134326_23/` | Step 6 crashed：外部 down，outcome=crashed |
| `runs/20261209_135250_23/` | Step 6 aborted：Ctrl+C，outcome=aborted |
| `runs/ui_results_smoke_20261209/` | Step 7 Results 页截图（过滤前后）+ CSV 导出 + README |
| `runs/20261211_165902_11/` | Step 8 批量 seed 11：success 1/1，700.9s |
| `runs/20261211_171043_12/` | Step 8 批量 seed 12：卡死人工打断 → aborted |
| `runs/20261211_175232_60/` 等 | Step 8b 调试期记录，部分已被标记 aborted（遗留记录清理） |

> `runs/` 被 `.gitignore` 忽略，证据不随 git 走；重要结论已写进本文件、
> `CLAUDE.md` 和交接文档。**仓库没有 remote，请考虑备份。**

---

## 12. 下周开工清单

- [ ] 新终端 `cd /work/wuyuxuan/simlab`
- [ ] 让 Claude 先读本文件 + `CLAUDE.md`
- [ ] 跑 pytest，确认 **127 passed**、HEAD = `501462c`
- [ ] 后续候选：Step 9 回放 / Batch GUI 页 / 卡死检测 / headless 实测
- [ ] 提交前必须 pytest 全绿；git commit 需用户明确同意

---

## 附录 A：真实仿真启动配方（已实测，2026-11-26）

### A.1 Client

```bash
xhost +local:docker
docker volume create supermarket_sorting_cache   # 已存在会跳过

docker rm -f supermarket_sorting_client >/dev/null 2>&1 || true
docker run -dit --gpus all --network host --ipc host \
  --name supermarket_sorting_client \
  -e ROS_DOMAIN_ID=99 \
  -e RMW_IMPLEMENTATION=rmw_cyclonedds_cpp \
  -v /work/wuyuxuan/baseline:/workspace/baseline:rw \
  challengecup_submit:client

docker exec -d supermarket_sorting_client bash -lc \
  'cd /workspace/baseline && ./scripts/run_ROOT_noaruco.sh \
   > /workspace/baseline/logs/root_client.log 2>&1'
```

### A.2 就绪检查（起 Server 之前）

```bash
source /opt/ros/humble/setup.bash
unset RMW_IMPLEMENTATION
ROS_DOMAIN_ID=99 ros2 topic info -v /supermarket_sorting/task
# 看到 Subscription count >= 1（有 SimLab GUI 时通常是 2）即可
```

### A.3 打开 SimLab（可选，实时对照）

```bash
cd /work/wuyuxuan/simlab
source /opt/ros/humble/setup.bash
unset RMW_IMPLEMENTATION
ROS_DOMAIN_ID=99 DISPLAY=:2 /usr/bin/python3 main.py
```

### A.4 Server（注意 `{ ...; }` 分组，不能照抄旧文档的 `&` 写法）

```bash
docker rm -f supermarket_sorting_server >/dev/null 2>&1 || true
docker run --rm -dit \
  --gpus device=0 --network host --ipc host \
  --name supermarket_sorting_server \
  -e DISPLAY=:2 -e ROS_DOMAIN_ID=99 \
  -e RMW_IMPLEMENTATION=rmw_cyclonedds_cpp \
  -e MUJOCO_GL=glfw -e SUPERMARKET_HEADLESS=0 \
  -e SUPERMARKET_ENABLE_RENDER=1 -e SUPERMARKET_ENABLE_LIDAR=1 \
  -e SUPERMARKET_USE_GS=1 \
  -e TORCH_EXTENSIONS_DIR=/root/.cache/torch_extensions \
  -e TORCHINDUCTOR_CACHE_DIR=/root/.cache/torch_inductor \
  -e TRITON_CACHE_DIR=/root/.cache/triton \
  -e CUDA_CACHE_PATH=/root/.cache/nv/ComputeCache \
  -e TORCH_CUDA_ARCH_LIST=8.6 \
  -e SUPERMARKET_RANDOMIZE=1 \
  -e SUPERMARKET_RANDOMIZE_OBSTACLES=1 \
  -e SUPERMARKET_SEED=23 \
  -e SUPERMARKET_TASKS=product_001 \
  -e CUDA_VISIBLE_DEVICES=0 \
  -v /tmp/.X11-unix:/tmp/.X11-unix:rw \
  -v /work/wuyuxuan/baseline/runtime:/runtime:rw \
  -v supermarket_sorting_cache:/root/.cache \
  supermarket_sorting:server \
  bash -lc "cd /workspace/supermarket_sorting_task && source /opt/ros/humble/setup.bash && { (while [ ! -f /tmp/retail_competition_ros2_runtime.xml ]; do sleep 2; done; cp /tmp/retail_competition_ros2_runtime.xml /runtime/retail_competition_ros2_runtime.xml) & python3 examples/supermarket_sorting/supermarket_sorting_server.py; }"
```

> `DISPLAY` 按 `echo $DISPLAY` 修改；`SUPERMARKET_TASKS` 改 body 名可换订单，
> `SUPERMARKET_SEED` 改随机布局。

### A.5 收尾

```bash
docker rm -f supermarket_sorting_server supermarket_sorting_client
pkill -f "python3 main.py"      # 关闭 SimLab GUI
```

---

## 附录 B：当前文件树（简）

```text
simlab/
├── main.py
├── compose.yaml
├── run_simlab.sh            # 快捷启动（自动选 GPU）
├── CLAUDE.md
├── data/
│   └── product_catalog.json # body↔品类目录（镜像导出）
├── core/
│   ├── ros_bridge.py        # Step 2
│   ├── replay_source.py     # Step 4
│   ├── episode.py           # Step 5
│   ├── judge.py             # Step 6
│   ├── recorder.py          # Step 6
│   ├── run_episode.py       # Step 8
│   ├── batch.py             # Step 8
│   ├── runner.py            # Step 8b（EpisodeRunner）
│   ├── batch_stats.py       # 2026-12-13 批量统计/CSV
│   ├── stuck.py             # 2026-12-13 卡死检测
│   └── orders.py            # 2026-12-13 订单解析
├── launcher/
│   ├── compose.py
│   └── ros_probe.py
├── storage/
│   ├── schema.sql
│   └── dao.py
├── ui/
│   ├── scene.py
│   ├── live_page.py
│   ├── results_page.py      # Step 7
│   ├── run_panel.py         # Step 8b
│   ├── batch_page.py        # 2026-12-13 批量压测页
│   └── main_window.py
├── tools/
│   ├── capture_samples.py
│   ├── bridge_smoke.py
│   ├── fake_publisher.py
│   ├── ui_smoke.py
│   ├── live_smoke.py
│   ├── episode_smoke.py
│   ├── batch_smoke.py
│   ├── ui_results_smoke.py
│   ├── ui_run_smoke.py
│   ├── ui_batch_smoke.py    # 2026-12-13 批量页离屏冒烟
│   └── dump_product_catalog.py
├── tests/
│   ├── fixtures/
│   ├── test_ros_bridge.py / test_dao.py / test_replay_source.py
│   ├── test_scene.py / test_compose_launcher.py / test_ros_probe.py
│   ├── test_episode.py / test_judge.py / test_recorder.py
│   ├── test_results.py / test_batch.py / test_runner.py
│   └── test_orders.py
└── runs/                    # gitignore
```
