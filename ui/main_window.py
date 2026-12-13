"""主窗口：装配 Live / Results 页，以固定频率从数据源拉取不可变快照。

控制模式（传入 ``runner``）时，左侧停靠「运行控制」面板：
启动/停止一局由 EpisodeRunner 承担，本窗口只轮询状态与刷新 UI。
"""

from __future__ import annotations

import os
import time
from typing import Optional

from PyQt5.QtCore import QTimer, Qt
from PyQt5.QtWidgets import QDockWidget, QMainWindow, QTabWidget

from core.ros_bridge import Snapshot
from storage.dao import Storage
from ui.batch_page import BatchPage
from ui.live_page import LivePage
from ui.results_page import DEFAULT_RUNS_ROOT, ResultsPage
from ui.run_panel import RunPanel
from ui.scene import (
    DEFAULT_RUNTIME_XML,
    parse_obstacles_from_xml,
)


class MainWindow(QMainWindow):
    """主窗口；UI 线程只读 `source.snapshot()`，不直接调用 rclpy。"""

    REFRESH_MS = 33  # 约 30Hz

    def __init__(self, source, xml_path: Optional[str] = None,
                 mode_label: str = "实时", speed: Optional[float] = None,
                 storage: Optional[Storage] = None,
                 runs_root: Optional[str] = None,
                 runner=None,
                 parent=None) -> None:
        super().__init__(parent)
        self._source = source
        self._runner = runner
        self._mode_label = mode_label
        self._first_status_wall: Optional[float] = None
        # 本局是否已结束：结束时冻结「时长」，并把连接状态改为「仿真已结束」，
        # 避免容器停止后桥仍常驻、两个计时器一直涨。
        self._episode_finished = False
        self._frozen_duration: Optional[float] = None
        self._base_status_text = f"数据源: {mode_label}"
        self._is_replay = bool(getattr(source, "is_replay", False))
        if self._is_replay and speed:
            self._base_status_text += f" | 速度 {speed:g}x"

        # 运行时 XML 的"更新时间戳"，用于运行期间检测新布局
        self._xml_path: Optional[str] = xml_path
        if self._xml_path is None and runner is not None:
            # 第一局之前文件可能还不存在，但路径是固定的
            self._xml_path = DEFAULT_RUNTIME_XML
        self._xml_stamp: Optional[tuple[int, int]] = None

        if runner is not None:
            # 控制模式：启动时磁盘上的 XML 是上一局的布局，不能拿来画；
            # 先清空，等本局 Server 写入后再按时间戳变化重载。
            obstacles: list[dict] = []
            self._remember_xml_stamp()
        else:
            obstacles = parse_obstacles_from_xml(xml_path) if xml_path else []
        self.live_page = LivePage(obstacles)

        self.tabs = QTabWidget()
        self.tabs.addTab(self.live_page, "Live")
        self.results_page: Optional[ResultsPage] = None
        if storage is not None:
            self.results_page = ResultsPage(
                storage, runs_root=runs_root or DEFAULT_RUNS_ROOT)
            self.tabs.addTab(self.results_page, "Results")
            self.tabs.currentChanged.connect(self._on_tab_changed)
        self.setCentralWidget(self.tabs)

        self.batch_page: Optional[BatchPage] = None
        if runner is not None:
            self.batch_page = BatchPage(
                runner,
                on_started=self._on_batch_started,
                on_finished=self._on_batch_finished,
            )
            # 每局开始（批量循环中）都重置 Live 计时
            self.batch_page.episode_started.connect(self._on_run_started)
            self.tabs.addTab(self.batch_page, "Batch")

        self.run_panel: Optional[RunPanel] = None
        if runner is not None:
            self.run_panel = RunPanel(
                runner,
                on_run_started=self._on_single_started,
                on_finished=self._on_single_finished,
            )
            dock = QDockWidget("运行控制", self)
            dock.setObjectName("run_dock")
            dock.setWidget(self.run_panel)
            dock.setAllowedAreas(Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea)
            dock.setFeatures(QDockWidget.DockWidgetMovable
                             | QDockWidget.DockWidgetFloatable)
            self.addDockWidget(Qt.LeftDockWidgetArea, dock)
            self._run_dock = dock

        title = f"SimLab — {mode_label}"
        if self._is_replay and speed:
            title += f" ({speed:g}x)"
        self.setWindowTitle(title)
        self.resize(1180, 820)
        self.statusBar().showMessage(self._base_status_text)

        self._timer = QTimer(self)
        self._timer.setInterval(self.REFRESH_MS)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    # ---------------- 运行时 XML（障碍物布局） ----------------
    def _remember_xml_stamp(self) -> None:
        if not self._xml_path:
            return
        try:
            st = os.stat(self._xml_path)
            self._xml_stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            self._xml_stamp = None

    def _maybe_reload_obstacles(self, force: bool = False) -> None:
        """XML 被本局 Server 重写后重新解析障碍物。"""
        if not self._xml_path:
            return
        try:
            st = os.stat(self._xml_path)
        except OSError:
            return
        stamp = (st.st_mtime_ns, st.st_size)
        if not force and stamp == self._xml_stamp:
            return
        self._xml_stamp = stamp
        try:
            self.live_page.set_obstacles(
                parse_obstacles_from_xml(self._xml_path))
        except Exception:
            pass

    # ---------------- 运行控制回调 ----------------
    def _on_run_started(self) -> None:
        # 新一局：重置"时长"计时、结束标志与冻结值
        self._first_status_wall = None
        self._episode_finished = False
        self._frozen_duration = None
        self.statusBar().showMessage(f"{self._base_status_text} | 实验已启动")
        # 清掉上一局的障碍物，并记住旧文件的时戳，等 Server 写入新布局
        if self._runner is not None:
            self.live_page.set_obstacles([])
            self._remember_xml_stamp()

    def _freeze_duration(self) -> None:
        """把「时长」定格在收到首个 status 到当前时刻的差值。"""
        if self._first_status_wall is not None:
            self._frozen_duration = max(
                0.0, time.monotonic() - self._first_status_wall)

    def _on_run_finished(self, result) -> None:
        self._episode_finished = True
        self._freeze_duration()
        self.statusBar().showMessage(
            f"{self._base_status_text} | 完成：{result.outcome} "
            f"成功 {result.success_count}/{result.total_count}")
        if self.results_page is not None:
            self.results_page.refresh()
        self._maybe_reload_obstacles(force=True)

    # ---------------- 单局 / 批量互斥 ----------------
    def _on_single_started(self) -> None:
        if self.batch_page is not None:
            self.batch_page.set_locked(True)
        self._on_run_started()

    def _on_single_finished(self, result) -> None:
        if self.batch_page is not None:
            self.batch_page.set_locked(False)
        self._on_run_finished(result)

    def _on_batch_started(self) -> None:
        if self.run_panel is not None:
            self.run_panel.set_locked(True)

    def _on_batch_finished(self, stats) -> None:
        if self.run_panel is not None:
            self.run_panel.set_locked(False)
        self._episode_finished = True
        self._freeze_duration()
        if self.results_page is not None:
            self.results_page.refresh()
        self._maybe_reload_obstacles(force=True)
        if stats is not None:
            self.statusBar().showMessage(
                f"{self._base_status_text} | 批量完成：成功率 "
                f"{stats.success_rate:.0%}（{stats.n_specs} 局）")

    # ---------------- 周期刷新 ----------------
    def _tick(self) -> None:
        snap = self._source.snapshot()
        if self._runner is not None:
            runner_status = self._runner.status()
            # 局已结束（含异常/中止）时冻结计时；result 回调未触发的异常路径
            # 也在这里兜底检测一次。
            if (not runner_status.running
                    and runner_status.state != "Idle"
                    and not self._episode_finished):
                self._episode_finished = True
                self._freeze_duration()
            # 控制模式：尚未起局时桥未启动，"等待任务下发"有误导性；
            # 局结束后桥仍常驻，不能再显示不断增长的"断线 Xs"。
            if not runner_status.running and runner_status.state == "Idle":
                self.live_page.set_connection_override("未连接")
            elif self._episode_finished:
                self.live_page.set_connection_override("仿真已结束", "#7f8c8d")
            else:
                self.live_page.set_connection_override(None)
            if runner_status.running:
                # Server 开局后会重写运行时 XML，布局一变立即重画
                self._maybe_reload_obstacles()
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

        if self._episode_finished:
            if self._frozen_duration is None:
                self.live_page.set_time_text("时长 --:--")
            else:
                self.live_page.set_time_text(
                    f"时长 {self._frozen_duration:6.1f}s（已结束）")
            return

        now = time.monotonic()
        if snap.status is not None and self._first_status_wall is None:
            self._first_status_wall = now
        if self._first_status_wall is None:
            self.live_page.set_time_text("时长 --:--")
        else:
            self.live_page.set_time_text(
                f"时长 {now - self._first_status_wall:6.1f}s")

    def _on_tab_changed(self, index: int) -> None:
        if self.results_page is not None \
                and self.tabs.widget(index) is self.results_page:
            self.results_page.refresh()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        self._timer.stop()
        if self.batch_page is not None:
            try:
                self.batch_page.shutdown()
            except Exception:
                pass
        if self._runner is not None:
            # 运行中关闭：先停止当前局并等待清理（最多约 65s）
            try:
                self._runner.shutdown(stop_bridge=True, timeout_s=65.0)
            except Exception:
                pass
        else:
            try:
                self._source.stop()
            except Exception:
                pass
        super().closeEvent(event)
