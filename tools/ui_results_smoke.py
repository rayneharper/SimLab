#!/usr/bin/env python3
"""Results 页离屏冒烟：临时 DB 灌入三行，截图并验证过滤。

用法：
    QT_QPA_PLATFORM=offscreen /usr/bin/python3 tools/ui_results_smoke.py \
        --out /tmp/simlab_results.png
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ROWS = (
    # run_id, outcome, ok, failed, total, duration, path, start_ts
    ("20261209_134445_23", "success", 1, 0, 1, 465.9, 16.41, 1796795085.0),
    ("20261209_134326_23", "crashed", 0, 0, 1, 60.5, 5.58, 1796792100.0),
    ("20261209_135250_23", "aborted", 0, 0, 0, 24.4, 0.0, 1796795570.0),
)


def seed_db(db_path: Path) -> None:
    from storage.dao import Storage

    for suffix in ("", "-wal", "-shm"):
        path = Path(str(db_path) + suffix)
        if path.exists():
            path.unlink()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    storage = Storage(db_path)
    try:
        for run_id, outcome, ok, failed, total, dur, path_len, start in ROWS:
            storage.create_run(run_id, seed=23, start_ts=start,
                               total_count=total, notes="ui smoke")
            storage.update_run_result(
                run_id, outcome=outcome, success_count=ok,
                failed_count=failed, total_count=total, duration_s=dur,
                path_length_m=path_len, end_ts=start + dur)
        storage.flush()
    finally:
        storage.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="SimLab Results 页离屏冒烟")
    parser.add_argument("--out", default="/tmp/simlab_results_smoke.png")
    parser.add_argument("--db", default="/tmp/simlab_results_smoke.db")
    parser.add_argument("--runs-root", default=str(ROOT / "runs"))
    args = parser.parse_args(argv)

    db_path = Path(args.db)
    seed_db(db_path)

    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import QApplication

    from storage.dao import Storage
    from ui.results_page import ResultsPage

    app = QApplication(sys.argv[:1])
    storage = Storage(db_path)
    page = ResultsPage(storage, runs_root=args.runs_root)
    page.resize(1180, 560)
    page.show()

    result = {"code": 1}

    def finish() -> None:
        total_rows = page.model.rowCount()
        # 过滤：只看 success
        index = page.outcome_combo.findData("success")
        page.outcome_combo.setCurrentIndex(index)
        page.refresh()
        success_rows = page.model.rowCount()
        saved = page.grab().save(args.out)
        print(f"screenshot={args.out} saved={saved} "
              f"rows={total_rows} success_rows={success_rows} "
              f"db={db_path}")
        result["code"] = 0 if saved and total_rows == 3 and success_rows == 1 else 1
        page.close()
        app.quit()

    QTimer.singleShot(800, finish)
    app.exec_()
    storage.close()
    return result["code"]


if __name__ == "__main__":
    sys.exit(main())
