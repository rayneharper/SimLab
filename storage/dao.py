"""SQLite 数据访问层（DAO）。

- 所有 SQL 收敛在 Storage 类内，上层（UI/判定/批量）只调用方法；
- 单连接 + 可重入锁，支持从不同线程写入与查询（WAL 模式下读写不互斥）；
- telemetry 采用批量提交，避免 5Hz 写入拖慢采集。
"""

from __future__ import annotations

import csv
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SCHEMA_VERSION = 1

RUN_COLUMNS = (
    "run_id", "seed", "client_tag", "server_tag", "git_commit",
    "start_ts", "end_ts", "outcome", "success_count", "failed_count",
    "total_count", "duration_s", "path_length_m", "notes",
)


class Storage:
    """SQLite DAO。"""

    def __init__(self, db_path: str | Path,
                 telemetry_batch_size: int = 100) -> None:
        self.db_path = Path(db_path)
        if self.db_path.parent and not self.db_path.parent.exists():
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.telemetry_batch_size = max(1, int(telemetry_batch_size))
        self._lock = threading.RLock()
        self._telemetry_buf: list[tuple] = []
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._init_schema()

    # ---------------- 生命周期 ----------------
    def _init_schema(self) -> None:
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, SCHEMA_VERSION):
            raise RuntimeError(
                f"不支持的数据库版本 {version}（期望 {SCHEMA_VERSION}）")
        self._conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self.flush()
            if self._conn is not None:
                self._conn.close()
                self._conn = None  # type: ignore[assignment]

    def __enter__(self) -> "Storage":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # ---------------- runs ----------------
    def create_run(
        self,
        run_id: str,
        *,
        seed: Optional[int] = None,
        client_tag: Optional[str] = None,
        server_tag: Optional[str] = None,
        git_commit: Optional[str] = None,
        start_ts: Optional[float] = None,
        total_count: int = 0,
        notes: Optional[str] = None,
    ) -> None:
        """新建一局；run_id 重复会抛 sqlite3.IntegrityError（防止覆盖历史）。"""
        with self._lock:
            self._conn.execute(
                "INSERT INTO runs (run_id, seed, client_tag, server_tag, "
                "git_commit, start_ts, outcome, total_count, notes) "
                "VALUES (?, ?, ?, ?, ?, ?, 'running', ?, ?)",
                (run_id, seed, client_tag, server_tag, git_commit,
                 time.time() if start_ts is None else float(start_ts),
                 int(total_count), notes),
            )
            self._conn.commit()

    def update_run_result(
        self,
        run_id: str,
        *,
        outcome: Optional[str] = None,
        success_count: Optional[int] = None,
        failed_count: Optional[int] = None,
        total_count: Optional[int] = None,
        duration_s: Optional[float] = None,
        path_length_m: Optional[float] = None,
        end_ts: Optional[float] = None,
        notes: Optional[str] = None,
    ) -> int:
        values = {
            "outcome": outcome,
            "success_count": success_count,
            "failed_count": failed_count,
            "total_count": total_count,
            "duration_s": duration_s,
            "path_length_m": path_length_m,
            "end_ts": end_ts,
            "notes": notes,
        }
        fields = {k: v for k, v in values.items() if v is not None}
        if not fields:
            return 0
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE runs SET {sets} WHERE run_id = ?",
                (*fields.values(), run_id),
            )
            self._conn.commit()
            return cur.rowcount

    def has_run(self, run_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM runs WHERE run_id = ? LIMIT 1", (run_id,)
            ).fetchone()
            return row is not None

    def get_run(self, run_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            return None if row is None else dict(row)

    def _query_runs(
        self,
        limit: Optional[int],
        seed: Optional[int],
        outcome: Optional[str],
    ) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if seed is not None:
            where.append("seed = ?")
            params.append(int(seed))
        if outcome is not None:
            where.append("outcome = ?")
            params.append(outcome)
        sql = "SELECT * FROM runs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY start_ts DESC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params)]

    def query_runs(
        self,
        limit: Optional[int] = 50,
        *,
        seed: Optional[int] = None,
        outcome: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """按开始时间倒序查询；limit=None 表示不限。"""
        return self._query_runs(limit, seed, outcome)

    def run_count(self) -> int:
        with self._lock:
            return int(self._conn.execute(
                "SELECT COUNT(*) FROM runs").fetchone()[0])

    def mark_stale_runs_aborted(
        self, note: str = "stale: 进程在运行时退出") -> int:
        """把遗留的 running 记录标记为 aborted（应用崩溃/被杀后清理）。

        只应在新一局 create_run **之前**调用，避免误伤正在运行的记录。
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE runs SET outcome='aborted', "
                "notes=CASE WHEN notes IS NULL OR notes='' THEN ? "
                "ELSE notes || ' | ' || ? END "
                "WHERE outcome='running'",
                (note, note))
            self._conn.commit()
            return int(cur.rowcount or 0)

    # ---------------- tasks ----------------
    def add_task(
        self,
        run_id: str,
        seq: int,
        kind: str,
        *,
        item_id: Optional[str] = None,
        outcome: Optional[str] = None,
        t_start: Optional[float] = None,
        t_end: Optional[float] = None,
        retries: int = 0,
        detail: Optional[str] = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO tasks (run_id, seq, item_id, kind, outcome, "
                "t_start, t_end, retries, detail) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, int(seq), item_id, kind, outcome,
                 t_start, t_end, int(retries), detail),
            )
            self._conn.commit()

    def add_tasks(self, run_id: str,
                  tasks: Iterable[Mapping[str, Any]]) -> None:
        """批量添加任务；每项至少包含 kind。"""
        rows = []
        for seq, task in enumerate(tasks):
            rows.append((
                run_id, int(task.get("seq", seq)), task.get("item_id"),
                task["kind"], task.get("outcome"), task.get("t_start"),
                task.get("t_end"), int(task.get("retries", 0)),
                task.get("detail"),
            ))
        with self._lock:
            self._conn.executemany(
                "INSERT INTO tasks (run_id, seq, item_id, kind, outcome, "
                "t_start, t_end, retries, detail) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
            self._conn.commit()

    def update_task(
        self,
        run_id: str,
        seq: int,
        *,
        outcome: Optional[str] = None,
        t_start: Optional[float] = None,
        t_end: Optional[float] = None,
        retries: Optional[int] = None,
        detail: Optional[str] = None,
    ) -> int:
        values = {
            "outcome": outcome,
            "t_start": t_start,
            "t_end": t_end,
            "retries": retries,
            "detail": detail,
        }
        fields = {k: v for k, v in values.items() if v is not None}
        if not fields:
            return 0
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE tasks SET {sets} WHERE run_id = ? AND seq = ?",
                (*fields.values(), run_id, int(seq)),
            )
            self._conn.commit()
            return cur.rowcount

    def query_tasks(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM tasks WHERE run_id = ? ORDER BY seq",
                (run_id,)).fetchall()
            return [dict(r) for r in rows]

    # ---------------- telemetry ----------------
    def add_telemetry(
        self,
        run_id: str,
        tick: int,
        *,
        t: Optional[float] = None,
        x: Optional[float] = None,
        y: Optional[float] = None,
        yaw: Optional[float] = None,
        phase: Optional[str] = None,
        progress: Optional[str] = None,
        speed_lin: Optional[float] = None,
        speed_ang: Optional[float] = None,
        carrying: Optional[bool] = None,
    ) -> None:
        row = (
            run_id, int(tick), t, x, y, yaw, phase, progress,
            speed_lin, speed_ang,
            None if carrying is None else int(bool(carrying)),
        )
        with self._lock:
            self._telemetry_buf.append(row)
            if len(self._telemetry_buf) >= self.telemetry_batch_size:
                self._flush_telemetry_locked()

    def _flush_telemetry_locked(self) -> int:
        if not self._telemetry_buf:
            return 0
        rows, self._telemetry_buf = self._telemetry_buf, []
        self._conn.executemany(
            "INSERT OR REPLACE INTO telemetry "
            "(run_id, tick, t, x, y, yaw, phase, progress, "
            " speed_lin, speed_ang, carrying) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        self._conn.commit()
        return len(rows)

    def flush(self) -> int:
        """立即写入缓冲区中的 telemetry。"""
        with self._lock:
            return self._flush_telemetry_locked()

    def query_telemetry(
        self, run_id: str, limit: Optional[int] = None
    ) -> list[dict[str, Any]]:
        self.flush()
        sql = "SELECT * FROM telemetry WHERE run_id = ? ORDER BY tick"
        params: list[Any] = [run_id]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params)]

    # ---------------- events ----------------
    def add_event(
        self,
        run_id: str,
        seq: int,
        event_type: str,
        *,
        t: Optional[float] = None,
        payload: Optional[Any] = None,
    ) -> None:
        if payload is None:
            payload_text = None
        elif isinstance(payload, (dict, list)):
            payload_text = json.dumps(payload, ensure_ascii=False)
        else:
            payload_text = str(payload)
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO events (run_id, seq, t, type, payload) "
                "VALUES (?, ?, ?, ?, ?)",
                (run_id, int(seq), t, event_type, payload_text),
            )
            self._conn.commit()

    def query_events(
        self,
        run_id: str,
        *,
        event_type: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM events WHERE run_id = ?"
        params: list[Any] = [run_id]
        if event_type is not None:
            sql += " AND type = ?"
            params.append(event_type)
        sql += " ORDER BY seq"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params)]

    # ---------------- 导出 ----------------
    def export_runs_csv(
        self,
        path: str | Path,
        *,
        seed: Optional[int] = None,
        outcome: Optional[str] = None,
    ) -> int:
        """导出 runs 表为 CSV，返回导出行数。"""
        rows = self._query_runs(None, seed, outcome)
        out = Path(path)
        if out.parent and not out.parent.exists():
            out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=RUN_COLUMNS,
                                    extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        return len(rows)
