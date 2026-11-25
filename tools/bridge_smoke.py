#!/usr/bin/env python3
"""无 GUI 验证 ROS Bridge：每秒打印一次快照。

用法（宿主）:
    source /opt/ros/humble/setup.bash
    ROS_DOMAIN_ID=99 /usr/bin/python3 tools/bridge_smoke.py --duration 60
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.ros_bridge import RosBridge  # noqa: E402


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="RosBridge smoke test")
    p.add_argument("--domain", default=None, help="ROS_DOMAIN_ID（默认读环境变量）")
    p.add_argument("--duration", type=float, default=60.0)
    p.add_argument("--interval", type=float, default=1.0)
    return p.parse_args(argv)


def format_snapshot(snap) -> str:
    st = snap.status
    if st is None:
        head = "status=-"
    else:
        head = (f"phase={st.phase} progress={st.task_progress} "
                f"kind={st.current_kind} base=({st.base_x:.2f},{st.base_y:.2f},"
                f"{st.base_yaw_deg:.0f}deg)")
    task = "-" if snap.task is None else f"{snap.task.count}件"
    age = "-" if snap.last_status_age is None else f"{snap.last_status_age:.2f}s"
    return (f"[bridge] connected={int(snap.connected)} "
            f"waiting={int(snap.waiting_task)} {head} "
            f"task={task} events={snap.event_count} "
            f"traj={len(snap.trajectory)} scan={len(snap.scan_points)} "
            f"joints={len(snap.joints)} age={age}")


def main(argv=None) -> int:
    args = parse_args(argv)
    bridge = RosBridge(domain_id=args.domain)
    bridge.start()

    started = time.time()
    snap = bridge.snapshot()
    try:
        while time.time() - started < args.duration:
            snap = bridge.snapshot()
            print(format_snapshot(snap), flush=True)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("[bridge] interrupted", flush=True)
    finally:
        bridge.stop()

    print(f"[bridge] summary: status={snap.status_count} events={snap.event_count} "
          f"traj={len(snap.trajectory)} scan={len(snap.scan_points)} "
          f"errors={snap.error_count} last_error={snap.last_error}",
          flush=True)
    if snap.status_count == 0:
        print("[bridge] 未收到任何 /diag/status（仿真未运行或未接单）", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
