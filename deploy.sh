#!/bin/sh
# QQ 机器人 · Linux 一键部署
#
# 把整个目录拷到 Linux 机器上，然后：
#     chmod +x deploy.sh
#     ./deploy.sh
#
# 它会依次做这些事（每一步都幂等，重复跑没副作用）：
#   1. 检查系统（Ubuntu / Debian 系优先）和 Python 3.9+
#   2. 缺 Python 就尝试用 apt 装（需要 sudo，会先问你）
#   3. 把依赖装进项目内的 libs/（不污染系统 site-packages）
#   4. 下载本平台的 llama.cpp 运行时（约 17 MB）
#   5. 下载 GGUF 模型（约 1 GB，ModelScope 优先，国内快）
#   6. 让你填 AppID / AppSecret，写进 .env
#   7. 校验凭据、试跑一次
#   8. 可选：装成 systemd 服务，开机自启 + 崩溃重启
#
# 用法：
#     ./deploy.sh                  完整流程
#     ./deploy.sh --no-model       跳过模型下载（只装依赖，用 Ollama 或在线 API）
#     ./deploy.sh --yes            全程不问，用默认答案（无人值守 / 云初始化脚本）
#     ./deploy.sh --appid X --secret Y   凭据直接给，跳过交互
#     ./deploy.sh --systemd        装成 systemd 服务
#     ./deploy.sh --no-systemd     明确不装服务
#     ./deploy.sh --uninstall      卸载 systemd 服务
#
# 只支持 POSIX sh，在 Ubuntu / Debian / CentOS / Alpine 上都能跑。

set -eu

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #
HERE=$(cd "$(dirname "$0")" && pwd)
cd "$HERE"

APP_NAME="qqbot"
ENV_FILE="$HERE/.env"
SERVICE_SRC="$HERE/qqbot.service"
SERVICE_DST="/etc/systemd/system/${APP_NAME}.service"

ASSUME_YES=0
DO_SYSTEMD=""          # "" = 问；"yes"/"no" = 明确指定
SKIP_MODEL=0
UNINSTALL=0
ARG_APPID=""
ARG_SECRET=""

# --------------------------------------------------------------------------- #
# 输出helper
# --------------------------------------------------------------------------- #
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    C_RESET=$(printf '\033[0m')
    C_RED=$(printf '\033[31m')
    C_GREEN=$(printf '\033[32m')
    C_YELLOW=$(printf '\033[33m')
    C_CYAN=$(printf '\033[36m')
    C_BOLD=$(printf '\033[1m')
else
    C_RESET="" C_RED="" C_GREEN="" C_YELLOW="" C_CYAN="" C_BOLD=""
fi

say()  { printf '%s\n' "$*"; }
info() { printf '%s%s%s\n' "$C_CYAN" "$*" "$C_RESET"; }
ok()   { printf '%s  ✓ %s%s\n' "$C_GREEN" "$*" "$C_RESET"; }
warn() { printf '%s  ! %s%s\n' "$C_YELLOW" "$*" "$C_RESET"; }
die()  { printf '\n%s[错误] %s%s\n\n' "$C_RED" "$*" "$C_RESET" >&2; exit 1; }
step() {
    printf '\n%s%s==> %s%s\n' "$C_BOLD" "$C_CYAN" "$*" "$C_RESET"
}

# 问一个 yes/no 问题。默认答案放第二个参数（y 或 n）。
ask_yn() {
    _q=$1
    _def=${2:-n}

    # 不用 `[ x ] && return 0 || return 1` 这种写法：
    # set -e 下 && || 链的行为容易出意外，而且可读性差。老老实实 if。
    if [ "$ASSUME_YES" -eq 1 ]; then
        if [ "$_def" = "y" ]; then return 0; else return 1; fi
    fi
    if [ ! -t 0 ]; then
        # 没有交互终端（比如被 curl | sh 调起），按默认答案走
        if [ "$_def" = "y" ]; then return 0; else return 1; fi
    fi

    if [ "$_def" = "y" ]; then _hint="[Y/n]"; else _hint="[y/N]"; fi
    while :; do
        printf '%s %s ' "$_q" "$_hint"
        read -r _ans || _ans=""
        _ans=$(printf '%s' "$_ans" | tr -d ' \t\r\n')
        if [ -z "$_ans" ]; then _ans=$_def; fi
        case "$_ans" in
            y|Y|yes|YES|Yes) return 0 ;;
            n|N|no|NO|No)    return 1 ;;
            *) warn "请输入 y 或 n" ;;
        esac
    done
}

# --------------------------------------------------------------------------- #
# 参数解析
# --------------------------------------------------------------------------- #
while [ $# -gt 0 ]; do
    case "$1" in
        --yes|-y)       ASSUME_YES=1 ;;
        --no-model)     SKIP_MODEL=1 ;;
        --systemd)      DO_SYSTEMD="yes" ;;
        --no-systemd)   DO_SYSTEMD="no" ;;
        --uninstall)    UNINSTALL=1 ;;
        --appid)        shift; ARG_APPID=${1:-} ;;
        --secret)       shift; ARG_SECRET=${1:-} ;;
        --help|-h)
            # 打印文件开头连续的注释块作为帮助（到第一个非注释行为止）
            awk 'NR==1{next} /^#/{sub(/^# ?/,""); print; next} {exit}' "$0"
            exit 0 ;;
        *) die "不认识的参数：$1（用 --help 看用法）" ;;
    esac
    shift
done

# --------------------------------------------------------------------------- #
# 卸载
# --------------------------------------------------------------------------- #
if [ "$UNINSTALL" -eq 1 ]; then
    step "卸载 systemd 服务"
    if [ ! -f "$SERVICE_DST" ]; then
        say "  没有装过 $SERVICE_DST，无需卸载。"
        exit 0
    fi
    need_sudo=""
    if [ "$(id -u)" -ne 0 ]; then need_sudo="sudo"; fi
    $need_sudo systemctl stop "$APP_NAME" 2>/dev/null || true
    $need_sudo systemctl disable "$APP_NAME" 2>/dev/null || true
    $need_sudo rm -f "$SERVICE_DST"
    $need_sudo systemctl daemon-reload 2>/dev/null || true
    ok "服务已卸载。项目目录 $HERE 保留着，想彻底删除： rm -rf $HERE"
    exit 0
fi

# --------------------------------------------------------------------------- #
# 1. 系统检查
# --------------------------------------------------------------------------- #
step "1/8 检查系统"

OS_NAME=$(uname -s 2>/dev/null || echo unknown)
case "$OS_NAME" in
    Linux) ok "Linux（$(uname -m)）" ;;
    Darwin) ok "macOS（$(uname -m)）—— 能跑，但 systemd 那步会跳过" ;;
    *) warn "不是 Linux/macOS（$OS_NAME），继续尝试" ;;
esac

# 包管理器
PKG=""
if command -v apt-get >/dev/null 2>&1; then PKG="apt"
elif command -v dnf >/dev/null 2>&1; then PKG="dnf"
elif command -v yum >/dev/null 2>&1; then PKG="yum"
elif command -v apk >/dev/null 2>&1; then PKG="apk"
elif command -v pacman >/dev/null 2>&1; then PKG="pacman"
elif command -v brew >/dev/null 2>&1; then PKG="brew"
fi
[ -n "$PKG" ] && ok "包管理器：$PKG" || warn "没识别出包管理器，装 Python 需要你手动来"

# 有没有 systemd
HAS_SYSTEMD=0
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    HAS_SYSTEMD=1
    ok "systemd 可用"
else
    warn "没有 systemd（容器里很常见），常驻那步会跳过"
fi

# --------------------------------------------------------------------------- #
# 2. Python
# --------------------------------------------------------------------------- #
step "2/8 检查 Python"

find_python() {
    for cand in "$HERE/.venv/bin/python3" "$HERE/.venv/bin/python" python3 python; do
        command -v "$cand" >/dev/null 2>&1 || continue
        if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,9) else 1)' 2>/dev/null; then
            printf '%s' "$cand"
            return 0
        fi
    done
    return 1
}

PY=""
if PY=$(find_python); then
    ok "Python：$("$PY" -c 'import sys;print(sys.version.split()[0])')（$PY）"
else
    warn "没找到 Python 3.9+"
    if [ "$PKG" = "apt" ]; then
        if ask_yn "要用 apt 装 python3 / python3-venv 吗？（需要 sudo）" y; then
            need_sudo=""
            if [ "$(id -u)" -ne 0 ]; then need_sudo="sudo"; fi
            $need_sudo apt-get update -qq || true
            $need_sudo apt-get install -y python3 python3-venv python3-pip \
                || die "apt 装 Python 失败，请手动装 python3 后重跑"
            PY=$(find_python) || die "装完了还是找不到 Python 3.9+，请手动检查"
            ok "Python 装好了：$PY"
        else
            die "没有 Python 就跑不了。手动装：sudo apt install python3 python3-venv"
        fi
    elif [ "$PKG" = "apk" ]; then
        if ask_yn "要用 apk 装 python3 / py3-pip 吗？" y; then
            need_sudo=""
            if [ "$(id -u)" -ne 0 ]; then need_sudo="sudo"; fi
            $need_sudo apk add --no-cache python3 py3-pip || die "apk 装 Python 失败"
            PY=$(find_python) || die "装完还是找不到 Python"
        else
            die "没有 Python 就跑不了。手动装：apk add python3 py3-pip"
        fi
    else
        die "请先装 Python 3.9+ 再重跑（dnf install python3 / yum install python3 / brew install python3）"
    fi
fi

export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

# --------------------------------------------------------------------------- #
# 3. 依赖
# --------------------------------------------------------------------------- #
step "3/8 安装依赖到 libs/"
say "  这一步不碰系统 Python 的 site-packages，全部装进 $HERE/libs"
say "  已有可用依赖时会自动跳过。"
say ""

if "$PY" install.py --no-model; then
    ok "依赖就绪"
else
    warn "install.py 返回非 0（可能是凭据还没填，下面会问）"
fi

# --------------------------------------------------------------------------- #
# 4. llama.cpp 运行时
# --------------------------------------------------------------------------- #
step "4/8 llama.cpp 运行时"

SERVER=$(find "$HERE/tools" -name 'llama-server' -type f 2>/dev/null | head -n 1 || true)
if [ -n "$SERVER" ]; then
    ok "已有：$SERVER"
else
    say "  没找到，正在下载本平台的 llama.cpp（约 17 MB）..."
    if "$PY" setup_local_model.py --runtime-only; then
        SERVER=$(find "$HERE/tools" -name 'llama-server' -type f 2>/dev/null | head -n 1 || true)
        [ -n "$SERVER" ] && ok "装好了：$SERVER" || warn "下载完但没找到 llama-server"
    else
        warn "下载失败。机器人仍可启动（会尝试 Ollama，都没有就回退固定回复）"
        warn "想重试： $PY setup_local_model.py --runtime-only"
    fi
fi

# 补可执行位 —— zip / tar 解包后常常没有
if [ -n "$SERVER" ]; then
    chmod +x "$SERVER" 2>/dev/null || true
    find "$(dirname "$SERVER")" -maxdepth 2 -type f -name 'llama-*' -exec chmod +x {} \; 2>/dev/null || true
fi

# --------------------------------------------------------------------------- #
# 5. 模型
# --------------------------------------------------------------------------- #
step "5/8 GGUF 模型"

if [ "$SKIP_MODEL" -eq 1 ]; then
    warn "按 --no-model 跳过"
else
    MODEL=$(find "$HERE/tools/models" -name '*.gguf' -type f -size +1M 2>/dev/null | head -n 1 || true)
    if [ -n "$MODEL" ]; then
        ok "已有：$MODEL（$(du -h "$MODEL" 2>/dev/null | cut -f1)）"
    else
        say "  没有模型文件，开始下载（约 1 GB，ModelScope 优先）"
        say "  慢网可能要十几分钟，中断了重跑本脚本会断点续传。"
        say ""
        if "$PY" setup_local_model.py; then
            ok "模型下载完成"
        else
            warn "模型没下成。机器人仍可启动，只是模型不可用时回退固定回复"
            warn "想重试： $PY setup_local_model.py"
        fi
    fi
fi

# --------------------------------------------------------------------------- #
# 6. 凭据
# --------------------------------------------------------------------------- #
step "6/8 机器人凭据"

# 已有 .env 就读出来，别覆盖用户填过的。
#
# 注意：不要用 tr -d "\"' \t\r" 这种写法 —— 双引号里的 \t \r 在 sh 里
# 不会变成制表符/回车，而是字面的反斜杠+t、反斜杠+r，tr 收到后会把
# 字母 t 和 r 也当成要删的字符，AppSecret 里有 t/r 就被悄悄改坏了。
# 这里改成：sed 去前缀 → shell 参数展开去首尾引号 → tr 只删空格和 CR。
EXIST_APPID=""
EXIST_SECRET=""
if [ -f "$ENV_FILE" ]; then
    EXIST_APPID=$(sed -n 's/^QQ_BOT_APPID=//p' "$ENV_FILE" | head -n 1)
    EXIST_SECRET=$(sed -n 's/^QQ_BOT_SECRET=//p' "$ENV_FILE" | head -n 1)

    # 去首尾双引号
    EXIST_APPID=${EXIST_APPID#\"}; EXIST_APPID=${EXIST_APPID%\"}
    EXIST_SECRET=${EXIST_SECRET#\"}; EXIST_SECRET=${EXIST_SECRET%\"}
    # 去首尾单引号
    EXIST_APPID=${EXIST_APPID#\'}; EXIST_APPID=${EXIST_APPID%\'}
    EXIST_SECRET=${EXIST_SECRET#\'}; EXIST_SECRET=${EXIST_SECRET%\'}
    # 只删空格和 CR（' \r' 里 \r 由 tr 自己解释，删除集只有空格和 CR）
    EXIST_APPID=$(printf '%s' "$EXIST_APPID" | tr -d ' \r')
    EXIST_SECRET=$(printf '%s' "$EXIST_SECRET" | tr -d ' \r')
fi

NEW_APPID="${ARG_APPID:-$EXIST_APPID}"
NEW_SECRET="${ARG_SECRET:-$EXIST_SECRET}"

# 环境变量里已经有也算数
# 注意：`[ -z "$X" ] && X=...` 在 set -e 下，条件为假时整行返回 1，
# 会被当成命令失败直接退出脚本。必须写成 if。
if [ -z "$NEW_APPID" ]; then
    NEW_APPID=${QQ_BOT_APPID:-}
fi
if [ -z "$NEW_SECRET" ]; then
    NEW_SECRET=${QQ_BOT_SECRET:-}
fi

if [ -z "$NEW_APPID" ]; then
    if [ "$ASSUME_YES" -eq 1 ] || [ ! -t 0 ]; then
        warn "没提供 AppID，跳过（之后可编辑 $ENV_FILE）"
    else
        say "  AppID 在 https://q.qq.com 机器人管理端 →「开发设置」里"
        printf '  AppID: '
        read -r NEW_APPID || NEW_APPID=""
        NEW_APPID=$(printf '%s' "$NEW_APPID" | tr -d ' \t\r\n')
    fi
fi

if [ -z "$NEW_SECRET" ] && [ -n "$NEW_APPID" ]; then
    if [ "$ASSUME_YES" -eq 1 ] || [ ! -t 0 ]; then
        warn "没提供 AppSecret，跳过"
    else
        printf '  AppSecret（输入时不显示）: '
        stty -echo 2>/dev/null || true
        read -r NEW_SECRET || NEW_SECRET=""
        stty echo 2>/dev/null || true
        printf '\n'
        NEW_SECRET=$(printf '%s' "$NEW_SECRET" | tr -d ' \t\r\n')
    fi
fi

if [ -n "$NEW_APPID" ] && [ -n "$NEW_SECRET" ]; then
    # 保留 .env 里其它自定义项，只替换这两行
    TMP_ENV="$ENV_FILE.tmp.$$"
    if [ -f "$ENV_FILE" ]; then
        grep -v -e '^QQ_BOT_APPID=' -e '^QQ_BOT_SECRET=' "$ENV_FILE" > "$TMP_ENV" 2>/dev/null || true
    else
        : > "$TMP_ENV"
    fi
    {
        printf 'QQ_BOT_APPID=%s\n' "$NEW_APPID"
        printf 'QQ_BOT_SECRET=%s\n' "$NEW_SECRET"
    } >> "$TMP_ENV"
    mv "$TMP_ENV" "$ENV_FILE"
    chmod 600 "$ENV_FILE" 2>/dev/null || true
    ok "已写入 $ENV_FILE（权限 600，只有本人可读）"
else
    warn "凭据没填全，校验那步会失败。之后手动编辑 $ENV_FILE 即可"
fi

# --------------------------------------------------------------------------- #
# 7. 校验
# --------------------------------------------------------------------------- #
step "7/8 校验凭据"

if "$PY" bot.py --check; then
    ok "凭据有效"
    CHECK_OK=1
else
    warn "校验没通过 —— 看上面的提示改 $ENV_FILE，然后重跑本脚本或直接 ./start.sh"
    CHECK_OK=0
fi

# --------------------------------------------------------------------------- #
# 8. systemd
# --------------------------------------------------------------------------- #
step "8/8 常驻服务"

if [ "$HAS_SYSTEMD" -eq 0 ]; then
    warn "这台机器没有 systemd，跳过。手动后台跑： nohup ./start.sh >/dev/null 2>&1 &"
elif [ ! -f "$SERVICE_SRC" ]; then
    warn "找不到 qqbot.service，跳过"
else
    if [ -z "$DO_SYSTEMD" ]; then
        if ask_yn "装成 systemd 服务？（开机自启 + 崩溃自动重启）" y; then
            DO_SYSTEMD="yes"
        else
            DO_SYSTEMD="no"
        fi
    fi

    if [ "$DO_SYSTEMD" = "yes" ]; then
        need_sudo=""
        if [ "$(id -u)" -ne 0 ]; then need_sudo="sudo"; fi

        RUN_USER=$(id -un)
        say "  运行用户：$RUN_USER"
        say "  工作目录：$HERE"

        # 按实际路径生成 service，别用写死的 /opt/qqbot
        TMP_SVC=$(mktemp)
        sed -e "s|/opt/qqbot|$HERE|g" \
            -e "s|^User=.*|User=$RUN_USER|" \
            -e "s|^ExecStart=.*|ExecStart=$PY $HERE/watchdog.py --start|" \
            "$SERVICE_SRC" > "$TMP_SVC"

        $need_sudo cp "$TMP_SVC" "$SERVICE_DST" || die "写 $SERVICE_DST 失败（sudo 权限不够？）"
        rm -f "$TMP_SVC"
        $need_sudo systemctl daemon-reload || die "systemctl daemon-reload 失败"
        $need_sudo systemctl enable "$APP_NAME" >/dev/null 2>&1 || warn "开机自启没设上"
        $need_sudo systemctl restart "$APP_NAME" || die "服务启动失败，看： journalctl -u $APP_NAME -n 50"

        sleep 2
        if $need_sudo systemctl is-active --quiet "$APP_NAME"; then
            ok "服务已启动并设为开机自启"
            say ""
            say "  看日志：   journalctl -u $APP_NAME -f"
            say "  停止：     sudo systemctl stop $APP_NAME"
            say "  重启：     sudo systemctl restart $APP_NAME"
            say "  卸载：     ./deploy.sh --uninstall"
        else
            warn "服务没起来，看日志： journalctl -u $APP_NAME -n 50"
        fi
    else
        say "  没装服务。想手动跑： ./start.sh"
    fi
fi

# --------------------------------------------------------------------------- #
# 收尾
# --------------------------------------------------------------------------- #
printf '\n%s%s\n' "$C_GREEN" "============================================================"
printf '  部署完成\n'
printf '%s\n' "============================================================"
say ""
say "  项目目录： $HERE"
say "  启动：     ./start.sh"
say "  只校验：   ./start.sh --check"
say "  换模型：   ./choose_model.sh"
say "  控制台聊天：./console_chat.sh"
say ""

if [ "${CHECK_OK:-0}" -eq 0 ]; then
    printf '%s  凭据还没校验通过，先改好 .env 再启动。%s\n' "$C_YELLOW" "$C_RESET"
    say ""
    exit 1
fi

say "  日志在：$HERE/logs/bot.log"
say ""
exit 0
