# -*- coding: utf-8 -*-
"""验证 bot.py 的发送路径：失败会输出人话，并且优先走被动回复。

不启动机器人、不连 QQ。跑：python _test_send_errors.py
"""
import asyncio
import io
import logging
import sys
import time
from collections import OrderedDict

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

logging.basicConfig(level=logging.CRITICAL)   # 安静点，只看我们自己打印的
logging.getLogger("botpy").propagate = False

from bot import WaitBot                        # noqa: E402

RAW = (
    "[botpy] 接口请求异常，请求连接: "
    "https://api.sgroup.qq.com/v2/groups/4C7B6F3478EE8DBCF8F10CBC12831D35/messages, "
    "错误代码: 400, 返回内容: {'message': '主动消息失败, 无权限', "
    "'code': 40034105, 'err_code': 40034105, "
    "'trace_id': '83dd706548222d753718483a29d3f63c'}, "
    "trace_id:83dd706548222d753718483a29d3f63c"
)


class FakeApi:
    """假装是 botpy 的 api。fail=True 时打一行 botpy 日志再抛异常。"""

    def __init__(self, fail=True):
        self.calls = []
        self.fail = fail

    async def post_group_message(self, **kw):
        self.calls.append(("group", kw))
        if self.fail:
            logging.getLogger("botpy").error(RAW)
            raise RuntimeError("主动消息失败, 无权限")
        return {"id": "OK"}

    async def post_c2c_message(self, **kw):
        self.calls.append(("c2c", kw))
        if self.fail:
            logging.getLogger("botpy").error(RAW)
            raise RuntimeError("主动消息失败, 无权限")
        return {"id": "OK"}


class FakeMessage:
    def __init__(self):
        self.replies = []
        self.id = "MSG1"

    async def reply(self, content, msg_seq=1):
        logging.getLogger("botpy").error(RAW)
        raise RuntimeError("主动消息失败, 无权限")


ok = 0
fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  [OK] %s" % name)
    else:
        fail += 1
        print("  [FAIL] %s %s" % (name, extra))


def make_bot(api=None):
    bot = WaitBot.__new__(WaitBot)
    bot.api = api or FakeApi(fail=False)
    bot.last_error = None
    bot.cfg = {}
    bot.reply_text = "请稍等"
    from rate_limit import RateLimiter
    bot.send_limiter = RateLimiter(1000, 1)
    bot.send_wait_timeout = 5
    bot.contacts = OrderedDict()
    bot.handover = type("H", (), {"feed": lambda *a, **k: None})()
    return bot


GKEY = "group:4C7B6F3478EE8DBCF8F10CBC12831D35:ME"
CKEY = "c2c:ABCDEF"


async def main():
    print("=== 1. 群聊没有 msg_id -> 退回主动消息 ===")
    bot = make_bot()
    okk, err = await bot.push_message(GKEY, "测试")
    print("  返回：%r %r" % (okk, err))
    print("  调用：%r" % (bot.api.calls,))
    check("真的发了请求", len(bot.api.calls) == 1, repr(bot.api.calls))
    kw = bot.api.calls[0][1]
    check("没带 msg_id", not kw.get("msg_id"), repr(kw.get("msg_id")))
    check("群 openid 对", kw.get("group_openid") == GKEY.split(":")[1], repr(kw))
    check("没记录错误", bot.last_error is None, repr(bot.last_error))

    print()
    print("=== 2. 单聊没有 msg_id -> 同样退回主动消息 ===")
    bot = make_bot()
    okk2, err2 = await bot.push_message(CKEY, "测试")
    print("  返回：%r %r" % (okk2, err2))
    check("真的发了请求", len(bot.api.calls) == 1, repr(bot.api.calls))
    kw2 = bot.api.calls[0][1]
    check("没带 msg_id", not kw2.get("msg_id"))
    check("openid 对", kw2.get("openid") == "ABCDEF", repr(kw2))

    print()
    print("=== 2b. 主动消息被平台拒绝 -> 翻成人话 ===")
    bot = make_bot(FakeApi(fail=True))
    okk2b, err2b = await bot.push_message(GKEY, "测试")
    print(err2b)
    print()
    check("返回失败", okk2b is False)
    check("说清是群里开关", "机器人主动在群内发言" in err2b, repr(err2b[:80]))
    check("给了频控数字", "60/qpm" in err2b)
    check("last_error 已记录", bot.last_error is not None)
    check("last_error 有 detail", "机器人主动在群内发言" in (bot.last_error or {}).get("detail", ""))

    print()
    print("=== 3. 被动回复失败（_send）===")
    bot = make_bot()
    msg = FakeMessage()
    await bot._send(msg, "QQ群", "成员 xxx", "请稍等", key="")
    check("last_error 已记录", bot.last_error is not None)
    check("action 是回复", (bot.last_error or {}).get("action") == "回复")
    print("  last_error.detail 前两行：")
    for ln in (bot.last_error or {}).get("detail", "").splitlines()[:2]:
        print("    %s" % ln)

    # ------------------------------------------------------------------ #
    # 下面测被动回复优先
    # ------------------------------------------------------------------ #
    print()
    print("=== 4. 5 分钟内有消息 -> 走被动回复，不占主动额度 ===")
    bot = make_bot(FakeApi(fail=False))
    bot.remember_contact(GKEY, "QQ群", "成员 ME", "MSG_AAA")
    okk3, err3 = await bot.push_message(GKEY, "你好")
    print("  返回：%r %r" % (okk3, err3))
    kw = bot.api.calls[0][1]
    print("  发出的参数：msg_id=%r msg_seq=%r" % (kw.get("msg_id"), kw.get("msg_seq")))
    check("发送成功", okk3 is True)
    check("带了 msg_id", kw.get("msg_id") == "MSG_AAA")
    check("msg_seq=1", kw.get("msg_seq") == 1)

    print()
    print("=== 5. 连发 5 次，msg_seq 递增到 5 后退回主动消息 ===")
    seqs = []
    for _ in range(6):
        bot.api.calls.clear()
        await bot.push_message(GKEY, "x")
        if bot.api.calls:
            kw = bot.api.calls[0][1]
            seqs.append(kw.get("msg_seq") if kw.get("msg_id") else None)
        else:
            seqs.append("none")
    print("  依次用的 seq：%r" % (seqs,))
    check("前 4 次走被动回复（seq 上限 5，测试 4 已用掉 1）",
          seqs[:4] == [2, 3, 4, 5], repr(seqs))
    check("用满 5 次后退回主动消息（msg_id 为 None）",
          seqs[4:] == [None, None], repr(seqs))

    print()
    print("=== 6. 过了 5 分钟窗口 -> 退回主动消息 ===")
    bot = make_bot(FakeApi(fail=False))
    bot.remember_contact(GKEY, "QQ群", "成员 ME", "MSG_BBB")
    bot.contacts[GKEY]["msg_ts"] = time.time() - 301      # 假装 301 秒前
    okk6, err6 = await bot.push_message(GKEY, "x")
    check("发送成功", okk6 is True, repr(err6))
    check("发了请求", len(bot.api.calls) == 1, repr(bot.api.calls))
    kw6 = bot.api.calls[0][1]
    check("没带 msg_id（走主动消息）", not kw6.get("msg_id"), repr(kw6.get("msg_id")))

    print()
    print("=== 7. 单聊窗口是 60 分钟（比群聊长）===")
    bot = make_bot(FakeApi(fail=False))
    bot.remember_contact(CKEY, "QQ单聊", "成员 AB", "MSG_CCC")
    bot.contacts[CKEY]["msg_ts"] = time.time() - 301      # 301 秒：群聊已超，单聊没超
    await bot.push_message(CKEY, "x")
    kw = bot.api.calls[0][1]
    check("301 秒后单聊仍走被动回复", kw.get("msg_id") == "MSG_CCC", repr(kw.get("msg_id")))
    bot.contacts[CKEY]["msg_ts"] = time.time() - 3601     # 超过 60 分钟
    bot.api.calls.clear()
    okk7, _ = await bot.push_message(CKEY, "x")
    check("超过 60 分钟退回主动消息",
          okk7 is True and len(bot.api.calls) == 1 and not bot.api.calls[0][1].get("msg_id"))

    print()
    print("=== 8. _send 成功会占掉一个 msg_seq ===")
    bot = make_bot(FakeApi(fail=False))
    bot.remember_contact(GKEY, "QQ群", "成员 ME", "MSG_DDD")

    class OkMessage:
        id = "MSG_DDD"

        async def reply(self, content, msg_seq=1):
            return {"id": "OK"}

    await bot._send(OkMessage(), "QQ群", "成员 ME", "请稍等", key=GKEY)
    check("_send 之后 msg_seq 记到 1", bot.contacts[GKEY]["msg_seq"] == 1)
    await bot.push_message(GKEY, "x")
    kw = bot.api.calls[0][1]
    check("控制台接着用 seq=2", kw.get("msg_seq") == 2, repr(kw.get("msg_seq")))

    print()
    print("=== 9. 没有记过消息的会话 -> 退回主动消息 ===")
    bot = make_bot(FakeApi(fail=False))
    okk9, err9 = await bot.push_message("group:NEVER:ME", "x")
    check("发送成功", okk9 is True, repr(err9))
    check("发了请求", len(bot.api.calls) == 1, repr(bot.api.calls))
    check("没带 msg_id", not bot.api.calls[0][1].get("msg_id"))

    print()
    print("通过 %d 项，失败 %d 项" % (ok, fail))
    return 1 if fail else 0


sys.exit(asyncio.run(main()))
