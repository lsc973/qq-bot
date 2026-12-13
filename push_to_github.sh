#!/bin/sh
# 把项目推上 GitHub 的一次性脚本（在你自己的电脑上跑，不是在服务器上）
#
# 为什么需要它：私有仓库不能用 raw 直链下载，所以部署流程是
#   「先 clone → 再跑 deploy.sh」，而不是 curl | sh。
#
# 用法：
#   1. 在 GitHub 上新建一个**空**仓库（不要勾 Add README / .gitignore / license）
#      私有 / 公开都行，deploy.sh 不依赖仓库可见性
#   2. 在本目录跑：
#        chmod +x push_to_github.sh
#        ./push_to_github.sh git@github.com:你的用户名/qqbot.git
#      或者用 HTTPS：
#        ./push_to_github.sh https://github.com/你的用户名/qqbot.git
#
# 它会先做安全检查（确保 .env 之类的密钥不会被推上去），再提交和推送。

set -eu

if [ $# -lt 1 ]; then
    echo "用法： ./push_to_github.sh <仓库地址>"
    echo "例如： ./push_to_github.sh git@github.com:me/qqbot.git"
    exit 1
fi

REMOTE_URL=$1
HERE=$(cd "$(dirname "$0")" && pwd)
cd "$HERE"

say()  { printf '%s\n' "$*"; }
ok()   { printf '  ✓ %s\n' "$*"; }
warn() { printf '  ! %s\n' "$*"; }
die()  { printf '\n[错误] %s\n\n' "$*" >&2; exit 1; }

say "============================================================"
say "  推送到 GitHub"
say "============================================================"
say ""

# --------------------------------------------------------------------------- #
# 1. 安全检查：绝不能把密钥推上去
# --------------------------------------------------------------------------- #
say "[1/5] 安全检查"

if [ ! -f .gitignore ]; then
    die "没有 .gitignore，拒绝继续（密钥可能被推上去）"
fi

for must in ".env" "config.local.json" "libs/" "tools/"; do
    if ! grep -q -- "$must" .gitignore; then
        die ".gitignore 里没有忽略 $must，拒绝继续"
    fi
done
ok ".gitignore 覆盖了 .env / config.local.json / libs / tools"

# 如果 .env 已经在 git 索引里（以前误加过），必须剔除
if [ -d .git ] && git ls-files --error-unmatch .env >/dev/null 2>&1; then
    die ".env 已经在 git 索引里了！先执行：
       git rm --cached .env
     然后去 https://q.qq.com 重置 AppSecret（已经泄露过就当它不安全）"
fi
ok ".env 不在 git 索引里"

# 扫真实密钥格式（AppSecret 是 AIR + 32 位）
if grep -rEn 'AIR[A-Za-z0-9]{30,}' \
        --include='*.py' --include='*.json' --include='*.md' \
        --include='*.sh' --include='*.bat' --include='*.yml' . 2>/dev/null \
        | grep -v '^\./\.env' ; then
    die "上面这些文件里有疑似真实 AppSecret，先删掉再推"
fi
ok "源码里没有明文 AppSecret"

say ""

# --------------------------------------------------------------------------- #
# 2. 初始化仓库
# --------------------------------------------------------------------------- #
say "[2/5] 初始化 git 仓库"

if [ -d .git ]; then
    ok "已经是 git 仓库，跳过初始化"
else
    git init -q
    # 主分支统一叫 main（GitHub 现在默认也是 main）
    git symbolic-ref HEAD refs/heads/main 2>/dev/null || true
    ok "已初始化"
fi

if ! git config user.email >/dev/null 2>&1; then
    warn "没配 git user.email，用占位值"
    git config user.email "qqbot@example.com"
fi
if ! git config user.name >/dev/null 2>&1; then
    warn "没配 git user.name，用占位值"
    git config user.name "qqbot"
fi

say ""

# --------------------------------------------------------------------------- #
# 3. 检查 .sh 的行尾（Windows 上 git 可能加 CRLF，Linux 会跑不起来）
# --------------------------------------------------------------------------- #
say "[3/5] 检查 shell 脚本行尾"

bad_crlf=0
for f in *.sh; do
    [ -e "$f" ] || continue
    if grep -q "$(printf '\r')" "$f" 2>/dev/null; then
        warn "$f 含 CRLF，正在转成 LF"
        # tr 删掉所有 CR
        tr -d '\r' < "$f" > "$f.tmp" && mv "$f.tmp" "$f"
        chmod +x "$f"
        bad_crlf=1
    fi
done
if [ "$bad_crlf" -eq 0 ]; then
    ok "全部是 LF"
fi

# 让 git 不要在这些文件上加 CRLF
if [ ! -f .gitattributes ]; then
    cat > .gitattributes <<'EOF'
# 所有 shell 脚本必须是 LF，否则 Linux 上报 bad interpreter
*.sh    text eol=lf
*.service text eol=lf
Dockerfile text eol=lf

# Windows 批处理必须是 CRLF，否则 cmd 解析出错
*.bat   text eol=crlf
*.cmd   text eol=crlf

# 二进制
*.gguf  binary
*.zip   binary
*.tar.gz binary
*.pyd   binary
*.exe   binary
EOF
    ok "已生成 .gitattributes（自动管好行尾）"
else
    ok ".gitattributes 已存在"
fi

say ""

# --------------------------------------------------------------------------- #
# 4. 提交
# --------------------------------------------------------------------------- #
say "[4/5] 提交"

git add -A

if git diff --cached --quiet 2>/dev/null; then
    ok "没有新改动，跳过提交"
else
    # 提交前最后确认一次：暂存区里不能有 .env
    if git diff --cached --name-only | grep -qx '\.env'; then
        die ".env 混进暂存区了！执行 git reset .env 后重跑"
    fi
    git commit -q -m "QQ 机器人：固定回复 + 本地模型 + Linux 一键部署" \
        -m "包含 deploy.sh（Linux 一键部署）、pack.ps1（Windows 打包）、
systemd 服务单元、GitHub Actions CI。"
    ok "已提交"
fi

say ""

# --------------------------------------------------------------------------- #
# 5. 推送
# --------------------------------------------------------------------------- #
say "[5/5] 推送"

if git remote get-url origin >/dev/null 2>&1; then
    current=$(git remote get-url origin)
    if [ "$current" != "$REMOTE_URL" ]; then
        warn "origin 原本是 $current，改成 $REMOTE_URL"
        git remote set-url origin "$REMOTE_URL"
    fi
else
    git remote add origin "$REMOTE_URL"
fi
ok "远程地址：$REMOTE_URL"

say ""
say "正在推送（私有仓库要输账号 / token）..."
say ""

git push -u origin main || die "推送失败。常见原因：
  · 仓库不是空的 —— GitHub 上建仓时别勾 Add README
  · 没权限 —— 私有仓库需要 PAT（Personal Access Token）当密码
  · SSH 没配 key —— 改用 HTTPS 地址试试"

say ""
say "============================================================"
say "  推送完成"
say "============================================================"
say ""
say "接下来在 Linux 服务器上："
say ""
say "  git clone $REMOTE_URL qqbot"
say "  cd qqbot"
say "  chmod +x deploy.sh"
say "  ./deploy.sh"
say ""
