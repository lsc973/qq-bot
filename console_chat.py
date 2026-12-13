# -*- coding: utf-8 -*-
"""本地控制台：不连 QQ，直接在终端里跟机器人对话。

用途：
  * 调提示词 / 试模型效果，不用真的在 QQ 里发消息
  * 验证指令（/状态 /概率 /模型 /禁言 …）是否正常
  * 检查限速、记忆、转人工这些逻辑

它复用真实的 WaitBot 和 _reply_fixed()，只是把「QQ 消息对象」换成假的，
所以行为和线上完全一致（除了不真的发到 QQ）。

用法：
    python console_chat.py                 单聊模式（默认）
    python console_chat.py --scene group   模拟群聊
    python console_chat.py --user U123     指定自己的 openid

启动后可用的本地命令：
    /quit 或 /exit   退出
    /clear           清空本地屏幕
    （其余以 / 开头的都交给机器人，跟 QQ 里一样）
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
LIBS = ROOT / "libs"
if LIBS.is_dir():
    sys.path.insert(0, str(LIBS))

import bot as botmod


class FakeAuthor:
    """假作者。同时给 member_openid / user_openid，群聊单聊都能用。"""

    def __init__(self, uid: str):
        self.id = uid
        self.user_openid = uid
        self.member_openid = uid
        self.username = uid


class FakeMessage:
    """假消息对象。只需要 _reply_fixed 用到的那些字段。"""

    _seq = 0

    def __init__(self, content: str, uid: str, group: str = ""):
        FakeMessage._seq += 1
        self.id = "console-%d" % FakeMessage._seq
        self.content = content
        self.group_openid = group
        self.author = FakeAuthor(uid)
        self.replies = []

    async def reply(self, content=None, **kwargs):
        self.replies.append(content)
        return {"id": "fake-%d" % FakeMessage._seq}


class ConsoleInput:
    """把 input() 丢到线程里，免得阻塞事件循环。"""

    @staticmethod
    async def read(prompt: str) -> str:
        loop = asyncio.get_running_loop()
        try:
            raw = await loop.run_in_executor(None, input, prompt)
        except (EOFError, KeyboardInterrupt):
            return ""
        # 管道喂输入时可能带 BOM / 零宽字符，清掉
        return (raw or "").replace("\ufeff", "").replace("\u200b", "")


def banner(cfg: dict, scene: str, uid: str, group: str) -> None:
    lm = cfg.get("local_model") or {}
    line = "=" * 66
    print(line)
    print("  本地控制台 —— 不连 QQ，直接和机器人对话")
    print(line)
    print("  场景      : %s" % scene)
    print("  我的 openid: %s" % uid)
    if group:
        print("  群 openid  : %s" % group)
    print("  模型      : %s" % (lm.get("model") or "(自动探测)"))
    print("  接口      : %s" % (lm.get("base_url") or "(自动探测)"))
    print("  命中概率  : %.0f%%" % float(lm.get("probability_percent") or 0))
    print()
    print("  直接打字就是「发消息」。本地命令：")
    print("    /quit 退出      /clear 清屏")
    print("  其余 / 开头的会交给机器人（/状态 /概率 /模型 /禁言 …）")
    print(line)
    print()


async def run(args) -> int:
    cfg = botmod.load_config()

    # 命令行参数覆盖配置，方便临时试
    if args.probability is not None:
        cfg["local_model"]["probability_percent"] = args.probability
    if args.model:
        cfg["local_model"]["model"] = args.model
    if args.base_url:
        cfg["local_model"]["base_url"] = args.base_url

    scene = "QQ群" if args.scene == "group" else "QQ单聊"

    # 默认用白名单里的第一个 openid，这样 /状态 /概率 这些指令能直接用。
    # 想模拟"普通用户"就加 --user SOMEONE_ELSE
    admins = (cfg.get("commands") or {}).get("admin_openids") or []
    default_uid = admins[0] if admins else "CONSOLE_USER"
    uid = args.user or default_uid
    group = args.group or ("CONSOLE_GROUP" if scene == "QQ群" else "")

    # 控制台自己的日志级别：默认安静（WARNING），-v 才跟着 config 走
    level = logging_level(cfg, args.verbose)
    botmod.setup_logging(level, cfg.get("color", True), log_file=args.log_file)
    banner(cfg, scene, uid, group)

    client = botmod.WaitBot(
        cfg=cfg,
        intents=botmod.build_intents(cfg["intents"]),
        is_sandbox=True,
        timeout=10,
        log_level=logging_level(cfg, args.verbose),
        ext_handlers=False,
    )

    # 直接调 detect() 而不是 on_ready()，避免去连网关
    print("  正在探测模型服务 ...")
    ok = await client.model.detect()
    if ok and client.model.ready:
        print("  ✔ 模型就绪：%s @ %s" % (client.model.model, client.model.base_url))
    else:
        print("  ⚠ 模型没就绪，命中的消息会回退成「%s」" % client.reply_text)
    print()

    try:
        while True:
            text = await ConsoleInput.read("你 > ")
            text = (text or "").strip()

            if not text:
                continue
            if text in ("/quit", "/exit", "/q"):
                print("  再见。")
                break
            if text == "/clear":
                print("\033[2J\033[H", end="")
                banner(cfg, scene, uid, group)
                continue

            msg = FakeMessage(text, uid, group)
            started = time.monotonic()
            before = getattr(client, "last_error", None)

            await client._reply_fixed(msg, scene)

            elapsed = time.monotonic() - started
            if msg.replies:
                for reply in msg.replies:
                    print()
                    print("机器人 > %s" % reply)
                print("         （%.1f 秒）" % elapsed)
            else:
                print("         （没有回复 —— 可能被限速/冷却/静音挡掉了，看上面的日志）")

            # 发送失败时把 QQ 的报错翻成人话打出来
            err = getattr(client, "last_error", None)
            if err and err is not before:
                print()
                for ln in str(err.get("detail", "")).splitlines():
                    print("     %s" % ln)
            print()

    finally:
        await client.close()

    return 0


def logging_level(cfg: dict, verbose: bool = False) -> int:
    import logging
    if verbose:
        name = str(cfg.get("log_level") or "INFO").upper()
        return getattr(logging, name, logging.INFO)
    # 默认安静：控制台里只留 WARNING 以上，回复靠 "机器人 > " 显示
    return logging.WARNING


def main() -> int:
    ap = argparse.ArgumentParser(
        description="本地控制台：不连 QQ，直接和机器人对话",
    )
    ap.add_argument("--scene", choices=["c2c", "group"], default="c2c",
                    help="模拟单聊(c2c，默认) 还是群聊(group)")
    ap.add_argument("--user", default="", help="自己的 openid（默认 CONSOLE_USER）")
    ap.add_argument("--group", default="", help="群 openid（群聊模式用）")
    ap.add_argument("--model", default="", help="临时指定模型名")
    ap.add_argument("--base-url", default="", help="临时指定接口地址")
    ap.add_argument("--probability", type=float, default=None,
                    help="临时指定命中概率（0-100）")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="显示完整日志（默认只显示警告和错误，避免刷屏）")
    ap.add_argument("--log-file", action="store_true",
                    help="同时写 logs/bot.log（默认不写，免得调试内容混进正式日志）")
    args = ap.parse_args()

    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\n  已退出。")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
