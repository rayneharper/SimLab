"""core.judge 判定器单元测试。

覆盖：fixtures 真实成功局、done 有失败 → partial、超时、crashed、aborted、
两种 task_progress 格式、同品类 FIFO、掉落重试、事件缺失兜底、EventRecord 兼容。
"""

from __future__ import annotations

from pathlib import Path

from core.judge import (
    ProgressCounts,
    judge_run,
    parse_progress,
)
from core.ros_bridge import (
    EventRecord,
    StatusView,
    TaskInfo,
    TaskTarget,
    parse_event,
    parse_status,
    parse_task,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


# ============================================================
# 辅助
# ============================================================
def make_task(kinds, ids=None) -> TaskInfo:
    targets = tuple(
        TaskTarget(id=(ids[i] if ids else f"item_run_test_{i + 1:02d}"), kind=kind)
        for i, kind in enumerate(kinds)
    )
    return TaskInfo(schema_version=1, run_prefix="run_test",
                    count=len(targets), targets=targets)


def ev(etype: str, **data) -> dict:
    return {"event": etype, **data}


def make_status(phase: str = "done", progress: str = "1/1") -> StatusView:
    return StatusView(phase=phase, task_progress=progress)


def load_fixture_events() -> list[EventRecord]:
    events: list[EventRecord] = []
    for index, line in enumerate(
            (FIXTURES / "event.jsonl").read_text(encoding="utf-8").splitlines()):
        if not line.strip():
            continue
        parsed = parse_event(line)
        events.append(EventRecord(
            seq=index + 1,
            type=parsed["type"],
            t=parsed["t"],
            tick=parsed["tick"],
            data=parsed["data"],
            rx_mono=0.0,
        ))
    return events


# ============================================================
# 解析
# ============================================================
def test_parse_progress_supports_both_formats():
    assert parse_progress("3/5") == ProgressCounts(ok=3, failed=0, total=5)
    assert parse_progress(" OK:3 Fail:1 All:5 ") == ProgressCounts(
        ok=3, failed=1, total=5)
    assert parse_progress("0/1") == ProgressCounts(ok=0, failed=0, total=1)


def test_parse_progress_rejects_invalid_text():
    assert parse_progress("") is None
    assert parse_progress(None) is None
    assert parse_progress("nonsense") is None


# ============================================================
# fixtures 真实局
# ============================================================
def test_fixture_run_is_success():
    task = parse_task(
        (FIXTURES / "task.jsonl").read_text(encoding="utf-8").strip())
    last_status = parse_status(
        (FIXTURES / "status.jsonl").read_text(
            encoding="utf-8").strip().splitlines()[-1])

    result = judge_run(
        task, load_fixture_events(),
        final_status=last_status, terminal_state="Archived")

    assert result.outcome == "success"
    assert (result.success_count, result.failed_count,
            result.total_count) == (1, 0, 1)
    assert len(result.items) == 1
    assert result.items[0].kind == "sanmingzhi"
    assert result.items[0].outcome == "success"


def test_eventrecord_and_dict_events_are_equivalent():
    task = make_task(["pingguo"])
    event = EventRecord(
        seq=1, type="grasp_success", t=1.0, tick=1,
        data={"kind": "pingguo", "assigned_xyz": [0.0, 0.0, 0.5]},
        rx_mono=2.0,
    )
    result = judge_run(
        task, [event], final_status=make_status(progress="1/1"))
    assert result.outcome == "success"
    assert result.items[0].success_attempts == 1


# ============================================================
# 单局终态
# ============================================================
def test_done_with_failure_is_partial():
    task = make_task(["pingguo", "kele"])
    events = [
        ev("grasp_success", kind="pingguo", assigned_xyz=[0, 0, 0]),
        ev("grasp_failed_empty_gripper", kind="kele",
           assigned_xyz=[1, 1, 1]),
    ]
    result = judge_run(
        task, events,
        final_status=make_status(progress="OK:1 Fail:1 All:2"))

    assert result.outcome == "partial"
    assert [item.outcome for item in result.items] == ["success", "failed"]
    assert (result.success_count, result.failed_count,
            result.total_count) == (1, 1, 2)


def test_run_timeout_maps_to_timeout():
    result = judge_run(
        make_task(["pingguo"]), [],
        final_status=make_status(phase="nav-direct-target", progress="0/1"),
        terminal_state="Failed", error="run timeout")
    assert result.outcome == "timeout"
    assert result.items[0].outcome == "pending"


def test_server_exit_maps_to_crashed():
    result = judge_run(
        make_task(["pingguo"]), [],
        final_status=make_status(phase="deploy", progress="0/1"),
        terminal_state="Failed", error="server exited")
    assert result.outcome == "crashed"


def test_user_stop_maps_to_aborted():
    result = judge_run(
        make_task(["pingguo"]), [], final_status=None,
        terminal_state="Aborted")
    assert result.outcome == "aborted"
    assert result.items[0].outcome == "pending"


# ============================================================
# 单件判定
# ============================================================
def test_same_kind_targets_match_fifo():
    task = make_task(["kele", "kele"],
                     ids=["item_run_x_01", "item_run_x_02"])
    events = [
        ev("grasp_success", kind="kele", assigned_xyz=[0, 0, 0]),
        ev("grasp_success", kind="kele", assigned_xyz=[1, 0, 0]),
    ]
    result = judge_run(
        task, events, final_status=make_status(progress="2/2"))

    assert result.outcome == "success"
    assert [item.outcome for item in result.items] == ["success", "success"]
    assert [item.success_attempts for item in result.items] == [1, 1]


def test_assignment_coordinates_match_specific_target():
    task = make_task(["kele", "kele"],
                     ids=["item_run_x_01", "item_run_x_02"])
    events = [
        ev("optimal_assignment", assigned=[
            {"order": 1, "kind": "kele", "xyz": [0.0, 0.0, 0.5]},
            {"order": 2, "kind": "kele", "xyz": [1.0, 0.0, 0.5]},
        ]),
        # 先抓第二件：坐标应把它归到 seq=2
        ev("grasp_success", kind="kele", assigned_xyz=[1.0, 0.0, 0.5]),
        ev("grasp_success", kind="kele", assigned_xyz=[0.0, 0.0, 0.5]),
    ]
    result = judge_run(
        task, events, final_status=make_status(progress="2/2"))

    assert [item.outcome for item in result.items] == ["success", "success"]


def test_drop_then_regrasp_counts_as_success():
    task = make_task(["sanmingzhi"])
    events = [
        ev("grasp_success", kind="sanmingzhi", assigned_xyz=[0, 0, 0.5]),
        ev("drop_detected", kind="sanmingzhi"),
        ev("drop_reassigned", kind="sanmingzhi", xyz=[0.2, 0, 0.5]),
        ev("grasp_success", kind="sanmingzhi", assigned_xyz=[0.2, 0, 0.5]),
    ]
    result = judge_run(
        task, events, final_status=make_status(progress="1/1"))

    assert result.outcome == "success"
    item = result.items[0]
    assert item.outcome == "success"
    assert item.success_attempts == 2
    assert item.drops == 1


def test_direct_target_timeout_then_success():
    task = make_task(["pingguo"])
    events = [
        ev("direct_target_timeout", kind="pingguo",
           assigned_xyz=[0, 0, 0.5]),
        ev("grasp_success", kind="pingguo", assigned_xyz=[0, 0, 0.5]),
    ]
    result = judge_run(
        task, events, final_status=make_status(progress="1/1"))

    assert result.outcome == "success"
    assert result.items[0].success_attempts == 1
    assert result.items[0].fail_attempts == 1
    assert "曾判定失败，后续重试成功" in " ".join(result.items[0].detail)


# ============================================================
# 事件缺失 / 进度不一致
# ============================================================
def test_missing_events_fall_back_to_progress():
    task = make_task(["pingguo", "kele"])
    result = judge_run(
        task, [], final_status=make_status(progress="2/2"))

    assert result.outcome == "success"
    assert [item.outcome for item in result.items] == ["success", "success"]
    assert any("task_progress" in note for note in result.notes)


def test_progress_failure_wins_over_success_events():
    task = make_task(["pingguo", "kele"])
    events = [
        ev("grasp_success", kind="pingguo", assigned_xyz=[0, 0, 0]),
        ev("grasp_success", kind="kele", assigned_xyz=[1, 1, 1]),
    ]
    result = judge_run(
        task, events,
        final_status=make_status(progress="OK:1 Fail:1 All:2"))

    assert result.outcome == "partial"


def test_no_task_falls_back_to_progress_counts():
    result = judge_run(
        None, [], final_status=make_status(progress="OK:2 Fail:0 All:2"),
        terminal_state="Archived")
    assert result.outcome == "success"
    assert (result.success_count, result.failed_count,
            result.total_count) == (2, 0, 2)
    assert result.items == ()


# ============================================================
# 卡死（stuck）
# ============================================================
def test_stuck_overrides_aborted():
    task = make_task(["pingguo"])
    result = judge_run(
        task, [], final_status=None,
        terminal_state="Aborted", stuck=True)
    assert result.outcome == "stuck"
    assert any("stuck" in note for note in result.notes)


def test_stuck_flag_ignored_when_archived_done():
    # 已完成归档的局不应因 stuck 标志被改判（防御性）
    task = make_task(["pingguo"])
    result = judge_run(
        task, [], final_status=make_status(phase="done", progress="1/1"),
        terminal_state="Archived", stuck=True)
    assert result.outcome != "stuck"
