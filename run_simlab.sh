#!/usr/bin/env bash
# SimLab 快捷启动：source ROS、授权 X11、启动控制界面。
# 用法：./run_simlab.sh [main.py 的参数]
set -e
cd "$(dirname "$(readlink -f "$0")")"

source /opt/ros/humble/setup.bash
unset RMW_IMPLEMENTATION
export ROS_DOMAIN_ID="${ROS_DOMAIN_ID:-99}"
# 中文输入依赖 IBus（本机已装 libpinyin），显式指定可避免个别环境 Qt 找不到输入法
export QT_IM_MODULE="${QT_IM_MODULE:-ibus}"

# 仿真容器要往 DISPLAY 上画窗口，需要放开本机 docker 的 X11 访问
xhost +local:docker >/dev/null 2>&1 || true

exec /usr/bin/python3 main.py "$@"
