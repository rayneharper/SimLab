"""主窗口：装配 Live 页，以固定频率从数据源拉取不可变快照。"""

from __future__ import annotations

import time
from typing import Optional

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QMainWindow

from core.ros_bridge import Snapshot
from ui.live_page import LivePage
from ui.scene import parse_obstacles_from_xml


class MainWindow(QMainWindow):
    """Live 页主窗口；UI 线程只读 `source.snapshot()`，不直接调用 rclpy。"""

    REFRESH_MS = 33  # 约 30Hz

    def __init__(self, source, xml_path: Optional[str] = None,
                 mode_label: str = "实时", speed: Optional[float] = None,
                 parent=None) -> None:
        super().__init__(parent)
        self._source = source
        self._mode_label = mode_label
        self._first_status_wall: Optional[float] = None
        self._base_status_text = f"数据源: {mode_label}"
        self._is_replay = bool(getattr(source, "is_replay", False))
        if self._is_replay and speed:
            self._base_status_text += f" | 速度 {speed:g}x"

        obstacles = parse_obstacles_from_xml(xml_path) if xml_path else []
        self.live_page = LivePage(obstacles)
        self.setCentralWidget(self.live_page)

        title = f"SimLab Live — {mode_label}"
        if self._is_replay and speed:
            title += f" ({speed:g}x)"
        self.setWindowTitle(title)
        self.resize(1180, 820)
        self.statusBar().showMessage(self._base_status_text)

        self._timer = QTimer(self)
        self._timer.setInterval(self.REFRESH_MS)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _tick(self) -> None:
        snap = self._source.snapshot()
        self.live_page.update_snapshot(snap)
        self._update_time(snap)
        if snap.error_count:
            self.statusBar().showMessage(
                f"{self._base_status_text} | 解析错误 {snap.error_count}: "
                f"{snap.last_error or ''}")

    def _update_time(self, snap: Snapshot) -> None:
        if self._is_replay:
            duration = getattr(self._source, "duration_s", 0.0)
            sim_time = getattr(self._source, "sim_time_s", 0.0)
            suffix = "（回放结束）" if getattr(self._source, "finished", False) else ""
            if duration > 0:
                percent = min(100.0, sim_time / duration * 100.0)
                text = (f"回放 {sim_time:6.1f}s / {duration:.1f}s  "
                        f"{percent:5.1f}%{suffix}")
            else:
                text = f"回放 {sim_time:6.1f}s{suffix}"
            self.live_page.set_time_text(text)
            return

        now = time.monotonic()
        if snap.status is not None and self._first_status_wall is None:
            self._first_status_wall = now
        if self._first_status_wall is None:
            self.live_page.set_time_text("时长 --:--")
        else:
            self.live_page.set_time_text(
                f"时长 {now - self._first_status_wall:6.1f}s")

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        self._timer.stop()
        try:
            self._source.stop()
        except Exception:
            pass
        super().closeEvent(event)
