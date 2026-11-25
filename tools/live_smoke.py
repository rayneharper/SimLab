#!/usr/bin/env python3
"""真实仿真联调冒烟：连接 ROS，驱动 Live 页，打印状态并定时截图。

前提（在调用方 shell 中）：
    source /opt/ros/humble/setup.bash
    export ROS_DOMAIN_ID=99
    unset RMW_IMPLEMENTATION

用法：
    QT_QPA_PLATFORM=offscreen /usr/bin/python3 tools/live_smoke.py \
        --out-dir /tmp/simlab_live --interval 10 --shot-every 60

行为：
- 先启动 RosBridge（在 Server 发布任务前就订阅），收到首条 status 后创建窗口；
- 每 `--interval` 秒打印摘要，每 `--shot-every` 秒 + 首帧/done/断线时截图；
- 看到 phase=done 后继续观察，若 status 停止（断线）则记录并退出；
- 超过 `--wait-timeout` 无 status 或 `--max-duration` 仍未 done 则失败退出。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _safe(text: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z_.-]+", "_", text).strip("_")
    return (cleaned[:48] or "phase")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="SimLab 实时联调冒烟")
    parser.add_argument("--out-dir", default="/tmp/simlab_live")
    parser.add_argument("--domain-id", default="99")
    parser.add_argument("--interval", type=float, default=10.0)
    parser.add_argument("--shot-every", type=float, default=60.0)
    parser.add_argument("--wait-timeout", type=float, default=600.0)
    parser.add_argument("--after-done", type=float, default=120.0)
    parser.add_argument("--max-duration", type=float, default=1500.0)
    parser.add_argument("--xml", default=None)
    args = parser.parse_args(argv)

    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import QApplication

    from core.ros_bridge import RosBridge
    from ui.main_window import MainWindow
    from ui.scene import DEFAULT_RUNTIME_XML

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    app = QApplication(sys.argv[:1])
    bridge = RosBridge(domain_id=args.domain_id)
    bridge.start()

    state = {
        "window": None,
        "t_start": time.monotonic(),
        "first_status": None,
        "last_print": 0.0,
        "last_shot": 0.0,
        "done_at": None,
        "disconnected_at": None,
        "last_status_count": 0,
        "last_rate_t": None,
        "shots": [],
        "phases": [],
        "finished": False,
        "exit_code": 0,
        "reason": "",
        "last_snapshot": None,
    }

    def summary_text(snap, now: float) -> str:
        status = snap.status
        elapsed = 0.0 if state["first_status"] is None else now - state["first_status"]
        rate = 0.0
        if state["last_rate_t"] is not None:
            dt = now - state["last_rate_t"]
            if dt > 0:
                rate = (snap.status_count - state["last_status_count"]) / dt
        state["last_rate_t"] = now
        state["last_status_count"] = snap.status_count
        phase = status.phase if status else "-"
        progress = status.task_progress if status else "-"
        kind = status.current_kind if status else "-"
        conn = "connected" if snap.connected else (
            "waiting_task" if snap.waiting_task else "disconnected")
        task_count = snap.task.count if snap.task else 0
        return (f"[summary] t={elapsed:7.1f}s conn={conn} phase={phase} "
                f"progress={progress} kind={kind} status={snap.status_count} "
                f"rate={rate:4.1f}Hz traj={len(snap.trajectory)} "
                f"events={snap.event_count} tasks={task_count} "
                f"errors={snap.error_count}")

    def take_shot(snap, tag: str) -> None:
        window = state["window"]
        if window is None:
            return
        path = out_dir / f"{len(state['shots']) + 1:02d}_{_safe(tag)}.png"
        saved = window.grab().save(str(path))
        state["shots"].append(str(path))
        print(f"[shot] {path} saved={saved} phase="
              f"{snap.status.phase if snap.status else '-'}", flush=True)

    def finish(code: int, reason: str) -> None:
        if state["finished"]:
            return
        state["finished"] = True
        state["exit_code"] = code
        state["reason"] = reason
        snap = state["last_snapshot"] or bridge.snapshot()
        take_shot(snap, f"final_{reason}")
        now = time.monotonic()
        summary = {
            "reason": reason,
            "connected": snap.connected,
            "phase": snap.status.phase if snap.status else None,
            "progress": snap.status.task_progress if snap.status else None,
            "status_count": snap.status_count,
            "event_count": snap.event_count,
            "trajectory_points": len(snap.trajectory),
            "task_count": snap.task.count if snap.task else None,
            "global_map_total": (snap.global_map.total
                                 if snap.global_map else None),
            "error_count": snap.error_count,
            "last_error": snap.last_error,
            "elapsed_s": (None if state["first_status"] is None
                          else round(now - state["first_status"], 1)),
            "done_after_s": (None if state["done_at"] is None
                             else round(state["done_at"] - state["first_status"], 1)),
            "disconnect_after_done_s": (
                None if state["disconnected_at"] is None
                else round(state["disconnected_at"] - state["done_at"], 1)),
            "phases_seen": state["phases"],
            "screenshots": state["shots"],
        }
        (out_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[finish] reason={reason} summary={out_dir / 'summary.json'}",
              flush=True)
        print(json.dumps(summary, ensure_ascii=False), flush=True)
        if state["window"] is not None:
            state["window"].close()
        QTimer.singleShot(200, app.quit)

    def tick() -> None:
        if state["finished"]:
            return
        snap = bridge.snapshot()
        state["last_snapshot"] = snap
        now = time.monotonic()

        if state["first_status"] is None and snap.status is not None:
            state["first_status"] = now
            state["last_shot"] = now
            xml_path = args.xml
            if xml_path is None:
                xml_path = DEFAULT_RUNTIME_XML if os.path.exists(
                    DEFAULT_RUNTIME_XML) else None
            window = MainWindow(
                bridge, xml_path=xml_path, mode_label="实时")
            window.resize(1180, 820)
            window.show()
            state["window"] = window
            print(f"[ui] window created (xml={xml_path})", flush=True)
            take_shot(snap, "first")

        elapsed_since_start = now - state["t_start"]
        if state["first_status"] is None:
            if elapsed_since_start > args.wait_timeout:
                print(f"[error] no /diag/status within {args.wait_timeout:.0f}s",
                      flush=True)
                finish(3, "no-status-timeout")
            return

        if elapsed_since_start > args.max_duration:
            finish(4, "max-duration")
            return

        status = snap.status
        if status is not None and status.phase:
            if not state["phases"] or state["phases"][-1] != status.phase:
                state["phases"].append(status.phase)
                take_shot(snap, status.phase)
                print(f"[phase] {status.phase}", flush=True)

        if now - state["last_print"] >= args.interval:
            state["last_print"] = now
            print(summary_text(snap, now), flush=True)

        if now - state["last_shot"] >= args.shot_every:
            state["last_shot"] = now
            take_shot(snap, "periodic")

        if status is not None and status.phase == "done":
            if state["done_at"] is None:
                state["done_at"] = now
                take_shot(snap, "done")
                print(f"[done] phase=done progress={status.task_progress} "
                      f"events={snap.event_count}", flush=True)
            if not snap.connected:
                if state["disconnected_at"] is None:
                    state["disconnected_at"] = now
                    print(f"[disconnect] status stopped "
                          f"{now - state['done_at']:.1f}s after done", flush=True)
                    take_shot(snap, "disconnect")
                    finish(0, "disconnect-after-done")
                    return
            if now - state["done_at"] > args.after_done:
                finish(0, "after-done-timeout")

    timer = QTimer()
    timer.setInterval(500)
    timer.timeout.connect(tick)
    timer.start()
    app.exec_()

    bridge.stop()
    return state["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
