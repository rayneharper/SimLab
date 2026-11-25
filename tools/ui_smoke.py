#!/usr/bin/env python3
"""离屏 UI 冒烟：回放 fixtures，指定秒数后截图并退出。

用法：
    QT_QPA_PLATFORM=offscreen /usr/bin/python3 tools/ui_smoke.py \
        --seconds 3 --speed 20 --out /tmp/simlab_live.png
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="SimLab Live 页离屏冒烟")
    parser.add_argument("--out", default="/tmp/simlab_live_smoke.png")
    parser.add_argument("--seconds", type=float, default=3.0)
    parser.add_argument("--speed", type=float, default=20.0)
    args = parser.parse_args(argv)

    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import QApplication

    from core.replay_source import ReplaySource
    from ui.main_window import MainWindow
    from ui.scene import DEFAULT_RUNTIME_XML

    app = QApplication(sys.argv[:1])
    source = ReplaySource(speed=args.speed)
    source.start()
    xml_path = DEFAULT_RUNTIME_XML if os.path.exists(DEFAULT_RUNTIME_XML) else None
    window = MainWindow(source, xml_path=xml_path,
                        mode_label="回放", speed=args.speed)
    window.resize(1180, 820)
    window.show()

    result = {"code": 1}

    def finish() -> None:
        saved = window.grab().save(args.out)
        snap = source.snapshot()
        phase = snap.status.phase if snap.status else None
        print(f"screenshot={args.out} saved={saved} "
              f"status_count={snap.status_count} phase={phase} "
              f"trajectory={len(snap.trajectory)} events={snap.event_count}")
        result["code"] = 0 if saved else 1
        window.close()
        app.quit()

    QTimer.singleShot(int(args.seconds * 1000), finish)
    app.exec_()
    source.stop()
    return result["code"]


if __name__ == "__main__":
    sys.exit(main())
