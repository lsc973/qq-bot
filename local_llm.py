# -*- coding: utf-8 -*-
"""本地小模型接入（OpenAI 兼容接口 /v1/chat/completions）+ 概率骰子。

常见的本地推理服务都提供这个接口，所以这里不依赖任何厂商 SDK，只用 aiohttp 发 POST：

    llama.cpp server  http://127.0.0.1:8080/v1      <-- setup_local_model.py 装的就是它
    Ollama            http://127.0.0.1:11434/v1
    LM Studio         http://127.0.0.1:1234/v1
    vLLM              http://127.0.0.1:8000/v1
    Jan               http://127.0.0.1:1337/v1
    text-gen-webui    http://127.0.0.1:5000/v1
    KoboldCpp         http://127.0.0.1:5001/v1

三件事：
  1. 骰子        hit()      按概率决定这条消息要不要交给模型
  2. 自动探测    detect()   config 里地址留空时扫描上面的端口；
                            都没有就用 tools\\llamacpp\\llama-server 自己拉一个起来
  3. 对话        chat()     失败/超时/空回复一律回退固定话术，不会让机器人变哑巴
"""

import asyncio
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

import aiohttp

log = logging.getLogger("qqbot")

ROOT = Path(__file__).resolve().parent
LOGS_DIR = ROOT / "logs"
LLAMA_DIR = ROOT / "tools" / "llamacpp"
MODEL_DIR = ROOT / "tools" / "models"

# 自动探测顺序：(base_url, 显示名)
CANDIDATES = [
    ("http://127.0.0.1:8080/v1", "llama.cpp"),
    ("http://127.0.0.1:11434/v1", "Ollama"),
    ("http://127.0.0.1:1234/v1", "LM Studio"),
    ("http://127.0.0.1:8000/v1", "vLLM"),
    ("http://127.0.0.1:1337/v1", "Jan"),
    ("http://127.0.0.1:5000/v1", "text-generation-webui"),
    ("http://127.0.0.1:5001/v1", "KoboldCpp"),
]

PROBE_TIMEOUT = 3          # 探测单个端口的超时（秒）
BOOT_TIMEOUT = 90          # 自己拉起 llama-server 后等待就绪的上限（秒）

# Ollama：地址连不上时自动执行 ollama serve
OLLAMA_PORT = 11434
OLLAMA_BOOT_TIMEOUT = 40   # 等 ollama serve 起来的上限（秒）


def _looks_like_ollama(base_url: str) -> bool:
    """判断这个地址是不是 Ollama。"""
    if not base_url:
        return False
    low = base_url.lower()
    return (":%d" % OLLAMA_PORT) in low or "ollama" in low


def find_ollama_exe() -> str:
    """找 ollama 可执行文件：先查 PATH，再查几个常见安装位置。"""
    name = "ollama.exe" if os.name == "nt" else "ollama"
    for cand in (name, "ollama"):
        found = shutil.which(cand)
        if found:
            return found

    paths = []
    if os.name == "nt":
        local = os.getenv("LOCALAPPDATA") or ""
        prog = os.getenv("ProgramFiles") or ""
        prog86 = os.getenv("ProgramFiles(x86)") or ""
        if local:
            paths.append(Path(local) / "Programs" / "Ollama" / "ollama.exe")
            paths.append(Path(local) / "Ollama" / "ollama.exe")
        if prog:
            paths.append(Path(prog) / "Ollama" / "ollama.exe")
        if prog86:
            paths.append(Path(prog86) / "Ollama" / "ollama.exe")
    else:
        paths += [
            Path("/usr/local/bin/ollama"),
            Path("/usr/bin/ollama"),
            Path("/opt/homebrew/bin/ollama"),
            Path.home() / ".ollama" / "ollama",
        ]
    for one in paths:
        try:
            if one.is_file():
                return str(one)
        except OSError:
            continue
    return ""

# 推理模型（deepseek-r1 之类）的思考段落，输出里要剥掉
_THINK_BLOCK = re.compile(r"<think(?:ing)?>.*?</think(?:ing)?>", re.S | re.I)
_THINK_OPEN = re.compile(r"<think(?:ing)?>.*$", re.S | re.I)


def strip_thinking(text: str) -> str:
    """去掉  thinking... 段落。Ollama 新版会把思考放进单独的字段，
    但老版本或别的推理模型会直接混在 content 里，这里做个兜底。"""
    if not text:
        return ""
    text = _THINK_BLOCK.sub("", text)
    text = _THINK_OPEN.sub("", text)
    return text.strip()


# --------------------------------------------------------------------------- #
# 在线服务商的 API Key
# --------------------------------------------------------------------------- #
# config.json 里写 api_key_env 指向某个环境变量名，key 本身放 .env，
# 这样配置文件和日志里都不会出现明文密钥。
PROVIDER_KEY_ENV = {
    "deepseek": "DEEPSEEK_API_KEY",
    "openai": "OPENAI_API_KEY",
    "moonshot": "MOONSHOT_API_KEY",
    "zhipu": "ZHIPU_API_KEY",
    "qwen": "DASHSCOPE_API_KEY",
    "siliconflow": "SILICONFLOW_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "groq": "GROQ_API_KEY",
}


def resolve_api_key(cfg: dict) -> str:
    """按优先级取 API Key：显式环境变量名 > 服务商默认变量 > 配置里的明文。"""
    cfg = cfg or {}

    # 1) 用户指定了环境变量名
    env_name = str(cfg.get("api_key_env") or "").strip()
    if env_name:
        val = os.getenv(env_name)
        if val:
            return val.strip()

    # 2) 按 provider 猜默认的环境变量
    provider = str(cfg.get("provider") or "").strip().lower()
    guess = PROVIDER_KEY_ENV.get(provider)
    if guess:
        val = os.getenv(guess)
        if val:
            return val.strip()

    # 3) 通用变量 / 配置里直接写的
    return str(os.getenv("QQ_BOT_MODEL_API_KEY") or cfg.get("api_key") or "").strip()


class LocalModel:
    """本地小模型客户端 + 概率骰子。"""

    def __init__(self, cfg: dict | None = None):
        cfg = cfg or {}

        self.enabled = bool(cfg.get("enabled", True))

        # 概率：配置里写百分数（10 表示 10%），环境变量可覆盖
        percent = os.getenv("QQ_BOT_MODEL_PERCENT")
        if percent is None:
            percent = cfg.get("probability_percent", 10)
        try:
            self.probability = max(0.0, min(100.0, float(percent))) / 100.0
        except (TypeError, ValueError):
            self.probability = 0.1

        # 测试用：强制每次都走模型
        if os.getenv("QQ_BOT_MODEL_FORCE") == "1":
            self.probability = 1.0

        self.base_url = str(os.getenv("QQ_BOT_MODEL_BASE_URL") or cfg.get("base_url") or "").rstrip("/")
        self.model = str(os.getenv("QQ_BOT_MODEL_NAME") or cfg.get("model") or "")
        self.api_key = resolve_api_key(cfg)
        self.timeout = float(cfg.get("timeout", 90))
        self.max_tokens = int(cfg.get("max_tokens", 800))
        self.max_chars = int(cfg.get("max_chars", 1500))
        self.system_prompt = str(cfg.get("system_prompt") or "").strip()
        self.fallback = str(cfg.get("fallback") or "请稍等")

        # 自动拉起本地服务
        self.autostart = bool(cfg.get("autostart", True))
        self.auto_download = bool(cfg.get("auto_download", True))   # 模型缺失时自动下载
        self.auto_ollama = bool(cfg.get("auto_ollama", True))       # 地址是 Ollama 且没跑时执行 ollama serve
        self.ollama_exe = str(cfg.get("ollama_exe") or "")
        self.port = int(cfg.get("port", 8080))
        self.server_exe = str(cfg.get("server_exe") or "")
        self.model_path = str(cfg.get("model_path") or "")
        self.context_size = int(cfg.get("context_size", 4096))
        self.threads = int(cfg.get("threads", 0))
        self.model_alias = str(cfg.get("model_alias") or "")

        # 并发控制：本地模型大多一次只能算一个，堆太多请求会全部超时
        self.concurrency = max(1, int(cfg.get("concurrency", 1) or 1))
        self.queue_timeout = float(cfg.get("queue_timeout", 30) or 0)
        self._slots = asyncio.Semaphore(self.concurrency)

        self.reachable: bool | None = None   # 探测结果：None=还没探过

        self._session: aiohttp.ClientSession | None = None
        self._proc: subprocess.Popen | None = None
        self._ollama_proc: subprocess.Popen | None = None
        self._log_fp = None

    def apply(self, cfg: dict) -> None:
        """运行时热更新配置（/重载 用）：不重建对象、不动已拉起的进程。

        base_url / model 留空表示「自动探测」，这种情况下保留探测到的值不变，
        否则一重载就把连着的服务忘了。
        """
        cfg = cfg or {}

        self.enabled = bool(cfg.get("enabled", self.enabled))

        percent = os.getenv("QQ_BOT_MODEL_PERCENT")
        if percent is None:
            percent = cfg.get("probability_percent")
        if percent is not None:
            try:
                self.probability = max(0.0, min(100.0, float(percent))) / 100.0
            except (TypeError, ValueError):
                pass

        base_url = str(os.getenv("QQ_BOT_MODEL_BASE_URL") or cfg.get("base_url") or "").rstrip("/")
        if base_url:
            self.base_url = base_url

        model = str(os.getenv("QQ_BOT_MODEL_NAME") or cfg.get("model") or "")
        if model:
            self.model = model

        # key 可能来自环境变量（api_key_env / provider），统一走解析函数
        new_key = resolve_api_key(cfg)
        if new_key:
            self.api_key = new_key

        for key, caster, attr in (
            ("timeout", float, "timeout"),
            ("max_tokens", int, "max_tokens"),
            ("max_chars", int, "max_chars"),
            ("context_size", int, "context_size"),
            ("threads", int, "threads"),
        ):
            if cfg.get(key) is not None:
                try:
                    setattr(self, attr, caster(cfg[key]))
                except (TypeError, ValueError):
                    pass

        prompt = str(cfg.get("system_prompt") or "").strip()
        if prompt:
            self.system_prompt = prompt
        fallback = str(cfg.get("fallback") or "").strip()
        if fallback:
            self.fallback = fallback

        if "autostart" in cfg:
            self.autostart = bool(cfg["autostart"])
        if "auto_download" in cfg:
            self.auto_download = bool(cfg["auto_download"])
        if "auto_ollama" in cfg:
            self.auto_ollama = bool(cfg["auto_ollama"])
        exe = str(cfg.get("ollama_exe") or "").strip()
        if exe:
            self.ollama_exe = exe

        if cfg.get("concurrency") is not None:
            new_limit = max(1, int(cfg["concurrency"]))
            if new_limit != self.concurrency:
                self.concurrency = new_limit
                self._slots = asyncio.Semaphore(new_limit)
        if cfg.get("queue_timeout") is not None:
            try:
                self.queue_timeout = float(cfg["queue_timeout"])
            except (TypeError, ValueError):
                pass

    # ------------------------------------------------------------------ #
    # 骰子
    # ------------------------------------------------------------------ #
    def hit(self) -> bool:
        """按配置概率决定这条消息要不要交给本地模型。"""
        return self.enabled and random.random() < self.probability

    @property
    def ready(self) -> bool:
        return bool(self.base_url and self.model)

    # ------------------------------------------------------------------ #
    # HTTP 基础设施
    # ------------------------------------------------------------------ #
    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            # 本地模型默认直连；aiohttp 的 trust_env=False 本来就是我们要的行为。
            # 只有非本机地址（用户自己填的远程接口）才可能走代理。
            self._session = aiohttp.ClientSession()
        return self._session

    def _proxy_for(self, url: str):
        """本机模型地址永远不走代理；远程地址按环境变量决定。"""
        try:
            from proxy_env import proxy_for
            return proxy_for(url)
        except Exception:
            return None

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        return headers

    async def list_models(self, base_url: str) -> list:
        """GET {base}/models，拿服务上可用的模型 id 列表。"""
        session = await self._get_session()
        timeout = aiohttp.ClientTimeout(total=PROBE_TIMEOUT)
        _url = base_url.rstrip("/") + "/models"
        _p = self._proxy_for(_url)
        async with session.get(
            _url, headers=self._headers(), timeout=timeout,
            **({"proxy": _p} if _p else {}),
        ) as resp:
            if resp.status != 200:
                return []
            data = await resp.json(content_type=None)
        return [m.get("id") for m in (data.get("data") or []) if m.get("id")]

    async def probe_ok(self, base_url: str) -> bool:
        """服务是否**真的**就绪：只有 HTTP 200 才算。

        Ollama 刚起来的那几秒会返回 500（还在加载 GPU / 建索引），
        不能因为 list_models 没抛异常就当成已经好了。
        """
        if not base_url:
            return False
        session = await self._get_session()
        timeout = aiohttp.ClientTimeout(total=PROBE_TIMEOUT)
        try:
            _url = base_url.rstrip("/") + "/models"
            _p = self._proxy_for(_url)
            async with session.get(
                _url, headers=self._headers(), timeout=timeout,
                **({"proxy": _p} if _p else {}),
            ) as resp:
                return resp.status == 200
        except Exception:
            return False

    # ------------------------------------------------------------------ #
    # 自动探测 / 自动拉起
    # ------------------------------------------------------------------ #
    async def _spawn_ollama(self, base_url: str = "", detach: bool = False) -> bool:
        """配置指向 Ollama 但服务没起来时，执行 ollama serve 把它拉起来。

        只对 Ollama 生效（看地址里有没有 11434 或 ollama），别的服务不猜。

        detach=True 时把子进程完全脱钩（ensure_ollama.py 用）——
        这样这个 Python 进程退出后 Ollama 还活着，给后面的 bot.py 用。
        """
        if not self.auto_ollama:
            return False
        target = (base_url or self.base_url or "").rstrip("/")
        if not _looks_like_ollama(target):
            return False
        target = target or ("http://127.0.0.1:%d/v1" % OLLAMA_PORT)

        exe = self.ollama_exe or find_ollama_exe()
        if not exe:
            log.warning(
                "Ollama 没在跑，也没找到 ollama 可执行文件。\n"
                "          —— 装好 Ollama 后它会自动启动；或者手动在终端执行： ollama serve"
            )
            return False

        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        self._log_fp = (LOGS_DIR / "ollama.log").open("ab")

        # Windows 上不弹黑窗的关键：
        # ollama.exe 是控制台程序（PE subsystem = 3），启动它必然会要一个控制台。
        #   CREATE_NO_WINDOW (0x08000000)      -> 给一个隐藏的控制台，不弹窗
        #   DETACHED_PROCESS (0x00000008)      -> 干脆不要控制台
        # 这两个**互斥**：MSDN 明确写 CREATE_NO_WINDOW 在同时给了
        # DETACHED_PROCESS 时会被忽略。之前两个一起给，结果就是每次
        # 启动都真的弹出一个黑窗口。
        #
        # 现在只用 CREATE_NO_WINDOW —— 实测这样 Python 退出后 Ollama 依然存活
        # （它是独立的进程，不会被父进程带走），所以不需要 DETACHED_PROCESS。
        creationflags = 0x08000000 if os.name == "nt" else 0   # CREATE_NO_WINDOW
        startupinfo = None
        if os.name == "nt":
            # 双保险：再显式告诉系统「别显示窗口」
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0      # SW_HIDE

        log.info("Ollama 没在跑，正在执行 ollama serve（%s）...", exe)
        try:
            self._ollama_proc = subprocess.Popen(
                [exe, "serve"],
                cwd=str(Path(exe).parent),
                stdout=self._log_fp,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                creationflags=creationflags,
                startupinfo=startupinfo,
                close_fds=True,
            )
        except Exception as exc:
            log.error("执行 ollama serve 失败：%r", exc)
            return False

        log.info("等待 Ollama 起来（最多 %d 秒）...", OLLAMA_BOOT_TIMEOUT)
        for _ in range(OLLAMA_BOOT_TIMEOUT):
            await asyncio.sleep(1)
            if self._ollama_proc.poll() is not None:
                log.error(
                    "ollama serve 启动即退出（返回码 %s），详情见 logs/ollama.log\n"
                    "          —— 多半是已经有一个 Ollama 在跑了，或者端口 %d 被占用",
                    self._ollama_proc.returncode, OLLAMA_PORT,
                )
                return False
            # 刚起来的头几秒会返回 500（还在加载 GPU / 建索引），
            # 必须等到真正 200 才算就绪
            if not await self.probe_ok(target):
                continue
            try:
                ids = await self.list_models(target)
            except Exception:
                ids = []
            log.info("Ollama 已启动（%s），可用模型 %d 个", target, len(ids))
            return True

        log.error("等了 %d 秒 Ollama 还没就绪，详情见 logs/ollama.log", OLLAMA_BOOT_TIMEOUT)
        return False

    def _find_server_exe(self) -> str:
        if self.server_exe and Path(self.server_exe).is_file():
            return self.server_exe
        if not LLAMA_DIR.is_dir():
            return ""
        for name in ("llama-server.exe", "llama-server"):
            for path in sorted(LLAMA_DIR.rglob(name)):
                return str(path)
        return ""

    def _find_model_file(self) -> str:
        if self.model_path and Path(self.model_path).is_file():
            return self.model_path
        if not MODEL_DIR.is_dir():
            return ""
        files = sorted(MODEL_DIR.glob("*.gguf"))
        return str(files[0]) if files else ""

    async def _spawn_server(self) -> bool:
        """本地没有服务在跑时，自己把 tools/llamacpp/llama-server 拉起来。"""
        exe = self._find_server_exe()
        model = self._find_model_file()
        if not exe or not model:
            return False

        base = "http://127.0.0.1:%d/v1" % self.port
        threads = self.threads or max(2, (os.cpu_count() or 4) - 1)
        alias = self.model_alias or Path(model).stem
        cmd = [
            exe, "-m", model,
            "--alias", alias,
            "--host", "127.0.0.1",
            "--port", str(self.port),
            "-c", str(self.context_size),
            "-t", str(threads),
            "--jinja",
        ]

        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        self._log_fp = (LOGS_DIR / "model.log").open("ab")
        # 和 Ollama 那处同理：只给 CREATE_NO_WINDOW，别再叠 DETACHED_PROCESS
        creationflags = 0x08000000 if os.name == "nt" else 0   # CREATE_NO_WINDOW
        startupinfo = None
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0      # SW_HIDE

        log.info("没有探测到本地模型服务，尝试自动启动 llama-server ...")
        log.info("模型文件：%s", model)
        try:
            self._proc = subprocess.Popen(
                cmd,
                cwd=str(Path(exe).parent),
                stdout=self._log_fp,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                creationflags=creationflags,
                startupinfo=startupinfo,
            )
        except Exception as exc:
            log.error("启动 llama-server 失败：%r", exc)
            return False

        log.info("等待模型加载（最多 %d 秒，模型越大越慢）...", BOOT_TIMEOUT)
        for _ in range(BOOT_TIMEOUT):
            await asyncio.sleep(1)
            if self._proc.poll() is not None:
                log.error("llama-server 启动即退出（返回码 %s），详情见 logs/model.log",
                          self._proc.returncode)
                return False
            try:
                ids = await self.list_models(base)
            except Exception:
                continue
            if ids:
                self.base_url = base
                self.model = self.model or ids[0]
                log.info("本地模型服务已就绪：%s（模型 %s）", base, self.model)
                return True

        log.error("llama-server %d 秒内没有就绪，详情见 logs/model.log", BOOT_TIMEOUT)
        return False

    async def _download_model(self) -> None:
        """第一次运行时把模型拉下来（之后就不用联网了）。

        下载是同步阻塞的，丢到线程池里跑，免得卡住 QQ 网关的心跳。
        """
        log.info("没有找到模型文件，开始自动下载（只需一次，之后离线可用）...")
        try:
            sys.path.insert(0, str(ROOT))
            import setup_local_model
        except Exception as exc:
            log.error("无法加载 setup_local_model.py：%r", exc)
            return

        loop = asyncio.get_running_loop()
        try:
            rc = await loop.run_in_executor(None, setup_local_model.main)
        except Exception as exc:
            log.error("模型下载出错：%r", exc)
            return

        if rc != 0:
            log.error("模型下载失败（返回码 %s），可手动执行： python setup_local_model.py", rc)

    async def detect(self) -> bool:
        """确定用哪个本地服务，顺序：

        1. 显式配了 base_url + model  → 直接用
        2. autostart 开着且自带 llama.cpp → 优先拉起自带的
           （模型文件不在就自动下载一次；这样也不会误连到 Ollama 之类的服务）
        3. 扫描常见端口
        """
        if not self.enabled:
            return False

        if self.ready:
            # 显式配了地址：先探一下通不通，方便启动时就知道
            try:
                ids = await self.list_models(self.base_url)
            except Exception as exc:
                # 配的是 Ollama 就自动执行 ollama serve 再试一次
                if _looks_like_ollama(self.base_url) and await self._spawn_ollama():
                    try:
                        ids = await self.list_models(self.base_url)
                    except Exception:
                        ids = []
                else:
                    self.reachable = False
                    hint = ""
                    if _looks_like_ollama(self.base_url):
                        hint = (
                            "\n          —— 已经试过自动执行 ollama serve 也没起来，"
                            "手动开一下 Ollama（开始菜单）或执行： ollama serve"
                        )
                    log.error(
                        "模型服务连不上：%s（%r）\n"
                        "          —— 现在所有命中的消息都会回退成固定回复。%s",
                        self.base_url, exc, hint,
                    )
                    return False
            self.reachable = True
            if ids and self.model not in ids:
                log.warning(
                    "服务上没有名为 %r 的模型，现有：%s —— 请换一个（用 /模型 或 choose_model）",
                    self.model, ", ".join(ids[:10]),
                )
            elif ids:
                log.info("已连接模型服务 %s，可用模型 %d 个", self.base_url, len(ids))
            return True

        # 自带 llama.cpp 优先：config 里 autostart = true 的语义就是这个
        if self.autostart and self._find_server_exe():
            if not self._find_model_file() and self.auto_download:
                await self._download_model()
            if self._find_model_file() and await self._spawn_server():
                return True
            log.warning("自带的 llama.cpp 没起来，继续扫描其它本地服务 ...")

        # 自动探测：Ollama 单独处理 —— 没起来就先 ollama serve 再探
        if self.auto_ollama:
            ollama_base = "http://127.0.0.1:%d/v1" % OLLAMA_PORT
            try:
                ids = await self.list_models(ollama_base)
            except Exception:
                ids = []
            if not ids and await self._spawn_ollama(ollama_base):
                try:
                    ids = await self.list_models(ollama_base)
                except Exception:
                    ids = []
            if ids:
                self.base_url = ollama_base
                self.model = self.model or ids[0]
                log.info("自动探测到本地模型服务：Ollama（%s），使用模型 %s", ollama_base, self.model)
                return True

        for base, name in CANDIDATES:
            if _looks_like_ollama(base):
                continue          # 上面已经单独处理过
            try:
                ids = await self.list_models(base)
            except Exception:
                continue
            if not ids:
                continue
            self.base_url = base
            self.model = self.model or ids[0]
            log.info("自动探测到本地模型服务：%s（%s），使用模型 %s", name, base, self.model)
            return True

        log.warning("没有可用的本地模型服务，命中概率时将回退固定回复")
        return False

    # ------------------------------------------------------------------ #
    # 对话
    # ------------------------------------------------------------------ #
    async def chat(self, user_text: str, history=None) -> str:
        """把用户这句话交给本地模型；任何异常都回退到固定回复。

        history: 可选的多轮历史 [{"role": "user"/"assistant", "content": ...}, ...]
        """
        if not self.ready:
            log.warning("本地模型未就绪，回退固定回复：%s", self.fallback)
            return self.fallback

        messages = []
        if self.system_prompt:
            messages.append({"role": "system", "content": self.system_prompt})
        # 多轮记忆：历史夹在 system 和本次提问之间
        for item in (history or []):
            role = item.get("role")
            content = item.get("content")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": user_text})

        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "temperature": 0.9,
        }
        if self.max_tokens > 0:
            payload["max_tokens"] = self.max_tokens

        # 并发闸：模型大多一次只算一个，堆太多请求会全部超时。
        # 排队超过 queue_timeout 就直接放弃，别让用户干等 4 分钟。
        try:
            if self.queue_timeout > 0:
                await asyncio.wait_for(self._slots.acquire(), timeout=self.queue_timeout)
            else:
                await self._slots.acquire()
        except asyncio.TimeoutError:
            log.warning(
                "模型排队超过 %.1f 秒（并发上限 %d），直接回退固定回复",
                self.queue_timeout, self.concurrency,
            )
            return self.fallback

        try:
            session = await self._get_session()
            timeout = aiohttp.ClientTimeout(total=self.timeout)
            _url = self.base_url + "/chat/completions"
            _p = self._proxy_for(_url)
            async with session.post(
                _url,
                headers=self._headers(),
                json=payload,
                timeout=timeout,
                **({"proxy": _p} if _p else {}),
            ) as resp:
                body = await resp.text()
                if resp.status != 200:
                    log.error("本地模型返回 HTTP %s：%s", resp.status, body[:300])
                    return self.fallback

            data = json.loads(body)
            msg = (data.get("choices") or [{}])[0].get("message") or {}
            # 推理模型（如 deepseek-r1）有的版本会把思考过程塞进 content，
            # 这里统一剥掉，只留真正的回答。
            text = strip_thinking(msg.get("content") or "")
            if not text:
                log.warning("本地模型返回空内容，回退固定回复")
                return self.fallback

            if len(text) > self.max_chars:
                text = text[: self.max_chars].rstrip() + "…"
            return text

        except asyncio.TimeoutError:
            log.error("本地模型超时（>%ss），回退固定回复", self.timeout)
            return self.fallback
        except Exception as exc:
            log.error("调用本地模型失败：%r，回退固定回复", exc)
            return self.fallback
        finally:
            self._slots.release()

    # ------------------------------------------------------------------ #
    # 收尾
    # ------------------------------------------------------------------ #
    async def close(self, keep_ollama: bool = False) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()

        # 只关我们自己拉起来的那个进程，不碰用户手动开的服务
        if self._proc is not None and self._proc.poll() is None:
            log.info("正在关闭由机器人启动的本地模型服务 ...")
            try:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
            except Exception as exc:
                log.warning("关闭本地模型服务失败：%r", exc)

        # Ollama 同样只关我们自己拉起来的那个（keep_ollama 时留着给下一个进程用）
        if not keep_ollama and self._ollama_proc is not None and self._ollama_proc.poll() is None:
            log.info("正在关闭由机器人启动的 Ollama ...")
            try:
                self._ollama_proc.terminate()
                try:
                    self._ollama_proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self._ollama_proc.kill()
            except Exception as exc:
                log.warning("关闭 Ollama 失败：%r", exc)

        if self._log_fp is not None:
            try:
                self._log_fp.close()
            except Exception:
                pass
            self._log_fp = None
