#!/bin/sh
# 本地控制台：不连 QQ，直接在终端里跟机器人对话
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
    echo "  [错误] 找不到 Python 3.9+，先装一个：sudo apt install python3"
    exit 1
fi

exec "$PY" console_chat.py "$@"
