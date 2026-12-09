"""编排器冒烟：一条命令跑完整一局（Step 5）。

起 Client → 等订阅就绪 → 起 Server → 监控到 `phase=done` → 归档 → 清理容器。

完成信号用独立的 `ros2 topic echo` 子进程观察 /diag/status（只解析，
不判成败）；它与进程内探针互不干扰，也不影响任务话题的订阅计数。

用法（需先 source ROS，且 xhost 已授权）：
    source /opt/ros/humble/setup.bash
    unset RMW_IMPLEMENTATION
    ROS_DOMAIN_ID=99 /usr/bin/python3 tools/episode_smoke.py \
        --gpu 3 --display :2 --seed 23 --tasks product_001
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from core.episode import Episode  # noqa: E402
from core.recorder import Recorder  # noqa: E402
from core.ros_bridge import RosBridge  # noqa: E402
from storage.dao import Storage  # noqa: E402

STATUS_TOPIC = "/diag/status"


class DoneWatcher(threading.Thread):
    """用子进程 `ros2 topic echo --field data` 等待 phase=done。"""

    def __init__(self, topic: str = STATUS_TOPIC, domain_id: int = 99) -> None:
        super().__init__(name="done-watcher", daemon=True)
        self.topic = topic
        self.domain_id = domain_id
        self._done = threading.Event()
        self._stopped = threading.Event()
        self._proc: subprocess.Popen | None = None

    def is_done(self) -> bool:
        return self._done.is_set()

    def run(self) -> None:
        # 话题在接单前不存在；ros2 topic echo 遇到不存在的话题会直接退出，
        # 因此失败后隔几秒重试，直到话题出现或收到停止信号。
        env = {
            **os.environ,
            "ROS_DOMAIN_ID": str(self.domain_id),
            "PYTHONUNBUFFERED": "1",
        }
        warned = False
        while not self._stopped.is_set() and not self._done.is_set():
            try:
                proc = subprocess.Popen(
                    ["ros2", "topic", "echo", self.topic, "--field", "data"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                    env=env,
                )
            except OSError as exc:
                print(f"[watcher] 无法启动 ros2: {exc}", flush=True)
                return
            self._proc = proc
            got_done = False
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    line = line.strip()
                    if not line or line == "---":
                        continue
                    try:
                        payload = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if payload.get("phase") == "done":
                        self._done.set()
                        got_done = True
                        break
            finally:
                if proc.poll() is None:
                    proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            if got_done or self._stopped.is_set():
                return
            if not warned:
                print(f"[watcher] 等待 {self.topic} 出现 …", flush=True)
                warned = True
            self._stopped.wait(2.0)

    def stop(self) -> None:
        self._stopped.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        if self.is_alive():
            self.join(timeout=5)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="SimLab 编排器冒烟（Step 5）")
    parser.add_argument("--seed", type=int, default=23)
    parser.add_argument("--tasks", default="product_001", help="订单 body 名")
    parser.add_argument("--gpu", type=int, default=0, help="Server 使用的 GPU 编号")
    parser.add_argument("--display", default=os.environ.get("DISPLAY", ":2"))
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--timeout", type=float, default=40 * 60, help="Running 超时（秒）")
    parser.add_argument("--readiness-timeout", type=float, default=180.0)
    parser.add_argument("--runs-root", default=str(PROJECT_ROOT / "runs"))
    parser.add_argument("--db", default=str(PROJECT_ROOT / "simlab.db"),
                        help="SQLite 落库路径（默认项目根 simlab.db）")
    return parser.parse_args(argv)


def preflight() -> None:
    missing = [name for name in ("docker", "ros2") if shutil.which(name) is None]
    if missing:
        raise SystemExit(f"缺少命令: {', '.join(missing)}（先 source ROS 并确认 docker 可用）")
    if not os.environ.get("ROS_DOMAIN_ID"):
        print("[warn] ROS_DOMAIN_ID 未设置，容器内部使用 99；建议 export ROS_DOMAIN_ID=99",
              flush=True)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    preflight()

    watcher = DoneWatcher(domain_id=99)
    episode = Episode(
        seed=args.seed,
        tasks=args.tasks,
        gpu_device=args.gpu,
        display=args.display,
        headless=args.headless,
        run_timeout_s=args.timeout,
        readiness_timeout_s=args.readiness_timeout,
        runs_root=args.runs_root,
        finish_condition=watcher.is_done,
    )

    # 采集链路：ClientReady 后再启动 RosBridge，避免本进程的 task 订阅
    # 污染就绪探针（否则探针会把 SimLab 自己当成 Client，Server 提前启动，
    # 而 Client 的 VOLATILE 订阅可能错过任务）。
    storage = Storage(args.db)
    bridge = RosBridge(domain_id=99)
    bridge_state = {"started": False, "error": None}

    def ensure_bridge_started() -> None:
        if bridge_state["started"] or bridge_state["error"] is not None:
            return
        try:
            bridge.start()
        except Exception as exc:  # rclpy 未 source 等
            bridge_state["error"] = exc
            print(f"[smoke] RosBridge 启动失败：{exc}", flush=True)
            return
        bridge_state["started"] = True
        print("[smoke] RosBridge 已启动（ClientReady 后）", flush=True)

    recorder = Recorder(
        bridge,
        run_id=episode.run_id,
        run_dir=episode.run_dir,
        storage=storage,
        seed=args.seed,
        tasks=args.tasks,
        interval_s=0.1,
    )
    recorder.start()

    started = time.monotonic()

    def on_state(status) -> None:
        elapsed = time.monotonic() - started
        suffix = f"  error={status.error}" if status.error else ""
        print(f"[{elapsed:7.1f}s] {status.state}{suffix}", flush=True)
        if status.state == "ClientReady":
            ensure_bridge_started()

    episode.on_state_change = on_state

    print(
        f"[smoke] run_id={episode.run_id} project={episode.project} "
        f"gpu={args.gpu} seed={args.seed} tasks={args.tasks} display={args.display}",
        flush=True,
    )
    print(f"[smoke] db={args.db}", flush=True)
    watcher.start()
    try:
        try:
            episode.start()
            episode.wait_terminal(
                timeout_s=args.timeout + args.readiness_timeout + 300.0
            )
        except KeyboardInterrupt:
            print("[smoke] 收到 Ctrl+C，请求中止并清理 …", flush=True)
            if not episode.stop():
                print("[smoke] 等待收尾超时，执行兜底清理", flush=True)
                episode.force_cleanup()

        status = episode.status()
        print(f"[smoke] final={status.state} error={status.error}", flush=True)
        print(f"[smoke] run_dir={episode.run_dir}", flush=True)

        judgment = recorder.finalize(
            terminal_state=status.state, error=status.error)
        print(
            f"[smoke] outcome={judgment.outcome} "
            f"success={judgment.success_count}/{judgment.total_count} "
            f"failed={judgment.failed_count} "
            f"path={recorder.path_length_m:.2f}m",
            flush=True,
        )
        for item in judgment.items:
            detail = f"  ({'; '.join(item.detail)})" if item.detail else ""
            print(f"[smoke]   #{item.seq} {item.kind} "
                  f"{item.outcome}{detail}", flush=True)
        for note in judgment.notes:
            print(f"[smoke]   note: {note}", flush=True)
        print(f"[smoke] summary={episode.run_dir / 'summary.json'}", flush=True)

        return 0 if status.state == "Archived" else 1
    finally:
        watcher.stop()
        try:
            bridge.stop()
        finally:
            storage.close()


if __name__ == "__main__":
    raise SystemExit(main())
