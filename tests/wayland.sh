#!/bin/sh
# SPDX-License-Identifier: MIT
set -eu

project=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
sandbox=$(mktemp -d)
trap 'rm -rf -- "$sandbox"' EXIT
mkdir -m 700 "$sandbox/runtime" "$sandbox/home"
unset DISPLAY WAYLAND_DISPLAY WAYLAND_SOCKET DBUS_SESSION_BUS_ADDRESS XDG_CURRENT_DESKTOP
export HOME="$sandbox/home"
export XDG_CONFIG_HOME="$sandbox/config" XDG_DATA_HOME="$sandbox/data"
export XDG_CACHE_HOME="$sandbox/cache" XDG_RUNTIME_DIR="$sandbox/runtime"
export QT_QPA_PLATFORM=wayland QT_QUICK_BACKEND=software LIBGL_ALWAYS_SOFTWARE=1
export PYTHONDONTWRITEBYTECODE=1
runner=${DBUS_RUN_SESSION:-dbus-run-session}
if ! command -v "$runner" >/dev/null; then
    echo "dbus-run-session is required for the headless KWin test" >&2
    exit 1
fi
cd "$project"
timeout 45 "$runner" -- kwin_wayland --virtual --no-kactivities --no-lockscreen \
    --exit-with-session "$project/tests/qml_live.py"
