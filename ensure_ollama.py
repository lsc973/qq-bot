# -*- coding: utf-8 -*-
"""启动前的 Ollama 检查：没在跑就执行 ollama serve。

start.bat / start.sh 在跑 bot.py 之前先调这个，好处是能在控制台窗口里
直接看到「Ollama 没起来 → 正在启动 → 起来了」，而不是等机器人连上 QQ
之后才在日志里发现。

本身是幂等的：Ollama 已经在跑就什么也不做，直接退出。
退出码 0 = 可以继续启动机器人（不管 Ollama 有没有起来，机器人都会跑，
         只是模型不可用时会回退固定回复）。
"""

import asyncio
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from bot import load_config          # noqa: E402
from local_llm import (              # noqa: E402
    LocalModel,
    _looks_like_ollama,
    find_ollama_exe,
)


async def main() -> int:
    cfg = load_config()
    lm = cfg.get("local_model") or {}

    if not lm.get("enabled"):
        return 0
    if not lm.get("auto_ollama", True):
        return 0

    base = str(lm.get("base_url") or "").rstrip("/")
    if not _looks_like_ollama(base):
        # 地址留空（自动探测）或者指向别的服务，交给 bot.py 自己处理
        return 0

    model = LocalModel(lm)
    try:
        ids = await model.list_models(base)
        print("  Ollama 已经在跑（%s），模型 %d 个" % (base, len(ids)))
        return 0
    except Exception:
        pass
    finally:
        # 不管走哪条路，自己的连接池都要关掉，否则 aiohttp 会警告
        await model.close(keep_ollama=True)

    exe = find_ollama_exe()
    if not exe:
        print("  Ollama 没在跑，也没找到 ollama 可执行文件。")
        print("  装好之后它会自动启动；或者手动执行： ollama serve")
        print("  （机器人照样会启动，只是模型不可用时回退固定回复）")
        await model.close(keep_ollama=True)
        return 0

    print("  Ollama 没在跑，正在执行 ollama serve ...")
    print("  可执行文件：%s" % exe)
    try:
        ok = await model._spawn_ollama(base, detach=True)
    finally:
        # 脱钩的那个 Ollama 留着给 bot.py 用，只关自己的连接池
        await model.close(keep_ollama=True)
    if ok:
        print("  Ollama 已启动。")
    else:
        print("  Ollama 没起来，详情见 logs/ollama.log")
        print("  （机器人照样会启动，只是模型不可用时回退固定回复）")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
