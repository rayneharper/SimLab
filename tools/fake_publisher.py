#!/usr/bin/env python3
"""发布模拟话题，用于无 GPU / 无容器的 RosBridge 集成冒烟测试。

不依赖仿真镜像，只验证 SimLab 自身的数据链路。

用法:
    source /opt/ros/humble/setup.bash
    ROS_DOMAIN_ID=99 /usr/bin/python3 tools/fake_publisher.py \
        --duration 15 --silence-after 8
"""

import argparse
import json
import math
import os
import sys
import time

def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Fake simulation topics")
    p.add_argument("--domain", default=None)
    p.add_argument("--duration", type=float, default=20.0)
    p.add_argument("--silence-after", type=float, default=None,
                   help="到该时刻后停止发布（模拟断线）")
    p.add_argument("--node-name", default=None,
                   help="ROS 节点名（默认带 PID 后缀）")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.domain is not None:
        os.environ.setdefault("ROS_DOMAIN_ID", str(args.domain))

    import rclpy
    from rclpy.node import Node
    from rclpy.qos import (DurabilityPolicy, HistoryPolicy, QoSProfile,
                           ReliabilityPolicy)
    from sensor_msgs.msg import JointState, LaserScan
    from std_msgs.msg import String

    rclpy.init()
    # 默认使用唯一节点名，避免连续冒烟时与上一进程的残留端点同名冲突；
    # 测试真实场景时可用 --node-name 固定成与 Client 一致的节点名。
    node = Node(args.node_name or f"simlab_fake_source_{os.getpid()}")

    qos = QoSProfile(depth=10)
    task_qos = QoSProfile(
        depth=1,
        reliability=ReliabilityPolicy.RELIABLE,
        durability=DurabilityPolicy.TRANSIENT_LOCAL,
        history=HistoryPolicy.KEEP_LAST,
    )

    pub_status = node.create_publisher(String, "/diag/status", qos)
    pub_event = node.create_publisher(String, "/diag/event", 100)
    pub_task = node.create_publisher(String, "/supermarket_sorting/task", task_qos)
    pub_map = node.create_publisher(String, "/supermarket_sorting/global_map", 5)
    pub_scan = node.create_publisher(
        LaserScan, "/slamware_ros_sdk_server_node/scan", 5)
    pub_joints = node.create_publisher(JointState, "/joint_states", 10)

    pub_task.publish(String(data=json.dumps({
        "schema_version": 1,
        "run_prefix": "run_fake0001",
        "count": 1,
        "targets": [{"id": "item_run_fake0001_01", "kind": "sanmingzhi"}],
    })))
    pub_map.publish(String(data=json.dumps({
        "A": {"sanmingzhi": [{"id": "p1", "position": [0.0, 3.2, 0.56]},
                             {"id": "p2", "position": [0.2, 3.2, 0.9]}]},
        "B": {"maidong": [{"id": "p3", "position": [0.0, 3.2, 0.56]}]},
    })))

    started = time.monotonic()
    state = {"tick": 0, "events_sent": set()}

    joint_names = [f"j{i}" for i in range(17)]

    def elapsed() -> float:
        return time.monotonic() - started

    def maybe_event(name: str, after_s: float, payload: dict) -> None:
        if elapsed() >= after_s and name not in state["events_sent"]:
            state["events_sent"].add(name)
            pub_event.publish(String(data=json.dumps({"event": name, **payload})))

    def tick() -> None:
        t = elapsed()
        if args.silence_after is not None and t >= args.silence_after:
            return
        if t >= args.duration:
            return

        state["tick"] += 1
        i = state["tick"]

        # 5 Hz status，机器人在半径 1m 的圆上移动
        if i % 2 == 0:
            progress = "1/1" if t >= 6.0 else "0/1"
            phase = "done" if t >= 6.0 else "nav->direct-target"
            pub_status.publish(String(data=json.dumps({
                "phase": phase,
                "phase_id": 14 if phase == "done" else 15,
                "base_x": round(math.cos(t / 3.0), 4),
                "base_y": round(math.sin(t / 3.0), 4),
                "base_yaw_deg": round(math.degrees(t / 3.0) % 360, 2),
                "task_progress": progress,
                "current_kind": "" if phase == "done" else "sanmingzhi",
                "carrying_item": 3.5 <= t < 6.0,
                "drop_detected": False,
                "grasp_retry_count": 0,
                "target_locked": t >= 3.0,
                "ik_fail_count": 0,
                "det_buf_size": 5,
                "slide_meas": 0.2,
                "slide_cmd": 0.2,
                "grip_r_cmd": 1.0,
                "nav_goal": [1.0, 3.0],
                "current_shelf": "A",
                "shelf_sub": "align",
                "deploy_sub": "detect",
                "scan_layer": "mid",
                "avoidance_on": True,
                "cmd_lin": 0.3,
                "cmd_ang": 0.0,
            })))

        # 10 Hz 雷达
        scan = LaserScan()
        scan.header.stamp = node.get_clock().now().to_msg()
        scan.header.frame_id = "laser"
        scan.angle_min = -math.pi
        scan.angle_increment = 2 * math.pi / 180
        scan.range_min = 0.1
        scan.range_max = 10.0
        scan.ranges = [2.0] * 180
        pub_scan.publish(scan)

        # 10 Hz 关节
        js = JointState()
        js.header.stamp = node.get_clock().now().to_msg()
        js.name = joint_names
        js.position = [0.01 * k for k in range(17)]
        pub_joints.publish(js)

        maybe_event("target_locked", 3.0, {"obj_world": [0.0, 3.2, 0.56],
                                           "shelf": "A", "layer": "mid"})
        maybe_event("grasp_success", 4.5, {"kind": "sanmingzhi",
                                           "assigned_xyz": [0.0, 3.2, 0.56],
                                           "assigned_shelf": "A"})
        maybe_event("inventory_removed", 6.0, {"shelf": "A",
                                               "kind": "sanmingzhi",
                                               "removed": 1})

    node.create_timer(0.1, tick)
    print(f"[fake] publishing for {args.duration}s"
          + (f", silence after {args.silence_after}s"
             if args.silence_after is not None else ""), flush=True)
    try:
        while rclpy.ok() and elapsed() < args.duration:
            rclpy.spin_once(node, timeout_sec=0.1)
    finally:
        node.destroy_node()
        rclpy.shutdown()
    print("[fake] done", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
