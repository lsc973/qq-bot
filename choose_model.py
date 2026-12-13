# -*- coding: utf-8 -*-
"""在终端里交互式选择机器人用哪个模型。

会自动检测：
  * 自带的 llama.cpp —— 扫描 tools/models/ 里所有的 .gguf
  * 本机正在跑的 OpenAI 兼容服务 —— Ollama / LM Studio / llama.cpp / vLLM / Jan
    （先快速探端口，端口开了才去问模型列表，不会傻等超时）
  * 在线服务商 —— DeepSeek / OpenAI / Kimi / 智谱 / 通义 / 硅基流动 等
    （只列出已经配了 API Key 的，key 从 .env 或环境变量读，不落配置文件）

选完写进 config.local.json（本机专用，不会被打包带走），重启机器人后生效。

用法：
    python choose_model.py          Windows 也可以直接双击 choose_model.bat
"""

import json
import os
import socket
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LIBS = ROOT / "libs"
if LIBS.is_dir() and str(LIBS) not in sys.path:
    sys.path.insert(0, str(LIBS))

CONFIG = ROOT / "config.json"
LOCAL_CONFIG = ROOT / "config.local.json"
ENV_FILE = ROOT / ".env"
MODELS_DIR = ROOT / "tools" / "models"

# 常见的本地推理服务：(基地址, 显示名)
LOCAL_SERVICES = [
    ("http://127.0.0.1:11434", "Ollama"),
    ("http://127.0.0.1:1234", "LM Studio"),
    ("http://127.0.0.1:8080", "llama.cpp"),
    ("http://127.0.0.1:8000", "vLLM"),
    ("http://127.0.0.1:1337", "Jan"),
    ("http://127.0.0.1:5000", "text-generation-webui"),
    ("http://127.0.0.1:5001", "KoboldCpp"),
]

# 在线服务商。key_env 是读密钥的环境变量名；models 是没网/没权限列模型时的兜底清单。
# 都是 OpenAI 兼容接口，走 /v1/chat/completions。
PROVIDERS = [
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "base": "https://api.deepseek.com/v1",
        "key_env": "DEEPSEEK_API_KEY",
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "timeout": 120,
        "max_tokens": 2048,
    },
    {
        "id": "openai",
        "name": "OpenAI",
        "base": "https://api.openai.com/v1",
        "key_env": "OPENAI_API_KEY",
        "models": ["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini", "gpt-4.1"],
        "timeout": 120,
        "max_tokens": 2048,
    },
    {
        "id": "moonshot",
        "name": "Kimi (月之暗面)",
        "base": "https://api.moonshot.cn/v1",
        "key_env": "MOONSHOT_API_KEY",
        "models": ["moonshot-v1-8k", "moonshot-v1-32k", "moonshot-v1-128k"],
        "timeout": 120,
        "max_tokens": 2048,
    },
    {
        "id": "zhipu",
        "name": "智谱 GLM",
        "base": "https://open.bigmodel.cn/api/paas/v4",
        "key_env": "ZHIPU_API_KEY",
        "models": ["glm-4-flash", "glm-4-air", "glm-4-plus"],
        "timeout": 120,
        "max_tokens": 2048,
    },
    {
        "id": "qwen",
        "name": "通义千问 (DashScope)",
        "base": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "key_env": "DASHSCOPE_API_KEY",
        "models": ["qwen-plus", "qwen-turbo", "qwen-max", "qwen-long"],
        "timeout": 120,
        "max_tokens": 2048,
    },
    {
        "id": "siliconflow",
        "name": "硅基流动",
        "base": "https://api.siliconflow.cn/v1",
        "key_env": "SILICONFLOW_API_KEY",
        "models": [
            "deepseek-ai/DeepSeek-V3",
            "deepseek-ai/DeepSeek-R1",
            "Qwen/Qwen2.5-72B-Instruct",
            "Qwen/Qwen2.5-7B-Instruct",
        ],
        "timeout": 120,
        "max_tokens": 2048,
    },
    {
        "id": "openrouter",
        "name": "OpenRouter",
        "base": "https://openrouter.ai/api/v1",
        "key_env": "OPENROUTER_API_KEY",
        "models": ["deepseek/deepseek-chat", "openai/gpt-4o-mini",
                   "anthropic/claude-3.5-sonnet"],
        "timeout": 150,
        "max_tokens": 2048,
    },
    {
        "id": "groq",
        "name": "Groq",
        "base": "https://api.groq.com/openai/v1",
        "key_env": "GROQ_API_KEY",
        "models": ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"],
        "timeout": 90,
        "max_tokens": 2048,
    },
]

LINE = "=" * 64
PORT_TIMEOUT = 0.3
HTTP_TIMEOUT = 4


# --------------------------------------------------------------------------- #
# 读配置
# --------------------------------------------------------------------------- #
def read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        with path.open(encoding="utf-8") as fp:
            return json.load(fp) or {}
    except Exception as exc:
        print("  [警告] %s 读不出来，按空处理：%r" % (path.name, exc))
        return {}


def load_env_file() -> dict:
    """读 .env（不覆盖已有环境变量），返回文件里定义的键值。"""
    data = {}
    if not ENV_FILE.is_file():
        return data
    try:
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key:
                data[key] = val
                if not os.getenv(key):
                    os.environ[key] = val
    except Exception as exc:
        print("  [警告] .env 读不出来：%r" % (exc,))
    return data


def current_choice() -> dict:
    base = read_json(CONFIG).get("local_model") or {}
    local = read_json(LOCAL_CONFIG).get("local_model") or {}
    merged = dict(base)
    merged.update(local)
    return merged


# --------------------------------------------------------------------------- #
# 自动检测
# --------------------------------------------------------------------------- #
def port_open(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, port), timeout=PORT_TIMEOUT):
            return True
    except OSError:
        return False


def fetch_models(base: str, api_key: str = ""):
    """问一个服务有哪些模型，返回 [(模型名, 字节数或0), ...]。"""
    headers = {"User-Agent": "qqbot-chooser"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key

    # Ollama 原生接口带体积信息，优先用它
    if not api_key:
        try:
            req = urllib.request.Request(base + "/api/tags", headers=headers)
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            items = [(m.get("name"), m.get("size") or 0)
                     for m in data.get("models", []) if m.get("name")]
            if items:
                return items
        except Exception:
            pass

    # 其余服务走 OpenAI 兼容接口（不带体积）
    try:
        req = urllib.request.Request(base + "/models", headers=headers)
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return [(m.get("id"), 0) for m in data.get("data", []) if m.get("id")]
    except Exception:
        return []


def discover_services():
    """扫描本机在跑的服务，返回 [(显示名, v1 基地址, [(模型,体积)])]。"""
    found = []
    for base, name in LOCAL_SERVICES:
        try:
            port = int(base.rsplit(":", 1)[1].strip("/"))
        except ValueError:
            continue
        if not port_open(port):
            continue
        models = fetch_models(base)
        if models:
            found.append((name, base + "/v1", models))
    return found


def discover_custom():
    """读 config.json / config.local.json 里用户自己写的 custom_providers。

    格式（两种都行）：

        "custom_providers": [
          {
            "id": "my-api",
            "name": "我自己的接口",
            "base_url": "https://api.example.com/v1",
            "models": ["my-model", "my-model-pro"],
            "api_key_env": "MY_API_KEY",     // 留空 = 不需要密钥
            "timeout": 120,
            "max_tokens": 2048
          }
        ]

    也支持简写：只给 base_url + model 两行就够。
    """
    raw = []
    for path in (CONFIG, LOCAL_CONFIG):
        items = read_json(path).get("custom_providers")
        if isinstance(items, list):
            raw.extend(items)

    found = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        base = str(item.get("base_url") or item.get("base") or "").strip().rstrip("/")
        if not base:
            continue
        cid = str(item.get("id") or base).strip()
        if cid in seen:
            continue
        seen.add(cid)

        prov = {
            "id": cid,
            "name": str(item.get("name") or cid).strip(),
            "base": base,
            "key_env": str(item.get("api_key_env") or "").strip(),
            "timeout": int(item.get("timeout") or 120),
            "max_tokens": int(item.get("max_tokens") or 2048),
            "custom": True,
        }

        # 单个 model 或 models 列表
        declared = item.get("models")
        if not declared and item.get("model"):
            declared = [item["model"]]
        declared = [str(m).strip() for m in (declared or []) if str(m).strip()]

        # 配了 key 变量就必须有值，否则标成未配置
        key_env = prov["key_env"]
        if key_env and not (os.getenv(key_env) or "").strip():
            prov["models"] = [(m, 0) for m in declared] or []
            found.append((prov, prov["models"], "missing"))
            continue

        # 有 key（或根本不需要 key）就去拉真实列表，拉不到用声明的
        key = (os.getenv(key_env) or "").strip() if key_env else ""
        models = fetch_models(base, key)
        if not models:
            models = [(m, 0) for m in declared]
        found.append((prov, models, "ok"))

    return found


def discover_providers():
    """找出配了 key 的在线服务商，返回 [(provider, [模型...])]。

    有 key 就去拉真实模型列表，拉不到就用内置兜底清单。
    """
    found = []
    for p in PROVIDERS:
        key = (os.getenv(p["key_env"]) or "").strip()
        if not key:
            continue
        models = fetch_models(p["base"], key)
        if not models:
            models = [(m, 0) for m in p["models"]]
        found.append((p, models))
    return found


def bundled_models():
    """扫描 tools/models 里的 GGUF。"""
    if not MODELS_DIR.is_dir():
        return []
    out = []
    for p in sorted(MODELS_DIR.glob("*.gguf")):
        try:
            out.append((p.name, p.stat().st_size))
        except OSError:
            out.append((p.name, 0))
    return out


def human(n: float) -> str:
    """体积显示。0 = 未知；几百字节 = 云端模型的引用，不是真权重。"""
    if not n:
        return "   ?  "
    if n < 1024 ** 2:          # < 1MB，基本只可能是 :cloud 这类云端引用
        return "  云  "
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1024:
            return "%5.1f %s" % (n, unit)
        n /= 1024
    return "%.1f TB" % n


def mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 10:
        return key[:2] + "***"
    return key[:6] + "..." + key[-4:]


# --------------------------------------------------------------------------- #
# 写配置
# --------------------------------------------------------------------------- #
def write_local(local_model: dict) -> None:
    """写 config.local.json；值为 None 表示删掉该覆盖项。"""
    data = read_json(LOCAL_CONFIG)
    if not isinstance(data, dict):
        data = {}
    data.setdefault("_说明", "本机专用覆盖，会盖在 config.json 上面。这个文件不会被打包带走。")
    lm = data.get("local_model")
    if not isinstance(lm, dict):
        lm = {}
    for key, value in local_model.items():
        if value is None:
            lm.pop(key, None)
        else:
            lm[key] = value
    data["local_model"] = lm

    with LOCAL_CONFIG.open("w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)
        fp.write("\n")


def append_env_hint(key_env: str) -> None:
    """把缺失的 key 名提示写进 .env.example（方便用户知道该填什么）。"""
    example = ROOT / ".env.example"
    try:
        text = example.read_text(encoding="utf-8") if example.is_file() else ""
        if key_env in text:
            return
        if "在线模型服务商" not in text:
            text = text.rstrip() + "\n\n# 在线模型服务商（用哪个填哪个）\n"
        text += "%s=\n" % key_env
        example.write_text(text, encoding="utf-8")
    except OSError:
        pass


def save_custom(entry: dict) -> None:
    """把自定义接口写进 config.local.json 的 custom_providers（去重）。"""
    data = read_json(LOCAL_CONFIG)
    if not isinstance(data, dict):
        data = {}
    data.setdefault("_说明", "本机专用覆盖，会盖在 config.json 上面。这个文件不会被打包带走。")

    items = data.get("custom_providers")
    if not isinstance(items, list):
        items = []
    cid = entry.get("id") or entry.get("base_url")
    items = [x for x in items
             if not (isinstance(x, dict) and (x.get("id") or x.get("base_url")) == cid)]
    items.append(entry)
    data["custom_providers"] = items

    with LOCAL_CONFIG.open("w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)
        fp.write("\n")


def ask_custom() -> int:
    """交互式添加一个自定义接口。返回 0 = 加好了，1 = 取消。"""
    print()
    print("  " + "-" * 58)
    print("  添加自定义接口（任何 OpenAI 兼容的 /v1/chat/completions）")
    print("  " + "-" * 58)
    print("  例：https://api.example.com/v1")
    print("      http://192.168.1.10:8080/v1")
    print("      https://your-proxy.com/openai/v1")
    print()

    def ask(prompt, default=""):
        hint = " [%s]" % default if default else ""
        try:
            val = input("  %s%s: " % (prompt, hint)).replace("\ufeff", "").strip()
        except (EOFError, KeyboardInterrupt):
            return None
        return val or default

    base = ask("接口地址（含 /v1）")
    if base is None:
        return 1
    if not base:
        print("  没填地址，已取消。")
        return 1
    base = base.rstrip("/")
    if not base.startswith(("http://", "https://")):
        print("  [错误] 地址要以 http:// 或 https:// 开头")
        return 1

    name = ask("给它起个名字", base.split("//")[-1].split("/")[0])
    if name is None:
        return 1

    model = ask("模型名（不确定就留空，会自动拉列表）")
    if model is None:
        return 1

    print()
    print("  密钥：填环境变量名（推荐），或直接留空表示不需要密钥")
    print("        例如 DEEPSEEK_API_KEY、MY_API_KEY")
    key_env = ask("密钥的环境变量名（可留空）")
    if key_env is None:
        return 1
    key_env = key_env.strip()

    # 先探一下通不通，顺便拿模型列表
    print()
    print("  正在探测 %s ..." % base)
    key = (os.getenv(key_env) or "").strip() if key_env else ""
    models = fetch_models(base, key)
    declared = [model] if model else []
    if models:
        print("  ✔ 连上了，发现 %d 个模型：%s"
              % (len(models), "、".join(m for m, _ in models[:6])))
    else:
        print("  ⚠ 没拉到模型列表（服务没开 / 需要密钥 / 地址不对）")
        print("    没关系，先把配置存下来，之后照样能选。")
        if not declared:
            manual = ask("手动填一个模型名")
            if manual is None:
                return 1
            if manual:
                declared = [manual]

    entry = {
        "id": "custom-" + name.lower().replace(" ", "-")[:24],
        "name": name,
        "base_url": base,
        "api_key_env": key_env or None,
        "models": [m for m, _ in models] if models else declared,
        "timeout": 120,
        "max_tokens": 2048,
    }
    save_custom(entry)
    if key_env:
        append_env_hint(key_env)

    print()
    print("  ✔ 已保存到 %s" % LOCAL_CONFIG.name)
    print("    名称      ：%s" % entry["name"])
    print("    接口      ：%s" % entry["base_url"])
    if key_env:
        print("    密钥变量  ：%s%s" % (key_env,
                                      "" if key else "   ← 还没填，记得在 .env 里加上"))
    print("    模型      ：%s" % ("、".join(entry["models"]) or "（稍后选）"))
    print()
    print("  再跑一次本程序，它就会出现在菜单里。")
    return 0


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def main() -> int:
    env_file = load_env_file()

    cur = current_choice()
    cur_model = cur.get("model") or ""
    cur_base = cur.get("base_url") or ""
    cur_model_path = cur.get("model_path") or ""
    cur_bundled_id = Path(cur_model_path).name if cur_model_path else ""

    print(LINE)
    print("  选择模型")
    print(LINE)

    print("  正在扫描本机 ...")
    services = discover_services()
    bundles = bundled_models()

    print("  正在检查在线服务商 ...")
    providers = discover_providers()
    custom = discover_custom()

    if services:
        print("  发现 %d 个在跑的本地推理服务：%s"
              % (len(services), "、".join(s[0] for s in services)))
    else:
        print("  没发现任何在跑的本地推理服务（Ollama 是不是没开？）")
    print("  自带 llama.cpp 的模型：%d 个" % len(bundles))
    if providers:
        print("  已配置密钥的在线服务商：%s"
              % "、".join(p[0]["name"] for p in providers))
    else:
        missing = [p for p in PROVIDERS if not (os.getenv(p["key_env"]) or "").strip()]
        print("  没有配任何在线服务商的密钥（在 .env 里填 %s 之类即可）"
              % missing[0]["key_env"] if missing else "")
    if custom:
        ready = sum(1 for _p, _m, st in custom if st == "ok")
        print("  自定义接口：%d 个（%d 个可用）" % (len(custom), ready))
    print()

    # ---------------- 组装选项 ----------------
    # ("bundled", 文件名或None, 说明)
    # ("service", (v1地址, 模型名), 说明)
    # ("provider", (provider dict, 模型名), 说明)
    options = []

    if bundles:
        for fname, size in bundles:
            tag = "   [当前]" if fname == cur_bundled_id else ""
            options.append(("bundled", fname,
                            "自带 llama.cpp · %-38s %s%s" % (fname, human(size), tag)))
    else:
        tag = "   [当前]" if not cur_model else ""
        options.append(("bundled", None,
                        "自带 llama.cpp（还没下载，首次启动会自动拉）%s" % tag))

    for name, v1base, models in services:
        options.append(("header", None, "%s（%s）" % (name, v1base.replace("/v1", ""))))
        for model_name, size in models:
            tag = "   [当前]" if (model_name == cur_model and v1base == cur_base) else ""
            options.append(("service", (v1base, model_name),
                            "%-34s %s%s" % (model_name, human(size), tag)))

    for prov, models in providers:
        options.append(("header", None,
                        "%s（%s）" % (prov["name"], prov["base"])))
        for model_name, _size in models:
            tag = "   [当前]" if (model_name == cur_model and prov["base"] == cur_base) else ""
            options.append(("provider", (prov, model_name),
                            "%-34s %s%s" % (model_name, " 在线 ", tag)))

    # 没配 key 的也列出来，标个"未配置"，方便用户知道怎么加
    for p in PROVIDERS:
        if any(p is x[0] for x in providers):
            continue
        options.append(("header", None,
                        "%s（%s）  —— 未配置，在 .env 里加 %s"
                        % (p["name"], p["base"], p["key_env"])))
        for model_name in p["models"]:
            options.append(("disabled", (p, model_name),
                            "%-34s 缺 %s" % (model_name, p["key_env"])))

    # ---------------- 自定义接口 ----------------
    if custom:
        options.append(("header", None, "自定义接口（config.local.json 里的 custom_providers）"))
        for prov, models, state in custom:
            if state == "missing":
                options.append(("header", None,
                                "%s（%s）  —— 未配置，在 .env 里加 %s"
                                % (prov["name"], prov["base"], prov["key_env"])))
                for model_name, _s in models:
                    options.append(("disabled", (prov, model_name),
                                    "%-34s 缺 %s" % (model_name, prov["key_env"])))
                continue
            options.append(("header", None, "%s（%s）" % (prov["name"], prov["base"])))
            for model_name, _size in models:
                tag = "   [当前]" if (model_name == cur_model and prov["base"] == cur_base) else ""
                options.append(("provider", (prov, model_name),
                                "%-34s %s%s" % (model_name, " 自定义", tag)))

    options.append(("header", None, "其它"))
    options.append(("addcustom", None, "＋ 添加自定义接口（填地址和模型名）"))

    # ---------------- 打印（分组标题不占序号）----------------
    numbers = {}          # 显示的序号 -> (kind, value, desc)
    n = 0
    for kind, value, desc in options:
        if kind == "header":
            print("  %s" % desc)
            continue
        if kind == "disabled":
            print("     %s" % desc)
            continue
        numbers[n] = (kind, value, desc)
        print("  %d) %s" % (n, desc))
        n += 1

    if n == 0:
        print()
        print("  [错误] 没有任何可选的模型。")
        return 1

    print()
    print("  提示：直接回车 = 不修改")
    print()

    try:
        raw = input("  请输入序号: ")
    except (EOFError, KeyboardInterrupt):
        print("\n  已取消。")
        return 1

    raw = (raw or "").replace("\ufeff", "").replace("\u200b", "").strip()
    if not raw:
        print("  什么都没改。")
        return 0

    if not raw.isdigit() or int(raw) not in numbers:
        print("  [错误] 序号超出范围：%s（可选 0-%d）" % (raw, n - 1))
        return 1

    kind, value, _desc = numbers[int(raw)]

    # ---------------- 应用 ----------------
    if kind == "addcustom":
        return ask_custom()

    if kind == "bundled":
        patch = {"base_url": "", "model": "", "autostart": True,
                 "timeout": None, "max_tokens": None,
                 "api_key": None, "api_key_env": None, "provider": None}
        if value:
            patch["model_path"] = str(MODELS_DIR / value)
            label = "自带 llama.cpp · %s" % value
        else:
            patch["model_path"] = None
            label = "自带 llama.cpp（首次启动自动下载模型）"
        write_local(patch)
        print()
        print("  ✔ 已切换：%s" % label)

    elif kind == "provider":
        prov, model_name = value
        write_local({
            "base_url": prov["base"],
            "model": model_name,
            "provider": prov["id"],
            "api_key_env": prov["key_env"],
            "api_key": None,              # key 不落配置文件
            "autostart": False,
            "model_path": None,
            "timeout": prov["timeout"],
            "max_tokens": prov["max_tokens"],
        })
        key = (os.getenv(prov["key_env"]) or "").strip() if prov["key_env"] else ""
        print()
        print("  ✔ 已切换：%s" % model_name)
        print("    服务商    ：%s" % prov["name"])
        print("    接口      ：%s" % prov["base"])
        if prov["key_env"]:
            print("    密钥来源  ：%s = %s" % (prov["key_env"], mask_key(key)))
        else:
            print("    密钥      ：不需要")
        print("    超时      ：%d 秒" % prov["timeout"])
        print("    max_tokens：%d" % prov["max_tokens"])
        print()
        if prov["key_env"]:
            print("    ⚠ 密钥只从环境变量 / .env 读，不会写进 config.local.json")

    else:
        v1base, model_name = value
        size = 0
        for _n, _b, models in services:
            for m, s in models:
                if m == model_name:
                    size = s
                    break
            if size:
                break

        # 按体积给个合理的超时和输出上限
        if size and size < 2 * 1024 ** 3:
            timeout, max_tokens = 120, 1024
        elif size and size < 5 * 1024 ** 3:
            timeout, max_tokens = 240, 2048
        else:
            timeout, max_tokens = 400, 2048

        write_local({
            "base_url": v1base,
            "model": model_name,
            "provider": None,
            "api_key_env": None,
            "api_key": None,
            "autostart": False,
            "model_path": None,
            "timeout": timeout,
            "max_tokens": max_tokens,
        })
        print()
        print("  ✔ 已切换：%s" % model_name)
        print("    接口      ：%s" % v1base)
        print("    超时      ：%d 秒" % timeout)
        print("    max_tokens：%d" % max_tokens)

    print()
    print("  " + "-" * 60)
    print("  重启机器人后生效：")
    if os.name == "posix":
        print("      ./start.sh")
    else:
        print("      双击 start.bat")
    print("  已写入：%s" % LOCAL_CONFIG.name)
    print("  " + "-" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
