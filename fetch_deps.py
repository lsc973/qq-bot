# -*- coding: utf-8 -*-
"""依赖安装兜底脚本：不经过 pip 的解析/安装流程，
直接从 PyPI 下载当前平台匹配的 wheel 并解包到 libs/。

什么时候用：
  * pip 装不上（公司网络、代理、沙箱限制等）
  * 想离线部署：把整个目录拷到目标机器后跑一次

用法：
    python fetch_deps.py

跨平台说明：
  脚本会按当前系统 / CPU / Python 版本挑 wheel（Windows、Linux、macOS 都支持）。
  如果某个包在当前平台没有预编译 wheel（只有源码包），脚本会明确报错，
  这时请改用：python -m pip install -r requirements.txt
"""

import json
import pathlib
import platform
import sys
import urllib.request
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent
WHEELS = ROOT / "_wheels"
LIBS = ROOT / "libs"

# 与 requirements.txt 保持一致
PINS = [
    ("qq-botpy", "1.2.1"),
    ("aiohttp", "3.11.18"),
    ("aiohappyeyeballs", "2.6.1"),
    ("aiosignal", "1.3.2"),
    ("attrs", "25.1.0"),
    ("frozenlist", "1.5.0"),
    ("multidict", "6.1.0"),
    ("propcache", "0.3.1"),
    ("yarl", "1.18.3"),
    ("idna", "3.10"),
    ("typing_extensions", "4.12.2"),
    ("PyYAML", "6.0.2"),
    ("APScheduler", "3.11.0"),
    ("tzlocal", "5.3"),
    ("tzdata", "2025.2"),
]


def current_tags():
    """返回 (解释器标签, 架构关键字列表)，用于挑选本机可用的 wheel。"""
    interp = "cp%d%d" % sys.version_info[:2]
    machine = platform.machine().lower()

    if sys.platform.startswith("win"):
        return interp, ["win_amd64" if sys.maxsize > 2 ** 32 else "win32"]

    if sys.platform == "darwin":
        if machine in ("arm64", "aarch64"):
            return interp, ["arm64", "universal2"]
        return interp, ["x86_64", "universal2", "intel"]

    # linux
    if machine in ("x86_64", "amd64"):
        return interp, ["x86_64", "amd64"]
    if machine in ("aarch64", "arm64"):
        return interp, ["aarch64", "arm64"]
    return interp, [machine]


def score(filename, interp, archs):
    """给候选 wheel 打分，-1 表示本机用不了。"""
    if not filename.endswith(".whl"):
        return -1
    n = filename.lower()

    # 纯 Python 包，任何平台都能用
    if "py3-none-any" in n or "py2.py3-none-any" in n:
        return 90

    if not any(a in n for a in archs):
        return -1
    if interp in n:
        return 100
    if "abi3" in n:          # 稳定 ABI，兼容更高版本解释器
        return 85
    return -1


def pick(name, version, interp, archs):
    url = "https://pypi.org/pypi/%s/%s/json" % (name, version)
    with urllib.request.urlopen(url, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    best, best_score = None, -1
    for f in data["urls"]:
        s = score(f["filename"], interp, archs)
        if s > best_score:
            best, best_score = f, s
    if best is None:
        raise RuntimeError(
            "%s %s 在当前平台（%s / %s）没有可用的预编译 wheel，"
            "请改用 pip 安装" % (name, version, sys.platform, platform.machine())
        )
    return best["filename"], best["url"]


def main():
    interp, archs = current_tags()
    print("目标平台：%s / %s，解释器标签 %s"
          % (sys.platform, platform.machine(), interp))

    WHEELS.mkdir(parents=True, exist_ok=True)
    LIBS.mkdir(parents=True, exist_ok=True)

    for name, version in PINS:
        filename, url = pick(name, version, interp, archs)
        dest = WHEELS / filename
        if dest.exists():
            print("已存在 %s" % filename)
        else:
            print("下载 %s" % filename)
            with urllib.request.urlopen(url, timeout=180) as r, dest.open("wb") as fp:
                fp.write(r.read())

    for whl in sorted(WHEELS.glob("*.whl")):
        with zipfile.ZipFile(whl) as z:
            z.extractall(LIBS)
        print("解包 %s" % whl.name)

    print("完成：%s" % LIBS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
