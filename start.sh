#!/bin/sh
# QQ 机器人启动脚本（Linux / macOS / 任意 POSIX shell）
#
# 用法：
#     ./start.sh              启动机器人
#     ./start.sh --check      只校验凭据，不启动
#
# 第一次用请先跑 ./install.sh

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

echo
echo "  检查本地模型服务 ..."
"$PY" ensure_ollama.py || true
echo

exec "$PY" bot.py "$@"
