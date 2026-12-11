"""单局完整执行：编排 + 采集 + 判定 + 落库（供 CLI 冒烟与批量复用）。

把原先 ``tools/episode_smoke.py`` 里的"跑一局"链路抽成可复用函数：

    DoneWatcher（等 phase=done） + Episode（编排） + RosBridge（ClientReady 后启动）
    + Recorder（采集/判定/落库） + Storage

设计约束：
- 数据源 / RosBridge 的生命周期与启动时序在这里统一管理；
- ``Ctrl+C`` 会中断当前局，返回 ``interrupted=True`` 的 ``EpisodeResult``；
- 不碰 GUI；批量（``core/batch.py``）串行调用本函数。
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from core.episode import Episode
from core.recorder import Recorder
from core.ros_bridge import RosBridge
from storage.dao import Storage

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUNS_ROOT = PROJECT_ROOT / "runs"
DEFAULT_DB_PATH = PROJECT_ROOT / "simlab.db"

STATUS_TOPIC = "/diag/status"
RUN_TIMEOUT_S = 40 * 60
READINESS_TIMEOUT_S = 180.0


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


@dataclass
class EpisodeResult:
    """一局的最终结果（已与 judge 的具体类型解耦，方便批量统计与打印）。"""

    run_id: str
    run_dir: Path
    seed: int
    tasks: str
    terminal_state: str            # Episode 终态：Archived / Failed / Aborted
    error: Optional[str]
    outcome: str                   # judge 判定：success/partial/timeout/crashed/aborted/failed
    success_count: int
    failed_count: int
    total_count: int
    duration_s: float
    path_length_m: float
    notes: list[str] = field(default_factory=list)
    items: list[dict] = field(default_factory=list)
    interrupted: bool = False      # True 表示被 Ctrl+C 中断（对应 Aborted）


def run_one_episode(
    *,
    seed: int = 23,
    tasks: str = "product_001",
    gpu_device: int = 0,
    display: str = ":2",
    headless: bool = False,
    run_timeout_s: float = RUN_TIMEOUT_S,
    readiness_timeout_s: float = READINESS_TIMEOUT_S,
    runs_root: str | Path = DEFAULT_RUNS_ROOT,
    db_path: str | Path = DEFAULT_DB_PATH,
    domain_id: int = 99,
    log: Callable[[str], None] = print,
) -> EpisodeResult:
    """跑完整一局并落库；返回结构化结果。``Ctrl+C`` 不抛出，转为 interrupted。"""
    watcher = DoneWatcher(domain_id=domain_id)
    episode = Episode(
        seed=seed,
        tasks=tasks,
        gpu_device=gpu_device,
        display=display,
        headless=headless,
        run_timeout_s=run_timeout_s,
        readiness_timeout_s=readiness_timeout_s,
        runs_root=runs_root,
        finish_condition=watcher.is_done,
    )

    storage = Storage(db_path)
    bridge = RosBridge(domain_id=domain_id)
    bridge_state = {"started": False, "error": None}

    def ensure_bridge_started() -> None:
        if bridge_state["started"] or bridge_state["error"] is not None:
            return
        try:
            bridge.start()
        except Exception as exc:  # rclpy 未 source 等
            bridge_state["error"] = exc
            log(f"RosBridge 启动失败：{exc}")
            return
        bridge_state["started"] = True
        log("RosBridge 已启动（ClientReady 后）")

    recorder = Recorder(
        bridge,
        run_id=episode.run_id,
        run_dir=episode.run_dir,
        storage=storage,
        seed=seed,
        tasks=tasks,
        interval_s=0.1,
    )
    recorder.start()

    started = time.monotonic()

    def on_state(status: Any) -> None:
        elapsed = time.monotonic() - started
        suffix = f"  error={status.error}" if status.error else ""
        log(f"[{elapsed:7.1f}s] {status.state}{suffix}")
        if status.state == "ClientReady":
            ensure_bridge_started()

    episode.on_state_change = on_state

    log(
        f"run_id={episode.run_id} project={episode.project} "
        f"gpu={gpu_device} seed={seed} tasks={tasks} display={display}"
    )

    interrupted = False
    watcher.start()
    try:
        try:
            episode.start()
            episode.wait_terminal(
                timeout_s=run_timeout_s + readiness_timeout_s + 300.0
            )
        except KeyboardInterrupt:
            log("收到 Ctrl+C，请求中止并清理 …")
            interrupted = True
            if not episode.stop():
                log("等待收尾超时，执行兜底清理")
                episode.force_cleanup()

        status = episode.status()
        log(f"final={status.state} error={status.error}")
        log(f"run_dir={episode.run_dir}")

        judgment = recorder.finalize(
            terminal_state=status.state, error=status.error)
        log(
            f"outcome={judgment.outcome} "
            f"success={judgment.success_count}/{judgment.total_count} "
            f"failed={judgment.failed_count} "
            f"path={recorder.path_length_m:.2f}m"
        )
        for item in judgment.items:
            detail = f"  ({'; '.join(item.detail)})" if item.detail else ""
            log(f"  #{item.seq} {item.kind} {item.outcome}{detail}")
        for note in judgment.notes:
            log(f"  note: {note}")
        log(f"summary={episode.run_dir / 'summary.json'}")

        return EpisodeResult(
            run_id=episode.run_id,
            run_dir=episode.run_dir,
            seed=seed,
            tasks=tasks,
            terminal_state=status.state,
            error=status.error,
            outcome=judgment.outcome,
            success_count=judgment.success_count,
            failed_count=judgment.failed_count,
            total_count=judgment.total_count,
            duration_s=recorder.duration_s,
            path_length_m=recorder.path_length_m,
            notes=list(judgment.notes),
            items=[
                {
                    "seq": item.seq,
                    "kind": item.kind,
                    "outcome": item.outcome,
                    "detail": "; ".join(item.detail) if item.detail else "",
                }
                for item in judgment.items
            ],
            interrupted=interrupted,
        )
    finally:
        watcher.stop()
        try:
            bridge.stop()
        finally:
            storage.close()
