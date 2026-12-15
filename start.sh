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

# 先看有没有代理：有代理就按代理真实连一次（CONNECT 隧道），
# 不能假设 aiohttp 会自动读环境变量——它默认 trust_env=False。
from urllib.parse import urlsplit

proxy = None
for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
    if os.environ.get(k):
        val = os.environ[k].strip()
        if val:
            proxy = val
            break

# 代理协议：程序只支持 http/https 代理（aiohttp 的 CONNECT 隧道）
proxy_bad = False
if proxy:
    try:
        _p = urlsplit(proxy)
        if _p.scheme.lower() not in ("http", "https") or not _p.hostname:
            proxy_bad = True
    except Exception:
        proxy_bad = True
    if proxy_bad:
        proxy = None

def probe_direct():
    try:
        infos = socket.getaddrinfo(HOST, PORT, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        return ("DNSFAIL|%s" % e, None)
    addrs = sorted({i[4][0] for i in infos})
    last_err = None
    for fam, _t, _p, _c, sa in infos:
        try:
            s = socket.socket(fam, socket.SOCK_STREAM)
            s.settimeout(6)
            s.connect(sa)
            ctx = ssl.create_default_context()
            ss = ctx.wrap_socket(s, server_hostname=HOST)
            ver = ss.version()
            ss.close()
            return ("OK|%s|%s" % (sa[0], ver), None)
        except OSError as e:
            last_err = e
        finally:
            try:
                s.close()
            except Exception:
                pass
    return ("FAIL|%s|%s" % (",".join(addrs), last_err), last_err)

def probe_proxy(url):
    try:
        p = urlsplit(url)
        if p.scheme.lower() not in ("http", "https") or not p.hostname:
            return ("FAIL|代理地址格式不对：%s" % url, None)
        s = socket.create_connection((p.hostname, p.port or (443 if p.scheme.lower() == "https" else 80)), timeout=8)
        s.settimeout(10)
        req = ("CONNECT %s:%d HTTP/1.1\r\nHost: %s:%d\r\n\r\n" % (HOST, PORT, HOST, PORT)).encode("ascii")
        s.sendall(req)
        buf = b""
        while b"\r\n\r\n" not in buf and len(buf) < 4096:
            chunk = s.recv(1024)
            if not chunk:
                break
            buf += chunk
        first = buf.split(b"\r\n", 1)[0].decode("latin-1", "replace")
        if " 200" not in first:
            return ("FAIL|代理拒绝隧道：%s" % first, None)
        ctx = ssl.create_default_context()
        ss = ctx.wrap_socket(s, server_hostname=HOST)
        ver = ss.version()
        ss.close()
        return ("PROXYOK|%s|%s" % (url.split("@")[-1], ver), None)
    except Exception as e:
        return ("PROXYFAIL|%s|%s" % (url.split("@")[-1], e), e)

if proxy:
    out, _ = probe_proxy(proxy)
    if out.startswith("PROXYOK|"):
        print(out)
    else:
        # 代理连不上时再试直连：直连能通说明可以不用代理
        d, _ = probe_direct()
        if d.startswith("OK|"):
            print("PROXYFALLBACK|%s" % proxy.split("@")[-1])
        elif d.startswith("DNSFAIL|"):
            print(d)
        elif out.startswith("PROXYFAIL|") and ("timed out" in out or "refused" in out.lower() or "Errno" in out):
            # 代理进程本身连不上（常见：squid 没启动），直连也不通
            print(out)
        else:
            # 代理通了但隧道被拒等：报直连的底层错误更有帮助
            print(d)
    sys.exit(0)

out, _ = probe_direct()
if proxy_bad and out.startswith("OK|"):
    print("PROXYBAD|%s" % out)
else:
    print(out)
PYEOF
)

    case "$probe_out" in
        OK\|*)
            # 连通正常，不啰嗦
            ;;
        PROXYBAD\|*)
            echo "  [提示] 代理地址不是 http/https（例如 socks5），程序不支持；当前将直连"
            echo "        当前直连可用：${probe_out#PROXYBAD|}"
            echo
            ;;
        PROXYOK\|*)
            rest="${probe_out#PROXYOK|}"
            echo "  检测到代理：${rest%%|*}（已连通，TLS ${rest#*|}）"
            echo "  （QQ 平台请求与 WebSocket 将走该代理，本地模型地址直连）"
            echo
            ;;
        PROXYFALLBACK\|*)
            echo "  检测到代理 ${probe_out#PROXYFALLBACK|} 但连不上，将尝试直连"
            echo
            ;;
        PROXYFAIL\|*)
            rest="${probe_out#PROXYFAIL|}"
            paddr="${rest%%|*}"
            perr="${rest#*|}"
            echo
            echo "  [错误] 代理连不上：$paddr"
            echo "  错误：$perr"
            echo
            echo "  检查代理服务是否在运行（例如 squid 监听 3128）："
            echo "      ss -ltnp | grep 3128"
            echo "  或换用直连/其它代理："
            echo "      unset HTTPS_PROXY HTTP_PROXY"
            echo "      ./start.sh"
            echo
            exit 1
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

# ------------------------------------------------------------------
# 进程互锁模式（默认开启）：
#     guard_a.py --守护--> bot.py
#     guard_b.py --守护--> guard_a.py
#     bot.py     --守护--> guard_b.py
# 任何一环退出，上游会把它拉回来。--no-guard 关掉，走普通单进程。
# --check 只是校验凭据，不启动互锁。
# ------------------------------------------------------------------
want_guard=1
for arg in "$@"; do
    case "$arg" in
        --no-guard|--check) want_guard=0 ;;
    esac
done

if [ "$want_guard" = "1" ]; then
    echo "  启动进程互锁：guard_a -> bot -> guard_b -> guard_a"
    exec "$PY" watchdog.py --start
fi

exec "$PY" bot.py "$@"
