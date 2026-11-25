"""RosBridge 解析与派生逻辑测试（不依赖 ROS / 仿真）。"""

import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.ros_bridge import (
    RosBridge,
    append_trajectory,
    connection_state,
    joint_positions,
    parse_event,
    parse_global_map,
    parse_status,
    parse_task,
    scan_points_world,
)

FIXTURES = Path(__file__).parent / "fixtures"


def read_jsonl(name: str) -> list[str]:
    return [line for line in (FIXTURES / name).read_text(
        encoding="utf-8").splitlines() if line.strip()]


# ---------------- 样本解析 ----------------
def test_parse_all_status_samples():
    views = [parse_status(line) for line in read_jsonl("status.jsonl")]
    assert len(views) > 100
    assert views[0].phase == "global-nav->shelf"
    assert views[-1].phase == "done"
    assert views[0].task_progress == "0/1"
    assert views[-1].task_progress == "1/1"
    assert all(view.phase for view in views)
    assert isinstance(views[-1].raw, dict)


def test_parse_events_samples():
    records = [parse_event(line) for line in read_jsonl("event.jsonl")]
    types = [r["type"] for r in records]
    assert "grasp_success" in types
    assert types.count("grasp_success") == 1
    grasp = next(r for r in records if r["type"] == "grasp_success")
    assert grasp["data"]["kind"] == "sanmingzhi"
    # 原始 /diag/event 消息不带时间戳（诊断节点落盘时才补 t/tick），
    # 因此这里 t/tick 为 None，接收时间由桥的 rx_mono 提供。
    assert grasp["t"] is None
    assert grasp["tick"] is None


def test_parse_task_sample():
    task = parse_task(read_jsonl("task.jsonl")[0])
    assert task.count == 1
    assert task.targets[0].kind == "sanmingzhi"
    assert task.targets[0].id.startswith("item_")


def test_parse_global_map_sample():
    gmap = parse_global_map(read_jsonl("global_map.jsonl")[0])
    assert set(gmap.per_shelf) == {"A", "B", "C", "D", "E"}
    assert gmap.total == 45


def test_malformed_payload_raises():
    with pytest.raises(ValueError):
        parse_status("[1, 2, 3]")
    with pytest.raises(ValueError):
        parse_event("not-json")


def test_status_defaults_for_missing_fields():
    view = parse_status('{"phase": "x"}')
    assert view.phase == "x"
    assert view.base_x == 0.0
    assert view.nav_goal is None
    assert view.carrying_item is False


# ---------------- 派生逻辑 ----------------
def test_append_trajectory_dedup_and_cap():
    traj = ()
    traj = append_trajectory(traj, 0.0, 0.0)
    traj = append_trajectory(traj, 0.01, 0.0)      # 太近，丢弃
    traj = append_trajectory(traj, 0.05, 0.0)      # 保留
    assert len(traj) == 2

    capped = ()
    for i in range(5):
        capped = append_trajectory(capped, float(i), 0.0, max_points=3)
    assert len(capped) == 3
    assert capped[-1] == (4.0, 0.0)


def test_append_trajectory_ignores_nan():
    traj = append_trajectory((), float("nan"), 1.0)
    assert traj == ()


def test_scan_points_world():
    scan = SimpleNamespace(
        angle_min=0.0,
        angle_increment=math.pi / 2,
        ranges=[1.0, 1.0, 1.0, 1.0],
        range_min=0.1,
        range_max=10.0,
    )
    points = scan_points_world(scan, 1.0, 2.0, 0.0)
    expected = ((2.0, 2.0), (1.0, 3.0), (0.0, 2.0), (1.0, 1.0))
    assert len(points) == len(expected)
    for got, exp in zip(points, expected):
        assert got == pytest.approx(exp)


def test_scan_points_world_skips_invalid_ranges():
    scan = SimpleNamespace(
        angle_min=0.0, angle_increment=1.0,
        ranges=[0.0, float("nan"), 99.0, 1.0],
        range_min=0.1, range_max=10.0,
    )
    points = scan_points_world(scan, 0.0, 0.0, 0.0)
    assert len(points) == 1


def test_joint_positions():
    joints = joint_positions(["a", "b", "c"], [1.0, float("nan"), 3.0])
    assert joints == {"a": 1.0, "c": 3.0}


def test_connection_state():
    assert connection_state(100.0, 99.0, task_received=True) == (True, False)
    assert connection_state(100.0, 90.0, task_received=True) == (False, False)
    assert connection_state(100.0, None, task_received=False) == (False, True)
    assert connection_state(100.0, 99.5, task_received=False) == (True, False)


# ---------------- Bridge 存储（不启动 rclpy） ----------------
def test_bridge_store_without_ros():
    bridge = RosBridge(domain_id="99")
    bridge._on_task(read_jsonl("task.jsonl")[0])
    bridge._on_status(read_jsonl("status.jsonl")[-1])
    bridge._on_event(read_jsonl("event.jsonl")[0])
    bridge._on_global_map(read_jsonl("global_map.jsonl")[0])

    snap = bridge.snapshot()
    assert snap.connected is True
    assert snap.waiting_task is False
    assert snap.task is not None and snap.task.count == 1
    assert snap.status is not None and snap.status.phase == "done"
    assert snap.event_count == 1
    assert len(snap.trajectory) == 1
    assert snap.global_map is not None and snap.global_map.total == 45
    assert len(bridge.events_since(0)) == 1
    assert bridge.events_since(1) == ()
