"""运行控制面板：设定 seed / 订单，一键启动、停止一局实验。

- 订单框支持中文与拼音输入，多件用逗号分隔（中文逗号自动归一为英文逗号）；
- 面板以 250ms 轮询 ``EpisodeRunner.status()``，不直接触碰工作线程；
- 运行中禁用输入；结束后回调 ``on_finished(result)`` 供主窗口刷新。
"""

from __future__ import annotations

import shutil
from typing import Callable, Optional

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import (
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from core.orders import resolve_order
from core.runner import EpisodeResult, RunnerStatus


def normalize_tasks(text: str) -> str:
    """归一化订单输入：中文逗号→英文逗号，去空白；空串返回 ""。"""
    text = (text or "").replace("，", ",")
    parts = [part.strip() for part in text.split(",")]
    return ",".join(part for part in parts if part)


class RunPanel(QWidget):
    """左停靠的「运行控制」面板。"""

    POLL_MS = 250

    def __init__(
        self,
        runner,
        *,
        on_run_started: Optional[Callable[[], None]] = None,
        on_finished: Optional[Callable[[EpisodeResult], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._runner = runner
        self._on_run_started = on_run_started
        self._on_finished = on_finished
        self._last_result_shown: Optional[EpisodeResult] = None
        self._was_running = False
        # 批量运行中由主窗口置为 True：暂停轮询并禁用单局起停控件
        self._locked = False

        self.seed_spin = QSpinBox()
        self.seed_spin.setRange(0, 999999)
        self.seed_spin.setValue(23)

        self.tasks_edit = QLineEdit("product_001")
        self.tasks_edit.setPlaceholderText(
            "如 product_001、sanmingzhi 或中文名，多件用逗号分隔")
        # 支持中文输入：不设置任何字符集限制（Qt 走 IBus/XIM 输入法）
        self.tasks_edit.setClearButtonEnabled(True)

        form = QFormLayout()
        form.addRow("随机种子", self.seed_spin)
        form.addRow("订单", self.tasks_edit)

        self.start_button = QPushButton("启动仿真")
        self.stop_button = QPushButton("停止")
        self.stop_button.setEnabled(False)
        buttons = QHBoxLayout()
        buttons.addWidget(self.start_button, 1)
        buttons.addWidget(self.stop_button)

        self.state_label = QLabel("空闲")
        self.state_label.setWordWrap(True)
        self.state_label.setTextInteractionFlags(Qt.TextSelectableByMouse)

        gpu = getattr(runner, "gpu_device", None)
        gpu_text = f"GPU {gpu} · " if gpu is not None else ""
        hint = QLabel(
            f"{gpu_text}中文/拼音每个词代表 1 件，多件用逗号分隔（如 可乐,薯片）；"
            "也可直接写 product_xxx。")
        hint.setStyleSheet("color: gray;")
        hint.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addLayout(buttons)
        layout.addWidget(self.state_label, 1)
        layout.addWidget(hint)

        self.start_button.clicked.connect(self._on_start_clicked)
        self.stop_button.clicked.connect(self._on_stop_clicked)

        self._timer = QTimer(self)
        self._timer.setInterval(self.POLL_MS)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    # ---------------- 按钮 ----------------
    def _set_error(self, text: str) -> None:
        self.state_label.setStyleSheet("color: #b00020;")
        self.state_label.setText(text)

    def _on_start_clicked(self) -> None:
        missing = [name for name in ("docker", "ros2")
                   if shutil.which(name) is None]
        if missing:
            self._set_error(
                f"缺少命令：{', '.join(missing)}。\n"
                "请通过桌面图标或 run_simlab.sh 启动（它会 source ROS）。")
            return

        tasks = normalize_tasks(self.tasks_edit.text())
        if not tasks:
            self._set_error("请填写订单（如 可乐 或 product_001）。")
            return
        # 每个逗号词解析成一件具体 body：中文/拼音品类都只取该品类的一件，
        # 避免 Server 把品类名展开成整类 5 件。
        try:
            resolved = resolve_order(tasks)
        except ValueError as exc:
            self._set_error(str(exc))
            return
        self.tasks_edit.setText(tasks)
        self.tasks_edit.setToolTip(f"将下发：{resolved}")

        try:
            self._runner.start(seed=self.seed_spin.value(), tasks=resolved)
        except RuntimeError as exc:
            self._set_error(str(exc))
            return
        except Exception as exc:  # 启动失败（rclpy/文件系统等）
            self._set_error(f"启动失败：{exc}")
            return

        self._last_result_shown = None
        self._set_running(True)
        self.state_label.setStyleSheet("")
        self.state_label.setText("正在启动 …")
        if self._on_run_started is not None:
            self._on_run_started()

    def _on_stop_clicked(self) -> None:
        self.stop_button.setEnabled(False)
        self.state_label.setText("正在停止并清理 …")
        self._runner.request_stop()

    def set_locked(self, locked: bool) -> None:
        """批量运行中锁定单局面板；解除时按 runner 实际状态恢复控件。"""
        self._locked = bool(locked)
        if locked:
            self.seed_spin.setEnabled(False)
            self.tasks_edit.setEnabled(False)
            self.start_button.setEnabled(False)
            self.stop_button.setEnabled(False)
            self.state_label.setStyleSheet("")
            self.state_label.setText("批量运行中 …")
            return
        running = bool(self._runner.status().running)
        self._was_running = running
        self._set_running(running)
        if not running:
            self.state_label.setStyleSheet("")
            self.state_label.setText("空闲")

    def _set_running(self, running: bool) -> None:
        self.seed_spin.setEnabled(not running)
        self.tasks_edit.setEnabled(not running)
        self.start_button.setEnabled(not running)
        self.stop_button.setEnabled(running)

    # ---------------- 轮询 ----------------
    def _tick(self) -> None:
        if self._locked:  # 批量运行中：由批量页展示进度
            return
        status: RunnerStatus = self._runner.status()
        running = status.running

        if running:
            self.state_label.setStyleSheet("")
            self.state_label.setText(
                f"{status.state}  ({status.elapsed_s:5.1f}s)")
        elif self._was_running and not running:
            # 刚结束：展示结果、恢复输入
            self._set_running(False)
            result = status.result
            if result is not None and result is not self._last_result_shown:
                self._last_result_shown = result
                self._show_result(result)
                if self._on_finished is not None:
                    try:
                        self._on_finished(result)
                    except Exception:
                        pass
            elif status.error:
                self._set_error(f"异常结束：{status.error}")
            else:
                self.state_label.setText("空闲")

        self._was_running = running

    def _show_result(self, result: EpisodeResult) -> None:
        color = {
            "success": "#1b5e20",
            "partial": "#e65100",
        }.get(result.outcome, "#b00020")
        self.state_label.setStyleSheet(f"color: {color}; font-weight: bold;")
        self.state_label.setText(
            f"完成：{result.outcome}  "
            f"成功 {result.success_count}/{result.total_count}  "
            f"耗时 {result.duration_s:.0f}s\n"
            f"归档：{result.run_dir}")
