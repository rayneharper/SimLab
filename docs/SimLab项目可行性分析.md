# SimLab（智慧零售仿真实验编排与观测平台）可行性分析

> 分析对象：`项目描述_简化版.md`（v1.0，2026-10-27）
> 分析日期：2026-10-30
> 依据：宿主环境实测 + 当前运行中的 seed=23 仿真（5 任务、随机障碍）观测数据 + baseline/diag 源码核对

---

## 总体结论

**项目在技术上可行，整体架构（黑盒 Client + 宿主 ROS 桥 + 编排 + UI + SQLite + 批量）是正确的；但文档里有几处假设与环境实测不符，如果不改会在实现阶段直接影响判定与批量流程。** 我按 §12 的开工验证清单实际跑了一遍，并结合当前正在运行的 seed=23 实验做了核对。

---

## 一、§12 开工验证清单的实测结果

| # | 待验证项 | 实测结果 |
|---|---------|---------|
| 1 | `rclpy`、`PyQt5` 可用 | PyQt5 ✅；`rclpy` 需先 `source /opt/ros/humble/setup.bash` 才能 import（裸 `/usr/bin/python3` 不行）。**宿主没有安装 `rmw_cyclonedds_cpp`**，若照检查单设置 `RMW_IMPLEMENTATION=rmw_cyclonedds_cpp`，进程会直接因 dlopen 失败退出 |
| 2 | 宿主机能看到容器话题 | ✅ 默认 RMW（FastRTPS）在 `ROS_DOMAIN_ID=99` 下能看到全部话题，包括 `/diag/status`、`/diag/event`、`/scan`、`/joint_states`、`/supermarket_sorting/*`。宿主与容器的 CycloneDDS 通过 RTPS 互通可用 |
| 3 | 镜像存在 | ✅ `supermarket_sorting:server`(18.7GB)、`challengecup_submit:client`(12.1GB)；且 client 镜像里的 `supermarket_sorting_client.py` 与宿主 baseline **md5 完全一致**，diag 发布代码在镜像内，黑盒前提成立 |
| 4 | headless 可跑批量 | ⚠️ **未验证，且比文档描述的更难**：Server 镜像内有 EGL/OSMesa，但宿主和镜像都没有 Xvfb；更关键的是 Client 感知依赖服务器发布的相机图像，不能简单 `ENABLE_RENDER=0`，headless 必须做**离屏渲染**（`MUJOCO_GL=egl`）。这是全项目最大的未验证项 |
| 5 | `/diag/status` 5Hz、字段齐全 | ✅ 实测 **5.001 Hz**；`phase`、`task_progress`、`base_x/y/yaw`、`current_kind`、`carrying_item`、`drop_detected`、`grasp_retry_count`、`slide_meas`、`grip_r_cmd` 全部存在 |
| 6 | 只重启 Server 是否可行 | 文档结论（必须双端重建）**仍然成立**。另外补充一个更硬的理由：Client 的 `/diag/status` **只有收到任务后才开始发布**（`supermarket_sorting_client.py:2479-2492` 在 `task_received=False` 时直接 return），状态机停在上一局 `DONE` 时无法自证"已就绪" |

---

## 二、必须修正的文档假设（按影响排序）

### 1. 启动顺序与 Ready 条件（会直接导致偶发"永远等不到任务"）

文档 §5「Ready = 收到 task **且** 收到 diag/status」在实现上不可直接用：

- 任务话题的订阅端（Client）是默认 **VOLATILE** QoS（`supermarket_sorting_client.py:929-931`），必须**先订阅、后发布**，否则任务丢失、Client 永远等；
- 但 Client 只有收到任务后才发 `/diag/status`，所以不能用 status 判定 Client 已订阅。

**建议**：

- 编排顺序改为：**起 Client → 用 `/supermarket_sorting/task` 的订阅者就绪（`ros2 topic info -v`）或容器日志出现 `[TaskScheduler] 等待任务下发` 作为门闩 → 再起 Server**；
- 观测桥应在起 Server **之前**启动订阅，并且任务话题用 `TRANSIENT_LOCAL` QoS（Server 端发布者实测就是 RELIABLE + TRANSIENT_LOCAL，晚订阅也能拿到最后一条，`diag/diag_node.py:355-359` 已验证这种写法）。

### 2. `task_progress` 的格式与"单件成功"判定（会算错成功率）

- 正常时是 `"3/5"`，一旦有失败会变成 **`"OK:3 Fail:1 All:5"`**（`supermarket_sorting_client.py:561-570`），文档里 `task_progress == N/N` 的写法会在有失败时永远不成立；
- 更关键：**失败任务也会被标记 `completed=True` 并跳过**（`:552-559`），`task_progress` 会随失败一起递增。所以文档规则"单件成功 = task_progress 递增 + 经历 DEPLOY→…→PLACE 相位序列"是**错的**——失败同样递增，重试还会重复相位序列；
- 正解：订阅 `/diag/event`，用 `grasp_success` / `grasp_failed_empty_gripper` / `drop_detected` / `direct_target_timeout` 做单件与异常判定（这些事件带 `kind`、`assigned_xyz`、`retry`），相位序列只作为辅助。

### 3. 数据接入表遗漏了 `/diag/event`（强烈建议加上）

文档 §5 的接入表只有 status/task/global_map/scan/joint_states。但 Client 实际发布的 `/diag/event` 才是判定与复盘的"真值流"：抓取成功/失败、掉落、任务重排、跳过货架、`optimal_assignment` 等。只靠 5Hz 状态快照去推断这些，会丢边界、增加误判。加上它，判定模块的工作量反而下降。

### 4. 单局时长与超时（影响演示和批量排期）

当前这局（seed=23，5 个任务，随机障碍）实测：

- 任务 05:20:18 下发，开局全集扫描约 **2.5 分钟**（46 件商品）；
- 第 1 件（kouxiangtang）05:25:42 送达，第 2 件（maidong）05:46:31 抓取；
- 约 30 分钟完成约 2 件，按此外推 **5 件单局约 50–70 分钟**，远高于文档"≤10 min、12 min 超时"的假设。

**建议**：演示用 **1–2 件**（注意开局全场扫描无法跳过，最短也要 ~5–8 分钟，现场演示建议用录制回放兜底）；统计批量把超时设到 **30–40 分钟**，10 个 seed 的批量实际是 **8–12 小时**级别，过夜可行但没有余量。若课程要求 10 局，建议降到 6 局或把每局任务数压到 2–3 件，并在报告里写清楚口径。

### 5. 头显/批量：不是"关掉渲染"而是"离屏渲染"

Client 的商品检测订阅 `/head_camera/color/image_raw`，所以 `SUPERMARKET_ENABLE_RENDER=0` 会让整套抓取失效。批量可行的路径只有 `SUPERMARKET_HEADLESS=1 + MUJOCO_GL=egl`（镜像内有 EGL/OSMesa）；Xvfb 两头都没装。**建议把它作为第一天的 spike，跑一个 1 件任务的短局验证**，失败则退化为"用当前 :1 显示串行跑"，批量时间不变但省去方案改动。

### 6. 宿主机 RMW 配置

不要照文档设置 `RMW_IMPLEMENTATION=rmw_cyclonedds_cpp`（宿主未安装）。两个选择：装 `ros-humble-rmw-cyclonedds-cpp`（需 sudo），或让宿主 App 显式使用 FastRTPS（当前实测互通良好）。同时在启动器里固化 `ROS_DOMAIN_ID=99` 和 `source /opt/ros/humble/setup.bash`。

---

## 三、分模块可行性评价

| 模块 | 可行性 | 关键点 |
|------|--------|--------|
| **实验编排** | ✅ 可行 | Compose 支持 host 网络/ipc/GPU/卷；注意：①Server 启动命令里"拷贝 runtime XML 到共享卷"的后台循环必须原样带进 compose；②每局唯一 project 名天然隔离容器名；③就绪门闩见上文；④`docker compose logs` 归档替代 `--rm`；⑤**必须串行**，同一 DDS domain 下并行会话题串线 |
| **遥测/判定** | ✅ 可行 | 5Hz 足够算轨迹/耗时；补上 `/diag/event`；判定用事件而非仅相位；"通信中断"监测要在接单后开始（status 接单前不存在） |
| **UI** | ✅ 可行 | PyQt5 已装；场景几何（A–E 货架、障碍区、配送台、起点）可直接复用 `plot_trajectory.py` 里的常量；雷达点云用 odom/yaw 做机器人系→世界系变换即可；joint_states 高频，回调只存最新值、UI 20–30Hz 拉取 |
| **存储/批量** | ✅ 可行 | 5Hz×3000 行/局数据量微不足道；建议 `telemetry` 主键用 `(run_id, tick)` 或自增 seq，避免浮点 t 碰撞；批量页需禁用会抢占 ROS 的操作 |

补充资源事实：机器是 4×RTX3090，但**另外 3 块被其他用户的 vLLM/ComfyUI 占用**，只剩一块约 10GB 空闲；本局 Server 实测占 ~4GB，YOLO 检测 ~0.5GB。批量只能顺序跑一块卡，且**GPU 竞争会让耗时指标抖动**——固定 seed 回归只能断言"结果/路径区间"，不能断言耗时相等。

---

## 四、与本机既有资产的重复度

`diag/` 目录里的 `diag_node.py`（订阅+落盘）、`analyzer.py`（13 模块统计）、`plot_trajectory.py`（轨迹图）已经实现了本项目"数据沉淀 + 指标 + 可视化"的大半。**建议明确复用**：把 diag 的 JSONL 当作批量实验的原始数据格式和回放素材，新项目只新增"编排 + 实时 UI + SQLite + 批量调度 + 测试"。这既省 2–3 天，也符合文档"不重复造轮子"的定位；在报告里作为"资产复用决策"写反而加分。

---

## 五、更新后的风险表

| 风险 | 实测依据 | 影响 | 对策 |
|------|---------|------|------|
| headless 离屏渲染不可用 | EGL 库在、Xvfb 无、未实测 | 批量方案整体受阻 | 第一天 spike；失败则串行用 X 显示 |
| 启动顺序竞态 | Client 任务订阅是 VOLATILE | 偶发空等/超时误报 | 订阅就绪门闩 + 先起观测桥 |
| 单局过长 | 约 30 min 跑 1.5 件 | 批量/演示排期失控 | 1–2 件短局 + 30–40 min 超时 + 回放兜底 |
| GPU 与他人共享 | 3/4 卡被占，仅 ~10GB 空闲 | 耗时抖动、偶发 OOM | 顺序执行、超时重试、报告中声明口径 |
| 判定口径依赖私有接口 | `task_progress` 双格式、失败也递增 | 成功率统计错误 | 以 `/diag/event` 为主 + 契约测试 + 双格式解析 |
| 固定 seed 不可精确复现 | 控制器按墙钟实时运行 | 回归断言不稳定 | 断言语义指标区间，重复 3 次取分布 |

---

## 六、排期评估

10 个工作日做完整 DoD **偏紧但可行**，前提是第一天就把两个未知数（headless、启动顺序）打掉。建议把原排期重排为：

1. **D1**：环境固化（source/domain/RMW 策略）+ 启动顺序门闩 spike + headless 1 件短局验证；
2. **D2**：ROS Bridge + 事件流接入（status + event + task + scan + joints）；
3. **D3–5**：Compose 编排（起停/就绪/超时/归档/清理）；
4. **D6–7**：Live 页（复用场景几何）；
5. **D8**：判定 + 指标 + SQLite；
6. **D9**：批量页 + 统计 + 导出；
7. **D10**：测试（契约/冒烟/回归）+ 文档 + 演示脚本。

最大的排期风险不是编码，而是"跑一局 50 分钟"——所有集成测试都要用 1–2 件的短订单。

---

## 七、建议直接改写的几处验收/口径

1. Ready 条件改为"Client 已订阅任务"而非"已收到 status"；
2. 单局成功 = `done` **且** `OK == All`（解析 `OK:x Fail:y All:n` 与 `k/n` 两种格式）；
3. 单件成功/异常改由 `/diag/event` 判定；
4. 超时默认 30 min（可配置），演示订单 1–2 件；
5. 回归测试断言"结果与路径长度区间"，不做耗时精确相等；
6. 数据层优先复用 `diag_runs/` 格式，SQLite 做聚合索引。

按这些修正后，这个项目的核心交付物（可执行上位机、自动化一局生命周期、SQLite 压测数据）都在当前环境中具备清晰、可验证的实现路径。
