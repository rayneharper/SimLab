"""Storage（SQLite DAO）单元测试。"""

import csv
import sqlite3
import time
from pathlib import Path

import pytest

from storage.dao import RUN_COLUMNS, SCHEMA_VERSION, Storage


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "simlab_test.db"


@pytest.fixture
def store(db_path: Path):
    s = Storage(db_path, telemetry_batch_size=10)
    yield s
    s.close()


def make_run(store: Storage, run_id: str = "run_001", **kwargs) -> None:
    params = dict(seed=1, client_tag="client:v1", server_tag="server:v1",
                  start_ts=1000.0, total_count=2)
    params.update(kwargs)
    store.create_run(run_id, **params)


def test_schema_created(db_path: Path):
    with Storage(db_path):
        pass
    conn = sqlite3.connect(db_path)
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"runs", "tasks", "telemetry", "events"} <= tables
        indexes = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'")}
        assert "idx_runs_seed" in indexes
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    finally:
        conn.close()


def test_create_and_query_run(store: Storage):
    make_run(store)
    run = store.get_run("run_001")
    assert run is not None
    assert run["seed"] == 1
    assert run["outcome"] == "running"
    assert run["total_count"] == 2
    assert store.run_count() == 1
    assert store.has_run("run_001")
    assert not store.has_run("nope")

    runs = store.query_runs(limit=10)
    assert [r["run_id"] for r in runs] == ["run_001"]


def test_duplicate_run_id_rejected(store: Storage):
    make_run(store)
    with pytest.raises(sqlite3.IntegrityError):
        make_run(store)


def test_update_run_result_persists(db_path: Path):
    with Storage(db_path) as store:
        make_run(store)
        changed = store.update_run_result(
            "run_001", outcome="success", success_count=2, failed_count=0,
            duration_s=321.5, path_length_m=20.4, end_ts=1321.5)
        assert changed == 1

    with Storage(db_path) as store:
        run = store.get_run("run_001")
        assert run["outcome"] == "success"
        assert run["success_count"] == 2
        assert run["duration_s"] == pytest.approx(321.5)
        assert run["path_length_m"] == pytest.approx(20.4)
        assert run["end_ts"] == pytest.approx(1321.5)


def test_update_run_result_no_fields(store: Storage):
    make_run(store)
    assert store.update_run_result("run_001") == 0


def test_tasks_add_update_query(store: Storage):
    make_run(store)
    store.add_task("run_001", 0, "sanmingzhi", item_id="p01",
                   t_start=1001.0)
    store.add_task("run_001", 1, "maidong", item_id="p05")
    assert store.update_task("run_001", 0, outcome="success", t_end=1010.0,
                             retries=1) == 1

    tasks = store.query_tasks("run_001")
    assert [t["seq"] for t in tasks] == [0, 1]
    assert tasks[0]["outcome"] == "success"
    assert tasks[0]["retries"] == 1
    assert tasks[1]["outcome"] is None


def test_tasks_bulk_add(store: Storage):
    make_run(store)
    store.add_tasks("run_001", [
        {"kind": "sanmingzhi"},
        {"kind": "pingguo", "outcome": "pending"},
    ])
    tasks = store.query_tasks("run_001")
    assert [t["kind"] for t in tasks] == ["sanmingzhi", "pingguo"]
    assert [t["seq"] for t in tasks] == [0, 1]


def test_telemetry_batched_write_and_query(store: Storage):
    make_run(store)
    for i in range(25):
        store.add_telemetry("run_001", i, t=1000.0 + i * 0.2, x=0.1 * i,
                            y=-0.2 * i, yaw=0.0, phase="nav->shelf",
                            progress="0/2", speed_lin=0.3, speed_ang=0.0,
                            carrying=False)
    rows = store.query_telemetry("run_001")
    assert len(rows) == 25
    assert rows[0]["tick"] == 0
    assert rows[-1]["tick"] == 24
    assert rows[0]["carrying"] == 0
    assert len(store.query_telemetry("run_001", limit=5)) == 5


def test_telemetry_duplicate_tick_is_idempotent(store: Storage):
    make_run(store)
    store.add_telemetry("run_001", 0, x=1.0)
    store.add_telemetry("run_001", 0, x=2.0)
    rows = store.query_telemetry("run_001")
    assert len(rows) == 1
    assert rows[0]["x"] == pytest.approx(2.0)


def test_events_payload_roundtrip(store: Storage):
    make_run(store)
    store.add_event("run_001", 1, "grasp_success",
                    t=1005.0, payload={"kind": "sanmingzhi",
                                       "assigned_xyz": [0.0, 3.2, 0.56]})
    store.add_event("run_001", 2, "note", payload="plain text")

    events = store.query_events("run_001")
    assert len(events) == 2
    assert events[0]["type"] == "grasp_success"
    assert '"kind"' in events[0]["payload"]
    assert events[1]["payload"] == "plain text"
    assert len(store.query_events("run_001", event_type="grasp_success")) == 1


def test_query_filters_and_order(store: Storage):
    make_run(store, "run_a", seed=1, start_ts=1000.0)
    make_run(store, "run_b", seed=2, start_ts=2000.0)
    make_run(store, "run_c", seed=1, start_ts=3000.0)
    store.update_run_result("run_b", outcome="success", success_count=1)
    store.update_run_result("run_c", outcome="failed")

    assert [r["run_id"] for r in store.query_runs()] == ["run_c", "run_b", "run_a"]
    assert [r["run_id"] for r in store.query_runs(seed=1)] == ["run_c", "run_a"]
    assert [r["run_id"] for r in store.query_runs(outcome="success")] == ["run_b"]
    assert len(store.query_runs(limit=1)) == 1


def test_foreign_key_enforced(store: Storage):
    with pytest.raises(sqlite3.IntegrityError):
        store.add_task("missing_run", 0, "sanmingzhi")


def test_export_runs_csv(store: Storage, tmp_path: Path):
    make_run(store, "run_a", seed=1, start_ts=1000.0)
    make_run(store, "run_b", seed=2, start_ts=2000.0)
    store.update_run_result("run_b", outcome="success", success_count=2,
                            total_count=2, duration_s=99.0)

    out = tmp_path / "runs.csv"
    assert store.export_runs_csv(out) == 2

    with out.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)
    assert reader.fieldnames == list(RUN_COLUMNS)
    assert rows[0]["run_id"] == "run_b"  # start_ts 倒序
    assert rows[0]["outcome"] == "success"
    assert rows[1]["run_id"] == "run_a"


def test_bulk_telemetry_performance(store: Storage):
    make_run(store)
    store.telemetry_batch_size = 1000
    n = 20000
    started = time.perf_counter()
    for i in range(n):
        store.add_telemetry("run_001", i, t=float(i) * 0.2,
                            x=0.001 * i, y=0.0, phase="nav")
    store.flush()
    elapsed = time.perf_counter() - started
    rows = store.query_telemetry("run_001")
    assert len(rows) == n
    assert elapsed < 3.0, f"20k telemetry 写入耗时 {elapsed:.2f}s"
