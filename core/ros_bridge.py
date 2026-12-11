"""ROS2 -> SimLab 数据桥。

后台线程运行 rclpy，把多话题、高频、异步的数据整理成**线程安全的不可变快照**，
供 GUI（QTimer 拉取）、判定器、CLI 复用。

设计约束：
- 导入本模块不依赖 rclpy / PyQt（rclpy 仅在 start() 时延迟导入），
  因此解析与派生逻辑可以在无 ROS 环境下单测。
- 回调只写锁内的状态，绝不操作界面。
- 高频话题（雷达、关节）只保留最新值；历史只保留轨迹与事件。
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

LOGGER = logging.getLogger("simlab.ros_bridge")

# ---- 话题 ----
STATUS_TOPIC = "/diag/status"
EVENT_TOPIC = "/diag/event"
TASK_TOPIC = "/supermarket_sorting/task"
GLOBAL_MAP_TOPIC = "/supermarket_sorting/global_map"
SCAN_TOPIC = "/slamware_ros_sdk_server_node/scan"
JOINT_TOPIC = "/joint_states"

# ---- 默认参数 ----
STATUS_TIMEOUT_S = 2.0       # 超过该时长未收到 status 视为断线
TRAJ_MIN_DIST_M = 0.03       # 轨迹点最小间距，过滤静止抖动
TRAJ_MAX_POINTS = 20000
EVENT_BUFFER = 2000
SCAN_MAX_POINTS = 720

_EVENT_META_KEYS = {"event", "type", "t", "tick"}


# ============================================================
# 纯解析函数（可在无 ROS 环境单测）
# ============================================================
def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_opt_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_opt_point2(value: Any) -> Optional[tuple[float, float]]:
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        try:
            return (float(value[0]), float(value[1]))
        except (TypeError, ValueError):
            return None
    return None


@dataclass(frozen=True)
class StatusView:
    """`/diag/status` 的解析结果（常用字段 + 原始字典）。"""

    phase: str = ""
    phase_id: int = -1
    base_x: float = 0.0
    base_y: float = 0.0
    base_yaw_deg: float = 0.0
    task_progress: str = ""
    current_kind: str = ""
    carrying_item: bool = False
    drop_detected: bool = False
    grasp_retry_count: int = 0
    target_locked: bool = False
    ik_fail_count: int = 0
    det_buf_size: int = 0
    slide_meas: float = 0.0
    slide_cmd: float = 0.0
    grip_r_cmd: float = 0.0
    nav_goal: Optional[tuple[float, float]] = None
    current_shelf: str = ""
    shelf_sub: str = ""
    deploy_sub: str = ""
    scan_layer: str = ""
    avoidance_on: bool = False
    cmd_lin: float = 0.0
    cmd_ang: float = 0.0
    raw: Mapping[str, Any] = field(default_factory=dict, compare=False, repr=False)


@dataclass(frozen=True)
class EventRecord:
    """一条 `/diag/event` 事件（按接收顺序编号）。"""

    seq: int
    type: str
    t: Optional[float]
    tick: Optional[int]
    data: Mapping[str, Any]
    rx_mono: float


@dataclass(frozen=True)
class TaskTarget:
    id: str
    kind: str


@dataclass(frozen=True)
class TaskInfo:
    """本局订单（`/supermarket_sorting/task`）。"""

    schema_version: int = 1
    run_prefix: str = ""
    count: int = 0
    targets: tuple[TaskTarget, ...] = ()


@dataclass(frozen=True)
class GlobalMapInfo:
    """全局盘点结果（`/supermarket_sorting/global_map`）。"""

    per_shelf: Mapping[str, int]
    total: int
    inventory: Mapping[str, Any]


@dataclass(frozen=True)
class Snapshot:
    """某一时刻的完整只读视图；UI / 判定 / CLI 的唯一读取入口。"""

    connected: bool
    waiting_task: bool
    has_status_ever: bool
    last_status_age: Optional[float]
    status: Optional[StatusView]
    task: Optional[TaskInfo]
    global_map: Optional[GlobalMapInfo]
    events: tuple[EventRecord, ...]
    trajectory: tuple[tuple[float, float], ...]
    scan_points: tuple[tuple[float, float], ...]
    joints: Mapping[str, float]
    status_count: int
    event_count: int
    error_count: int
    last_error: Optional[str]


def parse_status(payload: str) -> StatusView:
    """解析 `/diag/status` 的 JSON 字符串。"""
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("status payload is not a JSON object")
    return StatusView(
        phase=str(data.get("phase", "")),
        phase_id=_as_int(data.get("phase_id"), -1),
        base_x=_as_float(data.get("base_x")),
        base_y=_as_float(data.get("base_y")),
        base_yaw_deg=_as_float(data.get("base_yaw_deg")),
        task_progress=str(data.get("task_progress", "")),
        current_kind=str(data.get("current_kind", "")),
        carrying_item=bool(data.get("carrying_item", False)),
        drop_detected=bool(data.get("drop_detected", False)),
        grasp_retry_count=_as_int(data.get("grasp_retry_count")),
        target_locked=bool(data.get("target_locked", False)),
        ik_fail_count=_as_int(data.get("ik_fail_count")),
        det_buf_size=_as_int(data.get("det_buf_size")),
        slide_meas=_as_float(data.get("slide_meas")),
        slide_cmd=_as_float(data.get("slide_cmd")),
        grip_r_cmd=_as_float(data.get("grip_r_cmd")),
        nav_goal=_as_opt_point2(data.get("nav_goal")),
        current_shelf=str(data.get("current_shelf", "")),
        shelf_sub=str(data.get("shelf_sub", "")),
        deploy_sub=str(data.get("deploy_sub", "")),
        scan_layer=str(data.get("scan_layer", "")),
        avoidance_on=bool(data.get("avoidance_on", False)),
        cmd_lin=_as_float(data.get("cmd_lin")),
        cmd_ang=_as_float(data.get("cmd_ang")),
        raw=data,
    )


def parse_event(payload: str) -> dict[str, Any]:
    """解析 `/diag/event`，返回 {type, t, tick, data}。"""
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("event payload is not a JSON object")
    etype = data.get("event") or data.get("type") or ""
    return {
        "type": str(etype),
        "t": _as_opt_float(data.get("t")),
        "tick": _as_int(data["tick"]) if data.get("tick") is not None else None,
        "data": {k: v for k, v in data.items() if k not in _EVENT_META_KEYS},
    }


def parse_task(payload: str) -> TaskInfo:
    """解析 `/supermarket_sorting/task`。"""
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("task payload is not a JSON object")
    targets = tuple(
        TaskTarget(str(t.get("id", "")), str(t.get("kind", "")))
        for t in (data.get("targets") or [])
        if isinstance(t, dict)
    )
    return TaskInfo(
        schema_version=_as_int(data.get("schema_version"), 1),
        run_prefix=str(data.get("run_prefix", "")),
        count=_as_int(data.get("count"), len(targets)),
        targets=targets,
    )


def parse_global_map(payload: str) -> GlobalMapInfo:
    """解析 `/supermarket_sorting/global_map`（shelf -> kind -> [items]）。"""
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("global_map payload is not a JSON object")
    per_shelf: dict[str, int] = {}
    total = 0
    for shelf, kinds in data.items():
        n = 0
        if isinstance(kinds, dict):
            for items in kinds.values():
                if isinstance(items, (list, tuple)):
                    n += len(items)
        per_shelf[str(shelf)] = n
        total += n
    return GlobalMapInfo(per_shelf=per_shelf, total=total, inventory=data)


def append_trajectory(
    points: tuple[tuple[float, float], ...],
    x: float,
    y: float,
    min_dist: float = TRAJ_MIN_DIST_M,
    max_points: int = TRAJ_MAX_POINTS,
) -> tuple[tuple[float, float], ...]:
    """在轨迹末尾追加点；过近的点会被丢弃，长度超过上限时保留最新的部分。"""
    if not math.isfinite(x) or not math.isfinite(y):
        return points
    if points:
        lx, ly = points[-1]
        if math.hypot(x - lx, y - ly) < min_dist:
            return points
    new = points + ((x, y),)
    if len(new) > max_points:
        new = new[-max_points:]
    return new


def scan_points_world(
    scan: Any,
    base_x: float,
    base_y: float,
    yaw_rad: float,
    max_points: int = SCAN_MAX_POINTS,
) -> tuple[tuple[float, float], ...]:
    """把 LaserScan 的极坐标点转换到世界坐标（机器人系 -> 世界系）。"""
    ranges = list(getattr(scan, "ranges", []) or [])
    if not ranges:
        return ()
    angle_min = _as_float(getattr(scan, "angle_min", 0.0))
    angle_inc = _as_float(getattr(scan, "angle_increment", 0.0))
    range_min = _as_float(getattr(scan, "range_min", 0.0))
    range_max = _as_float(getattr(scan, "range_max", float("inf")), float("inf"))
    step = max(1, len(ranges) // max_points)

    cos_yaw, sin_yaw = math.cos(yaw_rad), math.sin(yaw_rad)
    points: list[tuple[float, float]] = []
    for i in range(0, len(ranges), step):
        r = _as_float(ranges[i], float("nan"))
        if not math.isfinite(r) or r < range_min or r > range_max:
            continue
        angle = angle_min + i * angle_inc
        lx, ly = r * math.cos(angle), r * math.sin(angle)
        points.append((base_x + lx * cos_yaw - ly * sin_yaw,
                       base_y + lx * sin_yaw + ly * cos_yaw))
    return tuple(points)


def joint_positions(names: Any, positions: Any) -> dict[str, float]:
    """JointState 的 names/positions -> {name: position}。"""
    if not names:
        return {}
    return {str(n): _as_float(p)
            for n, p in zip(names, positions or [])
            if math.isfinite(_as_float(p))}


def connection_state(
    now: float,
    last_status_rx: Optional[float],
    task_received: bool,
    timeout: float = STATUS_TIMEOUT_S,
) -> tuple[bool, bool]:
    """返回 (connected, waiting_task)。

    - 最近 timeout 内收到 status → 已连接；
    - 否则若还没收到过任务 → 等待任务下发（status 只有接单后才发布）；
    - 否则 → 已断开。
    """
    if last_status_rx is not None and (now - last_status_rx) <= timeout:
        return True, False
    return False, not task_received


# ============================================================
# Bridge
# ============================================================
class RosBridge:
    """后台订阅 ROS 话题并维护线程安全快照。"""

    def __init__(
        self,
        domain_id: Optional[str] = None,
        status_timeout_s: float = STATUS_TIMEOUT_S,
        node_name: str = "simlab_bridge",
    ) -> None:
        if domain_id is not None and "ROS_DOMAIN_ID" not in os.environ:
            os.environ["ROS_DOMAIN_ID"] = str(domain_id)
        self.domain_id = os.environ.get("ROS_DOMAIN_ID")
        self.status_timeout_s = status_timeout_s
        self.node_name = node_name

        self._lock = threading.Lock()
        self._status: Optional[StatusView] = None
        self._status_rx: Optional[float] = None
        self._status_count = 0
        self._task: Optional[TaskInfo] = None
        self._task_rx: Optional[float] = None
        self._global_map: Optional[GlobalMapInfo] = None
        self._events: deque[EventRecord] = deque(maxlen=EVENT_BUFFER)
        self._event_seq = 0
        self._trajectory: tuple[tuple[float, float], ...] = ()
        self._scan: tuple[tuple[float, float], ...] = ()
        self._joints: dict[str, float] = {}
        self._error_count = 0
        self._last_error: Optional[str] = None

        self._node = None
        self._executor = None
        self._thread: Optional[threading.Thread] = None
        self._owns_context = False
        self._started = False

    # ---------------- 生命周期 ----------------
    @property
    def started(self) -> bool:
        return self._started

    def reset(self) -> None:
        """清空上一局的状态/任务/事件/轨迹（桥跨局复用时调用）。

        仅清内存，不动订阅；调用时机为本局 Starting 之后、新数据到达之前。
        """
        with self._lock:
            self._status = None
            self._status_rx = None
            self._status_count = 0
            self._task = None
            self._task_rx = None
            self._global_map = None
            self._events.clear()
            self._event_seq = 0
            self._trajectory = ()
            self._scan = ()
            self._joints = {}
            self._error_count = 0
            self._last_error = None

    def start(self) -> None:
        if self._started:
            return
        import rclpy
        from rclpy.executors import SingleThreadedExecutor

        if not rclpy.ok():
            rclpy.init(args=None)
            self._owns_context = True

        self._node = _create_node(self)
        self._executor = SingleThreadedExecutor()
        self._executor.add_node(self._node)
        self._thread = threading.Thread(
            target=self._spin, name="simlab-ros-bridge", daemon=True)
        self._started = True
        self._thread.start()
        LOGGER.info("RosBridge started (domain=%s)", self.domain_id)

    def _spin(self) -> None:
        try:
            self._executor.spin()
        except Exception as exc:  # pragma: no cover - 运行时异常
            self._record_error("spin", exc)

    def stop(self) -> None:
        if self._executor is not None:
            try:
                self._executor.shutdown()
            except Exception:  # pragma: no cover
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        if self._node is not None:
            try:
                self._node.destroy_node()
            except Exception:  # pragma: no cover
                pass
        if self._owns_context:
            import rclpy
            if rclpy.ok():
                rclpy.shutdown()
        self._node = None
        self._executor = None
        self._thread = None
        self._started = False
        LOGGER.info("RosBridge stopped")

    # ---------------- 回调 ----------------
    def _record_error(self, where: str, exc: Exception) -> None:
        msg = f"{where}: {exc!r}"
        LOGGER.warning("RosBridge error: %s", msg)
        with self._lock:
            self._error_count += 1
            self._last_error = msg

    def _on_status(self, payload: str) -> None:
        try:
            view = parse_status(payload)
        except Exception as exc:
            self._record_error("status", exc)
            return
        now = time.monotonic()
        with self._lock:
            self._status = view
            self._status_rx = now
            self._status_count += 1
            self._trajectory = append_trajectory(
                self._trajectory, view.base_x, view.base_y)

    def _on_event(self, payload: str) -> None:
        try:
            parsed = parse_event(payload)
        except Exception as exc:
            self._record_error("event", exc)
            return
        now = time.monotonic()
        with self._lock:
            self._event_seq += 1
            self._events.append(EventRecord(
                seq=self._event_seq,
                type=parsed["type"],
                t=parsed["t"],
                tick=parsed["tick"],
                data=parsed["data"],
                rx_mono=now,
            ))

    def _on_task(self, payload: str) -> None:
        try:
            task = parse_task(payload)
        except Exception as exc:
            self._record_error("task", exc)
            return
        with self._lock:
            self._task = task
            self._task_rx = time.monotonic()

    def _on_global_map(self, payload: str) -> None:
        try:
            gmap = parse_global_map(payload)
        except Exception as exc:
            self._record_error("global_map", exc)
            return
        with self._lock:
            self._global_map = gmap

    def _on_scan(self, msg: Any) -> None:
        with self._lock:
            status = self._status
            base = ((status.base_x, status.base_y,
                     math.radians(status.base_yaw_deg))
                    if status is not None else None)
        if base is None:
            return
        try:
            points = scan_points_world(msg, *base)
        except Exception as exc:
            self._record_error("scan", exc)
            return
        with self._lock:
            self._scan = points

    def _on_joints(self, msg: Any) -> None:
        try:
            joints = joint_positions(getattr(msg, "name", []),
                                     getattr(msg, "position", []))
        except Exception as exc:
            self._record_error("joints", exc)
            return
        with self._lock:
            self._joints = joints

    # ---------------- 读取 ----------------
    def snapshot(self) -> Snapshot:
        now = time.monotonic()
        with self._lock:
            age = None if self._status_rx is None else now - self._status_rx
            connected, waiting = connection_state(
                now, self._status_rx, self._task is not None,
                self.status_timeout_s)
            return Snapshot(
                connected=connected,
                waiting_task=waiting,
                has_status_ever=self._status is not None,
                last_status_age=age,
                status=self._status,
                task=self._task,
                global_map=self._global_map,
                events=tuple(self._events),
                trajectory=self._trajectory,
                scan_points=self._scan,
                joints=dict(self._joints),
                status_count=self._status_count,
                event_count=self._event_seq,
                error_count=self._error_count,
                last_error=self._last_error,
            )

    def events_since(self, seq: int) -> tuple[EventRecord, ...]:
        """返回序号大于 seq 的事件（供判定器增量消费）。"""
        with self._lock:
            return tuple(e for e in self._events if e.seq > seq)


def _create_node(bridge: RosBridge):
    """延迟导入 rclpy 并创建订阅节点。"""
    from rclpy.node import Node
    from rclpy.qos import (DurabilityPolicy, HistoryPolicy, QoSProfile,
                           ReliabilityPolicy)
    from sensor_msgs.msg import JointState, LaserScan
    from std_msgs.msg import String

    task_qos = QoSProfile(
        depth=1,
        reliability=ReliabilityPolicy.RELIABLE,
        durability=DurabilityPolicy.TRANSIENT_LOCAL,
        history=HistoryPolicy.KEEP_LAST,
    )

    class _BridgeNode(Node):
        def __init__(self) -> None:
            super().__init__(bridge.node_name)
            self.create_subscription(
                String, STATUS_TOPIC,
                lambda m: bridge._on_status(m.data), 10)
            self.create_subscription(
                String, EVENT_TOPIC,
                lambda m: bridge._on_event(m.data), 100)
            self.create_subscription(
                String, TASK_TOPIC,
                lambda m: bridge._on_task(m.data), task_qos)
            self.create_subscription(
                String, GLOBAL_MAP_TOPIC,
                lambda m: bridge._on_global_map(m.data), 5)
            self.create_subscription(
                LaserScan, SCAN_TOPIC, bridge._on_scan, 5)
            self.create_subscription(
                JointState, JOINT_TOPIC, bridge._on_joints, 10)

    return _BridgeNode()
