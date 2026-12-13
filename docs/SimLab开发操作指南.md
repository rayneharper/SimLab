# SimLab 开发操作指南（Claude Code 辅助开发）

> 目标：先做到及格线，再逐步优化；每一步都有明确的验证标准与提交点
> 依据：`项目描述_简化版.md`、`SimLab项目可行性分析.md`、`SimLab项目最终交付形态.md` 及现有仿真环境实测

---

## 0. 总策略：每个功能都用同一个闭环

```
写进 CLAUDE.md（上下文） → 让 Claude Code 先出方案（不改代码）
→ 小范围实现 → 运行验证命令 → 你亲眼确认输出 → git commit
```

**关键习惯**：一个功能一次会话；每次只改一个小模块；验证不通过不进入下一步。

---

## 1. 开工准备（约 40 分钟）

### 1.1 建项目目录

```bash
mkdir -p /work/wuyuxuan/simlab && cd /work/wuyuxuan/simlab
git init
printf '__pycache__/\n*.pyc\nruns/\n*.sqlite*\n.venv/\n' > .gitignore
```

> 放 `/work` 而不是家目录：`/work` 还有 17T 空闲，家目录只剩 125G。

### 1.2 写 `CLAUDE.md`（最重要的一步）

在项目根目录建 `CLAUDE.md`，把你和 Claude Code 都需要记住的环境事实写进去。**Claude Code 每次会话会自动读取它**，相当于固定的项目指令。建议内容：

```markdown
# SimLab 项目说明

## 环境事实（已实测）
- 宿主 Ubuntu 22.04，ROS2 Humble 在 /opt/ros/humble（必须 source 后才能 import rclpy）
- 宿主未安装 rmw_cyclonedds_cpp；宿主用默认 FastRTPS，ROS_DOMAIN_ID=99 可与容器互通
- 一律使用 /usr/bin/python3（3.10），禁止使用 conda/其他 python
- PyQt5 已安装；GUI 必须在宿主运行，ROS 回调不可直接操作控件
- 仿真镜像：supermarket_sorting:server、challengecup_submit:client
- 启动顺序：Client 必须先订阅 /supermarket_sorting/task，Server 后启动
- /diag/status 仅在收到任务后发布，5Hz；字段样本见 tests/fixtures/
- 客户端代码 /work/wuyuxuan/baseline 只读参考，禁止修改

## 约束
- 不修改 baseline、不修改镜像内代码；只消费 ROS 话题
- 每局容器名唯一，结束必须清理；批量必须串行
- 提交前必须通过 pytest
```

### 1.3 验证

```bash
source /opt/ros/humble/setup.bash && ROS_DOMAIN_ID=99 /usr/bin/python3 -c "import rclpy, PyQt5; print('env ok')"
```

**✅ 验证标准**：打印 `env ok`；`git status` 只有 `.gitignore`、`CLAUDE.md` 两个未跟踪文件。

---

## 2. 及格线：7 个步骤

### Step 1：采集契约样本（30 分钟）

**目标**：把 `/diag/status`、`/diag/event`、`/supermarket_sorting/task`、`global_map` 录成 JSONL 样本，放到 `tests/fixtures/`。后续 UI、判定、测试全部可以离线开发，不必每次都等仿真。

**给 Claude Code 的指令**：

> 写一个 `tools/capture_samples.py`：用 rclpy 订阅 `/diag/status`、`/diag/event`、`/supermarket_sorting/task`、`/supermarket_sorting/global_map`，把消息原样按行写成 JSONL 到 `tests/fixtures/<topic>.jsonl`，跑 60 秒后退出。注意 task 话题用 TRANSIENT_LOCAL QoS。禁止修改 baseline。

**验证**：

```bash
source /opt/ros/humble/setup.bash
ROS_DOMAIN_ID=99 /usr/bin/python3 tools/capture_samples.py   # 需有一局仿真在跑
wc -l tests/fixtures/*.jsonl
```

**✅ 验证标准**：status 文件约 300 行（60s×5Hz，±10%）；task 文件至少 1 行；event 文件非空。

**提交**：`git add . && git commit -m "capture diag contract samples"`

---

### Step 2：ROS 桥（核心，约半天）

**目标**：`core/ros_bridge.py` —— 在后台线程跑 rclpy，把所有话题整理成线程安全的"最新快照 + 环形缓冲"，**完全不含 Qt 代码**。

**给 Claude Code 的指令**：

> 实现 `core/ros_bridge.py`：后台线程 rclpy executor，订阅 status/event/task/scan/joint_states，维护 `get_snapshot()` 返回不可变快照（phase、base_x/y/yaw、task_progress、current_kind、event 队列、轨迹点缓冲、雷达点、关节字典）。提供 `start()`/`stop()`。另写 `tools/bridge_smoke.py` 每秒打印快照。要求：回调只写锁内快照；不 import PyQt；任务话题 QoS 用 TRANSIENT_LOCAL。

**验证**：

```bash
source /opt/ros/humble/setup.bash
ROS_DOMAIN_ID=99 /usr/bin/python3 tools/bridge_smoke.py   # 对着正在跑的仿真，看 60 秒
```

**✅ 验证标准**：每秒一行、phase/坐标/进度持续变化；60 秒无异常；`top` 里进程 CPU 个位数百分比；仿真停止后 5 秒内快照标记"断线"而不崩溃。

**提交**：`git commit -m "ros bridge"`

---

### Step 3：数据层（约 2 小时）

**目标**：`storage/schema.sql` + `storage/dao.py` + 单元测试。表结构沿用文档里的 runs/tasks/telemetry/events 四张表，`telemetry` 主键改成 `(run_id, tick)`。

**给 Claude Code 的指令**：

> 实现 storage 层：schema.sql 建四张表（WAL 模式）；dao.py 提供 create_run/update_run/add_task/add_telemetry/batch_add_telemetry/add_event/query_runs/query_run_detail/export_csv。写 `tests/test_dao.py`，用临时数据库覆盖插入、查询、批量提交、CSV 导出。

**验证**：

```bash
/usr/bin/python3 -m pytest tests/test_dao.py -q
```

**✅ 验证标准**：测试全绿（至少 5 个用例）；CSV 内容与插入数据一致。

**提交**：`git commit -m "storage: schema + dao + tests"`

---

### Step 4：最小 Live 页（及格线最关键的一步，1–2 天）

**目标**：PyQt5 主窗口 + Live 页：2D 场地（A–E 货架、配送台、障碍区、起点）、机器人位姿与历史轨迹、状态栏（phase / 进度 / 当前商品 / 时长）、任务列表、连接状态。**先不做**关节曲线、雷达、甘特图。

**给 Claude Code 的指令**：

> 实现 `ui/main_window.py` + `ui/live_page.py`：用 QPainter 画场景（坐标常量参考 `/work/wuyuxuan/baseline/plot_trajectory.py` 的 ARENA/SHELVES/ZONE/配送台/起点），QTimer 以 30Hz 从 RosBridge 拉快照重绘；任务面板列出订单与当前进度；左上角显示"已连接/断线:Xs"。UI 线程绝不调用 rclpy。另加 `--fake` 参数用 tests/fixtures 回放，便于无仿真开发。

**验证（两部分）**：

```bash
/usr/bin/python3 main.py --fake          # 无仿真：轨迹应沿样本动起来
/usr/bin/python3 main.py                 # 有仿真：真实数据
```

**✅ 验证标准**：
1. 窗口 3 秒内出现并开始刷新；
2. 连续看 2 分钟无冻结、无卡顿；
3. 关掉仿真 → 状态变"断线"但程序不崩；
4. 轨迹与 `/diag/status` 的 base_x/y 一致（可抽样比对）。

**提交**：`git commit -m "live page v1"`

---

### Step 5：编排器 MVP（难度最高，1–2 天）

**目标**：`core/episode.py` + `compose.yaml`。状态机：`Idle → Starting → ClientReady → ServerStarting → Running → Finishing → Archived / Failed`。

**必须实现的两个关键点**（可行性分析中发现的）：
- 起 Client 后，**等到 `/supermarket_sorting/task` 有订阅者**（或容器日志出现 `等待任务下发`）**再起 Server**；
- 每局 unique project 名，结束时 `docker compose -p <name> down` 并归档日志。

**给 Claude Code 的指令**：

> 实现编排器：compose.yaml 模板（client/server 两个服务，host 网络、ipc、GPU、runtime 卷、3DGS 缓存卷、演示 profile 带 DISPLAY + X11，batch profile 用 headless+egl）；`core/episode.py` 状态机与工作线程 API：start(seed, tasks) / wait_ready(timeout) / stop()。就绪门闩按"Client 订阅者就绪 → 起 Server → 收到 task 且收到 status"实现。提供 `tools/episode_smoke.py` 跑一局 1 件订单并打印状态迁移。编排逻辑用子进程调用 docker compose，不依赖 Docker SDK。

**验证**：

```bash
source /opt/ros/humble/setup.bash
ROS_DOMAIN_ID=99 /usr/bin/python3 tools/episode_smoke.py --seed 23 --tasks product_001
```

**✅ 验证标准**：
1. 日志依次出现 `ClientReady → ServerStarting → Running`，且无任务丢失；
2. 命令行 Ctrl+C 或调用 stop() 后，`docker ps` 里没有任何该 project 的容器；
3. **失败路径**：手动 `docker rm -f` 掉 Server 后，编排器在超时内判定 `Failed` 并完成清理；
4. 连续起停两次都成功（验证没有状态残留）。

> 这一步一定要用 **1 件订单**，否则验证一次要 10 分钟。

**提交**：`git commit -m "orchestrator mvp"`，打 tag `v0.0-orchestrator`。

---

### Step 6：判定 + 归档 + 落库（1 天）

**目标**：`core/judge.py` 用 `/diag/event` + `/diag/status` 判定；每局结束写 DB 并归档到 `runs/<run_id>/`（status/event 原始数据、容器日志、summary.json、轨迹图）。

**判定口径（写进代码注释和文档）**：
- 单局：`done` 且 `OK == All` → success；`done` 但有失败 → partial；超时 → timeout；容器退出 → crashed；
- 单件：`grasp_success` → success；`grasp_failed_empty_gripper`/`direct_target_timeout` → failed；
- 解析 task_progress 时同时支持 `"3/5"` 和 `"OK:3 Fail:1 All:5"`。

**给 Claude Code 的指令**：

> 实现 judge：订阅桥接快照与事件，维护每件任务状态机；结束后产出 outcome 与逐件记录；归档模块复制日志与 JSONL 到 runs/<run_id>/，调用 plot_trajectory 生成轨迹图（可复用 baseline 的实现思路但自己写，不改 baseline）；写库。为判定规则写 6 个以上单元测试，用 fixtures 构造成功/失败/超时/掉场景。

**验证**：

```bash
/usr/bin/python3 -m pytest tests/test_judge.py -q
ROS_DOMAIN_ID=99 /usr/bin/python3 tools/episode_smoke.py --seed 23 --tasks product_001
sqlite3 simlab.db "select run_id,seed,outcome,success_count,total_count from runs;"
ls runs/*/
```

**✅ 验证标准**：pytest 全绿；实际跑完 1 件后 DB 有 1 行且 outcome 正确；`runs/<id>/` 有 events/states/log/summary/轨迹图；**再故意跑一局中途 kill 掉**，outcome 应为 timeout/crashed 并有记录。

**提交**：`git tag v0.1-pass`（及格线达成）。

---

### Step 7：最小 Results 页 + 导出（半天）

**目标**：Results 页表格（seed、结果、耗时、成功件数、重试次数）+ CSV 导出 + "打开该局目录"按钮。

**给 Claude Code 的指令**：

> Results 页：QTableView 显示 query_runs 结果，支持按 seed/outcome 过滤；导出 CSV；双击行打开 runs/<run_id>。写一个 UI 冒烟脚本 `tools/ui_results_smoke.py` 加载假数据截图。

**✅ 验证标准**：能看到前面 1–2 局的记录；导出的 CSV 用 LibreOffice/Excel 能打开；双击能打开归档目录。

**提交**：`git commit -m "results page v1"`

> 到这里，及格线完成：**GUI 实时显示、一键起停、结果落库、可导出**。先做一个 5 分钟录屏存档。

---

## 3. 迭代优化：5 个步骤

| 步骤 | 做什么 | 验证标准 |
|------|--------|---------|
| **Step 8 批量** | Batch 页/CLI：种子队列、串行执行、每局超时 30–40 min、失败重试 1 次、进度与日志尾部、批量中禁用冲突操作 | 用 `--seeds 11-13 --tasks product_001,product_005` 跑 3 局（约 40–60 min），DB 里 3 行、无容器残留、中途停止能回收 |
| **Step 9 回放** | `--replay runs/<id>`：同一套 Live 组件离线加载归档 JSONL，支持时间轴拖动/倍速 | 关掉仿真与容器，仍能完整回放一局；轨迹与时间线正确 |
| **Step 10 UI 增强** | 17 关节曲线（分组、降采样）、雷达点云叠加、相位甘特图、事件流、健康指示灯 | 演示一局，三项数据 100% 来自真实话题；60 分钟长局内存稳定 |
| **Step 11 工程化** | 契约测试（fixtures 字段校验）、端到端冒烟、固定 seed 回归（断言区间）、GitHub Actions/Gitee CI 跑单测 | CI 绿；改坏一个 status 字段名，契约测试必须失败；回归脚本一条命令跑完 |
| **Step 12 文档与演示** | README、架构图、用户手册、测试报告、实验报告（用批量数据出图）、5–8 分钟演示视频 | 一个不了解项目的人照 README 能跑起来；实验报告有 2–3 张由图导出的结论 |

**顺序建议**：8 → 9 → 11 → 10 → 12。把 10（UI 美化）放后面，是因为它最不影响"系统是否成立"。

---

## 4. 和 Claude Code 协作的 8 条经验

1. **先计划后编码**：每个 Step 开头都先说"先读 CLAUDE.md 和相关文件，给我 5–10 行实现计划，不要改代码"，确认方案后再让它动手。
2. **一次只开一个模块**：跨模块改动容易失控。Step 之间用 `/clear` 开新会话，让 CLAUDE.md 携带上下文。
3. **用文件引用**：提问时写 `@core/ros_bridge.py` 或给出绝对路径，比让它自己搜更快。
4. **让它自己验证**：在指令末尾加"写完请运行 X 命令并把输出贴给我"，避免"看起来完成了"。
5. **长仿真用后台**：不要说"等 10 分钟"，让它用后台命令 + 轮询日志条件（例如等 `task published`、等 `phase=done`）。
6. **每个功能配测试**：判定、解析、DAO 这类纯逻辑必须有单测；UI 和 docker 编排用冒烟脚本，不要硬做全自动 UI 测试。
7. **禁止改 baseline**：把这条写进 CLAUDE.md；需要参考时让它只读 `/work/wuyuxuan/baseline/...`。
8. **小步提交**：每个 Step 验证通过立刻 commit，出错可回退；里程碑打 tag（`v0.1-pass`、`v0.2-batch`）。

---

## 5. 两个必须记住的坑

- **验证成本**：一次真实短局 5–8 分钟，5 件局 50–70 分钟。所以 Step 1 先录样本、Step 4 用 `--fake` 开发 UI、Step 5–7 一律用 1 件订单。
- **启动顺序**：Client 的任务订阅是 VOLATILE，Server 必须后启动。编排器如果出现"偶发一直等待任务"，先查这里，不是 bug 排查方向搞错。

---

> 附注：家目录中有 `-e`、`--gpus`、`--network` 等文件，像是粘贴 docker 命令时反斜杠断行失败误创建的，确认后可删除。
