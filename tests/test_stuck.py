"""StuckDetector 单元测试：纯逻辑，用假 status 对象与显式时间戳。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.stuck import StuckDetector, is_move_phase


def st(phase: str, x: float = 0.0, y: float = 0.0, prog: str = "0/1"):
    return SimpleNamespace(phase=phase, base_x=x, base_y=y,
                           task_progress=prog)


@pytest.mark.parametrize("phase", [
    "nav->entry(p2p)",
    "nav->direct-target",
    "nav->table(SafePt+raise)",
    "global-nav->shelf",
    "creep-in",
])
def test_move_phases(phase):
    assert is_move_phase(phase) is True


@pytest.mark.parametrize("phase", [
    "global-scan-shelf",
    "deploy-arm",
    "close",
    "lift",
    "place",
    "retreat",
    "done",
    "",
    None,
    "some-unknown-phase",
])
def test_non_move_phases(phase):
    assert is_move_phase(phase) is False


def test_static_in_nav_triggers_after_threshold():
    det = StuckDetector(min_static_s=10, eps_m=0.1)
    assert det.update(st("nav->entry(p2p)", 0, 0), 0.0) is False
    assert det.update(st("nav->entry(p2p)", 0, 0), 5.0) is False
    assert det.update(st("nav->entry(p2p)", 0, 0), 10.0) is True
    assert det.is_stuck is True
    # 只触发一次
    assert det.update(st("nav->entry(p2p)", 0, 0), 11.0) is False


def test_scan_phase_never_triggers():
    det = StuckDetector(min_static_s=10, eps_m=0.1)
    assert det.update(st("global-scan-shelf", 0, 0), 0.0) is False
    assert det.update(st("global-scan-shelf", 0, 0), 1000.0) is False
    assert det.is_stuck is False


def test_movement_resets_anchor():
    det = StuckDetector(min_static_s=10, eps_m=0.1)
    assert det.update(st("nav->entry(p2p)", 0, 0), 0.0) is False
    # 移动超过 eps：锚点前移到 (1,0)，t=5
    assert det.update(st("nav->entry(p2p)", 1.0, 0), 5.0) is False
    assert det.update(st("nav->entry(p2p)", 1.0, 0), 14.0) is False
    assert det.update(st("nav->entry(p2p)", 1.0, 0), 15.0) is True


def test_progress_change_resets():
    det = StuckDetector(min_static_s=10, eps_m=0.1)
    assert det.update(st("nav->table(x)", 0, 0, prog="0/2"), 0.0) is False
    # 进度变了：重置，重新计时
    assert det.update(st("nav->table(x)", 0, 0, prog="1/2"), 8.0) is False
    assert det.update(st("nav->table(x)", 0, 0, prog="1/2"), 17.0) is False
    assert det.update(st("nav->table(x)", 0, 0, prog="1/2"), 18.0) is True


def test_phase_change_resets():
    det = StuckDetector(min_static_s=10, eps_m=0.1)
    assert det.update(st("nav->direct-target", 0, 0), 0.0) is False
    assert det.update(st("nav->entry(p2p)", 0, 0), 8.0) is False
    assert det.update(st("nav->entry(p2p)", 0, 0), 17.0) is False
    assert det.update(st("nav->entry(p2p)", 0, 0), 18.0) is True


def test_none_status_suspends():
    det = StuckDetector(min_static_s=10, eps_m=0.1)
    assert det.update(st("nav->entry(p2p)", 0, 0), 0.0) is False
    assert det.update(None, 5.0) is False
    # 断线后重新出现：锚点重置，不能把空档算成静止
    assert det.update(st("nav->entry(p2p)", 0, 0), 6.0) is False
    assert det.update(st("nav->entry(p2p)", 0, 0), 15.0) is False
    assert det.update(st("nav->entry(p2p)", 0, 0), 16.0) is True


def test_reset_clears_fired():
    det = StuckDetector(min_static_s=5, eps_m=0.1)
    det.update(st("nav->entry(p2p)", 0, 0), 0.0)
    assert det.update(st("nav->entry(p2p)", 0, 0), 5.0) is True
    det.reset()
    assert det.is_stuck is False
    assert det.update(st("nav->entry(p2p)", 0, 0), 100.0) is False


def test_invalid_thresholds():
    with pytest.raises(ValueError):
        StuckDetector(min_static_s=0)
    with pytest.raises(ValueError):
        StuckDetector(eps_m=-0.1)
