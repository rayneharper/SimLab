"""场地常量坐标变换与障碍物 XML 解析测试（纯逻辑，无 Qt 绘制）。"""

import math

import pytest

from ui.scene import (
    ARENA,
    ViewTransform,
    obstacle_corners,
    parse_obstacles_from_xml,
)


def test_fit_preserves_aspect_and_margins():
    t = ViewTransform.fit(1000, 800, margin=20.0)
    x0, y0 = t.world_to_screen(ARENA["xmin"], ARENA["ymin"])
    x1, y1 = t.world_to_screen(ARENA["xmax"], ARENA["ymax"])

    assert y1 == pytest.approx(20.0)
    assert y0 == pytest.approx(780.0)
    assert x0 == pytest.approx(246.6667, abs=1e-3)
    assert x1 == pytest.approx(753.3333, abs=1e-3)
    # 等比缩放：屏幕宽高比与场地一致
    assert (x1 - x0) / (y0 - y1) == pytest.approx(5.0 / 7.5)


def test_world_center_maps_to_widget_center():
    t = ViewTransform.fit(1000, 800, margin=20.0)
    assert t.world_to_screen(0.0, 0.0) == pytest.approx((500.0, 400.0))


def test_y_flip_and_yaw_direction():
    t = ViewTransform.fit(1000, 800)
    # 世界 +y 向上 -> 屏幕 y 减小
    _, y_a = t.world_to_screen(0.0, 1.0)
    _, y_b = t.world_to_screen(0.0, 2.0)
    assert y_b < y_a

    # 世界朝向 90°（+y）-> 屏幕绘制角 -90°（向上）
    angle = t.yaw_deg_to_screen_rad(90.0)
    assert math.cos(angle) == pytest.approx(0.0, abs=1e-9)
    assert math.sin(angle) == pytest.approx(-1.0)


def test_degenerate_size_does_not_crash():
    t = ViewTransform.fit(0, 0)
    assert t.scale > 0
    assert all(math.isfinite(v) for v in t.world_to_screen(0.0, 0.0))


def test_parse_obstacles_from_runtime_xml(tmp_path):
    xml = """<mujoco><worldbody>
      <body name="dynamic_obstacle_corridor" pos="1.0 2.0 0"/>
      <body name="dynamic_obstacle_box_1" pos="0.5 -0.3 0" euler="0 0 0.5">
        <geom size="0.3 0.2 0.25"/>
      </body>
    </worldbody></mujoco>"""
    path = tmp_path / "runtime.xml"
    path.write_text(xml, encoding="utf-8")

    obstacles = parse_obstacles_from_xml(str(path))
    assert len(obstacles) == 1
    ob = obstacles[0]
    assert ob["cx"] == pytest.approx(1.5)
    assert ob["cy"] == pytest.approx(1.7)
    assert ob["yaw"] == pytest.approx(0.5)
    assert (ob["half_x"], ob["half_y"]) == pytest.approx((0.3, 0.2))

    corners = obstacle_corners(ob)
    assert len(corners) == 4
    for x, y in corners:
        assert math.hypot(x - ob["cx"], y - ob["cy"]) == pytest.approx(
            math.hypot(0.3, 0.2))


def test_parse_obstacles_missing_or_bad_file(tmp_path):
    assert parse_obstacles_from_xml(None) == []
    assert parse_obstacles_from_xml(str(tmp_path / "nope.xml")) == []

    bad = tmp_path / "bad.xml"
    bad.write_text("<not-xml", encoding="utf-8")
    assert parse_obstacles_from_xml(str(bad)) == []
