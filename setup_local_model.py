# -*- coding: utf-8 -*-
"""下载并配置本地小模型：llama.cpp 运行时 + GGUF 模型文件。

跑完之后目录结构：
    tools/llamacpp/llama-server.exe    推理服务（提供 OpenAI 兼容接口）
    tools/models/*.gguf                模型权重

启动服务：双击 start_model.bat
（也可以让 bot.py 自己拉起，config.json 里 local_model.autostart = true）

命令行：
    python setup_local_model.py
换模型：改 MODEL_NAME，或设环境变量 QQ_BOT_GGUF_FILE
换 llama.cpp 版本：改 LLAMA_TAG
"""

import os
import platform
import shutil
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# 输出目录可用环境变量改（交叉打包时指到临时目录）
TOOLS = Path(os.getenv("QQ_BOT_TOOLS_DIR") or (ROOT / "tools"))
LLAMA_DIR = TOOLS / "llamacpp"
MODEL_DIR = TOOLS / "models"
DOWNLOAD_DIR = TOOLS / "_download"

LLAMA_TAG = os.getenv("QQ_BOT_LLAMA_TAG") or "b11565"


def _detect_platform() -> str:
    if sys.platform.startswith("win"):
        return "win"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


# 目标平台，默认本机；在 Windows 上准备 Linux 包时用 QQ_BOT_PLATFORM=linux
TARGET_PLATFORM = (os.getenv("QQ_BOT_PLATFORM") or _detect_platform()).lower()
TARGET_ARCH = os.getenv("QQ_BOT_ARCH") or ""

# 只准备 llama.cpp 运行时、不下模型（打包用）
RUNTIME_ONLY = "--runtime-only" in sys.argv

# 模型：Qwen2.5-1.5B-Instruct，Q4_K_M 量化（约 1.0 GB，纯 CPU 也跑得动）
# 换模型时文件名和仓库要配套，可用环境变量分别覆盖：
#   set QQ_BOT_GGUF_FILE=qwen2.5-0.5b-instruct-q4_k_m.gguf
#   set QQ_BOT_GGUF_REPO=Qwen/Qwen2.5-0.5B-Instruct-GGUF
MODEL_NAME = os.getenv("QQ_BOT_GGUF_FILE") or "qwen2.5-1.5b-instruct-q4_k_m.gguf"
MODEL_REPO = os.getenv("QQ_BOT_GGUF_REPO") or "Qwen/Qwen2.5-1.5B-Instruct-GGUF"

MODEL_URLS = [
    # 国内首选：ModelScope（实测单连接 11 MB/s，8 并发近 60 MB/s）
    "https://modelscope.cn/models/%s/resolve/master/%s" % (MODEL_REPO, MODEL_NAME),
    # 备选：HF 镜像 / 官方
    "https://hf-mirror.com/%s/resolve/main/%s" % (MODEL_REPO, MODEL_NAME),
    "https://huggingface.co/%s/resolve/main/%s" % (MODEL_REPO, MODEL_NAME),
]

UA = {"User-Agent": "Mozilla/5.0 (qqbot-setup)"}
WORKERS = 8                    # 分片下载的并发数（同时也是分片数，改动会让断点失效）
PARALLEL_MIN_SIZE = 16 * 1024 * 1024    # 超过这个大小才走分片


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #
def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1024:
            return "%.1f %s" % (n, unit)
        n /= 1024
    return "%.1f TB" % n


def _probe(url: str):
    """探测文件总大小，以及服务端是否支持 Range 分片。"""
    headers = dict(UA)
    headers["Range"] = "bytes=0-0"
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            content_range = resp.headers.get("Content-Range") or ""
            if resp.status == 206 and "/" in content_range:
                return int(content_range.rsplit("/", 1)[1]), True
            return int(resp.headers.get("Content-Length") or 0), False
    except Exception:
        return 0, False


def _progress_printer(label: str, total: int, done_ref, lock, stop, t0):
    def run():
        while not stop.is_set():
            time.sleep(1.0)
            with lock:
                done = done_ref[0]
            elapsed = max(time.time() - t0, 1e-9)
            sys.stdout.write(
                "\r      %s  %5.1f%%  %s / %s  %s/s   "
                % (label, done / total * 100 if total else 0,
                   human(done), human(total), human(done / elapsed))
            )
            sys.stdout.flush()
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


# --------------------------------------------------------------------------- #
# 下载：单连接（可断点续传）/ 多线程分片
# --------------------------------------------------------------------------- #
def _download_single(url: str, dest: Path, label: str, retries: int = 4) -> bool:
    part = dest.with_suffix(dest.suffix + ".part")
    part.parent.mkdir(parents=True, exist_ok=True)

    for attempt in range(1, retries + 1):
        done = part.stat().st_size if part.exists() else 0
        headers = dict(UA)
        if done:
            headers["Range"] = "bytes=%d-" % done
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as resp:
                if done and resp.status == 200:
                    done = 0
                total = int(resp.headers.get("Content-Length") or 0) + done

                t0 = time.time()
                last = 0.0
                with part.open("ab" if done else "wb") as fp:
                    while True:
                        chunk = resp.read(262144)
                        if not chunk:
                            break
                        fp.write(chunk)
                        done += len(chunk)
                        now = time.time()
                        if now - last > 1.0 or done == total:
                            last = now
                            sys.stdout.write(
                                "\r      %s  %5.1f%%  %s / %s  %s/s   "
                                % (label, done / total * 100 if total else 0,
                                   human(done), human(total),
                                   human(done / max(now - t0, 1e-9)))
                            )
                            sys.stdout.flush()

            if total and done < total:
                raise IOError("下载不完整：%d/%d" % (done, total))

            sys.stdout.write("\n")
            if dest.exists():
                dest.unlink()
            part.rename(dest)
            return True

        except urllib.error.HTTPError as exc:
            sys.stdout.write("\n")
            if exc.code in (400, 401, 403, 404, 410):
                # 地址不对 / 文件不存在，重试没有意义，立刻换下一个源
                print("      HTTP %s（地址或文件不存在），跳过" % exc.code)
                return False
            print("      第 %d/%d 次尝试失败：%s" % (attempt, retries, repr(exc)[:110]))
            if attempt < retries:
                time.sleep(3)

        except Exception as exc:
            sys.stdout.write("\n")
            print("      第 %d/%d 次尝试失败：%s" % (attempt, retries, repr(exc)[:110]))
            if attempt < retries:
                time.sleep(3)
    return False


def _download_parallel(url: str, dest: Path, label: str, total: int) -> bool:
    """多线程分片下载（服务端需支持 Range）。分片落盘，天然支持续传。"""
    part_dir = Path(str(dest) + ".parts")
    part_dir.mkdir(parents=True, exist_ok=True)

    per = (total + WORKERS - 1) // WORKERS
    segments = []
    for i in range(WORKERS):
        a = i * per
        b = min(a + per - 1, total - 1)
        if a <= b:
            segments.append((i, a, b))

    lock = threading.Lock()
    state = [0]
    for idx, _a, _b in segments:                       # 已下载的部分计入进度
        fp = part_dir / ("%05d.part" % idx)
        if fp.exists():
            state[0] += fp.stat().st_size

    stop = threading.Event()
    t0 = time.time()
    _progress_printer(label, total, state, lock, stop, t0)

    def fetch(idx: int, a: int, b: int) -> bool:
        fp = part_dir / ("%05d.part" % idx)
        need = b - a + 1
        for attempt in range(1, 4):
            have = fp.stat().st_size if fp.exists() else 0
            if have >= need:
                return True
            headers = dict(UA)
            headers["Range"] = "bytes=%d-%d" % (a + have, b)
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=60) as resp, fp.open("ab") as out:
                    while True:
                        chunk = resp.read(262144)
                        if not chunk:
                            break
                        out.write(chunk)
                        with lock:
                            state[0] += len(chunk)
                if fp.stat().st_size >= need:
                    return True
            except Exception:
                time.sleep(2)
        return False

    ok = True
    with ThreadPoolExecutor(max_workers=len(segments)) as pool:
        results = list(pool.map(lambda s: fetch(*s), segments))
    ok = all(results)

    stop.set()
    time.sleep(0.2)
    sys.stdout.write("\n")

    if not ok:
        print("      有分片下载失败（已保留断点，重跑本脚本可续传）")
        return False

    print("      合并分片 ...")
    with dest.open("wb") as out:
        for idx, _a, _b in segments:
            with (part_dir / ("%05d.part" % idx)).open("rb") as src:
                shutil.copyfileobj(src, out, 1024 * 1024)

    if dest.stat().st_size != total:
        print("      合并后大小不对：%d / %d" % (dest.stat().st_size, total))
        return False

    shutil.rmtree(part_dir, ignore_errors=True)
    return True


def download(url: str, dest: Path, label: str) -> bool:
    """自动选择下载方式：大文件走分片，小文件或服务端不支持 Range 走单连接。"""
    total, ranges_ok = _probe(url)
    if total and ranges_ok and total >= PARALLEL_MIN_SIZE:
        print("      %s（分片 %d 线程，共 %s）" % (url.split("/")[2], WORKERS, human(total)))
        if _download_parallel(url, dest, label, total):
            return True
        print("      分片下载失败，退回单连接 ...")
    return _download_single(url, dest, label)


# --------------------------------------------------------------------------- #
# llama.cpp 资源名
# --------------------------------------------------------------------------- #
def llama_asset() -> str:
    """llama.cpp release 里的资源名（含扩展名）。

    命名规律（以 b11565 为例）：
        Windows : llama-b11565-bin-win-cpu-x64.zip
        Linux   : llama-b11565-bin-ubuntu-x64.tar.gz     <-- 注意是 tar.gz，不是 zip
        macOS   : llama-b11565-bin-macos-arm64.tar.gz
    """
    machine = platform.machine().lower()
    arch = TARGET_ARCH or ("arm64" if machine in ("arm64", "aarch64") else "x64")

    if TARGET_PLATFORM == "win":
        return "llama-%s-bin-win-cpu-%s.zip" % (LLAMA_TAG, arch)
    if TARGET_PLATFORM == "macos":
        return "llama-%s-bin-macos-%s.tar.gz" % (LLAMA_TAG, arch)
    return "llama-%s-bin-ubuntu-%s.tar.gz" % (LLAMA_TAG, arch)


def is_our_archive(path: Path) -> bool:
    """文件是不是一个完好的、我们能解开的压缩包。"""
    name = path.name.lower()
    try:
        if name.endswith(".zip"):
            return zipfile.is_zipfile(path)
        if name.endswith((".tar.gz", ".tgz")):
            with tarfile.open(path, "r:gz"):
                return True
    except Exception:
        return False
    return False


def extract_archive(path: Path, dest: Path) -> None:
    """.zip 和 .tar.gz 都支持；在类 Unix 上补回可执行权限。"""
    dest.mkdir(parents=True, exist_ok=True)
    name = path.name.lower()

    if name.endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            z.extractall(dest)
    elif name.endswith((".tar.gz", ".tgz")):
        with tarfile.open(path, "r:gz") as t:
            try:
                t.extractall(dest, filter="data")      # Python 3.12+
            except TypeError:
                t.extractall(dest)                     # 老版本没有 filter 参数
    else:
        raise RuntimeError("不认识的压缩包：%s" % path.name)

    if os.name == "posix":
        # zip 根本不保存权限位，tar 的 data 过滤器也可能清掉，
        # 这里统一给所有文件补上可执行位 —— 不加的话 Linux 上 llama-server 起不来
        fixed = 0
        for p in dest.rglob("*"):
            if p.is_file():
                p.chmod(p.stat().st_mode | 0o111)
                fixed += 1
        if fixed:
            print("      已给 %d 个文件补上可执行权限" % fixed)


def find_server() -> str:
    if not LLAMA_DIR.is_dir():
        return ""
    for name in ("llama-server.exe", "llama-server"):
        for path in sorted(LLAMA_DIR.rglob(name)):
            return str(path)
    return ""


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def main() -> int:
    TOOLS.mkdir(parents=True, exist_ok=True)
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

    print("=" * 62)
    print("  本地小模型安装")
    print("=" * 62)
    print("  运行环境：%s / %s" % (sys.platform, platform.machine()))
    print("  目标平台：%s（运行时目录 %s）" % (TARGET_PLATFORM, TOOLS))
    if RUNTIME_ONLY:
        print("  模式：只装运行时，不下载模型")
    print()

    total_steps = 1 if RUNTIME_ONLY else 2

    # ---------------- 1. llama.cpp ----------------
    print("[1/%d] llama.cpp 运行时" % total_steps)
    server = find_server()
    if server:
        print("      已安装：%s" % server)
    else:
        asset = llama_asset()
        url = "https://github.com/ggml-org/llama.cpp/releases/download/%s/%s" % (LLAMA_TAG, asset)
        archive = DOWNLOAD_DIR / asset
        print("      %s" % asset)

        if not (archive.exists() and is_our_archive(archive)):
            if not download(url, archive, "llama.cpp"):
                print("      [错误] 下载失败，请检查网络/加速器后重试。")
                return 1

        print("      解包 ...")
        extract_archive(archive, LLAMA_DIR)

        server = find_server()
        if not server:
            print("      [错误] 解包后没找到 llama-server。")
            return 1
        print("      已安装：%s" % server)
    print()

    if RUNTIME_ONLY:
        print("=" * 62)
        print("  运行时已就绪：%s" % LLAMA_DIR)
        print("=" * 62)
        return 0

    # ---------------- 2. GGUF 模型 ----------------
    print("[2/2] 模型文件（%s）" % MODEL_NAME)
    model_path = MODEL_DIR / MODEL_NAME
    if model_path.exists() and model_path.stat().st_size > 0:
        print("      已存在：%s（%s）" % (model_path, human(model_path.stat().st_size)))
    else:
        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        ok = False
        for url in MODEL_URLS:
            print("      源：%s" % url.split("/")[2])
            if download(url, model_path, MODEL_NAME):
                ok = True
                break
            print("      换下一个源 ...")
        if not ok:
            print("      [错误] 所有源都失败，请检查网络后重试。")
            return 1
        print("      已下载：%s（%s）" % (model_path, human(model_path.stat().st_size)))
    print()

    # ---------------- 收尾 ----------------
    print("=" * 62)
    print("  完成！")
    print("=" * 62)
    if os.name == "posix":
        print("  启动模型服务：./start_model.sh")
    else:
        print("  启动模型服务：双击 start_model.bat")
    print("  或者什么都不做 —— 启动机器人时会自动拉起模型。")
    print()
    print("  等价命令：")
    print('    "%s" -m "%s" --port 8080 -c 4096 --host 127.0.0.1 --jinja' % (server, model_path))
    print()
    print("  config.json 里 base_url / model 保持留空即可（会自动探测 8080 端口）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
