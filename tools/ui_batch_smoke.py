"""批量页离屏冒烟：用假 runner 串行跑几个种子并截图。

不需要 ROS / GPU / 容器；验证批量页装配、进度、结果表与统计文案。

    QT_QPA_PLATFORM=offscreen /usr/bin/python3 tools/ui_batch_smoke.py \
        --out /tmp/simlab_batch.png --seeds 11-13 --tasks product_001
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))


class FakeSource:
    is_replay = False

    def snapshot(self):
        from core.ros_bridge import Snapshot
        return Snapshot(
            connected=False, waiting_task=False, has_status_ever=False,
            last_status_age=None, status=None, task=None, global_map=None,
            events=(), trajectory=(), scan_points=(), joints={},
            status_count=0, event_count=0, error_count=0, last_error=None,
        )

    def stop(self) -> None:
        pass


class FakeRunner:
    """最小 runner：start/wait 立即返回一局假结果。"""

    def __init__(self, source: FakeSource) -> None:
        self._source = source
        self.gpu_device = 0
        self.run_timeout_s = 2400.0
        self.readiness_timeout_s = 180.0
        self.headless = False
        self.stuck_detection = True
        self._running = False
        self._result = None
        self._seed = 0
        self._tasks = ""
        self._n = 0

    @property
    def source(self) -> FakeSource:
        return self._source

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def result(self):
        return self._result

    def status(self):
        from core.runner import RunnerStatus
        return RunnerStatus(
            running=self._running,
            state="Running" if self._running else "Idle",
            error=None, elapsed_s=0.0, transitions=(), result=self._result)

    def start(self, *, seed: int, tasks: str) -> None:
        if self._running:
            raise RuntimeError("already running")
        self._running = True
        self._result = None
        self._seed = seed
        self._tasks = tasks

    def wait(self, timeout_s: float = 60.0) -> bool:
        from core.runner import EpisodeResult
        self._running = False
        self._n += 1
        outcome = "success" if self._seed % 2 else "partial"
        self._result = EpisodeResult(
            run_id=f"fake_{self._seed}_{self._n}",
            run_dir=Path("/tmp/fake_runs"),
            seed=self._seed, tasks=self._tasks,
            terminal_state="Archived", error=None, outcome=outcome,
            success_count=1, failed_count=0, total_count=1,
            duration_s=60.0 + self._seed, path_length_m=9.0 + self._seed,
        )
        return True

    def request_stop(self) -> None:
        pass

    def shutdown(self, **kwargs) -> None:
        self._running = False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SimLab 批量页离屏冒烟")
    parser.add_argument("--out", default="/tmp/simlab_batch.png")
    parser.add_argument("--seeds", default="11-13")
    parser.add_argument("--tasks", default="product_001")
    parser.add_argument("--timeout", type=float, default=15.0,
                        help="整体等待上限（秒）")
    args = parser.parse_args(argv)

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import QApplication

    app = QApplication(sys.argv[:1])

    from ui.main_window import MainWindow

    source = FakeSource()
    runner = FakeRunner(source)
    window = MainWindow(source, mode_label="批量冒烟", runner=runner)
    batch = window.batch_page
    assert batch is not None
    batch._check_env = False  # 冒烟不检查 docker/ros2
    batch.seeds_edit.setText(args.seeds)
    batch.tasks_edit.setText(args.tasks)
    window.tabs.setCurrentWidget(batch)
    window.resize(1280, 900)
    window.show()

    out = Path(args.out)
    state = {"done": False}

    def finish() -> None:
        state["done"] = True
        print(f"progress {batch.progress_bar.value()}/{batch.progress_bar.maximum()}")
        print(f"rows {batch.table.rowCount()}")
        print(f"state {batch.state_label.text()}")
        out.parent.mkdir(parents=True, exist_ok=True)
        window.grab().save(str(out))
        print(f"saved: {out}")
        window.close()
        app.quit()

    batch.batch_finished.connect(lambda _stats: QTimer.singleShot(200, finish))
    QTimer.singleShot(int(args.timeout * 1000),
                      lambda: finish() if not state["done"] else None)
    QTimer.singleShot(100, batch.start_batch)
    app.exec_()
    return 0 if state["done"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
