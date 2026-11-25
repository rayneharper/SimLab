"""ReplaySource 离线回放测试（不依赖 ROS / Qt / 仿真）。"""

import pytest

from core.replay_source import DEFAULT_FIXTURES, ReplaySource


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def replay():
    clock = FakeClock()
    source = ReplaySource(DEFAULT_FIXTURES, speed=1.0, now_fn=clock)
    return source, clock


def test_fixture_metadata(replay):
    source, _ = replay
    assert source.status_total == 1340
    assert source.event_total == 36
    assert source.duration_s == pytest.approx(312.63)


def test_initial_snapshot_after_start(replay):
    source, _ = replay
    source.start()
    snap = source.snapshot()
    assert snap.status is not None
    assert snap.status_count == 1
    assert snap.connected is True
    assert snap.waiting_task is False
    assert snap.has_status_ever is True
    assert snap.task is not None and snap.task.count == 1
    assert snap.global_map is not None and snap.global_map.total == 45
    assert len(snap.trajectory) == 1
    assert snap.event_count == 0
    assert snap.error_count == 0


def test_progress_follows_clock(replay):
    source, clock = replay
    source.start()
    clock.advance(10.0)
    snap = source.snapshot()
    assert 40 <= snap.status_count <= 46
    assert snap.status.phase != "done"
    assert len(snap.trajectory) >= 3
    assert snap.event_count <= 3
    # status 每 ~0.23s 一条，回放时钟应保持"新鲜"
    assert snap.last_status_age is not None
    assert snap.last_status_age < 1.0 / source.status_rate_hz


def test_replay_to_end(replay):
    source, clock = replay
    source.start()
    clock.advance(400.0)
    snap = source.snapshot()
    assert snap.status_count == 1340
    assert snap.status.phase == "done"
    assert snap.status.task_progress == "1/1"
    assert snap.event_count == 36
    assert source.finished is True
    assert source.sim_time_s == pytest.approx(source.duration_s)
    assert source.progress == pytest.approx(1.0)

    assert len(snap.trajectory) > 100
    xs = [p[0] for p in snap.trajectory]
    ys = [p[1] for p in snap.trajectory]
    assert -2.5 <= min(xs) and max(xs) <= 2.5
    assert -3.75 <= min(ys) and max(ys) <= 3.75


def test_speed_multiplier():
    clock = FakeClock()
    source = ReplaySource(DEFAULT_FIXTURES, speed=10.0, now_fn=clock)
    source.start()
    clock.advance(31.3)  # 313s 回放时间 > 312.63s
    snap = source.snapshot()
    assert source.finished is True
    assert snap.status_count == 1340


def test_counts_monotonic_and_event_order(replay):
    source, clock = replay
    source.start()
    previous = (0, 0, 0)
    snap = source.snapshot()
    for step in (0.5, 1.0, 2.0, 5.0, 30.0, 300.0):
        clock.advance(step)
        snap = source.snapshot()
        assert snap.status_count >= previous[0]
        assert len(snap.trajectory) >= previous[1]
        assert snap.event_count >= previous[2]
        previous = (snap.status_count, len(snap.trajectory), snap.event_count)

    seqs = [event.seq for event in snap.events]
    assert seqs == list(range(1, len(seqs) + 1))
    assert snap.events[0].type == "global_scan_shelf_done_next"


def test_stop_freezes_state(replay):
    source, clock = replay
    source.start()
    clock.advance(5.0)
    before = source.snapshot()
    source.stop()
    clock.advance(100.0)
    after = source.snapshot()
    assert after.status_count == before.status_count
    assert after.connected is False
    source.stop()  # 幂等


def test_invalid_speed():
    with pytest.raises(ValueError):
        ReplaySource(DEFAULT_FIXTURES, speed=0)


def test_empty_fixtures_dir(tmp_path):
    source = ReplaySource(tmp_path, now_fn=FakeClock())
    source.start()
    snap = source.snapshot()
    assert snap.status is None
    assert snap.status_count == 0
    assert snap.connected is False
    assert snap.waiting_task is True
    assert source.duration_s == 0.0
