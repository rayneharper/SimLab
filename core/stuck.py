"""卡死检测（纯逻辑）。

机器人卡在障碍物上时，原来只能等每局 40 分钟的 Running 超时（批量还会
再重试一次），一次卡死白耗近 1.5 小时。本模块按 ``/diag/status`` 的
位置/相位/进度判定"应移动却长时间不动"，让编排器提前中止。

判定口径（依据 seed=23 真实 status 的相位分布）：

- **应移动相位**：``nav->*``（``nav->entry(p2p)`` / ``nav->direct-target`` /
  ``nav->table(...)`` 等）、``global-nav->shelf``、``creep-in``；
- **豁免相位**：``global-scan-shelf``（开局全场扫描，底盘基本不动是正常的）、
  ``deploy*`` / ``close`` / ``lift`` / ``place`` / ``retreat``（操作期底盘静止
  正常）、``done``，以及空相位；
- 命中条件：同一应移动相位下，位置相对锚点连续 ``min_static_s`` 秒位移
  ``< eps_m``，且 ``task_progress`` 未变；
- 相位切换、进度变化、或明显位移都会**重置锚点**，避免误判。

本模块不依赖 ROS / Qt，``status`` 只需有 ``phase`` / ``base_x`` / ``base_y`` /
``task_progress`` 属性，便于用假对象单测。
"""

from __future__ import annotations

import math
from typing import Any, Optional

# 操作期/收尾等底盘本来就静止的相位
NON_MOVE_PHASES = frozenset({"done", "close", "lift", "place", "retreat"})
# 精确匹配的应移动相位
MOVE_PHASES_EXACT = frozenset({"creep-in"})


def is_move_phase(phase: Optional[str]) -> bool:
    """该相位下底盘是否"应当移动"（据此才做卡死判定）。"""
    name = (phase or "").strip()
    if not name:
        return False
    if name.startswith("global-scan"):   # 开局全场扫描
        return False
    if name.startswith("deploy"):        # 部署/操作
        return False
    if name in NON_MOVE_PHASES:
        return False
    if name.startswith("nav->"):         # 各类导航
        return True
    if name.startswith("global-nav"):    # global-nav->shelf
        return True
    return name in MOVE_PHASES_EXACT     # creep-in


class StuckDetector:
    """逐帧喂入 status，判定是否卡死。

    用法::

        det = StuckDetector(min_static_s=180, eps_m=0.15)
        stuck = det.update(status, time.monotonic())   # 每 ~2s 调一次
    """

    def __init__(self, *, min_static_s: float = 180.0,
                 eps_m: float = 0.15) -> None:
        if min_static_s <= 0:
            raise ValueError("min_static_s must be > 0")
        if eps_m < 0:
            raise ValueError("eps_m must be >= 0")
        self.min_static_s = float(min_static_s)
        self.eps_m = float(eps_m)
        self._active = False
        self._anchor = (0.0, 0.0)
        self._anchor_t = 0.0
        self._progress = ""
        self._phase = ""
        self._fired = False

    # ---------------- 生命周期 ----------------
    def reset(self) -> None:
        """新一局开始前清空内部状态。"""
        self._active = False
        self._anchor = (0.0, 0.0)
        self._anchor_t = 0.0
        self._progress = ""
        self._phase = ""
        self._fired = False

    @property
    def is_stuck(self) -> bool:
        return self._fired

    # ---------------- 判定 ----------------
    def update(self, status: Any, now: float) -> bool:
        """喂入一帧 status；返回本次是否**首次**判定为卡死。"""
        if self._fired:
            return False
        if status is None:
            # 无状态（断线/未接单）：暂停累计，避免把空档误算成静止
            self._active = False
            return False

        phase = str(getattr(status, "phase", "") or "")
        if not is_move_phase(phase):
            self._active = False
            self._phase = phase
            return False

        try:
            x = float(getattr(status, "base_x"))
            y = float(getattr(status, "base_y"))
        except (TypeError, ValueError):
            self._active = False
            return False

        progress = str(getattr(status, "task_progress", "") or "")
        if (not self._active or progress != self._progress
                or phase != self._phase):
            self._activate(x, y, now, progress, phase)
            return False

        ax, ay = self._anchor
        if math.hypot(x - ax, y - ay) >= self.eps_m:
            # 有明显位移：把锚点前移，重新计时
            self._anchor = (x, y)
            self._anchor_t = now
            return False

        if now - self._anchor_t >= self.min_static_s:
            self._fired = True
            return True
        return False

    def _activate(self, x: float, y: float, now: float,
                  progress: str, phase: str) -> None:
        self._active = True
        self._anchor = (x, y)
        self._anchor_t = now
        self._progress = progress
        self._phase = phase
