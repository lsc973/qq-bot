#!/bin/sh
# 手动启动本地模型服务（llama.cpp）
#
# 不手动开也行 —— 机器人启动时会自己拉起它。
# 这个脚本适合想先盯着模型加载日志看的场景。
#
# 用法：./start_model.sh        （Ctrl+C 停止）
#       PORT=9000 ./start_model.sh

cd "$(dirname "$0")" || exit 1

PORT="${PORT:-8080}"
SERVER="$(find tools/llamacpp -name 'llama-server' -type f 2>/dev/null | head -n 1)"
MODEL="$(find tools/models -name '*.gguf' -type f 2>/dev/null | head -n 1)"

if [ -z "$SERVER" ]; then
    echo "  [错误] 没找到 llama-server，先运行： ./install.sh"
    exit 1
fi
if [ -z "$MODEL" ]; then
    echo "  [错误] tools/models 里没有 .gguf 模型，先运行： ./install.sh"
    exit 1
fi

chmod +x "$SERVER" 2>/dev/null || true
THREADS="$(nproc 2>/dev/null || echo 4)"

echo "  server : $SERVER"
echo "  model  : $MODEL"
echo "  地址   : http://127.0.0.1:${PORT}/v1"
echo "  线程   : $THREADS"
echo
echo "  保持这个窗口开着，Ctrl+C 停止。"
echo "------------------------------------------------------------------"

exec "$SERVER" -m "$MODEL" --host 127.0.0.1 --port "$PORT" -c 4096 -t "$THREADS" --jinja
