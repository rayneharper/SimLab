"""Live 页：2D 场地 + 位姿 + 轨迹 + 状态栏 + 任务面板 + 连接状态。"""

from __future__ import annotations

import math
from typing import Optional

from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PyQt5.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.ros_bridge import Snapshot
from ui.scene import (
    ARENA,
    DELIVERY_TABLE,
    SHELVES,
    SHELF_HALF_X,
    SHELF_HALF_Y,
    SHELF_Y,
    START_ZONE,
    TABLE_HALF_X,
    TABLE_HALF_Y,
    ZONE,
    ViewTransform,
    obstacle_corners,
)


def _screen_rect(t: ViewTransform, x0: float, y0: float,
                 x1: float, y1: float) -> QRectF:
    ax, ay = t.world_to_screen(x0, y0)
    bx, by = t.world_to_screen(x1, y1)
    return QRectF(min(ax, bx), min(ay, by), abs(bx - ax), abs(by - ay))


class MapCanvas(QWidget):
    """QPainter 自绘场地、障碍物、轨迹与机器人位姿。"""

    def __init__(self, obstacles: Optional[list[dict]] = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._snapshot: Optional[Snapshot] = None
        self._obstacles = list(obstacles or [])
        self._traj_key: Optional[tuple] = None
        self._traj_path = QPainterPath()
        self.setMinimumSize(520, 560)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_snapshot(self, snap: Snapshot) -> None:
        self._snapshot = snap
        self.update()

    def set_obstacles(self, obstacles: Optional[list[dict]]) -> None:
        """替换障碍物（每局结束后运行时 XML 更新时调用）。"""
        self._obstacles = list(obstacles or [])
        self.update()

    # ---------------- 绘制 ----------------
    def paintEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.fillRect(self.rect(), QColor("#ffffff"))
        t = ViewTransform.fit(self.width(), self.height())

        self._draw_zone(painter, t)
        self._draw_arena(painter, t)
        self._draw_shelves(painter, t)
        self._draw_table(painter, t)
        self._draw_start(painter, t)
        self._draw_obstacles(painter, t)

        snap = self._snapshot
        if snap is None:
            painter.setPen(QColor("#8a8a8a"))
            painter.drawText(self.rect(), Qt.AlignCenter, "等待数据…")
        else:
            self._draw_trajectory(painter, t, snap)
            self._draw_nav_goal(painter, t, snap)
            self._draw_robot(painter, t, snap)
        painter.end()

    def _draw_arena(self, painter: QPainter, t: ViewTransform) -> None:
        painter.setPen(QPen(QColor("#222222"), 1.5))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(_screen_rect(
            t, ARENA["xmin"], ARENA["ymin"], ARENA["xmax"], ARENA["ymax"]))

    def _draw_zone(self, painter: QPainter, t: ViewTransform) -> None:
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#f6f1e3"))
        painter.drawRect(_screen_rect(
            t, ZONE["xmin"], ZONE["ymin"], ZONE["xmax"], ZONE["ymax"]))

    def _draw_shelves(self, painter: QPainter, t: ViewTransform) -> None:
        painter.setPen(QPen(QColor("#333333"), 1.0))
        painter.setBrush(QColor("#d9d9d9"))
        for name, sx in SHELVES.items():
            rect = _screen_rect(t, sx - SHELF_HALF_X, SHELF_Y - SHELF_HALF_Y,
                                sx + SHELF_HALF_X, SHELF_Y + SHELF_HALF_Y)
            painter.drawRect(rect)
            painter.setPen(QColor("#222222"))
            painter.drawText(rect, Qt.AlignCenter, name)
            painter.setPen(QPen(QColor("#333333"), 1.0))

    def _draw_table(self, painter: QPainter, t: ViewTransform) -> None:
        cx, cy = DELIVERY_TABLE
        rect = _screen_rect(t, cx - TABLE_HALF_X, cy - TABLE_HALF_Y,
                            cx + TABLE_HALF_X, cy + TABLE_HALF_Y)
        painter.setPen(QPen(QColor("#333333"), 1.0))
        painter.setBrush(QColor("#b8b8b8"))
        painter.drawRect(rect)
        painter.setPen(QColor("#222222"))
        painter.drawText(rect, Qt.AlignCenter, "配送台")

    def _draw_start(self, painter: QPainter, t: ViewTransform) -> None:
        sx, sy = t.world_to_screen(*START_ZONE)
        painter.setPen(QPen(QColor("#145a32"), 1.2))
        painter.setBrush(QColor("#2ecc71"))
        painter.drawEllipse(QRectF(sx - 6.0, sy - 6.0, 12.0, 12.0))
        painter.setPen(QColor("#145a32"))
        painter.drawText(QRectF(sx - 40.0, sy + 8.0, 80.0, 18.0),
                         Qt.AlignCenter, "起点")

    def _draw_obstacles(self, painter: QPainter, t: ViewTransform) -> None:
        if not self._obstacles:
            return
        painter.setPen(QPen(QColor("#7a4a1f"), 1.4))
        painter.setBrush(QColor("#c87533"))
        for idx, ob in enumerate(self._obstacles, 1):
            polygon = QPolygonF()
            for x, y in obstacle_corners(ob):
                sx, sy = t.world_to_screen(x, y)
                polygon.append(_point(sx, sy))
            painter.drawPolygon(polygon)
            sx, sy = t.world_to_screen(ob["cx"], ob["cy"])
            painter.setPen(QColor("#ffffff"))
            painter.drawText(QRectF(sx - 12.0, sy - 10.0, 24.0, 20.0),
                             Qt.AlignCenter, str(idx))
            painter.setPen(QPen(QColor("#7a4a1f"), 1.4))

    def _draw_trajectory(self, painter: QPainter, t: ViewTransform,
                         snap: Snapshot) -> None:
        points = snap.trajectory
        if not points:
            return
        key = (len(points), t.scale, t.off_x, t.off_y)
        if key != self._traj_key:
            path = QPainterPath()
            x, y = t.world_to_screen(*points[0])
            path.moveTo(x, y)
            for wx, wy in points[1:]:
                x, y = t.world_to_screen(wx, wy)
                path.lineTo(x, y)
            self._traj_key = key
            self._traj_path = path
        pen = QPen(QColor(59, 120, 231, 190), 1.6)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(self._traj_path)

    def _draw_nav_goal(self, painter: QPainter, t: ViewTransform,
                       snap: Snapshot) -> None:
        if snap.status is None or snap.status.nav_goal is None:
            return
        gx, gy = snap.status.nav_goal
        sx, sy = t.world_to_screen(gx, gy)
        painter.setPen(QPen(QColor("#8e44ad"), 1.6))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(QRectF(sx - 6.0, sy - 6.0, 12.0, 12.0))
        painter.drawLine(int(sx - 9), int(sy), int(sx + 9), int(sy))
        painter.drawLine(int(sx), int(sy - 9), int(sx), int(sy + 9))

    def _draw_robot(self, painter: QPainter, t: ViewTransform,
                    snap: Snapshot) -> None:
        status = snap.status
        if status is None:
            return
        sx, sy = t.world_to_screen(status.base_x, status.base_y)
        angle = t.yaw_deg_to_screen_rad(status.base_yaw_deg)
        length = max(14.0, min(42.0, 0.30 * t.scale))
        ex = sx + math.cos(angle) * length
        ey = sy + math.sin(angle) * length

        pen = QPen(QColor("#ffffff"), 2.0)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.setBrush(QColor("#e74c3c"))
        painter.drawEllipse(QRectF(sx - 7.0, sy - 7.0, 14.0, 14.0))
        painter.setPen(QPen(QColor("#c0392b"), 2.0))
        painter.drawLine(int(sx), int(sy), int(ex), int(ey))
        painter.setBrush(QColor("#ffffff"))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(QRectF(sx - 2.0, sy - 2.0, 4.0, 4.0))


def _point(x: float, y: float) -> QPointF:
    return QPointF(x, y)


class LivePage(QWidget):
    """Live 页整体布局与快照增量刷新。"""

    def __init__(self, obstacles: Optional[list[dict]] = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.canvas = MapCanvas(obstacles)

        self.phase_label = QLabel("阶段: -")
        self.phase_label.setStyleSheet("font-weight: bold;")
        self.progress_label = QLabel("进度: -")
        self.kind_label = QLabel("当前: -")
        self.inventory_label = QLabel("盘点: -")
        self.time_label = QLabel("时长 --:--")
        self.conn_label = QLabel("● 未连接")

        top = QHBoxLayout()
        for widget in (self.phase_label, self.progress_label,
                       self.kind_label, self.inventory_label):
            top.addWidget(widget)
            top.addSpacing(8)
        top.addStretch(1)
        top.addWidget(self.time_label)
        top.addSpacing(14)
        top.addWidget(self.conn_label)

        task_box = QGroupBox("任务")
        task_layout = QVBoxLayout(task_box)
        self.task_list = QListWidget()
        self.task_list.setAlternatingRowColors(True)
        task_layout.addWidget(self.task_list)

        event_box = QGroupBox("最近事件")
        event_layout = QVBoxLayout(event_box)
        self.event_list = QListWidget()
        event_layout.addWidget(self.event_list)

        right = QVBoxLayout()
        right.addWidget(task_box, 1)
        right.addWidget(event_box, 1)

        body = QHBoxLayout()
        body.addWidget(self.canvas, 3)
        body.addLayout(right, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addLayout(top)
        layout.addLayout(body, 1)

        self._task_signature: Optional[tuple] = None
        self._event_count = -1
        self._inventory_signature: Optional[tuple] = None
        self._conn_override: Optional[tuple[str, str]] = None

    def set_time_text(self, text: str) -> None:
        self.time_label.setText(text)

    def set_obstacles(self, obstacles: Optional[list[dict]]) -> None:
        self.canvas.set_obstacles(obstacles)

    def update_snapshot(self, snap: Snapshot) -> None:
        status = snap.status
        if status is None:
            self.phase_label.setText("阶段: -")
            self.progress_label.setText("进度: -")
            self.kind_label.setText("当前: -")
        else:
            self.phase_label.setText(f"阶段: {status.phase or '-'}")
            self.progress_label.setText(f"进度: {status.task_progress or '-'}")
            self.kind_label.setText(f"当前: {status.current_kind or '-'}")

        self._update_connection(snap)
        self._update_inventory(snap)
        self._update_tasks(snap)
        self._update_events(snap)
        self.canvas.set_snapshot(snap)

    # ---------------- 增量刷新 ----------------
    def set_connection_override(self, text: Optional[str],
                                color: str = "#7f8c8d") -> None:
        """控制模式下空闲时强制显示指定连接文案（如"未连接"）。"""
        self._conn_override = None if text is None else (text, color)
        # 立即生效一次，避免等待下一帧
        if self._conn_override is not None:
            self.conn_label.setText(f"● {text}")
            self.conn_label.setStyleSheet(
                f"color: {color}; font-weight: bold;")

    def _update_connection(self, snap: Snapshot) -> None:
        override = getattr(self, "_conn_override", None)
        if override is not None:
            return
        if snap.connected:
            text, color = "已连接", "#1e8449"
        elif snap.waiting_task:
            text, color = "等待任务下发", "#b9770e"
        elif snap.has_status_ever:
            text = f"断线 {snap.last_status_age or 0.0:.1f}s"
            color = "#c0392b"
        else:
            text, color = "未连接", "#7f8c8d"
        self.conn_label.setText(f"● {text}")
        self.conn_label.setStyleSheet(f"color: {color}; font-weight: bold;")
        tip = f"status 计数: {snap.status_count} | 错误: {snap.error_count}"
        if snap.last_error:
            tip += f"\n{snap.last_error}"
        self.conn_label.setToolTip(tip)

    def _update_inventory(self, snap: Snapshot) -> None:
        if snap.global_map is None:
            signature = None
        else:
            signature = (snap.global_map.total, len(snap.global_map.per_shelf))
        if signature == self._inventory_signature:
            return
        self._inventory_signature = signature
        if signature is None:
            self.inventory_label.setText("盘点: -")
        else:
            self.inventory_label.setText(
                f"盘点: {signature[0]} 件 / {signature[1]} 货架")

    def _update_tasks(self, snap: Snapshot) -> None:
        targets = snap.task.targets if snap.task else ()
        current = snap.status.current_kind if snap.status else ""
        signature = (tuple((t.id, t.kind) for t in targets), current)
        if signature == self._task_signature:
            return
        self._task_signature = signature
        self.task_list.clear()
        if not targets:
            item = QListWidgetItem("（未收到订单）")
            item.setFlags(Qt.NoItemFlags)
            self.task_list.addItem(item)
            return
        for index, target in enumerate(targets, 1):
            is_current = bool(current) and target.kind == current
            mark = "▶" if is_current else "  "
            suffix = target.id.rsplit("_", 1)[-1]
            item = QListWidgetItem(f"{mark} {index}. {target.kind}   #{suffix}")
            if is_current:
                item.setForeground(QColor("#1e8449"))
            self.task_list.addItem(item)

    def _update_events(self, snap: Snapshot) -> None:
        if snap.event_count == self._event_count:
            return
        self._event_count = snap.event_count
        self.event_list.clear()
        for event in snap.events[-12:]:
            kind = event.data.get("kind")
            text = f"{event.seq:>3}  {event.type}"
            if kind:
                text += f"  [{kind}]"
            item = QListWidgetItem(text)
            item.setToolTip(str(dict(event.data)))
            self.event_list.addItem(item)
        if self.event_list.count():
            self.event_list.scrollToBottom()
