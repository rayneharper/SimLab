#!/usr/bin/env python3
"""采集仿真接口契约样本。

订阅被测系统发布的 JSON 话题，把每条消息的原始 payload 逐行写入
tests/fixtures/<topic>.jsonl，供离线开发（--fake）、判定单元测试和契约测试使用。

用法（宿主，需先 source ROS2）:
    source /opt/ros/humble/setup.bash
    ROS_DOMAIN_ID=99 /usr/bin/python3 tools/capture_samples.py \
        --out tests/fixtures --duration 900 --stop-on-done
"""

import argparse
import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

TOPICS = {
    "status": "/diag/status",
    "event": "/diag/event",
    "vfh": "/diag/vfh",
    "nav": "/diag/nav",
    "task": "/supermarket_sorting/task",
    "global_map": "/supermarket_sorting/global_map",
}


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Capture raw contract samples")
    p.add_argument("--out", default="tests/fixtures", help="output directory")
    p.add_argument("--duration", type=float, default=60.0,
                   help="max capture seconds (default 60)")
    p.add_argument("--stop-on-done", action="store_true",
                   help="stop after /diag/status shows phase=done")
    p.add_argument("--done-grace", type=float, default=8.0,
                   help="extra seconds to keep capturing after done")
    p.add_argument("--domain", default=os.environ.get("ROS_DOMAIN_ID", "99"))
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)

    # 必须在 import rclpy 之前设置 domain
    os.environ.setdefault("ROS_DOMAIN_ID", str(args.domain))

    try:
        import rclpy
        from rclpy.node import Node
        from rclpy.qos import (DurabilityPolicy, HistoryPolicy, QoSProfile,
                               ReliabilityPolicy)
        from std_msgs.msg import String
    except ImportError as exc:  # pragma: no cover - 环境问题
        print(f"[capture] 无法导入 ROS2: {exc}\n"
              "请先: source /opt/ros/humble/setup.bash", file=sys.stderr)
        return 2

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    for key in TOPICS:
        (out_dir / f"{key}.jsonl").write_text("", encoding="utf-8")

    rclpy.init()
    node = Node("simlab_capture_samples")

    counts = {key: 0 for key in TOPICS}
    files = {key: open(out_dir / f"{key}.jsonl", "a", encoding="utf-8")
             for key in TOPICS}
    lock = threading.Lock()
    done_at = {"t": None}

    def make_cb(key):
        def cb(msg):
            with lock:
                files[key].write(msg.data.rstrip("\n") + "\n")
                files[key].flush()
                counts[key] += 1
            if key == "status" and args.stop_on_done and done_at["t"] is None:
                try:
                    if json.loads(msg.data).get("phase") == "done":
                        done_at["t"] = time.time()
                except (ValueError, AttributeError):
                    pass
        return cb

    for key, topic in TOPICS.items():
        if key == "task":
            qos = QoSProfile(depth=1,
                             reliability=ReliabilityPolicy.RELIABLE,
                             durability=DurabilityPolicy.TRANSIENT_LOCAL,
                             history=HistoryPolicy.KEEP_LAST)
        else:
            qos = QoSProfile(depth=10)
        node.create_subscription(String, topic, make_cb(key), qos)

    print(f"[capture] topics={len(TOPICS)} out={out_dir} "
          f"duration={args.duration}s domain={os.environ['ROS_DOMAIN_ID']}",
          flush=True)

    started = time.time()
    last_report = started
    stop_reason = "duration"
    try:
        while rclpy.ok():
            rclpy.spin_once(node, timeout_sec=0.1)
            now = time.time()
            if now - last_report >= 10.0:
                last_report = now
                print("[capture] " + " ".join(
                    f"{k}={counts[k]}" for k in TOPICS), flush=True)
            if done_at["t"] is not None and now - done_at["t"] >= args.done_grace:
                stop_reason = "done"
                break
            if now - started >= args.duration:
                break
    except KeyboardInterrupt:
        stop_reason = "interrupted"
    finally:
        for f in files.values():
            f.close()

        manifest = {
            "captured_at": datetime.now().isoformat(timespec="seconds"),
            "duration_s": round(time.time() - started, 2),
            "stop_reason": stop_reason,
            "ros_domain_id": os.environ.get("ROS_DOMAIN_ID"),
            "topics": TOPICS,
            "counts": counts,
            "format": "每行一条消息的原始 JSON payload（String.data）",
        }
        (out_dir / "MANIFEST.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8")

        node.destroy_node()
        rclpy.shutdown()

    print("[capture] finished: "
          + " ".join(f"{k}={counts[k]}" for k in TOPICS)
          + f" reason={stop_reason}", flush=True)
    return 0 if counts["status"] > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
