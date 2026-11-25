"""场地几何常量与绘制用坐标变换。

常量与 `/work/wuyuxuan/baseline/plot_trajectory.py` 保持一致（只读参考，
本项目独立维护，运行期不依赖 baseline）。
"""

from __future__ import annotations

import math
import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# 场景静态元素（世界坐标，单位 m）
# ---------------------------------------------------------------------------
ARENA = dict(xmin=-2.5, xmax=2.5, ymin=-3.75, ymax=3.75)

SHELVES = {"A": -1.735, "B": -0.850, "C": 0.035, "D": 0.920, "E": 1.805}
SHELF_Y = 3.323
SHELF_HALF_X, SHELF_HALF_Y = 0.43, 0.15

DELIVERY_TABLE = (-1.94, -3.41)
TABLE_HALF_X, TABLE_HALF_Y = 0.48, 0.22
START_ZONE = (1.92, -3.17)

# 障碍区（dynamic_obstacle_zone）
ZONE = dict(xmin=-0.96 - 1.46, xmax=-0.96 + 1.46,
            ymin=-1.01 - 2.71, ymax=-1.01 + 2.71)

# Server 启动时写入的运行时 XML（含本局随机障碍物位姿）
DEFAULT_RUNTIME_XML = (
    "/work/wuyuxuan/baseline/runtime/retail_competition_ros2_runtime.xml"
)


@dataclass(frozen=True)
class ViewTransform:
    """世界坐标 -> 屏幕坐标（等比缩放、居中留边、y 轴翻转）。"""

    width: int
    height: int
    margin: float
    scale: float
    off_x: float
    off_y: float

    @classmethod
    def fit(cls, width: int, height: int, margin: float = 18.0,
            arena: dict = ARENA) -> "ViewTransform":
        w = max(1, int(width))
        h = max(1, int(height))
        world_w = arena["xmax"] - arena["xmin"]
        world_h = arena["ymax"] - arena["ymin"]
        usable_w = max(1.0, w - 2 * margin)
        usable_h = max(1.0, h - 2 * margin)
        scale = min(usable_w / world_w, usable_h / world_h)
        off_x = (w - world_w * scale) / 2.0 - arena["xmin"] * scale
        # 屏幕 y 向下：sy = off_y - y * scale
        off_y = (h - world_h * scale) / 2.0 + arena["ymax"] * scale
        return cls(w, h, margin, scale, off_x, off_y)

    def world_to_screen(self, x: float, y: float) -> tuple[float, float]:
        return (x * self.scale + self.off_x, self.off_y - y * self.scale)

    def yaw_deg_to_screen_rad(self, yaw_deg: float) -> float:
        """世界朝向角（度，逆时针）-> 屏幕绘制角（弧度，y 向下）。"""
        return -math.radians(yaw_deg)


def parse_obstacles_from_xml(xml_path: str | None) -> list[dict]:
    """解析 Server 运行时 XML，返回本局障碍物纸箱位姿。

    每项 {cx, cy, yaw, half_x, half_y}。文件缺失或解析失败返回空列表。
    """
    if not xml_path or not os.path.exists(xml_path):
        return []
    try:
        root = ET.parse(xml_path).getroot()
    except Exception:
        return []

    corridor = [0.0, 0.0]
    bodies: dict[str, dict] = {}
    for body in root.iter("body"):
        name = body.get("name", "")
        pos = [float(v) for v in (body.get("pos") or "0 0 0").split()]
        euler = [float(v) for v in (body.get("euler") or "0 0 0").split()]
        if name == "dynamic_obstacle_corridor":
            corridor = pos
        elif name.startswith("dynamic_obstacle_box_"):
            half_x, half_y = 0.3, 0.2
            for geom in body.iter("geom"):
                size = geom.get("size")
                if size:
                    parts = [float(v) for v in size.split()]
                    if len(parts) >= 2:
                        half_x, half_y = parts[0], parts[1]
                    break
            bodies[name] = {
                "cx": corridor[0] + pos[0],
                "cy": corridor[1] + pos[1],
                "yaw": euler[2],
                "half_x": half_x,
                "half_y": half_y,
            }
    return [bodies[k] for k in sorted(bodies)]


def obstacle_corners(ob: dict) -> list[tuple[float, float]]:
    """旋转矩形障碍物的四个世界坐标角点。"""
    cx, cy, yaw = ob["cx"], ob["cy"], ob["yaw"]
    hx, hy = ob["half_x"], ob["half_y"]
    c, s = math.cos(yaw), math.sin(yaw)
    return [
        (cx + sx * c - sy * s, cy + sx * s + sy * c)
        for sx, sy in [(hx, hy), (-hx, hy), (-hx, -hy), (hx, -hy)]
    ]
