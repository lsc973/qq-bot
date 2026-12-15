# -*- coding: utf-8 -*-
"""
QQ 机器人 —— 无论用户说什么，都回复“请稍等”。

实现方式：腾讯官方 SDK qq-botpy（botpy）1.2.1 + WebSocket 长连接。
不需要公网 IP、域名或 HTTPS 证书，只要有网就能跑。

支持的场景
  1. QQ 群聊   ：用户 @机器人 发言      -> on_group_at_message_create
  2. QQ 单聊   ：用户私聊机器人发言      -> on_c2c_message_create
  3. QQ 频道   ：用户在子频道 @机器人    -> on_at_message_create
  4. QQ 频道私信：用户私信频道机器人     -> on_direct_message_create

用法
  python bot.py           启动机器人（常驻，Ctrl+C 退出）
  python bot.py --check   只校验 AppID/AppSecret 是否能换到 access_token
"""

import asyncio
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from collections import OrderedDict

from datetime import datetime, timedelta
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

# --------------------------------------------------------------------------- #
# 路径与依赖
# --------------------------------------------------------------------------- #
BASE_DIR = Path(__file__).resolve().parent
LIBS_DIR = BASE_DIR / "libs"          # 项目内自带的依赖目录（可选）
LOG_DIR = BASE_DIR / "logs"
CONFIG_FILE = BASE_DIR / "config.json"
LOCAL_CONFIG_FILE = BASE_DIR / "config.local.json"   # 本机专用覆盖，不打包
ENV_FILE = BASE_DIR / ".env"          # 可选的 .env，真实环境变量优先级更高

# 允许把依赖放在项目里，不必装进全局 Python 环境
if LIBS_DIR.is_dir() and str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

try:
    import botpy
    from botpy.message import C2CMessage, DirectMessage, GroupMessage, Message
except ImportError as exc:  # pragma: no cover
    sys.stderr.write(
        "缺少依赖 qq-botpy，请先安装：\n"
        "    python -m pip install -r requirements.txt\n"
        "原始错误：%s\n" % exc
    )
    raise SystemExit(1)

from commands import CommandRouter
from groups import GroupBook
from handover import Handover
from local_llm import LocalModel
from memory import ConversationMemory
from proxy_env import describe_proxy, proxy_for
from mute import MuteManager, describe, parse_target, scope_of, short_who
from nicks import NickBook
from qq_errors import CaptureBotpy, from_exception, one_line
from rate_limit import CooldownLimiter, RateLimiter

DEFAULT_REPLY = "请稍等"
DEFAULT_INTENTS = ("public_messages", "public_guild_messages")
TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"

# botpy 1.2.1 的 Intents 里没有群成员事件，但官方文档写明了这个位：
#   GROUP_MEMBER_EVENT (1<<24) —— 群成员加入 / 退出
# 直接按位或进 intents 就能收到，事件名是 GROUP_MEMBER_ADD / GROUP_MEMBER_REMOVE。
EXTRA_INTENT_BITS = {
    "group_member_event": 1 << 24,
    "group_member_events": 1 << 24,
}

# 另一个 botpy 没解析的事件：群里开了「获取群内全部消息」之后，
# 每条群消息都会推 GROUP_MESSAGE_CREATE（Intent = GROUP_AND_C2C_EVENT 1<<25，
# 也就是 botpy 的 public_messages —— 本来就是开着的）。
# 它跟 GROUP_AT_MESSAGE_CREATE 字段完全一致，区别只是不限于 @ 机器人。
# 参考：https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_message_create.html
#
# 这个事件很有用：它带 author.member_openid，等于「群里任何人说话都能拿到 openid」，
# 比 GROUP_MEMBER_ADD 覆盖面大得多。但它同样会触发自动禁言 / 冷却 / 回复逻辑，
# 所以默认只用来「认人」，不回复 —— 否则机器人会在群里对每句话都回「请稍等」。
DEFAULT_GROUP_FULL_MESSAGE = {
    "enabled": True,       # 订阅并处理 GROUP_MESSAGE_CREATE
    "reply": False,        # 是否也参与回复（默认不，只记 openid）
    "remember": True,      # 记下发言者 openid（/禁言 列表里会出现）
}

# 本地小模型的默认配置（config.json 里的 local_model 会覆盖这里的项）
DEFAULT_SYSTEM_PROMPT = (
    "你是一个要和用户聊天的人，\n"
    "内容每次控制在1500字以下，\n"
    "要带一些捉弄的语言风格。"
)

DEFAULT_LOCAL_MODEL = {
    "enabled": True,
    "probability_percent": 50,      # 百分之几的消息交给本地模型
    "base_url": "",                 # 留空则自动探测
    "model": "",                    # 留空则取探测到的第一个模型
    "provider": "",                 # 在线服务商标识（deepseek/openai/...），本地服务留空
    "api_key": "",                  # 不建议直接写这里，用 api_key_env 更好
    "api_key_env": "",              # 从哪个环境变量读密钥，如 DEEPSEEK_API_KEY
    "timeout": 60,
    "max_tokens": 800,
    "max_chars": 1500,
    "concurrency": 1,               # 同时最多几个模型请求（超出的排队）
    "queue_timeout": 30,            # 排队超过这么多秒就放弃，别让用户干等
    "auto_ollama": True,            # 地址是 Ollama 但没在跑时，自动执行 ollama serve
    "ollama_exe": "",               # ollama 可执行文件路径，留空则自动查找
    "system_prompt": DEFAULT_SYSTEM_PROMPT,
    "fallback": DEFAULT_REPLY,      # 模型失败时回复什么
}

log = logging.getLogger("qqbot")

# 限速默认值（config.json 里的 rate_limit 会覆盖）
DEFAULT_RATE_LIMIT = {
    "send_per_second": 2,        # 机器人每秒最多发几条消息（0 = 不限）
    "send_wait_timeout": 15,     # 排队等配额的秒数，超时就放弃这条（0 = 不排队）
    "inbound_per_second": 0,     # 每秒最多处理几条收到的消息（0 = 不限，超出直接忽略）
    "per_user_seconds": 5,       # 同一个用户几秒内只回一条（0 = 不限）
}

# 多轮对话记忆默认值
DEFAULT_MEMORY = {    "enabled": True,
    "max_turns": 6,              # 记住最近几轮问答
    "ttl_seconds": 1800,         # 30 分钟没说话就忘掉
    "max_chars": 4000,           # 历史总字数上限，防止撑爆上下文
}

# 群内指令默认值
DEFAULT_COMMANDS = {
    "enabled": True,
    "prefixes": ["/", "#"],      # 多个前缀都认；也可以只写一个字符串 "/"
    "admin_openids": [],         # 留空 = 所有人可用；填了就只认名单里的人
}

# 控制台发消息（机器人跑着的时候，在同一个窗口里主动给 QQ 发）
DEFAULT_CONSOLE = {
    "enabled": True,             # 关掉 = 控制台只能看日志，不能发
    "allow_send": True,          # 关掉 = 只能看 /list，不能真发出去
    "log_level": "WARNING",      # 窗口里显示到哪一级；完整日志照样写 logs/bot.log
}

# Web 控制台
DEFAULT_WEB_CONSOLE = {
    "enabled": True,
    "host": "127.0.0.1",         # 只有本机能访问；要外部访问改成 0.0.0.0
    "port": 8787,
    "token": "",                 # 对外开放时务必设一个，否则谁都能操作机器人
}

# 「转人工」默认值：用户发这个词后，往后记录 N 秒的对话
DEFAULT_HANDOVER = {
    "enabled": True,
    "keyword": "转人工",
    "seconds": 60,
    "keep_files": 200,
}

# 群成员事件（谁进群 / 谁退群）——只有这里能拿到「还没发过言的人」的 openid
DEFAULT_GROUP_MEMBERS = {
    "enabled": True,             # 订阅群成员进群事件，自动记下 openid
    "max_keep": 50,              # 每个群最多记多少个「进群但没说话」的人
    "max_cached": 500,           # 最多记多少个群，防止内存无限涨
}

# 昵称簿：把 32 位 openid 换成人能看的昵称。
# QQ 消息事件的 author 里本来就带 username，只是 botpy 1.2.1 把它丢掉了，
# 所以 bot.py 在 on_ready 里替换了解析函数把 username 补回来（见 _hook_extra_events）。
DEFAULT_NICKS = {
    "enabled": True,             # 关掉就退回显示 openid 短串
    "persist": True,             # 记到 logs/nicks.json，重启不用重新认人
    "max_entries": 2000,         # 最多记多少个 openid
    "file": "nicks.json",
    "save_interval": 30,         # 秒；攒着一起写，别每条消息都落盘
}

# 群名簿：把 group_openid 换成群名。
# 平台只在 GET /v2/groups/{group_openid}/info 里给群名（文档写着要白名单，
# 但实测本机器人能调通），所以第一次见到某个群时查一次，结果落盘复用。
DEFAULT_GROUPS = {
    "enabled": True,             # 关掉就退回显示 group_openid 短串
    "fetch": True,               # 允许调接口查群名（关了只用本地缓存）
    "persist": True,             # 记到 logs/groups.json，重启不用重查
    "max_entries": 500,          # 最多记多少个群
    "file": "groups.json",
    "save_interval": 30,         # 秒
}

# 刷屏静音默认值（注意：是机器人不理他，不是 QQ 群禁言）
DEFAULT_MUTE = {
    "enabled": True,
    "auto": True,                # 刷屏自动静音
    "threshold": 6,              # 窗口内发够几条算刷屏
    "window_seconds": 60,
    "duration_seconds": 600,     # 静音 10 分钟
    "notice": True,              # 静音时回一句提示
    "protect_admins": True,      # 管理员不会被自动静音
    "use_qq_api": True,          # 调 QQ 官方群禁言接口（机器人须是群管理员）
}


def load_dotenv(path: Path) -> None:
    """把 .env 里的键值对读进环境变量；已经存在的真实环境变量优先，不会被覆盖。

    不依赖第三方库，支持 KEY=VALUE、# 注释、以及值两边的引号。
    """
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #
def load_config() -> dict:
    """读取配置。凭据只从环境变量 / .env 读，不写进 config.json。

    优先级：真实环境变量 > .env 文件 > config.json 里的同名项 > 默认值
    """
    load_dotenv(ENV_FILE)

    cfg = {
        "appid": "",
        "secret": "",
        "reply": DEFAULT_REPLY,
        "sandbox": False,
        "intents": list(DEFAULT_INTENTS),
        "log_level": "INFO",
        "color": True,          # 控制台彩色日志（重定向时自动关闭）
        "prevent_sleep": True,  # 机器人运行期间阻止系统休眠
    }

    if CONFIG_FILE.is_file():
        with CONFIG_FILE.open(encoding="utf-8") as fp:
            data = json.load(fp) or {}
        cfg.update(data)

    # 本机专用覆盖：config.local.json（不进仓库、也不会被打包带走）
    # 典型用法：这台机器想接 Ollama，而打包出去的包仍用自带的 llama.cpp
    if LOCAL_CONFIG_FILE.is_file():
        try:
            with LOCAL_CONFIG_FILE.open(encoding="utf-8") as fp:
                local = json.load(fp) or {}
        except Exception as exc:
            log.warning("config.local.json 读不出来，已忽略：%r", exc)
            local = {}
        for key, value in local.items():
            if isinstance(value, dict) and isinstance(cfg.get(key), dict):
                cfg[key].update(value)          # local_model / rate_limit 只覆盖写到的字段
            else:
                cfg[key] = value
        if local:
            log.debug("已套用 config.local.json：%s", ", ".join(local))

    cfg["appid"] = str(os.getenv("QQ_BOT_APPID") or cfg.get("appid") or "").strip()
    cfg["secret"] = str(os.getenv("QQ_BOT_SECRET") or cfg.get("secret") or "").strip()
    cfg["reply"] = str(os.getenv("QQ_BOT_REPLY") or cfg.get("reply") or DEFAULT_REPLY)
    cfg["sandbox"] = bool(cfg.get("sandbox", False))

    intents = cfg.get("intents") or list(DEFAULT_INTENTS)
    if isinstance(intents, str):
        intents = [intents]
    cfg["intents"] = [str(name).strip() for name in intents if str(name).strip()]

    # 彩色日志开关：环境变量 QQ_BOT_COLOR=0/1 优先，其次 config.json 的 color
    color_env = os.getenv("QQ_BOT_COLOR")
    if color_env is not None:
        cfg["color"] = color_env.strip().lower() not in ("0", "false", "no", "off", "")
    else:
        cfg["color"] = bool(cfg.get("color", True))

    # 本地小模型配置：默认值 <- config.json
    local_model = dict(DEFAULT_LOCAL_MODEL)
    local_model.update(cfg.get("local_model") or {})
    if not str(local_model.get("system_prompt") or "").strip():
        local_model["system_prompt"] = DEFAULT_SYSTEM_PROMPT
    if not str(local_model.get("fallback") or "").strip():
        local_model["fallback"] = cfg["reply"]
    cfg["local_model"] = local_model

    # 限速配置：默认值 <- config.json
    rate_limit = dict(DEFAULT_RATE_LIMIT)
    rate_limit.update(cfg.get("rate_limit") or {})
    cfg["rate_limit"] = rate_limit

    # 多轮记忆配置
    memory = dict(DEFAULT_MEMORY)
    memory.update(cfg.get("memory") or {})
    cfg["memory"] = memory

    # 群内指令配置
    commands = dict(DEFAULT_COMMANDS)
    commands.update(cfg.get("commands") or {})
    cfg["commands"] = commands

    # 转人工配置
    handover = dict(DEFAULT_HANDOVER)
    handover.update(cfg.get("handover") or {})
    cfg["handover"] = handover

    # 刷屏静音配置
    mute = dict(DEFAULT_MUTE)
    mute.update(cfg.get("mute") or {})
    cfg["mute"] = mute

    # 群成员事件（进群时抓 openid）
    group_members = dict(DEFAULT_GROUP_MEMBERS)
    group_members.update(cfg.get("group_members") or {})
    cfg["group_members"] = group_members

    # 群消息全量模式（开了「获取群内全部消息」才会推送）
    group_full = dict(DEFAULT_GROUP_FULL_MESSAGE)
    group_full.update(cfg.get("group_full_message") or {})
    cfg["group_full_message"] = group_full

    # 昵称簿
    nicks = dict(DEFAULT_NICKS)
    nicks.update(cfg.get("nicks") or {})
    cfg["nicks"] = nicks

    # 群名簿
    groups = dict(DEFAULT_GROUPS)
    groups.update(cfg.get("groups") or {})
    cfg["groups"] = groups

    # 开了群成员事件就自动把 1<<24 这个 intent 位加上，不用手动改 intents
    if group_members.get("enabled"):
        if "group_member_event" not in cfg["intents"]:
            cfg["intents"].append("group_member_event")

    # 全量群消息走的是 public_messages（1<<25），本来就开着，不用额外加位
    if group_full.get("enabled"):
        if "public_messages" not in cfg["intents"]:
            cfg["intents"].append("public_messages")

    # 控制台发消息
    console = dict(DEFAULT_CONSOLE)
    console.update(cfg.get("console") or {})
    cfg["console"] = console

    # Web 控制台
    web_console = dict(DEFAULT_WEB_CONSOLE)
    web_console.update(cfg.get("web_console") or {})
    cfg["web_console"] = web_console

    return cfg


def build_intents(names) -> "botpy.Intents":
    """按配置打开事件订阅；未识别的名字直接忽略。

    botpy 1.2.1 的 Intents 里没有「群成员事件」（GROUP_MEMBER_EVENT = 1<<24），
    但这个位是官方文档写明的，直接按位或进去就能收到进群/退群事件。
    """
    valid = set(botpy.Intents.VALID_FLAGS)
    kwargs = {}
    extra = 0
    for name in names:
        if name in valid:
            kwargs[name] = True
        elif name in EXTRA_INTENT_BITS:
            extra |= EXTRA_INTENT_BITS[name]
        else:
            log.warning("config.json 里的 intents 项 %r 不是有效事件名，已忽略", name)
    if not kwargs and not extra:
        kwargs = {name: True for name in DEFAULT_INTENTS}
    obj = botpy.Intents(**kwargs)
    if extra:
        obj.value |= extra
    return obj


# --------------------------------------------------------------------------- #
# 日志
# --------------------------------------------------------------------------- #
RESET = "\033[0m"

LEVEL_COLORS = {
    "DEBUG": "\033[2;37m",       # 灰
    "INFO": "\033[0;36m",        # 青
    "WARNING": "\033[0;33m",     # 黄
    "ERROR": "\033[0;31m",       # 红
    "CRITICAL": "\033[1;97;41m", # 红底白字
}


def _enable_windows_ansi() -> bool:
    """让 Windows 控制台认识 ANSI 转义序列（Windows 10+ 才行）。"""
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)          # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        vt = 0x0004                                  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        if mode.value & vt:
            return True
        return bool(kernel32.SetConsoleMode(handle, mode.value | vt))
    except Exception:
        return False


def use_color_output() -> bool:
    """什么时候上色：输出是终端 + 没设 NO_COLOR + Windows 支持 ANSI。"""
    if os.getenv("NO_COLOR"):
        return False
    try:
        if not sys.stdout.isatty():      # 重定向到文件/管道就别上色
            return False
    except Exception:
        return False
    return _enable_windows_ansi()


class ColorFormatter(logging.Formatter):
    """只给级别上色，正文原样；文件日志用普通 Formatter，不受影响。"""

    def format(self, record: logging.LogRecord) -> str:
        original = record.levelname
        color = LEVEL_COLORS.get(original, "")
        if not color:
            return super().format(record)
        try:
            record.levelname = "%s%s%s" % (color, original, RESET)
            return super().format(record)
        finally:
            record.levelname = original      # 一定要还原，否则文件里会混进转义码


def setup_logging(level_name: str = "INFO", color: bool = None,
                  log_file: bool = True, console_level=None) -> None:
    """配好 root logger。

    log_file=False    只往控制台打（本地调试控制台用，免得污染 logs/bot.log）。
    console_level     单独指定窗口里的级别。控制台模式会把它压到 WARNING，
                      这样机器人自己的 INFO 日志不会和对话混在一起刷屏，
                      但完整日志仍然照常写进 logs/bot.log。
    """
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if isinstance(level_name, int):
        level = level_name
    else:
        level = getattr(logging, str(level_name).upper(), logging.INFO)

    plain_fmt = logging.Formatter(
        "[%(asctime)s] [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )

    if color is None:
        color = use_color_output()

    root = logging.getLogger()
    root.setLevel(level)
    # botpy 在 import 时已经往 root 上加过一个控制台 handler，这里换成统一的格式
    for handler in list(root.handlers):
        root.removeHandler(handler)

    console = logging.StreamHandler()
    console.setLevel(level if console_level is None else console_level)
    console.setFormatter(ColorFormatter(
        "[%(asctime)s] [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    ) if color else plain_fmt)
    root.addHandler(console)

    if log_file:
        file_handler = TimedRotatingFileHandler(
            LOG_DIR / "bot.log", when="D", backupCount=7, encoding="utf-8"
        )
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(plain_fmt)          # 文件里永远不带颜色码
        root.addHandler(file_handler)

    log.setLevel(level)


def _stdin_is_tty() -> bool:
    """判断有没有交互终端（服务模式下没有，控制台功能要关掉）。"""
    try:
        return bool(sys.stdin) and sys.stdin.isatty()
    except Exception:
        return False


def author_name(message) -> str:
    """取消息作者的昵称（QQ 里那个名字）。

    注意：botpy 1.2.1 的 GroupMessage._User / C2CMessage._User **只读 openid，
    把 author.username 丢了**。所以 on_ready 里替换了这两个事件的解析函数，
    把 username 补挂到 message.author 上（见 _patch_message_parsers）。
    没补到就返回空串，调用方自行退回显示 openid。
    """
    author = getattr(message, "author", None)
    if author is None:
        return ""
    name = getattr(author, "username", None)
    return str(name).strip() if name else ""


def message_identity(message, scene: str):
    """提取 (限速用的 key, 日志里显示的「谁 / 哪个群」)。

    注意平台的差异：
      * QQ 群   —— 只有 group_openid + 成员 member_openid，都是匿名 ID，**拿不到真实 QQ 号**
      * QQ 单聊 —— 只有 user_openid，同样是匿名 ID，**拿不到真实 QQ 号**
      * QQ 频道 —— author.id 就是真实 QQ 号，另有 guild_id / channel_id

    openid 是「每个机器人一份」的稳定标识：同一个人对同一个机器人永远是同一个值，
    但换一个机器人就变了，也无法反查 QQ 号。这是平台的隐私设计。

    显示用的 who 优先放**昵称**（author.username），拿不到才退回 openid 短串 ——
    日志里「成员 A1B2C3D4…」这种串人是分不清谁是谁的。
    """
    author = getattr(message, "author", None)
    name = author_name(message)

    if scene == "QQ群":
        group = getattr(message, "group_openid", None) or "unknown"
        member = getattr(author, "member_openid", None) or "unknown"
        who = "群 %s | %s" % (group, name or ("成员 " + member))
        return "group:%s:%s" % (group, member), who

    if scene == "QQ单聊":
        user = getattr(author, "user_openid", None) or "unknown"
        return "c2c:%s" % user, "用户 %s" % (name or user)

    # 频道 / 频道私信
    uid = getattr(author, "id", None) or "unknown"
    guild = getattr(message, "guild_id", None) or "-"
    channel = getattr(message, "channel_id", None) or "-"
    return ("%s:%s" % (scene, uid),
            "频道 %s | 子频道 %s | 用户 %s" % (guild, channel, name or uid))


def sender_id(message, scene: str) -> str:
    """取「发消息的人」的 ID，用于指令权限和日志（群/单聊是 openid，频道是 QQ 号）。"""
    author = getattr(message, "author", None)
    if scene == "QQ群":
        return str(getattr(author, "member_openid", None) or "unknown")
    if scene == "QQ单聊":
        return str(getattr(author, "user_openid", None) or "unknown")
    return str(getattr(author, "id", None) or "unknown")


# QQ 的表情 / 图片 / @ 都是这种尖括号标记，直接喂给模型只会让它困惑
_FACE_RE = re.compile(r"<faceType=[^>]*>", re.I)
_IMG_RE = re.compile(r"<img[^>]*>", re.I)
_MENTION_RE = re.compile(r"<@!?[^>]*>")

# 记住处理过的消息 ID：重连时 QQ 会重放事件，不去重就会重复回复，
# 而 QQ 会用「消息被去重，请检查请求msgseq」把第二次拒掉。
SEEN_LIMIT = 800

# 控制台 /list 最多列多少个会话
CONTACT_LIMIT = 200


def clean_content(text: str) -> str:
    """把表情、图片、艾特之类的标记去掉，只留真正的文字。"""
    if not text:
        return ""
    out = _FACE_RE.sub("", text)
    out = _IMG_RE.sub("", out)
    out = _MENTION_RE.sub("", out)
    return out.strip()


# --------------------------------------------------------------------------- #
# 机器人
# --------------------------------------------------------------------------- #
class WaitBot(botpy.Client):
    """收到消息后：指令优先；其余按概率交给本地模型，未命中回复固定话术。"""

    def __init__(self, cfg: dict = None, **kwargs):
        super().__init__(**kwargs)
        self.cfg = {}
        self.reply_text = DEFAULT_REPLY
        self.started_at = time.time()
        self.model = LocalModel({})
        self.memory = ConversationMemory(enabled=False)
        self.commands = CommandRouter(self, {})
        self.handover = Handover({}, BASE_DIR)
        self.mute = MuteManager({})
        self.nicks = NickBook({}, BASE_DIR)    # openid -> 昵称
        self.groups = GroupBook({}, BASE_DIR)  # group_openid -> 群名
        self._handover_tasks = set()
        self._seen_ids = OrderedDict()
        self.contacts = OrderedDict()      # 会话索引，控制台 /list 用
        self.last_error = None             # 最近一次发送失败，控制台用
        self._console = None               # 终端控制台
        self._web = None                   # Web 控制台
        self._apply(cfg or load_config(), first=True)
        # 显式注入代理：aiohttp 默认 trust_env=False，会忽略 HTTP(S)_PROXY。
        # 只影响 QQ 平台请求（token / API / WebSocket），本地模型地址不走代理。
        try:
            self.http.proxy = proxy_for("https://bots.qq.com/app/getAppAccessToken")
        except Exception:
            pass

    def _is_duplicate(self, message) -> bool:
        """同一条消息只处理一次，返回 True 表示是重复投递。"""
        mid = getattr(message, "id", None)
        if not mid:
            return False
        if mid in self._seen_ids:
            return True
        self._seen_ids[mid] = time.monotonic()
        while len(self._seen_ids) > SEEN_LIMIT:
            self._seen_ids.popitem(last=False)
        return False

    # ------------------------------------------------------------------ #
    def _apply(self, cfg: dict, first: bool = False) -> None:
        """把配置套到运行时对象上；构造和 /重载 共用。"""
        self.cfg = cfg or {}
        self.reply_text = str(self.cfg.get("reply") or DEFAULT_REPLY)

        lm = self.cfg.get("local_model") or {}
        if first:
            self.model = LocalModel(lm)
        else:
            self.model.apply(lm)        # 不重建，避免丢掉已经拉起的 llama-server

        rl = self.cfg.get("rate_limit") or {}
        self.send_limiter = RateLimiter(rl.get("send_per_second", 2), "发送限速")
        self.inbound_limiter = RateLimiter(rl.get("inbound_per_second", 0), "入站限速")
        self.user_cooldown = CooldownLimiter(rl.get("per_user_seconds", 5), "每用户冷却")
        self.send_wait_timeout = float(rl.get("send_wait_timeout", 15) or 0)

        mem = dict(DEFAULT_MEMORY)
        mem.update(self.cfg.get("memory") or {})
        if first:
            self.memory = ConversationMemory(
                enabled=mem.get("enabled", True),
                max_turns=mem.get("max_turns", 6),
                ttl_seconds=mem.get("ttl_seconds", 1800),
                max_chars=mem.get("max_chars", 4000),
            )
        else:
            # /重载 时只更新参数，已记住的对话保留
            self.memory.enabled = bool(mem.get("enabled", True))
            self.memory.max_turns = int(mem.get("max_turns", 6) or 0)
            self.memory.ttl = float(mem.get("ttl_seconds", 1800) or 0)
            self.memory.max_chars = int(mem.get("max_chars", 4000) or 0)

        self.commands = CommandRouter(self, self.cfg)
        self.handover = Handover(self.cfg.get("handover") or {}, BASE_DIR)
        nk = dict(DEFAULT_NICKS)
        nk.update(self.cfg.get("nicks") or {})
        self.nicks.apply(nk)
        gb = dict(DEFAULT_GROUPS)
        gb.update(self.cfg.get("groups") or {})
        self.groups.apply(gb)
        mute_cfg = dict(self.cfg.get("mute") or {})
        # 这两项放在 group_members 段，合并过去（mute 段里也认，以 mute 段为准）
        gm = self.cfg.get("group_members") or {}
        for k in ("max_keep", "max_cached"):
            if k in gm and k not in mute_cfg:
                mute_cfg[k] = gm[k]
        self.mute.apply(mute_cfg)

    async def close(self) -> None:
        try:
            self.nicks.save(force=True)     # 退出前把昵称簿落盘
        except Exception as exc:
            log.debug("保存昵称簿失败：%r", exc)
        try:
            self.groups.save(force=True)    # 群名簿同理
        except Exception as exc:
            log.debug("保存群名簿失败：%r", exc)
        await self.model.close()
        try:
            self.http.proxy = None
        except Exception:
            pass
        await super().close()

    # --- 生命周期 ---------------------------------------------------------- #
    async def on_ready(self):
        robot = getattr(self, "robot", None)
        name = getattr(robot, "name", "未知机器人")
        log.info("机器人已上线：%s", name)
        log.info("固定回复内容：%r", self.reply_text)
        log.info(
            "限速：发送 %s；入站 %s；每用户冷却 %s",
            ("每秒最多 %.1f 条（排队上限 %.0f 秒）" % (self.send_limiter.limit, self.send_wait_timeout))
            if self.send_limiter.enabled else "不限",
            ("每秒最多 %.1f 条" % self.inbound_limiter.limit)
            if self.inbound_limiter.enabled else "不限",
            ("%.0f 秒内只回一条" % self.user_cooldown.window)
            if self.user_cooldown.enabled else "不限",
        )
        log.info(
            "多轮记忆：%s；群内指令：%s",
            ("记住最近 %d 轮（%d 分钟过期）" % (self.memory.max_turns, int(self.memory.ttl / 60)))
            if self.memory.active else "关闭",
            ("前缀 %s（%s）" % (" ".join(self.commands.prefixes),
                              "所有人可用" if self.commands.open_to_all else "仅白名单"))
            if self.commands.enabled else "关闭",
        )

        # 昵称：botpy 1.2.1 把 author.username 丢了，这里给它的 _User 打补丁，
        # 否则日志和 /禁言 列表里只能看到 32 位 openid
        if self.nicks.active():
            self._patch_botpy_nickname()
            log.info("昵称显示：已开启（%s）", self.nicks.stats_text())

        # 网络代理状态（脱敏），方便排查“为什么连不上 QQ 服务器”
        log.info("网络代理：%s", describe_proxy())
        if self.groups.active():
            log.info("群名显示：已开启（%s）", self.groups.stats_text())

        # 群成员进/退群事件 + 群消息全量事件：botpy 1.2.1 都没有对应的解析器，
        # 得手动往它的 parser 表里补，否则日志会一直刷 _parser unknown event
        if (self.cfg.get("group_members") or {}).get("enabled", True) or \
                (self.cfg.get("group_full_message") or {}).get("enabled", True):
            self._hook_extra_events()

        if not self.model.enabled:
            log.info("本地模型已关闭（local_model.enabled = false），所有消息走固定回复")
        else:
            ok = await self.model.detect()
            if ok and self.model.ready:
                log.info(
                    "本地模型已就绪：%s @ %s  —— %.1f%% 的消息会交给它",
                    self.model.model,
                    self.model.base_url,
                    self.model.probability * 100,
                )
                if self.model.system_prompt:
                    log.info("系统提示词：%s", self.model.system_prompt.replace("\n", " / "))
            else:
                log.warning(
                    "本地模型没就绪，%.1f%% 的命中都会回退成固定回复。"
                    "（服务恢复后会自动接上，不用重启机器人）",
                    self.model.probability * 100,
                )

        # 起控制台：可以在这个窗口里主动给 QQ 发消息
        if getattr(self, "_console", None) is None:
            try:
                from console_send import ConsoleSender

                sender = ConsoleSender(self, self.cfg.get("console") or {})
                if sender.start():
                    self._console = sender
                else:
                    self._console = False
            except Exception as exc:
                log.debug("控制台发消息功能没起来：%r", exc)
                self._console = False

        # 起 Web 控制台
        if getattr(self, "_web", None) is None:
            try:
                from web_console import WebConsole

                wc = WebConsole(self, self.cfg.get("web_console") or {})
                if await wc.start():
                    self._web = wc
                else:
                    self._web = False
            except Exception as exc:
                log.warning("Web 控制台没起来：%r", exc)
                self._web = False

    async def on_error(self, event_method: str, *args, **kwargs):
        log.exception("处理事件 %s 时出错", event_method)

    # --- 给指令用的接口 ---------------------------------------------------- #
    def status_text(self, identity: str) -> str:
        m = self.model
        up = int(time.time() - self.started_at)
        return (
            "机器人状态\n"
            "  模型       : %s\n"
            "  接口       : %s\n"
            "  命中概率   : %.0f%%\n"
            "  多轮记忆   : 本会话 %d 轮 / 全局 %d 个会话\n"
            "  昵称       : %s\n"
            "  群名       : %s\n"
            "  发送限速   : %s\n"
            "  每用户冷却 : %s\n"
            "  已运行     : %d 小时 %d 分"
            % (
                m.model or "(未就绪)",
                m.base_url or "(未探测)",
                m.probability * 100,
                self.memory.turns_of(identity), self.memory.size(),
                self.nicks.stats_text(),
                self.groups.stats_text(),
                ("%.1f 条/秒" % self.send_limiter.limit) if self.send_limiter.enabled else "不限",
                ("%.0f 秒" % self.user_cooldown.window) if self.user_cooldown.enabled else "不限",
                up // 3600, (up % 3600) // 60,
            )
        )

    def whois_command(self, arg: str) -> str:
        """指令：/昵称 [openid] —— 查一个人叫什么。"""
        prefix = self.commands.prefix
        arg = (arg or "").strip()
        if not arg:
            known = self.nicks.top(10)
            if not known:
                return ("还没认到人。等有人在群里说句话、@我一下或者私聊我，就能记下昵称了。")
            lines = ["我认得的最近 %d 个人：" % len(known)]
            for openid, name in known:
                lines.append("  %s  =  %s" % (name, openid))
            lines.append("")
            lines.append("用法：%s昵称 <openid> 查某一个人的昵称" % prefix)
            return "\n".join(lines)
        name = self.nicks.get(arg)
        if not name:
            return "这个 openid 我还不认识（%s）。等他发一条消息就能记下来。" % arg[:16]
        return "%s… = %s" % (arg[:12], name)

    async def gname_command(self, arg: str) -> str:
        """指令：/群名 [group_openid] —— 查群叫什么，没查过的当场查一次。"""
        prefix = self.commands.prefix
        arg = (arg or "").strip()

        if not arg:
            known = self.groups.top(10)
            if not known:
                return ("还没认到群。等群里有人 @我一下、或者你说句话，我就能查出来。")
            lines = ["我认得的最近 %d 个群：" % len(known)]
            for gid, name in known:
                lines.append("  %s  =  %s" % (name, gid))
            lines.append("")
            lines.append("用法：%s群名 <群 openid> 查某个群" % prefix)
            return "\n".join(lines)

        name = self.groups.get(arg)
        if name:
            return "%s… = %s" % (arg[:12], name)

        # 没缓存就当场查一次（文档说白名单，实测能通，查不到就如实说）
        if not self.groups.should_fetch(arg):
            if not self.groups.active():
                return "群名功能关掉了（config.json 的 groups.enabled）。"
            if not self.groups.fetch:
                return "查群名被关掉了（config.json 的 groups.fetch）。"
            return "这个群之前查过但没查到名字（%s）。" % arg[:16]

        self.groups.mark_tried(arg)
        name = await self._qq_group_name(arg)
        if not name:
            return ("查不到这个群的名字（%s）。可能是机器人不在这个群里，"
                    "或者平台没给这个接口的权限。" % arg[:16])
        if self.groups.remember(arg, name):
            self.groups.save()
        return "%s… = %s" % (arg[:12], name)

    def clear_memory(self, identity: str) -> str:
        n = self.memory.clear(identity)
        return "已清空这个会话的记忆（%d 轮）。" % n

    def set_probability(self, arg: str) -> str:
        if not arg:
            return "当前命中概率：%.0f%%\n用法：%s概率 40" % (
                self.model.probability * 100, self.commands.prefix)
        try:
            value = float(arg.rstrip("%"))
        except ValueError:
            return "看不懂这个数字：%s（用法：%s概率 40）" % (arg, self.commands.prefix)
        value = max(0.0, min(100.0, value))
        self.model.probability = value / 100.0
        log.info("指令修改命中概率 -> %.0f%%", value)
        return "命中概率已改为 %.0f%%（重启后恢复配置文件里的值）。" % value

    async def switch_model(self, arg: str) -> str:
        names = []
        try:
            names = await self.model.list_models(self.model.base_url) if self.model.base_url else []
        except Exception as exc:
            log.warning("拉模型列表失败：%r", exc)
            names = []

        if not names:
            return "连不上模型服务，拿不到模型列表（先确认 Ollama 在跑）。"

        if not arg:
            lines = ["当前模型：%s" % (self.model.model or "?（未就绪）"), "", "可选："]
            for i, name in enumerate(names, start=1):
                lines.append("  %d) %s%s" % (i, name, "   <- 当前" if name == self.model.model else ""))
            lines.append("")
            lines.append("用法：%s模型 2" % self.commands.prefix)
            return "\n".join(lines)

        target = None
        if arg.isdigit():
            idx = int(arg)
            if 1 <= idx <= len(names):
                target = names[idx - 1]
        elif arg in names:
            target = arg

        if not target:
            return "没有这个模型：%s（用 %s模型 看列表）" % (arg, self.commands.prefix)

        self.model.model = target
        log.info("指令切换模型 -> %s", target)
        return "已切到 %s（重启后恢复配置文件里的值）。" % target

    async def reload_config(self) -> str:
        old_model = self.model.model
        old_prob = self.model.probability * 100
        self._apply(load_config())
        log.info("指令重载配置完成")
        return (
            "配置已重新加载。\n"
            "  模型   : %s -> %s\n"
            "  概率   : %.0f%% -> %.0f%%\n"
            "  固定回复: %r"
            % (old_model or "?", self.model.model or "?",
               old_prob, self.model.probability * 100, self.reply_text)
        )

    # --- 统一回复逻辑 ------------------------------------------------------ #
    async def _send(self, message, scene: str, who: str, text: str, key: str = "") -> None:
        """统一出口：过一遍发送限速再发；撞上「消息被去重」就用 msg_seq=2 重试一次。"""
        if not await self.send_limiter.acquire(self.send_wait_timeout):
            log.error(
                "[%s] %s | 发送排队超时，本条未回复（上限 %.1f 条/秒）",
                scene, who, self.send_limiter.limit,
            )
            return

        preview = text if len(text) <= 120 else text[:120] + "…"
        cap = CaptureBotpy()
        try:
            with cap:
                result = await message.reply(content=text)
            log.info("[%s] %s | 已回复：%s", scene, who, preview)
            log.debug("[%s] %s | 接口返回：%s", scene, who, result)
            self.last_error = None
            self._bump_seq(key)
            if key:
                self.handover.feed(key, "out", text)
            return
        except Exception as exc:
            err = str(exc)
            # QQ 对同一个 msg_id 只认一次 msg_seq，重复了会报 40054005
            if "去重" in err or "msgseq" in err.lower():
                log.warning(
                    "[%s] %s | 被判定重复发送（%s），改用 msg_seq=2 重试一次",
                    scene, who, err[:80],
                )
                cap2 = CaptureBotpy()
                try:
                    with cap2:
                        await message.reply(content=text, msg_seq=2)
                    log.info("[%s] %s | 重试成功，已回复：%s", scene, who, preview)
                    self.last_error = None
                    # 这次用掉了 seq=1 和 seq=2 两个号
                    self._bump_seq(key)
                    self._bump_seq(key)
                    if key:
                        self.handover.feed(key, "out", text)
                    return
                except Exception as exc2:
                    self._log_send_error(scene, who, exc2, cap2.texts, "回复（重试）")
                    return
            self._log_send_error(scene, who, exc, cap.texts, "回复")

    def _log_send_error(self, scene: str, who: str, exc: Exception,
                        records, action: str) -> None:
        """把 QQ 的报错翻成人话，同时保留原始错误。"""
        detail = from_exception(exc, records, action=action)
        log.error("[%s] %s | %s", scene, who, detail)
        self.last_error = {
            "ts": time.time(),
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "where": "%s %s" % (scene, who),
            "action": action,
            "detail": detail,
        }

    # --- 主动发消息（控制台用）------------------------------------------- #
    def remember_contact(self, key: str, scene: str, who: str,
                         msg_id: str = "") -> None:
        """记下最近说过话的会话，供控制台 /list 选人。

        顺手记下这条消息的 msg_id —— 之后从控制台发消息时，只要还在
        被动回复窗口内，就能拿它当被动回复发出去。窗口外发不出去。
        """
        if not key:
            return
        old = self.contacts.get(key) or {}
        self.contacts[key] = {
            "key": key,
            "scene": scene,
            "who": who,
            "ts": time.time(),
            "time": datetime.now().strftime("%H:%M:%S"),
            # 被动回复用的凭证；没给就沿用上一次的（沿用旧 msg_id 时不能清 seq）
            "msg_id": msg_id or old.get("msg_id", ""),
            "msg_ts": time.time() if msg_id else old.get("msg_ts", 0.0),
            "msg_seq": 0 if msg_id else int(old.get("msg_seq") or 0),
        }
        self.contacts.move_to_end(key)
        while len(self.contacts) > CONTACT_LIMIT:
            self.contacts.popitem(last=False)

    def _passive_credential(self, key: str, consume: bool = True):
        """能当被动回复发就用这条消息，返回 (msg_id, msg_seq) 或 None。

        QQ 的被动回复窗口：群聊 5 分钟、单聊 60 分钟，每条消息最多回 5 次
        （官方文档）。窗口外不是发不出去，而是退回主动消息 —— 那要占用
        主动消息频控额度，而且群里得先打开「机器人主动在群内发言」开关。

        consume=False 时只查看，不占用 msg_seq（给界面预览用）。
        """
        item = self.contacts.get(key) or {}
        msg_id = item.get("msg_id") or ""
        if not msg_id:
            return None

        if key.startswith("group:"):
            window, max_seq = 300.0, 5
        elif key.startswith("c2c:"):
            window, max_seq = 3600.0, 5
        else:
            return None

        if time.time() - float(item.get("msg_ts") or 0) > window:
            return None

        seq = int(item.get("msg_seq") or 0)
        if seq >= max_seq:
            return None
        seq += 1
        if consume:
            item["msg_seq"] = seq
        return msg_id, seq

    def _bump_seq(self, key: str) -> None:
        """记一笔：这条 msg_id 已经被正常回复占掉一个 msg_seq 了。"""
        if not key:
            return
        item = self.contacts.get(key)
        if item and item.get("msg_id"):
            item["msg_seq"] = int(item.get("msg_seq") or 0) + 1

    async def push_message(self, key: str, text: str):
        """往某个会话发消息。优先被动回复，窗口外退回主动消息。

        返回 (是否成功, 失败原因)。

        官方规则（https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/overview.html）：
        - 被动回复：带 msg_id，群聊 5 分钟内、单聊 60 分钟内，每条最多回 5 次
        - 主动消息：无任何条件，但
          · 群聊需要管理员在群设置里打开「机器人主动在群内发言」
          · 受频控：群聊 Bot 维度 60/qpm（未认证 30/qpm），单群 20/qpm、每天 1000 条
          · 用户可以关「允许主动发送」，关了之后主动消息一律失败
        所以这里先试被动回复（不占额度），不行才退回主动消息。
        """
        if not text:
            return False, "内容为空"

        if not await self.send_limiter.acquire(self.send_wait_timeout):
            return False, "发送排队超时（超过 %.1f 条/秒）" % self.send_limiter.limit

        bits = (key or "").split(":")
        is_guild = bits[0] == "guild" and len(bits) >= 2
        passive = self._passive_credential(key)

        cap = CaptureBotpy()
        try:
            with cap:
                if bits[0] == "group" and len(bits) >= 2:
                    if passive:
                        await self.api.post_group_message(
                            group_openid=bits[1], msg_type=0, content=text,
                            msg_id=passive[0], msg_seq=passive[1],
                        )
                    else:
                        # 窗口外：退回主动消息（群里需要打开「机器人主动在群内发言」）
                        await self.api.post_group_message(
                            group_openid=bits[1], msg_type=0, content=text,
                        )
                elif bits[0] == "c2c" and len(bits) >= 2:
                    if passive:
                        await self.api.post_c2c_message(
                            openid=bits[1], msg_type=0, content=text,
                            msg_id=passive[0], msg_seq=passive[1],
                        )
                    else:
                        await self.api.post_c2c_message(
                            openid=bits[1], msg_type=0, content=text,
                        )
                elif is_guild:
                    await self.api.post_message(channel_id=bits[1], content=text)
                else:
                    return False, "看不懂这个会话标识：%s" % key
        except Exception as exc:
            detail = from_exception(exc, cap.texts, action="发送")
            self.last_error = {
                "ts": time.time(),
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "where": key,
                "action": "发送",
                "detail": detail,
            }
            log.error("[控制台] 发送失败 -> %s\n%s", key, detail)
            return False, detail

        if is_guild:
            mode = "频道消息"
        elif passive:
            mode = "被动回复"
        else:
            mode = "主动消息"
        log.info("[控制台] 已发送（%s）-> %s", mode, key)
        self.handover.feed(key, "out", text)
        self.last_error = None
        return True, ""

    async def _qq_group_name(self, group_openid: str) -> str:
        """调官方接口查群名；拿不到就返回空串。

        GET /v2/groups/{group_openid}/info    30 QPM
        文档标着「该接口仅白名单机器人可用」（11253），但实测本机器人能调通，
        所以这里做了完全容错：失败只记 debug，不影响任何回复逻辑。
        """
        if not group_openid:
            return ""
        try:
            from botpy.http import Route

            route = Route(
                "GET",
                "/v2/groups/{group_openid}/info",
                group_openid=group_openid,
            )
            data = await self.api._http.request(route)
            if isinstance(data, dict):
                return str(data.get("group_name") or "").strip()
        except Exception as exc:
            log.debug("[群名] 查 %s… 失败：%r", group_openid[:8], exc)
        return ""

    async def _learn_group(self, group_openid: str) -> str:
        """见到新群时查一次群名并存下来；返回群名（可能为空）。"""
        gid = str(group_openid or "").strip()
        if not gid or gid == "unknown":
            return ""
        name = self.groups.get(gid)
        if name:
            return name
        if not self.groups.should_fetch(gid):
            return ""
        self.groups.mark_tried(gid)          # 先标记，失败过就别反复打接口
        name = await self._qq_group_name(gid)
        if name:
            if self.groups.remember(gid, name):
                self.groups.save()
            log.info("[群名] 认出群 %s… = %s", gid[:8], name)
        else:
            log.debug("[群名] 群 %s… 查不到名字，先显示 openid", gid[:8])
        return name

    async def _qq_mute(self, group_openid: str, member_openid: str,
                       seconds: float, op: str = "add"):
        """调 QQ 官方的「设置群成员禁言」接口。

        POST /v2/groups/{group_openid}/restrict_chat_setting
        前置条件：机器人必须是**群管理员**；只能禁言普通成员（群主/管理员/机器人不行）。

        返回 (是否成功, 失败原因)。
        """
        if not group_openid or not member_openid:
            return False, "缺群 openid 或成员 openid"

        if op == "del":
            expire = ""          # 空串 = 立即解除
        else:
            # RFC3339，带时区，例如 2026-10-17T20:30:00+08:00
            expire = (datetime.now().astimezone()
                      + timedelta(seconds=float(seconds))).isoformat(timespec="seconds")

        payload = {"members": [{
            "op": op,
            "member_openid": member_openid,
            "mute_expire_at": expire,
        }]}

        try:
            from botpy.http import Route

            route = Route(
                "POST",
                "/v2/groups/{group_openid}/restrict_chat_setting",
                group_openid=group_openid,
            )
            await self.api._http.request(route, json=payload)
            return True, ""
        except Exception as exc:
            return False, str(exc)

    async def _do_mute(self, key: str, who: str, seconds: float, scene: str,
                       group_openid: str = "", member_openid: str = ""):
        """静音：先试 QQ 官方禁言，失败就退回机器人层面静音。

        两个都做——官方禁言成功了他本来就发不出消息，软静音算双保险；
        官方接口失败（比如机器人不是管理员）时，软静音保证机器人不再理他。

        返回 (qq_ok, 错误原因)。
        """
        self.mute.mute(key, who, seconds)

        qq_ok = False
        err = ""
        if (self.cfg.get("mute") or {}).get("use_qq_api", True) and scene == "QQ群":
            qq_ok, err = await self._qq_mute(
                group_openid, member_openid, seconds, "add"
            )
            if qq_ok:
                log.info("[%s] %s | ✅ 已调用 QQ 群禁言接口，%.0f 秒", scene, who, seconds)
            else:
                log.warning(
                    "[%s] %s | QQ 群禁言接口失败：%s —— 已退回「机器人不理他」模式",
                    scene, who, err,
                )
        return qq_ok, err

    def _candidates(self, identity: str) -> list:
        """列表要展示的人：单聊看全局（跨群），群里只看本群。"""
        if identity.startswith("c2c:"):
            return self.mute.recent_all()
        return self.mute.recent(scope_of(identity))

    def _label(self, item, cross: bool) -> str:
        """列表里怎么称呼一个人。

        跨群（单聊里）要带上群名，否则一堆「成员 ABCD…」分不清是谁；
        群里只说人名就够了。
        """
        key = item.get("key", "")
        who = item.get("who", "")
        gid, member = parse_target(key)
        person = short_who(who) or (member[:8] + "…" if member else key)
        if cross:
            if gid:
                name = "%s 的成员 %s" % (self.group_label(gid), person)
            else:
                name = person
        else:
            name = person
        if not item.get("spoken", True):
            name += "（刚进群，没发过言）"
        return name

    async def mute_command(self, identity: str, arg: str, mentions=None) -> str:
        """指令：/禁言 [序号] [秒数]

        三种用法：
          /禁言 @某人 600     直接 @ 他（推荐，不用管序号）
          /禁言 <openid> 600  直接报 openid
          /禁言 1 600         按列表序号

        单聊里是**跨群**的：能看到所有群的最近发言人，直接禁言别的群的成员。
        """
        prefix = self.commands.prefix
        cross = identity.startswith("c2c:")

        # ---- 用法一：指令消息里 @ 了人，直接禁他 ----
        targets = []
        for one in (mentions or []):
            member = str(getattr(one, "member_openid", "") or "").strip()
            if member:
                targets.append((member, str(getattr(one, "username", "") or "").strip()))
        if targets:
            gid = ""
            if identity.startswith("group:"):
                gid = identity.split(":")[1] if len(identity.split(":")) >= 2 else ""
            if not gid:
                return "在群里 @ 要禁言的人再发这条指令；单聊里请用序号。"
            seconds = self.mute.duration
            tail = (arg or "").split()
            for token in tail:
                try:
                    seconds = max(1.0, float(token))
                    break
                except ValueError:
                    continue
            lines = []
            for member, name in targets:
                key = "group:%s:%s" % (gid, member)
                who = name or ("成员 " + member[:8] + "…")
                self.mute.learn(gid, member, name=name)
                qq_ok, _err = await self._do_mute(key, who, seconds, "QQ群", gid, member)
                when = datetime.fromtimestamp(time.time() + seconds).strftime("%H:%M:%S")
                mode = "QQ 群禁言已生效" if qq_ok else "机器人已静音（QQ 禁言没成功）"
                lines.append("  %s：%s，到 %s" % (who, mode, when))
            return "已处理 %d 人（%.0f 分钟）：\n%s" % (
                len(targets), seconds / 60, "\n".join(lines))

        # ---- 用法二：直接给 openid ----
        first = (arg or "").split()[0] if (arg or "").split() else ""
        if len(first) >= 24 and all(c in "0123456789abcdefABCDEF" for c in first):
            gid = ""
            if identity.startswith("group:"):
                bits = identity.split(":")
                gid = bits[1] if len(bits) >= 2 else ""
            if not gid:
                return ("单聊里没法直接按 openid 禁言（不知道是哪个群）。"
                        "请在群里 @ 他，或用序号：%s禁言 看列表" % prefix)
            seconds = self.mute.duration
            parts = (arg or "").split()
            if len(parts) > 1:
                try:
                    seconds = max(1.0, float(parts[1]))
                except ValueError:
                    return "秒数不对：%s" % parts[1]
            name = self.nicks.get(first)
            key = "group:%s:%s" % (gid, first)
            who = name or ("成员 " + first[:8] + "…")
            self.mute.learn(gid, first, name=name)
            qq_ok, _err = await self._do_mute(key, who, seconds, "QQ群", gid, first)
            when = datetime.fromtimestamp(time.time() + seconds).strftime("%H:%M:%S")
            mode = "QQ 群禁言已生效" if qq_ok else "机器人已静音（QQ 禁言没成功）"
            return "已处理 %s：%s，%.0f 分钟，到 %s 自动恢复。" % (
                who, mode, seconds / 60, when)

        if not arg:
            # 列出时锁一份快照，避免"看完列表又有人说话"导致序号错位
            items = self.mute.snapshot(identity, self._candidates(identity))
            if cross:
                head = "单聊里可以管任意群的成员。用法："
            else:
                head = "用法："
            lines = [head,
                     "  %s禁言 <序号> [秒数，默认 %d]" % (prefix, int(self.mute.duration)),
                     "  %s解禁 <序号>" % prefix,
                     ""]
            if items:
                lines.append("最近出现过的人（跨群）：" if cross else "最近出现过的人：")
                for item in items[:10]:
                    flag = "  ← 禁言中 %.0f 秒" % item["left"] if item["left"] > 0 else ""
                    said = ("发了 %d 条" % item["count"]) if item.get("spoken", True) else "还没发过言"
                    lines.append("  %d) %s   %s%s"
                                 % (item["index"], self._label(item, cross),
                                    said, flag))
                lines.append("")
                lines.append("（序号 5 分钟内有效；过期就再发一次 %s禁言 刷新）" % prefix)
            else:
                lines.append("（还没记录到发言人）")
            return "\n".join(lines)

        parts = arg.split()
        try:
            idx = int(parts[0])
        except (ValueError, IndexError):
            return "序号要是数字，例如：%s禁言 1 600" % prefix

        target = self.mute.resolve(identity, idx)
        if target is None:
            n = self.mute.snapshot_count(identity)
            if n:
                return "序号超出范围（现在有 %d 个可选）" % n
            return ("序号无效或已过期。先发 %s禁言 看最新的列表"
                    "（单聊里能看到所有群的人）。" % prefix)

        seconds = self.mute.duration
        if len(parts) > 1:
            try:
                seconds = max(1.0, float(parts[1]))
            except ValueError:
                return "秒数不对：%s" % parts[1]

        gid, member = parse_target(target["key"])
        qq_ok, _ = await self._do_mute(
            target["key"], target["who"], seconds,
            "QQ群" if gid else "QQ单聊", gid, member,
        )
        when = datetime.fromtimestamp(time.time() + seconds).strftime("%H:%M:%S")
        mode = "QQ 群禁言已生效" if qq_ok else "机器人已静音（QQ 禁言没成功）"
        return ("已处理 %s：%s，%.0f 分钟，到 %s 自动恢复。"
                % (self._label(target, cross), mode, seconds / 60, when))

    async def unmute_command(self, identity: str, arg: str) -> str:
        """指令：/解禁 [序号]"""
        prefix = self.commands.prefix
        cross = identity.startswith("c2c:")

        if not arg:
            alive = self.mute.active()
            if not alive:
                return "当前没有人被禁言。"
            items = self.mute.snapshot(identity, alive)
            lines = ["当前被禁言："]
            for item in items[:20]:
                gid, _m = parse_target(item.get("key", ""))
                label = ("%s 的成员 %s" % (self.group_label(gid), short_who(item.get("who", ""))))
                lines.append("  %d) %s   还剩 %.0f 秒"
                             % (item["index"], label, item["left"]))
            lines.append("")
            lines.append("用 %s解禁 <序号> 解除" % prefix)
            return "\n".join(lines)

        try:
            idx = int(arg.split()[0])
        except (ValueError, IndexError):
            return "序号要是数字"

        target = self.mute.resolve(identity, idx)
        if target is None:
            return "序号无效或已过期。先发 %s解禁 看最新的列表。" % prefix

        gid, member = parse_target(target["key"])
        self.mute.unmute(target["key"])
        qq_ok = False
        if (self.cfg.get("mute") or {}).get("use_qq_api", True) and gid:
            qq_ok, err = await self._qq_mute(gid, member, 0, "del")
            if not qq_ok:
                log.warning("解除 QQ 群禁言失败：%s", err)
        return "已解除 %s 的禁言%s。" % (
            self._label(target, cross),
            "（QQ 群禁言也已解除）" if qq_ok else "",
        )

    def mute_list(self, identity: str) -> str:
        """指令：/禁言列表（全局，跨群）"""
        active = self.mute.active()
        if not active:
            return "当前没有人被禁言。"
        lines = ["当前被禁言："]
        for item in active[:20]:
            gid, _m = parse_target(item.get("key", ""))
            label = "%s 的成员 %s" % (self.group_label(gid), short_who(item.get("who", "")))
            lines.append("  %s   还剩 %.0f 秒" % (label, item["left"]))
        return "\n".join(lines)

    def _do_handover(self, key: str, who: str, scene: str, content: str) -> str:
        """用户发「转人工」：开一个记录窗口，往后 N 秒的对话都写进文件。"""
        status, payload = self.handover.start(key, who, scene, content)

        if status == "off":
            return "转人工功能没开启，或记录文件创建失败。"
        if status == "busy":
            return "已经在记录中了，还剩 %.0f 秒。" % payload

        path = payload
        seconds = self.handover.seconds

        # 到点自动收尾（后台任务，不阻塞这条回复）
        try:
            task = asyncio.create_task(self._close_handover_later(key, seconds))
            self._handover_tasks.add(task)
            task.add_done_callback(self._handover_tasks.discard)
        except RuntimeError:
            self.handover.close(key)

        try:
            shown = path.relative_to(BASE_DIR)
        except ValueError:
            shown = path
        return (
            "已转人工 🔔\n"
            "接下来 %.0f 秒的对话会自动记录，稍后交给人工。\n"
            "记录文件：%s" % (seconds, shown)
        )

    async def _close_handover_later(self, key: str, seconds: float) -> None:
        try:
            await asyncio.sleep(seconds + 0.5)
        except asyncio.CancelledError:
            return
        self.handover.close(key)

    async def _reply_fixed(self, message, scene: str) -> None:
        raw = getattr(message, "content", "") or ""
        content = clean_content(raw)
        # 先记昵称：这样 who 里显示的就是「小明」而不是 32 位 openid
        self._learn_nick(message, scene)
        # 群名也是：第一次见到这个群时查一次，之后都用缓存
        gid = getattr(message, "group_openid", "") or ""
        if gid and scene == "QQ群" and not self.groups.get(gid):
            await self._learn_group(gid)
        # @ 里带的人也要认下来：不用等他说话就能禁言
        self._learn_mentions(message, scene, gid)
        key, who = message_identity(message, scene)
        who = self.display_who(key, who, scene)

        # 0) 去重：重连时 QQ 会重放事件，同一条消息不能再回一次
        if self._is_duplicate(message):
            log.warning("[%s] %s | 重复投递的消息 ID（%s），忽略",
                        scene, who, getattr(message, "id", None))
            return
        sender = sender_id(message, scene)
        log.info("[%s] %s | 收到消息：%s", scene, who, content or "(空消息/非文本)")
        self.remember_contact(key, scene, who, getattr(message, "id", "") or "")
        self.handover.feed(key, "in", content or "(空消息/非文本)")
        # 1) 指令优先：不吃每用户冷却、不走概率
        if self.commands.matches(content):
            log.info("[%s] %s | 识别为指令：%s", scene, who, content)
            reply = await self.commands.handle(message, key, sender, content)
            if reply:
                await self._send(message, scene, who, reply, key=key)
            return

        # 1.5) 转人工：开一个记录窗口，同样不吃冷却
        if self.handover.matches(content):
            text = self._do_handover(key, who, scene, content)
            await self._send(message, scene, who, text, key=key)
            return

        # 2) 静音检查：被静音的这段时间里，机器人一律不理他
        #    （指令和「转人工」在上面已经放行，方便管理员自救）
        left = self.mute.remaining(key)
        if left > 0:
            log.warning(
                "[%s] %s | 静音中（还剩 %.0f 秒），本条不回复", scene, who, left
            )
            return

        # 2.5) 记一次发言：窗口内发够 threshold 条就自动静音
        protect = bool((self.cfg.get("mute") or {}).get("protect_admins", True))
        if not (protect and sender in self.commands.admin_openids):
            just_muted, secs = self.mute.note(key, who)
            if just_muted:
                log.warning(
                    "[%s] %s | 刷屏（%d 秒内 %d 条），静音 %.0f 秒",
                    scene, who, int(self.mute.window), self.mute.threshold, secs,
                )
                gid = (getattr(message, "group_openid", "") or "") if scene == "QQ群" else ""
                qq_ok, _ = await self._do_mute(
                    key, who, secs, scene, gid, sender if scene == "QQ群" else ""
                )
                if self.mute.notice:
                    tip = ("你发得太快了（%d 秒内 %d 条），已被禁言 %.0f 分钟。"
                           if qq_ok else
                           "你发得太快了（%d 秒内 %d 条），我先安静 %.0f 分钟。")
                    await self._send(
                        message, scene, who,
                        tip % (int(self.mute.window), self.mute.threshold, secs / 60),
                        key=key,
                    )
                return

        # 3) 每用户冷却：同一个用户在 N 秒内只处理一条，其余直接不回复
        allowed, wait = self.user_cooldown.check(key)
        if not allowed:
            log.warning(
                "[%s] %s | 距上一条不足 %.0f 秒（还需等 %.1f 秒），本条不回复",
                scene, who, self.user_cooldown.window, wait,
            )
            return

        # 4) 入站限速：超出的高频消息直接忽略，不回复也不排队
        if not self.inbound_limiter.try_acquire():
            log.warning(
                "[%s] %s | 超过入站频率上限（%.1f 条/秒），本条忽略",
                scene, who, self.inbound_limiter.limit,
            )
            return

        # 5) 掷骰子决定是否交给模型（纯表情/图片这类空正文不浪费模型）
        text = self.reply_text
        used_model = False
        if content and self.model.hit():
            history = self.memory.history(key)
            log.info(
                "[%s] %s | 🎲 命中 %.1f%% 概率 → 转交本地模型（%s），带 %d 条历史",
                scene, who,
                self.model.probability * 100,
                self.model.model or "未就绪",
                len(history),
            )
            started = time.monotonic()
            text = await self.model.chat(content, history=history)
            log.info(
                "[%s] %s | 本地模型用时 %.1fs，返回 %d 字",
                scene, who,
                time.monotonic() - started,
                len(text),
            )
            # 只有真的让模型答了才记进记忆；回退成固定话术的不记
            used_model = text and text != self.model.fallback

        # 4) 发送
        await self._send(message, scene, who, text, key=key)

        # 5) 记一轮对话（发出去之后再记，失败也照记，下轮能接上）
        if used_model:
            self.memory.add(key, content, text)

    # --- 群聊：@机器人 ----------------------------------------------------- #
    async def on_group_at_message_create(self, message: GroupMessage):
        await self._reply_fixed(message, "QQ群")

    # --- 单聊：直接给机器人发消息 ------------------------------------------ #
    async def on_c2c_message_create(self, message: C2CMessage):
        await self._reply_fixed(message, "QQ单聊")

    # --- 频道：子频道里 @机器人 -------------------------------------------- #
    async def on_at_message_create(self, message: Message):
        await self._reply_fixed(message, "QQ频道")

    # --- 频道：私信机器人 -------------------------------------------------- #
    async def on_direct_message_create(self, message: DirectMessage):
        await self._reply_fixed(message, "频道私信")

    # --- 群成员事件：进群时抓 openid --------------------------------------- #
    # botpy 1.2.1 没有封装这两个事件（Intents 里也没有 1<<24 这个位），
    # 所以靠 on_ready 里手动往 parser 表塞一个解析函数来接收，见 _hook_group_events。
    async def on_group_member_add(self, data: dict):
        """有人进群：记下他的 openid —— 这是唯一能拿到「没发过言的人」的机会。"""
        if not isinstance(data, dict):
            data = {}
        gid = str(data.get("group_openid") or "")
        member = str(data.get("member_openid") or "")
        if not gid or not member:
            log.debug("[群成员] 进群事件字段不全，忽略：%r", data)
            return

        name = self.nicks.get(member)
        self.mute.joined(gid, member, name=name)
        if not self.groups.get(gid):
            await self._learn_group(gid)          # 新群顺便把群名记下
        log.info(
            "[QQ群] %s | 👋 新成员进群，已记下：%s（openid %s）",
            self.group_label(gid), name or "还没有昵称", member,
        )

    async def on_group_member_remove(self, data: dict):
        """有人退群：从进群名单里删掉。"""
        if not isinstance(data, dict):
            data = {}
        gid = str(data.get("group_openid") or "")
        member = str(data.get("member_openid") or "")
        if not gid or not member:
            return
        if self.mute.left(gid, member):
            log.info("[QQ群] %s | 成员退群，已移除：%s", self.group_label(gid), member)
        else:
            log.debug("[QQ群] %s | 成员退群（本来就没记录）：%s", self.group_label(gid), member)

    # --- 群消息全量模式：群里任何人说话都能拿到 openid ---------------------- #
    async def on_group_message_create(self, data: dict):
        """群里有人说话（不限于 @机器人）。

        平台要求：群管理员在群设置里打开「机器人可获取的群聊消息范围 → 获取群内全部消息」，
        才会推送这个事件。它的字段和 GROUP_AT_MESSAGE_CREATE 完全一致。

        默认只「认人」不回复 —— 否则群里每句话机器人都要回一句，会炸。
        想让它也参与回复，把 config.json 的 group_full_message.reply 改成 true。
        """
        if not isinstance(data, dict):
            return
        cfg = self.cfg.get("group_full_message") or {}
        if not cfg.get("enabled", True):
            return

        # 机器人自己发的消息也会回推过来，先挡掉
        # （botpy 的 GroupMessage._User 只取 member_openid，bot 标记得看原始 data）
        raw_author = data.get("author") or {}
        if isinstance(raw_author, dict) and raw_author.get("bot"):
            return

        # 复用 botpy 的 GroupMessage，这样 _reply_fixed 能原样跑
        try:
            message = GroupMessage(self.api, data.get("id"), data)
        except Exception as exc:
            log.debug("[群消息] 构造消息失败：%r", exc)
            return

        key, who = message_identity(message, "QQ群")
        sender = sender_id(message, "QQ群")
        content = clean_content(getattr(message, "content", "") or "")

        # 群名：第一次见到这个群时查一次
        gid = getattr(message, "group_openid", "") or ""
        if gid and not self.groups.get(gid):
            await self._learn_group(gid)
        # @ 里带的人也要认下来（全量模式下每条消息都可能是线索）
        self._learn_mentions(message, "QQ群", gid)

        if cfg.get("remember", True) and sender and sender != "unknown":
            self._learn_nick(message, "QQ群")       # 顺便记下昵称
            key, who = message_identity(message, "QQ群")
            who = self.display_who(key, who, "QQ群")
            self.mute.remember(key, who)
            # 也记进会话索引，这样 Web 控制台 / 控制台能直接找到这个群和这个人
            self.remember_contact(key, "QQ群", who, getattr(message, "id", "") or "")

        if not cfg.get("reply", False):
            log.debug("[QQ群] 群消息（全量模式，只记人）：%s | %s", who, content[:40])
            return

        await self._reply_fixed(message, "QQ群")

    def _hook_extra_events(self) -> bool:
        """往 botpy 的事件解析表里补几个它不认的事件，并给消息事件补上昵称。

        botpy 1.2.1 的 ConnectionState 启动时扫自己身上的 parse_* 方法建表，
        表里没有的 dispatch 事件会直接打 `_parser unknown event xxx` 然后丢掉。
        这里在表建好之后补上：

          group_member_add      有人进群（GROUP_MEMBER_EVENT 1<<24）
          group_member_remove   有人退群（同上）
          group_message_create  群里任何人说话（需群管理打开「获取群内全部消息」）

        另外给 botpy 的 GroupMessage._User / C2CMessage._User 打了补丁，
        让它们保留 author.username —— botpy 1.2.1 原本把昵称丢掉了，
        不补的话日志和 /禁言 列表里只能显示 32 位 openid。
        （补丁在 _patch_botpy_nickname 里，on_ready 时先调）

        补完收到事件时会照常派发到对应的 on_xxx 方法。
        """
        conn = getattr(self, "_connection", None)
        parsers = getattr(getattr(conn, "state", None), "parsers", None)
        if not isinstance(parsers, dict):
            log.warning("[事件] 没找到 botpy 的事件解析表，扩展事件收不到")
            return False

        self._patch_botpy_nickname()

        def _register(event: str, handler_name: str, label: str) -> bool:
            handler = getattr(self, handler_name, None)
            if handler is None:
                return False

            def _parse(payload):
                data = payload.get("d") if isinstance(payload, dict) else None
                if not isinstance(data, dict):
                    return
                try:
                    self._schedule_event(handler, handler_name, data)
                except Exception as exc:      # 派发失败不能拖垮整个连接
                    log.warning("[%s] 事件派发失败：%r", label, exc)

            parsers[event] = _parse
            return True

        hooked = []
        if (self.cfg.get("group_members") or {}).get("enabled", True):
            if _register("group_member_add", "on_group_member_add", "群成员"):
                hooked.append("进群")
            if _register("group_member_remove", "on_group_member_remove", "群成员"):
                hooked.append("退群")

        if (self.cfg.get("group_full_message") or {}).get("enabled", True):
            if _register("group_message_create", "on_group_message_create", "群消息"):
                hooked.append("群内全部消息")

        if hooked:
            log.info("已订阅扩展事件：%s（botpy 本身没有这些解析器，已手动补上）",
                     "、".join(hooked))
        return bool(hooked)

    # --- 昵称：把 botpy 丢掉的 author.username 补回来 --------------------- #
    def _patch_botpy_nickname(self) -> bool:
        """给 botpy 的消息 _User 补上 username。

        botpy 1.2.1 的这两个类只读了 openid：
            GroupMessage._User.__init__:  self.member_openid = data.get("member_openid", None)
            C2CMessage._User.__init__:    self.user_openid = data.get("user_openid", None)
        而官方 payload 的 author 里**有 username（用户昵称）**。
        _User 没有 __slots__，所以包一层 __init__ 把 username 挂上去就行 ——
        比替换整个解析器风险小得多，botpy 的其余行为一点不动。
        """
        if not (self.cfg.get("nicks") or {}).get("enabled", True):
            return False
        try:
            from botpy import message as botpy_message
        except Exception as exc:
            log.debug("[昵称] 拿不到 botpy.message：%r", exc)
            return False

        patched = []
        for cls_name in ("GroupMessage", "C2CMessage"):
            outer = getattr(botpy_message, cls_name, None)
            inner = getattr(outer, "_User", None)
            if inner is None or getattr(inner, "_nick_patched", False):
                continue
            original = inner.__init__

            def _init(self, data, _orig=original):
                _orig(self, data)
                try:
                    self.username = str((data or {}).get("username") or "").strip()
                except Exception:
                    self.username = ""

            inner.__init__ = _init
            inner._nick_patched = True
            patched.append(cls_name)

        if patched:
            log.info("[昵称] 已让 botpy 保留 %s 的 author.username（原来被丢掉了）",
                     "、".join(patched))
        return bool(patched)

    def _learn_mentions(self, message, scene: str, gid: str) -> int:
        """从消息的 @ 列表里认人，返回认到了几个新面孔。

        关键：QQ 没有「查群成员列表」的接口（实测 `/v2/groups/{gid}/members`
        返回 11253 应用无接口访问权限），所以**没说过话的人**只能从三种时机拿到：
          1. 他自己进群（GROUP_MEMBER_ADD，只有 openid 没有昵称）
          2. 他自己说话（@ 机器人 或 群消息全量模式）
          3. **群里有人 @ 他** ← 这里用的就是这条

        mentions 里的每一项都带 member_openid 和 username，所以 @ 一下
        就等于把对方的 openid + 昵称都交出来了，不用等他开口。
        """
        if scene != "QQ群" or not gid:
            return 0
        items = getattr(message, "mentions", None) or []
        got = 0
        for one in items:
            member = str(getattr(one, "member_openid", "") or "").strip()
            if not member:
                continue
            name = str(getattr(one, "username", "") or "").strip()
            if self.mute.learn(gid, member, name=name):
                got += 1
            if name and self.nicks.remember(member, name):
                self.mute.rename(member, name)
                self.nicks.save()
        if got:
            log.info("[QQ群] %s | 从 @ 里认出 %d 个新成员", self.group_label(gid), got)
        return got

    def _learn_nick(self, message, scene: str) -> str:
        """从消息里学一个昵称，返回学到的（可能为空）。

        学到之后顺手把 mute 里存的旧 who（可能只有 openid）刷成昵称，
        这样 /禁言 列表不用等下一次发言才显示名字。
        """
        name = author_name(message)
        if not name:
            return ""
        sid = sender_id(message, scene)
        if not sid or sid == "unknown":
            return name
        if self.nicks.remember(sid, name):
            self.mute.rename(sid, name)
            self.nicks.save()          # 内部按 save_interval 节流，不会每条都写盘
        return name

    def group_label(self, group_openid: str) -> str:
        """群的显示名：有群名用「群「读书分享会」」，没有就退到 openid 前 8 位。"""
        gid = str(group_openid or "").strip()
        name = self.groups.get(gid) if gid else ""
        if name:
            return "群「%s」" % name
        return "群 %s" % (gid[:8] + "…" if len(gid) > 8 else (gid or "unknown"))

    def display_who(self, key: str, who: str, scene: str) -> str:
        """把 who 里的 openid 换成群名 / 昵称。

        who 的原始格式是「群 <gid> | <昵称或成员 openid>」。这里做两件事：
          1. 把「群 <gid>」换成「群「读书分享会」」（查群名簿）
          2. 尾巴只有 openid 时，用昵称簿里记的名字补上

        什么时候会走到这里：消息事件没带 username（重连重放的老消息、
        单聊下发的空串、进群事件根本没有这个字段）。
        """
        if scene != "QQ群":
            if scene == "QQ单聊" and self.nicks.active():
                bits = (key or "").split(":")
                if len(bits) >= 2:
                    name = self.nicks.get(bits[1])
                    if name:
                        return "用户 %s" % name
            return who

        bits = (key or "").split(":")
        if len(bits) < 3:
            return who
        tail = who.split("|")[-1].strip() if "|" in (who or "") else (who or "")
        if self.nicks.active():
            tail = self.nicks.get(bits[2]) or tail
        if not self.groups.active() and not self.nicks.active():
            return who
        return "%s | %s" % (self.group_label(bits[1]), tail or "成员 " + bits[2][:8] + "…")


# --------------------------------------------------------------------------- #
# 凭据自检
# --------------------------------------------------------------------------- #
def _safe_print(text: str) -> None:
    """打印一行文字，编码打不出来就降级，绝不因为一个符号把程序搞崩。

    Windows 控制台默认 GBK 代码页，Linux 上 LANG=C 时也是 ASCII，
    这时 "✓"（U+2713）会抛 UnicodeEncodeError —— 凭据其实校验通过了，
    却因为打不出对勾而报错退出，非常误导人。
    """
    try:
        print(text)
    except UnicodeEncodeError:
        enc = (sys.stdout.encoding or "ascii")
        try:
            print(text.encode(enc, "replace").decode(enc))
        except Exception:
            print(text.encode("ascii", "replace").decode("ascii"))


def check_credentials(appid: str, secret: str) -> bool:
    """调用官方接口换取 access_token，验证 AppID/AppSecret 是否有效。"""
    body = json.dumps({"appId": appid, "clientSecret": secret}).encode("utf-8")
    req = urllib.request.Request(
        TOKEN_URL, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        _safe_print("✗ 请求失败：%r" % (exc,))
        if "Network is unreachable" in str(exc) or "timed out" in str(exc).lower():
            _safe_print("提示：检测到 HTTP 代理时请设置 HTTPS_PROXY，例如")
            _safe_print("    export HTTPS_PROXY=http://127.0.0.1:3128")
        return False

    if data.get("access_token"):
        _safe_print("✓ AppID/AppSecret 有效，access_token 有效期 %s 秒" % data.get("expires_in"))
        return True
    _safe_print("✗ 平台返回：%s" % json.dumps(data, ensure_ascii=False))
    return False


# --------------------------------------------------------------------------- #
# 防休眠
# --------------------------------------------------------------------------- #
_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


def prevent_sleep(enable: bool = True):
    """机器人运行期间别让系统休眠（只挡睡眠，屏幕该关还关）。

    Windows 用 SetThreadExecutionState —— 这是**按线程**生效的，
    所以必须在跑事件循环的那个线程里调用（我们就在主线程调）。
    ES_CONTINUOUS 让状态一直有效，直到进程退出或主动清除。

    返回 (是否成功, 原始返回值)。
    """
    if os.name != "nt":
        return False, None
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint]
        kernel32.SetThreadExecutionState.restype = ctypes.c_uint
        flags = _ES_CONTINUOUS | (_ES_SYSTEM_REQUIRED if enable else 0)
        ret = kernel32.SetThreadExecutionState(flags)
        return bool(ret), ret
    except Exception as exc:
        log.debug("设置防休眠失败：%r", exc)
        return False, None


# --------------------------------------------------------------------------- #
# 进程互锁（bot 守护 guard_b）
# --------------------------------------------------------------------------- #
# 三个进程互相守护：
#   guard_a.py --守护--> bot.py
#   guard_b.py --守护--> guard_a.py
#   bot.py     --守护--> guard_b.py
# 下面这段和 watchdog.py / guard_*.py 用的是同一套心跳与 pid 文件
# （logs/watchdog/<role>.pid 和 .hb），这样三个进程才能互相看懂。
_WD_POLL = 2.0
_WD_HEARTBEAT = 5.0
_WD_STALE = 20.0
_WD_GRACE = 8.0
_WD_STOP = threading.Event()


def _wd_dir():
    d = BASE_DIR / "logs" / "watchdog"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _wd_pid_file(role: str):
    return _wd_dir() / ("%s.pid" % role)


def _wd_hb_file(role: str):
    return _wd_dir() / ("%s.hb" % role)


def _wd_read_pid(role: str):
    try:
        return int(_wd_pid_file(role).read_text(encoding="utf-8").strip())
    except Exception:
        return None


def _wd_read_hb(role: str):
    try:
        return float(_wd_hb_file(role).read_text(encoding="utf-8").strip())
    except Exception:
        return None


def _wd_write_pid(role: str, pid: int) -> None:
    try:
        _wd_pid_file(role).write_text(str(int(pid)), encoding="utf-8")
    except OSError:
        pass


def _wd_write_hb(role: str) -> None:
    try:
        _wd_hb_file(role).write_text(repr(time.time()), encoding="utf-8")
    except OSError:
        pass


def _wd_pid_alive(pid) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, int(pid))
            if not h:
                return False
            try:
                code = ctypes.c_ulong()
                if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return False
                return code.value == 259  # STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _wd_kill(pid) -> None:
    if not pid or pid <= 0:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
            )
        except Exception:
            pass
        return
    try:
        os.kill(int(pid), signal.SIGTERM)
    except OSError:
        return
    deadline = time.time() + 5
    while time.time() < deadline:
        if not _wd_pid_alive(pid):
            return
        time.sleep(0.2)
    try:
        os.kill(int(pid), signal.SIGKILL)
    except OSError:
        pass


def _wd_spawn(role: str):
    """拉起一个守护者脚本（guard_a / guard_b）。"""
    script = BASE_DIR / ("%s.py" % role)
    if not script.is_file():
        log.warning("互锁：找不到 %s", script.name)
        return None
    log_path = LOG_DIR / ("%s.out.log" % role)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(log_path, "ab") as fp:
            kwargs = {"cwd": str(BASE_DIR), "stdout": fp,
                      "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                kwargs["start_new_session"] = True
            proc = subprocess.Popen([sys.executable, str(script)], **kwargs)
        _wd_write_pid(role, proc.pid)
        log.info("互锁：已拉起 %s（pid=%s）", role, proc.pid)
        return proc
    except Exception as exc:
        log.warning("互锁：拉起 %s 失败：%r", role, exc)
        return None


def _wd_supervise() -> None:
    """后台线程：守护 guard_b。每 POLL 秒检查一次，心跳过期就重启。"""
    role = "guard_b"
    last_check = 0.0
    grace_until = 0.0
    last_beat = time.time()
    log.info("互锁：bot 开始守护 %s", role)
    while not _WD_STOP.is_set():
        now = time.time()
        if now - last_check >= _WD_POLL:
            last_check = now
            # 进程刚从 SIGSTOP 恢复：冻结期间心跳不会更新，给一个预热窗口再判定
            if now - last_beat > _WD_STALE:
                grace_until = max(grace_until, now + _WD_GRACE)
            last_beat = now
            pid = _wd_read_pid(role)
            alive = _wd_pid_alive(pid)
            if not alive:
                opid = _wd_owner_pid(role)
                if _wd_pid_alive(opid):
                    pid, alive = opid, True
            hb = _wd_read_hb(role)
            stale = (hb is None) or (now - hb > _WD_STALE)
            if alive and not stale:
                pass
            elif alive and stale and now >= grace_until:
                log.warning("互锁：%s 心跳过期（pid=%s），重启", role, pid)
                _wd_kill(pid)
                for p in (_wd_pid_file(role), _wd_hb_file(role),
                          _wd_dir() / ("%s.owner" % role)):
                    try:
                        p.unlink()
                    except OSError:
                        pass
                grace_until = time.time() + _WD_GRACE
                _wd_spawn(role)
            elif alive and stale and now < grace_until:
                pass  # 刚拉起还在预热，给点时间
            else:
                if pid:
                    log.info("互锁：%s 已退出（pid=%s），拉起", role, pid)
                else:
                    log.info("互锁：%s 不在运行，拉起", role)
                for p in (_wd_pid_file(role), _wd_hb_file(role),
                          _wd_dir() / ("%s.owner" % role)):
                    try:
                        p.unlink()
                    except OSError:
                        pass
                grace_until = time.time() + _WD_GRACE
                _wd_spawn(role)
        _WD_STOP.wait(0.2)


def _wd_owner_pid(role: str):
    try:
        return int((_wd_dir() / ("%s.owner" % role)).read_text(encoding="utf-8").strip())
    except Exception:
        return None


def _wd_mark_owner(role: str) -> None:
    try:
        (_wd_dir() / ("%s.owner" % role)).write_text(str(int(os.getpid())), encoding="utf-8")
    except OSError:
        pass


def _wd_start_interlock() -> None:
    """bot 进入互锁模式：先写自己的心跳，再把守护自己的线程拉起来。"""
    me = "bot"
    # 防重复：已经有一个 bot 在互锁里跑，就不重复登记
    if _wd_owner_pid(me) not in (None, os.getpid()) and _wd_pid_alive(_wd_owner_pid(me)):
        log.info("互锁：已有 bot 在运行（pid=%s），本进程退出", _wd_owner_pid(me))
        raise SystemExit(0)
    _wd_mark_owner(me)
    _wd_write_pid(me, os.getpid())
    _wd_write_hb(me)
    log.info("互锁：bot 已登记（pid=%s），开始守护 guard_b", os.getpid())

    def _beat():
        while not _WD_STOP.is_set():
            _wd_write_hb(me)
            _WD_STOP.wait(_WD_HEARTBEAT)

    threading.Thread(target=_beat, name="wd-heartbeat", daemon=True).start()
    threading.Thread(target=_wd_supervise, name="wd-supervise", daemon=True).start()


def _wd_stop_all() -> None:
    """退出时按安全顺序停掉整个互锁链（先停守卫，再停 bot）。"""
    _WD_STOP.set()
    try:
        import watchdog as wd
        wd.stop_all()
    except Exception as exc:
        log.debug("互锁停止失败：%r", exc)
    for p in (_wd_pid_file("bot"), _wd_hb_file("bot"),
              _wd_dir() / "bot.owner"):
        try:
            p.unlink()
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def main() -> int:
    cfg = load_config()

    if not cfg["appid"] or not cfg["secret"]:
        print("没有读到机器人凭据，请先设置环境变量：")
        print("")
        print("    setx QQ_BOT_APPID  \"你的AppID\"")
        print("    setx QQ_BOT_SECRET \"你的AppSecret\"")
        print("")
        print("设置完请重开一个命令行窗口再启动（setx 只对之后新开的进程生效）。")
        print("也可以把这两行写进同目录的 .env 文件（可参考 .env.example）。")
        return 1

    if "--check" in sys.argv:
        return 0 if check_credentials(cfg["appid"], cfg["secret"]) else 1

    # 进程互锁：由 watchdog 拉起时带 --interlock，此时 bot 要反过来守护 guard_b
    _interlock = "--interlock" in sys.argv
    if _interlock:
        _wd_start_interlock()

    # 控制台模式下，窗口里只留 WARNING 以上，避免机器人自己的 INFO 日志
    # 跟对话混在一起刷屏；完整日志仍然写进 logs/bot.log。
    con = cfg.get("console") or {}
    console_mode = bool(con.get("enabled")) and _stdin_is_tty()
    console_level = None
    if console_mode:
        want = str(con.get("log_level") or "WARNING").upper()
        console_level = getattr(logging, want, logging.WARNING)

    setup_logging(cfg["log_level"], cfg["color"], console_level=console_level)
    log.info("正在启动机器人 appid=%s（沙箱=%s）", cfg["appid"], cfg["sandbox"])
    log.info("网络代理：%s", describe_proxy())
    _p = proxy_for("https://bots.qq.com/app/getAppAccessToken")
    if _p:
        log.info("检测到 HTTP 代理 %s，QQ 平台请求与 WebSocket 将走该代理；本地模型地址直连", describe_proxy())
    else:
        log.info("未检测到代理环境变量，QQ 平台请求将直连")

    # 防休眠：机器人要一直在线，系统睡了就收不到消息了
    if cfg.get("prevent_sleep"):
        ok, raw = prevent_sleep(True)
        if ok:
            log.info("已阻止系统休眠（机器人运行期间保持唤醒；屏幕仍会正常关闭）")
        elif os.name == "nt":
            log.warning("阻止系统休眠失败（返回值 %r），可能没有权限", raw)
        else:
            log.info(
                "当前系统不是 Windows，没做防休眠处理。"
                "Linux 可以用 systemd-inhibit 包一层："
                "systemd-inhibit ./start.sh"
            )

    lm = cfg["local_model"]
    if lm.get("enabled"):
        log.info(
            "本地模型：%.1f%% 概率接入，接口 %s",
            float(lm.get("probability_percent", 0) or 0),
            lm.get("base_url") or "(自动探测)",
        )

    client = WaitBot(
        cfg=cfg,
        intents=build_intents(cfg["intents"]),
        is_sandbox=cfg["sandbox"],
        timeout=10,
        log_level=logging.INFO,
        ext_handlers=False,          # 用上面自己配的日志文件，不额外生成 botpy.log
    )

    try:
        client.run(appid=cfg["appid"], secret=cfg["secret"])
    except KeyboardInterrupt:
        log.info("收到 Ctrl+C，机器人已退出")
    except Exception as exc:
        # 网络不可达/代理连不上时，给出人话提示而不是一整页 traceback
        msg = str(exc)
        if "Network is unreachable" in msg or "Cannot connect to host" in msg:
            log.error(
                "无法连接 QQ 服务器（%s）。请检查：\n"
                "  1) 本机是否能直连 bots.qq.com:443；\n"
                "  2) 如果这台机器要走代理，请设置：\n"
                "       export HTTPS_PROXY=http://127.0.0.1:3128\n"
                "     （把地址换成你的代理）然后重新运行 ./start.sh\n"
                "  3) 也可以先跑 ./start.sh --check 验证凭据和网络。",
                msg,
            )
            return 2
        raise
    except RuntimeError as exc:
        # 控制台里 /quit 会主动停掉事件循环，run_until_complete 就会抛这个
        if "Event loop stopped" in str(exc):
            log.info("控制台里执行了 /quit，机器人已退出")
        else:
            raise
    finally:
        if cfg.get("prevent_sleep"):
            prevent_sleep(False)      # 退出时把休眠策略还回去
        if _interlock:
            _wd_stop_all()            # 互锁模式退出时，把三个进程都停掉
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
