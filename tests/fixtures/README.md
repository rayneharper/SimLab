# 契约样本（fixtures）

采集时间：2026-10-30 14:08–14:13（本地）
采集环境：seed=23，随机障碍，订单 1 件（`product_001` / sanmingzhi），
`ROS_DOMAIN_ID=99`，宿主默认 RMW（FastRTPS）订阅容器（CycloneDDS）话题。

采集工具：`tools/capture_samples.py`
输出格式：**每行一条消息的原始 JSON payload**（`std_msgs/String.data` 原样写入）。

## 文件说明

| 文件 | 条数 | 说明 |
|------|------|------|
| `status.jsonl` | 1340 | `/diag/status`，覆盖 `global-nav->shelf` → … → `done` 全过程（约 313s，平均 4.3Hz） |
| `event.jsonl` | 36 | `/diag/event`：`detection_batch`、`target_locked`、`ik_success`、`grasp_success`、`inventory_removed` 等 |
| `task.jsonl` | 1 | 本局订单（1 件 sanmingzhi） |
| `task_5items_sample.jsonl` | 1 | 额外样本：上一局 5 件订单（sanmingzhi/kouxiangtang/maidong/pingguo/heweidao） |
| `global_map.jsonl` | 1 | `/supermarket_sorting/global_map`，5 货架共 45 件商品 |
| `vfh.jsonl` / `nav.jsonl` | 0 | 本局未产生对应消息，按需补采 |
| `MANIFEST.json` | — | 采集元信息与整理说明 |

## 本局轨迹概况（可作为判定/回归参考）

- 结果：`task_progress: 0/1 → 1/1`，最终 `phase=done`，`grasp_success` 1 次
- 路径长度约 20.46 m；x ∈ [-1.83, 1.92]，y ∈ [-3.17, 2.77]
- 相位分布（行数）：`global-nav->shelf` 483、`nav->table(SafePt+raise)` 287、
  `global-scan-shelf` 225、`nav->direct-target` 86、`creep-in` 62、`nav->entry(p2p)` 58、
  `place` 49、`done` 41、`retreat` 23、`deploy-arm` 20、`close` 4、`lift` 2

## 使用方式

- UI 离线开发：`python3 main.py --fake`（读取本目录回放）
- 判定单元测试：用 `event.jsonl` 构造成功/失败/超时场景
- 契约测试：校验 `status.jsonl` 首行包含的必需字段与类型

> 注意：`/diag/status` 只在收到任务后发布，因此本目录的 status 样本从任务下发后开始。
