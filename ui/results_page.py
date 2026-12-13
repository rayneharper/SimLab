"""Results 页：查询 SQLite 中的实验记录。

功能：
- 逐局表格（seed、outcome、成功/失败/总数、耗时、路径、开始时间）；
- 按 outcome / seed 过滤；
- 导出 CSV（复用 ``Storage.export_runs_csv``）；
- 双击行打开 ``runs/<run_id>/`` 归档目录。

UI 只读 DAO，不触碰 ROS；查询与导出逻辑均走 ``Storage``，便于单测。
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from PyQt5.QtCore import QAbstractTableModel, QModelIndex, Qt, QUrl
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from storage.dao import Storage

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUNS_ROOT = PROJECT_ROOT / "runs"

COLUMNS = (
    ("run_id", "Run ID"),
    ("seed", "Seed"),
    ("outcome", "结果"),
    ("success_count", "成功"),
    ("failed_count", "失败"),
    ("total_count", "总数"),
    ("duration_s", "耗时(s)"),
    ("path_length_m", "路径(m)"),
    ("start_ts", "开始时间"),
    ("notes", "备注"),
)

# (显示文本, 查询值)
OUTCOME_CHOICES = (
    ("全部", None),
    ("success", "success"),
    ("partial", "partial"),
    ("stuck", "stuck"),
    ("timeout", "timeout"),
    ("crashed", "crashed"),
    ("aborted", "aborted"),
    ("running", "running"),
)


def parse_seed(text: str) -> Optional[int]:
    """把 seed 输入框转为 int；空或非法返回 None（不过滤）。"""
    text = (text or "").strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def format_cell(key: str, value: Any) -> str:
    if value is None:
        return ""
    if key == "duration_s":
        try:
            return f"{float(value):.1f}"
        except (TypeError, ValueError):
            return str(value)
    if key == "path_length_m":
        try:
            return f"{float(value):.2f}"
        except (TypeError, ValueError):
            return str(value)
    if key == "start_ts":
        try:
            return datetime.fromtimestamp(float(value)).strftime(
                "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError, OSError):
            return str(value)
    return str(value)


class RunTableModel(QAbstractTableModel):
    """runs 查询结果的只读表格模型。"""

    def __init__(self, rows: Optional[list[dict[str, Any]]] = None,
                 parent=None) -> None:
        super().__init__(parent)
        self._rows: list[dict[str, Any]] = list(rows or [])

    # ---------------- Qt 接口 ----------------
    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section: int, orientation: int,  # noqa: N802
                   role: int = Qt.DisplayRole) -> Any:
        if role != Qt.DisplayRole or orientation != Qt.Horizontal:
            return None
        return COLUMNS[section][1]

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole) -> Any:
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        row = self._rows[index.row()]
        if role == Qt.DisplayRole:
            key = COLUMNS[index.column()][0]
            return format_cell(key, row.get(key))
        if role == Qt.UserRole:
            return row
        return None

    # ---------------- 数据 ----------------
    def set_rows(self, rows: list[dict[str, Any]]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def rows(self) -> list[dict[str, Any]]:
        return list(self._rows)


class ResultsPage(QWidget):
    """Results 页面：过滤、导出、打开归档目录。"""

    def __init__(self, storage: Storage,
                 runs_root: str | Path = DEFAULT_RUNS_ROOT,
                 parent=None) -> None:
        super().__init__(parent)
        self.storage = storage
        self.runs_root = Path(runs_root)

        self.outcome_combo = QComboBox()
        for label, value in OUTCOME_CHOICES:
            self.outcome_combo.addItem(label, value)
        self.outcome_combo.currentIndexChanged.connect(self.refresh)

        self.seed_edit = QLineEdit()
        self.seed_edit.setPlaceholderText("seed（留空=全部）")
        self.seed_edit.setMaximumWidth(140)
        self.seed_edit.returnPressed.connect(self.refresh)

        self.refresh_button = QPushButton("刷新")
        self.refresh_button.clicked.connect(self.refresh)
        self.export_button = QPushButton("导出 CSV")
        self.export_button.clicked.connect(self.export_csv)

        self.model = RunTableModel(parent=self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.SingleSelection)
        self.table.setEditTriggers(QTableView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setStretchLastSection(True)
        self.table.doubleClicked.connect(self.open_archive)

        self.summary_label = QLabel("")

        controls = QHBoxLayout()
        controls.addWidget(QLabel("结果:"))
        controls.addWidget(self.outcome_combo)
        controls.addWidget(QLabel("Seed:"))
        controls.addWidget(self.seed_edit)
        controls.addWidget(self.refresh_button)
        controls.addWidget(self.export_button)
        controls.addStretch(1)
        controls.addWidget(self.summary_label)

        layout = QVBoxLayout(self)
        layout.addLayout(controls)
        layout.addWidget(self.table, 1)

        self.refresh()

    # ---------------- 查询 ----------------
    def _filters(self) -> tuple[Optional[int], Optional[str]]:
        seed = parse_seed(self.seed_edit.text())
        outcome = self.outcome_combo.currentData()
        return seed, outcome

    def refresh(self) -> None:
        seed, outcome = self._filters()
        try:
            rows = self.storage.query_runs(
                limit=None, seed=seed, outcome=outcome)
        except Exception as exc:  # DB 损坏/被锁时不崩溃
            self.summary_label.setText(f"查询失败：{exc}")
            self.model.set_rows([])
            return
        self.model.set_rows(rows)
        condition = []
        if seed is not None:
            condition.append(f"seed={seed}")
        if outcome is not None:
            condition.append(f"outcome={outcome}")
        suffix = ("（" + "，".join(condition) + "）") if condition else ""
        self.summary_label.setText(f"共 {len(rows)} 局{suffix}")

    # ---------------- 导出 / 打开 ----------------
    def export_csv(self) -> Optional[Path]:
        seed, outcome = self._filters()
        default_name = time.strftime("simlab_runs_%Y%m%d_%H%M%S.csv")
        path, _ = QFileDialog.getSaveFileName(
            self, "导出 CSV", str(Path.home() / default_name),
            "CSV 文件 (*.csv)")
        if not path:
            return None
        try:
            count = self.storage.export_runs_csv(
                path, seed=seed, outcome=outcome)
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return None
        QMessageBox.information(self, "导出完成", f"已导出 {count} 行到\n{path}")
        return Path(path)

    def open_archive(self, index: QModelIndex) -> None:
        row = self.model.data(index, Qt.UserRole)
        if not isinstance(row, dict):
            return
        run_id = str(row.get("run_id", ""))
        run_dir = self.runs_root / run_id
        if not run_dir.exists():
            QMessageBox.warning(
                self, "归档不存在", f"找不到目录：\n{run_dir}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(run_dir)))
