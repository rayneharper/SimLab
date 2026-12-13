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

# 默认自动选择当前空闲显存最多的 GPU（本机多张卡常被其他用户占满）；
# 需要固定某张卡时用 SIMLAB_GPU=N 覆盖。GPU 0 为满卡时曾导致 Server 3DGS OOM。
if [ -z "${SIMLAB_GPU:-}" ] && command -v nvidia-smi >/dev/null 2>&1; then
  _simlab_gpu="$(nvidia-smi --query-gpu=index,memory.free \
      --format=csv,noheader,nounits 2>/dev/null \
    | awk -F',' '{gsub(/ /,""); print $1, $2}' \
    | sort -k2 -nr | head -n1 | awk '{print $1}')"
  if [ -n "${_simlab_gpu}" ]; then
    export SIMLAB_GPU="${_simlab_gpu}"
    echo "[run_simlab] 自动选择 GPU ${SIMLAB_GPU}（当前空闲显存最多）" >&2
  fi
fi

# 仿真容器要往 DISPLAY 上画窗口，需要放开本机 docker 的 X11 访问
xhost +local:docker >/dev/null 2>&1 || true

exec /usr/bin/python3 main.py "$@"
