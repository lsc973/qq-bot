#!/bin/sh
# QQ 机器人启动脚本（Linux / macOS / 任意 POSIX shell）
#
# 用法：
#     ./start.sh              启动机器人
#     ./start.sh --check      只校验凭据，不启动
#     ./start.sh --no-probe   跳过联网预检
#
# 第一次用请先跑 ./install.sh 或 ./deploy.sh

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

# ------------------------------------------------------------------
# 联网预检：连不上 bots.qq.com 时给出人话提示，而不是甩一坨 traceback
# ------------------------------------------------------------------
need_probe=1
for arg in "$@"; do
    case "$arg" in
        --no-probe) need_probe=0 ;;
        --check)    need_probe=0 ;;   # --check 自己会处理网络错误
    esac
done

if [ "$need_probe" = "1" ]; then
    probe_out=$("$PY" - <<'PYEOF' 2>&1
import socket, ssl, os, sys

HOST = "bots.qq.com"
PORT = 443

# 先看有没有代理：有代理就跳过直连预检（aiohttp 会自己走代理）
proxy = None
for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
    if os.environ.get(k):
        proxy = os.environ[k]
        break
if proxy:
    print("PROXY|%s" % proxy)
    sys.exit(0)

# DNS
try:
    infos = socket.getaddrinfo(HOST, PORT, proto=socket.IPPROTO_TCP)
except socket.gaierror as e:
    print("DNSFAIL|%s" % e)
    sys.exit(0)
addrs = sorted({i[4][0] for i in infos})

# TCP
last_err = None
for fam, _t, _p, _c, sa in infos:
    try:
        s = socket.socket(fam, socket.SOCK_STREAM)
        s.settimeout(6)
        s.connect(sa)
        # TLS
        ctx = ssl.create_default_context()
        ss = ctx.wrap_socket(s, server_hostname=HOST)
        ver = ss.version()
        ss.close()
        print("OK|%s|%s" % (sa[0], ver))
        sys.exit(0)
    except OSError as e:
        last_err = e
    finally:
        try:
            s.close()
        except Exception:
            pass

print("FAIL|%s|%s" % (",".join(addrs), last_err))
PYEOF
)

    case "$probe_out" in
        OK\|*)
            # 连通正常，不啰嗦
            ;;
        PROXY\|*)
            echo "  检测到代理：${probe_out#PROXY|}"
            echo "  （将由程序自行使用）"
            echo
            ;;
        DNSFAIL\|*)
            echo
            echo "  [错误] 域名解析失败：${probe_out#DNSFAIL|}"
            echo "  说明：这台机器连不上 DNS，也就无法访问 QQ 服务器。"
            echo "  排查："
            echo "      cat /etc/resolv.conf          # 看 DNS 服务器"
            echo "      ping -c 2 8.8.8.8             # 测基础网络"
            echo "      curl -I --max-time 8 https://www.baidu.com"
            echo
            exit 1
            ;;
        FAIL\|*)
            rest="${probe_out#FAIL|}"
            ip="${rest%%|*}"
            err="${rest#*|}"
            echo
            echo "  [错误] 无法连接 bots.qq.com:443"
            echo "  已解析到 IP：$ip"
            echo "  连接错误：$err"
            echo
            if echo "$err" | grep -q "Network is unreachable"; then
                echo "  这是内核级错误：本机没有可用路由到公网。"
                echo
                echo "  排查："
                echo "      ip route                    # 有没有 default via ... 这一行？"
                echo "      ip addr show                # 网卡有没有拿到 IP？"
                echo "      ping -c 2 8.8.8.8           # 连 IP 都通不了 = 完全没外网"
                echo
                echo "  如果这是一台内网机器，需要："
                echo "      1) 配置默认网关，或"
                echo "      2) 走代理："
                echo "         export HTTPS_PROXY=http://代理地址:端口"
                echo "         ./start.sh"
            elif echo "$err" | grep -qi "timed out"; then
                echo "  连接超时，端口可能被防火墙拦截。"
                echo
                echo "  排查："
                echo "      curl -v --max-time 10 https://bots.qq.com"
                echo "      如有代理，请设置 HTTPS_PROXY 后重试。"
            else
                echo "  可能原因：DNS 污染、防火墙、需要代理。"
                echo "  如有代理，请设置：export HTTPS_PROXY=http://代理:端口"
            fi
            echo
            echo "  确认网络已恢复后可跳过预检："
            echo "      ./start.sh --no-probe"
            echo
            exit 1
            ;;
        *)
            # 预检脚本自身出错，不阻塞启动
            echo "  [提示] 联网预检异常，继续启动"
            echo
            ;;
    esac
fi

echo
echo "  检查本地模型服务 ..."
"$PY" ensure_ollama.py || true
echo

exec "$PY" bot.py "$@"
