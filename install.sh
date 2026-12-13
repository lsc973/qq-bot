#!/bin/sh
# QQ 机器人一键安装（Linux / macOS / 任意 POSIX shell）
#
# 做三件事（和 Windows 的 install.bat 等价）：
#   1. 找一个 3.9+ 的 Python
#   2. 把依赖装进项目内的 libs/
#   3. 用你的 AppID / AppSecret 校验一次凭据
#
# 用法：./install.sh

cd "$(dirname "$0")" || exit 1

PYTHONUTF8=1
PYTHONIOENCODING=utf-8
export PYTHONUTF8 PYTHONIOENCODING

find_python() {
    for cand in "./.venv/bin/python3" "./.venv/bin/python" python3 python; do
        command -v "$cand" >/dev/null 2>&1 || continue
        if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
            printf '%s' "$cand"
            return 0
        fi
    done
    return 1
}

PY="$(find_python)"
if [ -z "$PY" ]; then
    echo
    echo "  [错误] 找不到 Python 3.9 或更高版本，装上即可："
    echo "      sudo apt install python3 python3-pip      # Debian / Ubuntu"
    echo "      sudo dnf install python3 python3-pip      # Fedora / RHEL"
    echo "      sudo apk add python3 py3-pip              # Alpine"
    echo
    exit 1
fi

exec "$PY" install.py "$@"
