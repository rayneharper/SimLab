"""批量压测页：配置种子/订单，串行跑多局，实时显示进度与结果。

- 后台 ``BatchWorker``（QThread）驱动 ``core.batch.BatchRunner``，每局复用
  传入的 ``EpisodeRunner``（与 Live 页共用同一个桥，以便实时显示当前局）；
- 进度/日志经 Qt 信号回到主线程，工作线程绝不直接触碰控件；
- 与单局「运行控制」面板互斥：本页运行中锁定单局面板，单局运行中锁定本页。
"""

from __future__ import annotations

import shutil
import time
from typing import Callable, Optional

from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.batch import BatchRunner, BatchSpec, parse_seeds
from core.batch_stats import compute_stats
from core.orders import resolve_order
from core.runner import OUTER_SLACK_S, READINESS_TIMEOUT_S, RUN_TIMEOUT_S

MAX_LOG_LINES = 400

# 结果表列：(字段名, 表头)
TABLE_COLUMNS = (
    ("seed", "种子"),
    ("attempt", "尝试"),
    ("outcome", "结果"),
    ("success_count", "成功"),
    ("total_count", "总数"),
    ("duration_s", "耗时(s)"),
    ("path_length_m", "路径(m)"),
    ("run_id", "run_id"),
)


class BatchWorker(QThread):
    """在后台串行执行批量；每局复用同一个 ``EpisodeRunner``。"""

    episode_started = pyqtSignal()
    progress = pyqtSignal(object)      # BatchRecord
    log = pyqtSignal(str)
    done = pyqtSignal(object, object)  # (BatchSummary | None, BatchStats | None)

    def __init__(
        self,
        *,
        specs: list[BatchSpec],
        runner,
        run_timeout_s: float,
        max_attempts: int,
        stuck_detection: bool,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._specs = specs
        self._runner = runner
        self._run_timeout_s = float(run_timeout_s)
        self._max_attempts = int(max_attempts)
        self._stuck_detection = bool(stuck_detection)
        self._batch: Optional[BatchRunner] = None

    def request_stop(self) -> None:
        batch = self._batch
        if batch is not None:
            batch.request_stop()
        try:
            self._runner.request_stop()
        except Exception:
            pass

    def run(self) -> None:  # noqa: D401 - QThread 入口
        try:
            # 把本页配置应用到复用的 runner（属性在每局开始时读取）
            for name, value in (
                ("run_timeout_s", self._run_timeout_s),
                ("stuck_detection", self._stuck_detection),
            ):
                try:
                    setattr(self._runner, name, value)
                except Exception:
                    pass
            batch = BatchRunner(
                self._specs,
                run_one=self._run_one,
                max_attempts=self._max_attempts,
                on_progress=self._on_progress,
            )
            self._batch = batch
            summary = batch.run()
            stats = compute_stats(summary)
            self.done.emit(summary, stats)
        except Exception as exc:  # 单局异常不应让整页崩溃
            self.log.emit(f"批量异常：{type(exc).__name__}: {exc}")
            self.done.emit(None, None)

    def _ensure_idle(self) -> None:
        deadline = time.monotonic() + 10.0
        while getattr(self._runner, "is_running", False) \
                and time.monotonic() < deadline:
            time.sleep(0.05)

    def _run_one(self, spec: BatchSpec):
        self._ensure_idle()
        self.episode_started.emit()
        self.log.emit(f"[seed {spec.seed}] 开始（订单 {spec.tasks}）")
        self._runner.start(seed=spec.seed, tasks=spec.tasks)
        wait_s = (self._run_timeout_s + READINESS_TIMEOUT_S
                  + OUTER_SLACK_S + 120.0)
        finished = self._runner.wait(timeout_s=wait_s)
        result = self._runner.result
        if not finished or result is None:
            raise RuntimeError(f"seed {spec.seed} 未正常结束")
        self.log.emit(
            f"[seed {spec.seed}] {result.outcome} "
            f"{result.success_count}/{result.total_count} "
            f"{result.duration_s:.0f}s")
        return result

    def _on_progress(self, record) -> None:
        self.progress.emit(record)


class BatchPage(QWidget):
    """批量压测配置与运行页。"""

    batch_started = pyqtSignal()
    episode_started = pyqtSignal()
    batch_finished = pyqtSignal(object)  # BatchStats | None

    def __init__(
        self,
        runner,
        *,
        check_env: bool = True,
        on_started: Optional[Callable[[], None]] = None,
        on_finished: Optional[Callable[[object], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._runner = runner
        self._check_env = bool(check_env)
        self._on_started = on_started
        self._on_finished = on_finished
        self._worker: Optional[BatchWorker] = None
        self._locked = False
        self._n_specs = 0
        self._seen_specs: set[tuple[int, str]] = set()

        self.seeds_edit = QLineEdit("11-13")
        self.seeds_edit.setPlaceholderText("如 11-13 或 11,13,15")
        self.tasks_edit = QLineEdit("product_001")
        self.tasks_edit.setPlaceholderText(
            "如 product_001、可乐,薯片（中文/拼音，按词解析成单件）")
        self.tasks_edit.setClearButtonEnabled(True)

        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(1, 180)
        self.timeout_spin.setSuffix(" 分钟/局")
        self.timeout_spin.setValue(max(1, int(RUN_TIMEOUT_S // 60)))

        self.attempts_spin = QSpinBox()
        self.attempts_spin.setRange(1, 5)
        self.attempts_spin.setValue(2)

        self.stuck_check = QCheckBox("卡死提前中止（位置长时间停滞）")
        self.stuck_check.setChecked(True)

        form = QFormLayout()
        form.addRow("随机种子", self.seeds_edit)
        form.addRow("订单", self.tasks_edit)
        form.addRow("单局超时", self.timeout_spin)
        form.addRow("最多尝试", self.attempts_spin)
        form.addRow("", self.stuck_check)

        self.start_button = QPushButton("启动批量")
        self.stop_button = QPushButton("停止")
        self.stop_button.setEnabled(False)
        buttons = QHBoxLayout()
        buttons.addWidget(self.start_button, 1)
        buttons.addWidget(self.stop_button)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        self.state_label = QLabel("空闲")
        self.state_label.setWordWrap(True)
        self.state_label.setTextInteractionFlags(Qt.TextSelectableByMouse)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(MAX_LOG_LINES)
        self.log_view.setPlaceholderText("批量日志 …")

        self.table = QTableWidget(0, len(TABLE_COLUMNS))
        self.table.setHorizontalHeaderLabels([h for _, h in TABLE_COLUMNS])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addLayout(buttons)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.state_label)
        layout.addWidget(self.log_view, 1)
        layout.addWidget(self.table, 2)

        self.start_button.clicked.connect(self.start_batch)
        self.stop_button.clicked.connect(self._on_stop_clicked)

    # ---------------- 对外 ----------------
    def set_locked(self, locked: bool) -> None:
        """单局运行中锁定本页（禁止启动批量）。"""
        self._locked = bool(locked)
        editable = not locked and not self._is_running()
        self.start_button.setEnabled(editable and not self._is_running())
        self._set_inputs_enabled(editable)

    def shutdown(self, timeout_s: float = 70.0) -> None:
        """应用退出：停止批量并等待后台线程收尾。"""
        worker = self._worker
        if worker is not None and worker.isRunning():
            worker.request_stop()
            worker.wait(int(timeout_s * 1000))

    # ---------------- 启动/停止 ----------------
    def start_batch(self) -> bool:
        if self._is_running():
            return False
        if self._check_env:
            missing = [name for name in ("docker", "ros2")
                       if shutil.which(name) is None]
            if missing:
                self._set_error(
                    f"缺少命令：{', '.join(missing)}。\n"
                    "请通过桌面图标或 run_simlab.sh 启动（它会 source ROS）。")
                return False
        if getattr(self._runner, "is_running", False):
            self._set_error("已有单局在运行，请等其结束再启动批量。")
            return False

        try:
            seeds = parse_seeds(self.seeds_edit.text())
        except ValueError as exc:
            self._set_error(f"种子解析失败：{exc}")
            return False
        if not seeds:
            self._set_error("请填写种子（如 11-13）。")
            return False

        tasks_text = (self.tasks_edit.text() or "").replace("，", ",").strip()
        try:
            resolved = resolve_order(tasks_text)
        except ValueError as exc:
            self._set_error(str(exc))
            return False
        if not resolved:
            self._set_error("请填写订单（如 product_001 或 可乐）。")
            return False
        self.tasks_edit.setText(tasks_text)
        self.tasks_edit.setToolTip(f"将下发：{resolved}")

        specs = [BatchSpec(seed=s, tasks=resolved) for s in seeds]
        self._n_specs = len(specs)
        self._seen_specs = set()
        self.table.setRowCount(0)
        self.log_view.clear()
        self.progress_bar.setRange(0, self._n_specs)
        self.progress_bar.setValue(0)
        self.state_label.setStyleSheet("")
        self.state_label.setText(f"批量启动：{self._n_specs} 局 …")

        worker = BatchWorker(
            specs=specs,
            runner=self._runner,
            run_timeout_s=self.timeout_spin.value() * 60.0,
            max_attempts=self.attempts_spin.value(),
            stuck_detection=self.stuck_check.isChecked(),
            parent=self,
        )
        worker.log.connect(self._append_log)
        worker.episode_started.connect(self.episode_started.emit)
        worker.progress.connect(self._on_progress)
        worker.done.connect(self._on_done)
        self._worker = worker

        self._set_running(True)
        self.batch_started.emit()
        if self._on_started is not None:
            try:
                self._on_started()
            except Exception:
                pass
        worker.start()
        return True

    def _on_stop_clicked(self) -> None:
        worker = self._worker
        if worker is None:
            return
        self.stop_button.setEnabled(False)
        self.state_label.setText("正在停止批量（当前局收尾中）…")
        worker.request_stop()

    # ---------------- 工作线程回调（主线程执行） ----------------
    def _on_progress(self, record) -> None:
        key = (int(record.spec.seed), str(record.spec.tasks))
        self._seen_specs.add(key)
        self.progress_bar.setValue(len(self._seen_specs))
        result = record.result
        self.state_label.setText(
            f"进度 {len(self._seen_specs)}/{self._n_specs} · "
            f"seed={record.spec.seed} attempt={record.attempt} "
            f"→ {result.outcome}")
        self._append_row(record)

    def _on_done(self, summary, stats) -> None:
        self._set_running(False)
        self.stop_button.setEnabled(False)
        if stats is not None:
            self.progress_bar.setMaximum(max(1, self._n_specs))
            self.progress_bar.setValue(
                min(self._n_specs, len(self._seen_specs)))
            self.state_label.setStyleSheet("color: #1b5e20; font-weight: bold;")
            self.state_label.setText(
                f"批量完成：成功率 {stats.success_rate:.0%} · "
                f"尝试 {stats.n_attempts} · 卡死 {stats.stuck_attempts}")
            for line in stats.summary_lines():
                self._append_log(line)
            stopped = bool(getattr(summary, "stopped", False))
            if stopped:
                self._append_log("[batch] 已按请求停止（未跑完所有种子）")
        else:
            self._set_error("批量未正常结束（详见日志）")
        worker = self._worker
        self._worker = None
        if worker is not None:
            worker.deleteLater()
        self.batch_finished.emit(stats)
        if self._on_finished is not None:
            try:
                self._on_finished(stats)
            except Exception:
                pass

    # ---------------- 辅助 ----------------
    def _is_running(self) -> bool:
        worker = self._worker
        return worker is not None and worker.isRunning()

    def _set_running(self, running: bool) -> None:
        self.start_button.setEnabled(not running)
        self.stop_button.setEnabled(running)
        self._set_inputs_enabled(not running)

    def _set_inputs_enabled(self, enabled: bool) -> None:
        for widget in (self.seeds_edit, self.tasks_edit, self.timeout_spin,
                       self.attempts_spin, self.stuck_check):
            widget.setEnabled(enabled)

    def _set_error(self, text: str) -> None:
        self.state_label.setStyleSheet("color: #b00020;")
        self.state_label.setText(text)

    def _append_log(self, line: str) -> None:
        self.log_view.appendPlainText(line)

    def _append_row(self, record) -> None:
        result = record.result
        values = {
            "seed": record.spec.seed,
            "attempt": record.attempt,
            "outcome": result.outcome,
            "success_count": result.success_count,
            "total_count": result.total_count,
            "duration_s": f"{result.duration_s:.0f}",
            "path_length_m": f"{result.path_length_m:.2f}",
            "run_id": result.run_id,
        }
        row = self.table.rowCount()
        self.table.insertRow(row)
        for col, (name, _) in enumerate(TABLE_COLUMNS):
            self.table.setItem(row, col, QTableWidgetItem(str(values[name])))
