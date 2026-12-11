"""控制模式离屏冒烟：构造带「运行控制」面板的主窗口并截图。

不需要 ROS / GPU / 容器（桥不启动，仅验证 UI 装配）。

    QT_QPA_PLATFORM=offscreen /usr/bin/python3 tools/ui_run_smoke.py \
        --out /tmp/simlab_run_panel.png
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SimLab 控制模式 UI 冒烟")
    parser.add_argument("--out", default="/tmp/simlab_run_panel.png")
    parser.add_argument("--seconds", type=float, default=1.0)
    parser.add_argument("--seed", type=int, default=23)
    parser.add_argument("--tasks", default="product_001")
    args = parser.parse_args(argv)

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import QApplication

    app = QApplication(sys.argv[:1])

    from core.runner import EpisodeRunner
    from storage.dao import Storage
    from ui.main_window import MainWindow

    tmp = Path(tempfile.mkdtemp(prefix="simlab_ui_run_smoke_"))
    storage = Storage(str(tmp / "smoke.db"))
    runner = EpisodeRunner(db_path=str(tmp / "smoke.db"), runs_root=tmp / "runs")

    window = MainWindow(
        runner.source, mode_label="控制", storage=storage,
        runs_root=str(tmp / "runs"), runner=runner)
    if window.run_panel is not None:
        window.run_panel.seed_spin.setValue(args.seed)
        window.run_panel.tasks_edit.setText(args.tasks)
    window.resize(1280, 860)
    window.show()

    out = Path(args.out)

    def grab() -> None:
        out.parent.mkdir(parents=True, exist_ok=True)
        window.grab().save(str(out))
        print(f"saved: {out}")
        window.close()
        app.quit()

    QTimer.singleShot(int(args.seconds * 1000), grab)
    app.exec_()
    storage.close()
    runner.shutdown(stop_bridge=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
