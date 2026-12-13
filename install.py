# -*- coding: utf-8 -*-
"""一键安装：检查依赖 → 缺了就装 → 下载本地模型运行时 → 校验机器人凭据。

由 install.bat / install.sh 调用（那里面只做「找 Python」这一件事，中文提示
全部放在这里，这样在任何代码页的 Windows 上都不会乱码）。

也可以直接用：python install.py

安装顺序：
  1. libs/ 里已有可用依赖           → 直接跳过
  2. _wheels/ 里已缓存全部 wheel    → 离线解包装进 libs/（不打网络、最快）
  3. 否则用 pip 装                  → 最多等 PIP_TIMEOUT 秒，卡住就放弃
  4. pip 失败                       → 用 fetch_deps.py 直接下载 wheel
  5. setup_local_model.py           → 下载本平台的 llama.cpp + GGUF 模型
                                      （已有就跳过；失败不阻断，机器人照样能跑）

跳过运行时下载：python install.py --no-model
"""

import importlib
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent
LIBS = ROOT / "libs"
WHEELS = ROOT / "_wheels"
REQ = ROOT / "requirements.txt"
TOOLS = ROOT / "tools"

NEEDED = ("botpy", "aiohttp", "yaml", "apscheduler")
PIP_TIMEOUT = 240          # 秒；pip 卡住时不要无限等下去
SETUP_TIMEOUT = 3600       # 秒；下模型可能很久（1 GB 在慢网下），给足一小时
LINE = "=" * 60

SKIP_MODEL = "--no-model" in sys.argv or "--skip-model" in sys.argv


def _load_fetch_deps():
    sys.path.insert(0, str(ROOT))
    try:
        import fetch_deps
        return fetch_deps
    except Exception as exc:
        print("      无法加载 fetch_deps.py：%r" % (exc,))
        return None


def have_deps() -> bool:
    """检查依赖是否可用（优先用项目内的 libs/）。"""
    if LIBS.is_dir() and str(LIBS) not in sys.path:
        sys.path.insert(0, str(LIBS))
    importlib.invalidate_caches()
    try:
        for name in NEEDED:
            importlib.import_module(name)
        return True
    except Exception:
        return False


def local_wheels_ready() -> bool:
    """_wheels/ 里是否已经缓存了本平台所需版本的 wheel（离线部署场景）。"""
    if not WHEELS.is_dir():
        return False
    fd = _load_fetch_deps()
    if fd is None:
        return False
    files = [p.name.lower() for p in WHEELS.glob("*.whl")]
    for name, version in fd.PINS:
        prefix = "%s-%s-" % (name.replace("-", "_").lower(), version)
        if not any(f.startswith(prefix) for f in files):
            return False
    return True


def install_via_wheels() -> bool:
    """直接从 _wheels/ 解包到 libs/，完全离线。"""
    fd = _load_fetch_deps()
    if fd is None:
        return False
    try:
        return fd.main() == 0
    except Exception as exc:
        print("      解包失败：%r" % (exc,))
        return False


def install_via_pip() -> bool:
    cmd = [
        sys.executable, "-m", "pip", "install",
        "--no-deps", "--target", str(LIBS), "-r", str(REQ),
    ]
    print("      执行：%s" % " ".join(cmd))
    print("      （最多等 %d 秒，超时视为卡住并自动改用备用方式）" % PIP_TIMEOUT)
    try:
        return subprocess.call(cmd, timeout=PIP_TIMEOUT) == 0
    except subprocess.TimeoutExpired:
        print()
        print("      pip 超过 %d 秒仍未完成，已终止。" % PIP_TIMEOUT)
        return False
    except Exception as exc:
        print("      pip 无法启动：%r" % (exc,))
        return False


def install_via_download() -> bool:
    """联网从 PyPI 直接下载 wheel 再解包。"""
    fd = _load_fetch_deps()
    if fd is None:
        return False
    try:
        return fd.main() == 0
    except Exception as exc:
        print("      下载失败：%r" % (exc,))
        return False


def runtime_ready() -> bool:
    """tools/ 里是否已经有 llama-server（任何平台的文件名都认）。"""
    if not TOOLS.is_dir():
        return False
    for name in ("llama-server.exe", "llama-server"):
        for _ in TOOLS.rglob(name):
            return True
    return False


def model_ready() -> bool:
    """tools/models/ 里是否已经有 GGUF 权重。"""
    models = TOOLS / "models"
    if not models.is_dir():
        return False
    return any(p.stat().st_size > 0 for p in models.glob("*.gguf"))


def install_local_model() -> bool:
    """下载本平台的 llama.cpp 运行时和 GGUF 模型。

    失败不算致命 —— 机器人还能连 Ollama 或在线 API，实在不行回退固定回复。
    """
    setup = ROOT / "setup_local_model.py"
    if not setup.is_file():
        print("      没有 setup_local_model.py，跳过。")
        return False

    cmd = [sys.executable, str(setup)]
    print("      执行：%s" % " ".join(cmd))
    print("      （首次要下 llama.cpp 约 17 MB + 模型约 1 GB，慢网请耐心）")
    try:
        return subprocess.call(cmd, timeout=SETUP_TIMEOUT) == 0
    except subprocess.TimeoutExpired:
        print()
        print("      超过 %d 秒仍未完成，已放弃。" % SETUP_TIMEOUT)
        return False
    except Exception as exc:
        print("      无法启动：%r" % (exc,))
        return False


def main() -> int:
    print(LINE)
    print("  QQ 机器人 · 一键安装")
    print(LINE)
    print()

    print("[1/4] Python 解释器")
    print("      版本：%s" % sys.version.split()[0])
    print("      路径：%s" % sys.executable)
    print()

    print("[2/4] 依赖检查")
    if have_deps():
        print("      依赖已就绪，跳过安装。")
    else:
        if local_wheels_ready():
            print("      检测到 _wheels/ 已缓存全部依赖，离线安装中 ...")
            ok = install_via_wheels()
        else:
            print("      缺少依赖，正在安装到 libs/ 目录 ...")
            ok = install_via_pip()
            if not ok:
                print()
                print("      改用备用方式：直接下载 wheel ...")
                print()
                ok = install_via_download()

        if not ok or not have_deps():
            print()
            print("[错误] 依赖安装失败。请检查网络后手动执行：")
            print('      "%s" -m pip install -r "%s"' % (sys.executable, REQ))
            print("      或者：")
            print('      "%s" "%s"' % (sys.executable, ROOT / "fetch_deps.py"))
            return 1
        print("      依赖安装完成。")
    print()

    print("[3/4] 本地模型")
    if SKIP_MODEL:
        print("      按参数要求跳过。")
    elif runtime_ready() and model_ready():
        print("      运行时和模型都已就绪，跳过下载。")
    else:
        if runtime_ready():
            print("      运行时已有，只补模型 ...")
        elif model_ready():
            print("      模型已有，只补运行时 ...")
        if not install_local_model():
            print()
            print("      [警告] 本地模型没装好，机器人仍然可以启动：")
            print("             · 接了 Ollama 会自动用 Ollama")
            print("             · 都没有就回退固定回复「请稍等」")
            print("             想重试： python setup_local_model.py")
    print()

    print("[4/4] 校验机器人凭据")
    rc = subprocess.call([sys.executable, str(ROOT / "bot.py"), "--check"])
    if rc != 0:
        print()
        print("[提示] 凭据没配好，三选一：")
        print("       1) 编辑本目录下的 .env 文件（参考 .env.example）")
        print("       2) 设置系统环境变量，然后重开一个命令行窗口：")
        print('            Windows: setx QQ_BOT_APPID  "你的AppID"')
        print('            Linux  : export QQ_BOT_APPID=你的AppID')
        print("       3) 运行 ./deploy.sh（Linux）或 install.bat，按提示填")
        return 1

    print()
    print(LINE)
    if sys.platform.startswith("win"):
        print("  安装完成！双击 start.bat 就能启动机器人。")
    else:
        print("  安装完成！运行 ./start.sh 就能启动机器人。")
    print(LINE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
