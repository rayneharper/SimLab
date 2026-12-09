"""Results 页（模型/过滤/格式化）单元测试。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

from storage.dao import Storage  # noqa: E402
from ui.results_page import (  # noqa: E402
    RunTableModel,
    ResultsPage,
    format_cell,
    parse_seed,
)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def store(tmp_path: Path):
    storage = Storage(tmp_path / "results.db")
    rows = (
        ("run_success", "success", 2, 0, 2, 100.0, 12.345, 1000.0),
        ("run_crashed", "crashed", 0, 0, 2, 30.0, 1.5, 2000.0),
        ("run_aborted", "aborted", 0, 0, 0, 5.0, 0.0, 3000.0),
    )
    for run_id, outcome, ok, failed, total, dur, path_len, start in rows:
        storage.create_run(run_id, seed=23, start_ts=start,
                           total_count=total)
        storage.update_run_result(
            run_id, outcome=outcome, success_count=ok,
            failed_count=failed, total_count=total, duration_s=dur,
            path_length_m=path_len, end_ts=start + dur)
    yield storage
    storage.close()


# ============================================================
# 纯函数
# ============================================================
def test_parse_seed():
    assert parse_seed("23") == 23
    assert parse_seed(" 7 ") == 7
    assert parse_seed("") is None
    assert parse_seed("abc") is None


def test_format_cell():
    assert format_cell("duration_s", 12.345) == "12.3"
    assert format_cell("path_length_m", 12.345) == "12.35"
    assert format_cell("success_count", 2) == "2"
    assert format_cell("notes", None) == ""
    assert format_cell("start_ts", 1000.0).startswith("1970-01-01")


def test_run_table_model(qapp):
    rows = [{"run_id": "r1", "seed": 23, "outcome": "success",
             "success_count": 1, "failed_count": 0, "total_count": 1,
             "duration_s": 10.0, "path_length_m": 2.5,
             "start_ts": 1000.0, "notes": "x"}]
    model = RunTableModel(rows)
    assert model.rowCount() == 1
    assert model.columnCount() == 10
    assert model.data(model.index(0, 0), Qt.DisplayRole) == "r1"
    assert model.data(model.index(0, 2), Qt.DisplayRole) == "success"
    assert model.data(model.index(0, 0), Qt.UserRole) == rows[0]


# ============================================================
# 页面过滤
# ============================================================
def test_results_page_filters(qapp, store):
    page = ResultsPage(store)
    try:
        assert page.model.rowCount() == 3

        success_index = page.outcome_combo.findData("success")
        page.outcome_combo.setCurrentIndex(success_index)
        page.refresh()
        assert page.model.rowCount() == 1
        assert page.model.rows()[0]["run_id"] == "run_success"

        page.outcome_combo.setCurrentIndex(0)  # 全部
        page.seed_edit.setText("23")
        page.refresh()
        assert page.model.rowCount() == 3

        page.seed_edit.setText("24")
        page.refresh()
        assert page.model.rowCount() == 0
    finally:
        page.close()


def test_export_csv_respects_filters(tmp_path: Path, store):
    out = tmp_path / "export.csv"
    assert store.export_runs_csv(out, outcome="crashed") == 1
    text = out.read_text(encoding="utf-8")
    assert "run_crashed" in text
    assert "run_success" not in text
