"""单局与单件结果判定（Step 6）。

判定口径（与 CLAUDE.md / 交接文档一致）：

- **单局**：`done` 且 `OK == All` → ``success``；`done` 但有失败 → ``partial``；
  运行超时 → ``timeout``；容器退出 → ``crashed``；用户停止 → ``aborted``。
- **单件**：以 ``/diag/event`` 为准，不以 ``task_progress`` 递增为准。
  ``grasp_success`` 记成功；``grasp_failed_empty_gripper`` /
  ``direct_target_timeout`` / ``drop_detected`` 记失败证据。
  同一订单里同品类多件时，按事件顺序 + FIFO 归属到目标（v1 约定）。

本模块是**纯逻辑**：不依赖 ROS / Qt / 数据库 / 文件系统，可直接用 fixtures
或构造的字典事件单测。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Sequence

# 判定相关事件
SUCCESS_EVENT = "grasp_success"
FAILURE_EVENTS = {
    "grasp_failed_empty_gripper",       # 夹爪空载（客户端会重试/requeue）
    "grasp_first_fail_retry_same",      # 首次失败，原地重试
    "grasp_fail_second_enter_arm_reset",  # 二次失败，回队尾
    "direct_target_timeout",            # 直取目标超时（终态失败证据）
}
DROP_EVENT = "drop_detected"
ASSIGNMENT_EVENT = "optimal_assignment"

_SIMPLE_PROGRESS_RE = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*$")
_DETAIL_PROGRESS_RE = re.compile(
    r"^\s*OK\s*:\s*(\d+)\s*Fail\s*:\s*(\d+)\s*All\s*:\s*(\d+)\s*$",
    re.IGNORECASE,
)
_ORDER_SUFFIX_RE = re.compile(r"(\d+)\s*$")


# ============================================================
# 数据模型
# ============================================================
@dataclass(frozen=True)
class ProgressCounts:
    """`task_progress` 的解析结果。"""

    ok: int
    failed: int
    total: int


@dataclass(frozen=True)
class ItemResult:
    """单品判定结果。"""

    seq: int                     # 1-based 顺序
    item_id: str
    kind: str
    outcome: str                 # success / failed / pending
    success_attempts: int = 0
    fail_attempts: int = 0
    drops: int = 0
    detail: tuple[str, ...] = ()


@dataclass(frozen=True)
class JudgeResult:
    """单局判定结果。"""

    outcome: str                 # success/partial/failed/timeout/crashed/aborted
    success_count: int
    failed_count: int
    total_count: int
    items: tuple[ItemResult, ...] = ()
    notes: tuple[str, ...] = ()
    progress: Optional[ProgressCounts] = None


@dataclass
class _ItemState:
    seq: int
    item_id: str
    kind: str
    order_hint: Optional[int] = None
    xyz: Optional[tuple[float, float, float]] = None
    success_attempts: int = 0
    fail_attempts: int = 0
    drops: int = 0
    success_seen: bool = False
    terminal_fail: bool = False
    notes: list[str] = field(default_factory=list)


# ============================================================
# 纯解析辅助
# ============================================================
def parse_progress(text: str | None) -> Optional[ProgressCounts]:
    """解析 ``task_progress`` 的两种格式。

    - ``"3/5"``：已完成 3 / 共 5；
    - ``"OK:3 Fail:1 All:5"``：成功 3、失败 1、共 5。
    """
    if not text:
        return None
    detail = _DETAIL_PROGRESS_RE.match(str(text))
    if detail:
        ok, failed, total = (int(g) for g in detail.groups())
        return ProgressCounts(ok=ok, failed=failed, total=total)
    simple = _SIMPLE_PROGRESS_RE.match(str(text))
    if simple:
        ok, total = (int(g) for g in simple.groups())
        return ProgressCounts(ok=ok, failed=0, total=total)
    return None


def _event_type(event: Any) -> str:
    if hasattr(event, "type"):
        return str(getattr(event, "type"))
    if isinstance(event, Mapping):
        return str(event.get("event") or event.get("type") or "")
    return ""


def _event_data(event: Any) -> Mapping[str, Any]:
    if hasattr(event, "data"):
        data = getattr(event, "data")
        return data if isinstance(data, Mapping) else {}
    if isinstance(event, Mapping):
        return {k: v for k, v in event.items()
                if k not in {"event", "type", "t", "tick"}}
    return {}


def _as_xyz(value: Any) -> Optional[tuple[float, float, float]]:
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        try:
            return (float(value[0]), float(value[1]), float(value[2]))
        except (TypeError, ValueError):
            return None
    return None


def _order_from_id(item_id: str) -> Optional[int]:
    match = _ORDER_SUFFIX_RE.search(item_id or "")
    return int(match.group(1)) if match else None


def _build_states(task: Any) -> list[_ItemState]:
    targets = getattr(task, "targets", None) or ()
    states: list[_ItemState] = []
    for index, target in enumerate(targets):
        item_id = str(getattr(target, "id", "") or "")
        kind = str(getattr(target, "kind", "") or "")
        states.append(_ItemState(
            seq=index + 1,
            item_id=item_id,
            kind=kind,
            order_hint=_order_from_id(item_id) or (index + 1),
        ))
    return states


def _choose_state(
    states: Sequence[_ItemState],
    kind: str,
    *,
    xyz: Optional[tuple[float, float, float]] = None,
    order: Optional[int] = None,
    active: Optional[int] = None,
    prefer_active: bool = False,
) -> Optional[int]:
    """把一条事件归属到某个目标。

    优先级：order → xyz 最近 → （失败/掉落类）当前活跃件 → 同品类 FIFO。
    成功事件不优先用活跃指针，否则同品类多件会一直记到第一件上。
    """
    if not states:
        return None

    if order is not None:
        for index, state in enumerate(states):
            if state.seq != order and state.order_hint != order:
                continue
            if kind and state.kind != kind:
                continue
            return index

    if xyz is not None:
        best_index, best_dist = None, float("inf")
        for index, state in enumerate(states):
            if kind and state.kind != kind:
                continue
            if state.xyz is None:
                continue
            dist = sum((a - b) ** 2 for a, b in zip(state.xyz, xyz))
            if dist < best_dist:
                best_index, best_dist = index, dist
        if best_index is not None:
            return best_index

    if prefer_active and active is not None and 0 <= active < len(states):
        state = states[active]
        if not kind or state.kind == kind:
            return active

    if kind:
        candidates = [i for i, s in enumerate(states) if s.kind == kind]
        unresolved = [i for i in candidates if not states[i].success_seen]
        if unresolved:
            return unresolved[0]
        if candidates:
            return candidates[-1]

    for index, state in enumerate(states):
        if not state.success_seen:
            return index
    return None


def _bind_assignment(
    states: Sequence[_ItemState], data: Mapping[str, Any]
) -> None:
    assigned = data.get("assigned")
    if not isinstance(assigned, (list, tuple)):
        return
    for entry in assigned:
        if not isinstance(entry, Mapping):
            continue
        kind = str(entry.get("kind") or "")
        try:
            order = int(entry.get("order"))
        except (TypeError, ValueError):
            order = None
        index = _choose_state(states, kind, order=order)
        if index is None:
            continue
        xyz = _as_xyz(entry.get("xyz"))
        if xyz is not None:
            states[index].xyz = xyz


def _apply_events(
    states: list[_ItemState], events: Iterable[Any]
) -> tuple[int, list[str]]:
    """处理事件流，返回 (被事件命中的单件数, notes)。"""
    touched: set[int] = set()
    notes: list[str] = []
    active: Optional[int] = None

    for event in events:
        etype = _event_type(event)
        if not etype:
            continue
        data = _event_data(event)

        if etype == ASSIGNMENT_EVENT:
            _bind_assignment(states, data)
            continue

        kind = str(data.get("kind") or "")
        xyz = _as_xyz(data.get("assigned_xyz") or data.get("xyz"))
        index = _choose_state(
            states, kind, xyz=xyz, active=active,
            prefer_active=(etype != SUCCESS_EVENT))
        if index is None:
            continue
        state = states[index]
        touched.add(index)

        if etype == SUCCESS_EVENT:
            state.success_attempts += 1
            if state.terminal_fail:
                state.notes.append("曾判定失败，后续重试成功")
                state.terminal_fail = False
            state.success_seen = True
            active = index
        elif etype in FAILURE_EVENTS:
            state.fail_attempts += 1
            if etype == "direct_target_timeout":
                state.terminal_fail = True
            active = index
        elif etype == DROP_EVENT:
            state.drops += 1
            active = index
        elif etype == "drop_reassigned":
            # 掉落件重新分配坐标：更新目标 xyz，便于后续 grasp_success 匹配
            if xyz is not None:
                state.xyz = xyz
            active = index

    return len(touched), notes


def _reconcile_with_progress(
    states: list[_ItemState],
    progress: Optional[ProgressCounts],
    notes: list[str],
) -> None:
    """当事件流缺失时，用 task_progress 做保守兜底（不覆盖事件证据）。"""
    if progress is None or not states:
        return

    def _is_pending(state: _ItemState) -> bool:
        return (not state.success_seen and not state.terminal_fail
                and not state.fail_attempts and not state.drops)

    success_count = sum(1 for s in states if s.success_seen)
    pending = [s for s in states if _is_pending(s)]

    if progress.failed == 0 and progress.ok >= progress.total:
        # 进度显示全部成功：补齐事件缺失的件（事件证据仍优先）
        filled = 0
        for state in states:
            if _is_pending(state):
                state.success_seen = True
                state.notes.append("依据 task_progress 补齐成功")
                filled += 1
        if filled:
            notes.append(
                f"有 {filled} 件缺少事件证据，按 task_progress={progress.ok}/"
                f"{progress.total} 补齐为成功")
    elif success_count == 0 and progress.ok > 0:
        # 完全没有抓取事件时，才用 progress 推断（避免事件正常时被覆盖）
        for state in states[:min(progress.ok, len(states))]:
            state.success_seen = True
            state.notes.append("依据 task_progress 推断成功（未捕获 grasp_success）")
        notes.append(
            f"未捕获抓取事件，按 task_progress={progress.ok}/{progress.total} 推断")

    if progress.failed > 0:
        explicit_failed = sum(
            1 for s in states if not s.success_seen
            and (s.terminal_fail or s.fail_attempts or s.drops))
        shortfall = progress.failed - explicit_failed
        if shortfall > 0:
            for state in pending[-shortfall:]:
                state.terminal_fail = True
                state.notes.append("依据 task_progress 的 Fail 计数判失败")
            if shortfall <= len(pending):
                notes.append(
                    f"task_progress 报告 Fail:{progress.failed}，已按事件补齐")


def _finalize_items(states: Sequence[_ItemState]) -> tuple[ItemResult, ...]:
    items: list[ItemResult] = []
    for state in states:
        details = list(state.notes)
        if state.success_attempts > 1:
            details.append(f"抓取成功 {state.success_attempts} 次")
        if state.fail_attempts:
            details.append(f"抓取失败 {state.fail_attempts} 次")
        if state.drops:
            details.append(f"掉落 {state.drops} 次")
        if state.success_seen:
            if state.fail_attempts or state.drops:
                details.insert(0, "重试/掉落后续抓取成功")
            outcome = "success"
        elif state.terminal_fail or state.fail_attempts or state.drops:
            outcome = "failed"
        else:
            outcome = "pending"
        items.append(ItemResult(
            seq=state.seq,
            item_id=state.item_id,
            kind=state.kind,
            outcome=outcome,
            success_attempts=state.success_attempts,
            fail_attempts=state.fail_attempts,
            drops=state.drops,
            detail=tuple(details),
        ))
    return tuple(items)


def _decide_outcome(
    *,
    terminal_state: str,
    error: Optional[str],
    done: bool,
    items: Sequence[ItemResult],
    progress: Optional[ProgressCounts],
    notes: list[str],
    stuck: bool = False,
) -> str:
    if stuck and terminal_state != "Archived":
        notes.append("检测到长时间位置停滞（stuck），提前中止")
        return "stuck"
    if terminal_state == "Aborted":
        return "aborted"
    if terminal_state == "Failed":
        message = (error or "").lower()
        if "timeout" in message:
            return "timeout"
        if "server exited" in message:
            return "crashed"
        return "failed"

    # Archived：说明完成信号已到；仍以 phase/task_progress 复核
    if not done:
        notes.append("归档时 phase 不是 done，按失败处理")
        return "failed"

    failed = sum(1 for item in items if item.outcome == "failed")
    pending = sum(1 for item in items if item.outcome == "pending")
    total = len(items)

    if total == 0:
        if progress is not None and progress.total > 0:
            if progress.failed == 0 and progress.ok >= progress.total:
                return "success"
            if progress.failed > 0:
                return "partial"
        notes.append("无法确定订单件数，判为 failed")
        return "failed"

    if failed > 0 or (progress is not None and progress.failed > 0):
        if pending:
            notes.append(f"存在 {pending} 件未判定，但已确认 {failed} 件失败")
        return "partial"
    if pending:
        notes.append(f"存在 {pending} 件未判定（缺少事件证据）")
        return "failed"
    if progress is not None and not (
            progress.failed == 0 and progress.ok >= progress.total):
        notes.append(
            f"事件显示全部成功，但 task_progress={progress.ok}/"
            f"{progress.total} Fail:{progress.failed}，以进度为准")
        return "partial"
    return "success"


# ============================================================
# 对外入口
# ============================================================
def judge_run(
    task: Any,
    events: Iterable[Any],
    *,
    final_status: Any = None,
    terminal_state: str = "Archived",
    error: Optional[str] = None,
    total_count: Optional[int] = None,
    stuck: bool = False,
) -> JudgeResult:
    """判定一局。

    参数
    ----
    task : TaskInfo | None
        ``/supermarket_sorting/task`` 解析结果（``core.ros_bridge.TaskInfo``）。
    events : Iterable
        ``EventRecord`` 或 ``{"event": ..., ...}`` 形式的字典。
    final_status : StatusView | None
        最后一个 ``/diag/status``；用于取 ``phase`` 与 ``task_progress``。
    terminal_state : str
        Episode 终态：``Archived`` / ``Failed`` / ``Aborted``。
    error : str | None
        Episode 的错误信息（``run timeout`` / ``server exited`` 等）。
    total_count : int | None
        额外提供的任务总数（例如来自启动配置）。
    stuck : bool
        编排器是否因长时间位置停滞而提前中止本局；为真时判定为 ``stuck``。
    """
    states = _build_states(task)
    progress = parse_progress(
        getattr(final_status, "task_progress", None)
        if final_status is not None else None)
    notes: list[str] = []

    touched, event_notes = _apply_events(states, events)
    notes.extend(event_notes)
    if states and touched == 0:
        notes.append("未将任何事件归属到任务（事件缺失或品类不匹配）")

    _reconcile_with_progress(states, progress, notes)
    items = _finalize_items(states)

    phase = str(getattr(final_status, "phase", "") or "") \
        if final_status is not None else ""
    if terminal_state == "Archived":
        done = phase == "done" if final_status is not None else True
    else:
        done = False

    outcome = _decide_outcome(
        terminal_state=terminal_state,
        error=error,
        done=done,
        items=items,
        progress=progress,
        notes=notes,
        stuck=stuck,
    )

    success_count = sum(1 for item in items if item.outcome == "success")
    failed_count = sum(1 for item in items if item.outcome == "failed")
    if not items and progress is not None:
        # 没有任务信息时（极端情况），退化为进度计数
        success_count, failed_count = progress.ok, progress.failed

    task_total = int(getattr(task, "count", 0) or 0) if task is not None else 0
    candidates = [len(items), task_total]
    if progress is not None:
        candidates.append(progress.total)
    if total_count is not None:
        candidates.append(int(total_count))
    total = max(candidates) if candidates else 0
    if total == 0 and (success_count or failed_count):
        total = success_count + failed_count

    if progress is not None and outcome in {"success", "partial"}:
        if success_count < progress.ok:
            notes.append(
                f"事件判定成功 {success_count} 件，少于 task_progress 的 "
                f"{progress.ok} 件（保留事件口径）")

    return JudgeResult(
        outcome=outcome,
        success_count=success_count,
        failed_count=failed_count,
        total_count=total,
        items=items,
        notes=tuple(notes),
        progress=progress,
    )
