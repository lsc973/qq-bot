# -*- coding: utf-8 -*-
"""端到端验证：群里发过消息（没 @ 机器人）的人，能不能被 /禁言 禁掉。

跑法：python _test_mute_spoken.py
"""
import asyncio
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "libs"))

import bot as botmod
import mute as mutemod
from botpy.message import GroupMessage

OK, BAD = [], []


def check(name, cond, extra=""):
    (OK if cond else BAD).append(name)
    print(("  OK   " if cond else "  FAIL ") + name + ("" if cond else " " + str(extra)))


ADMIN = "CB8A131007DA25729330DA8B327F432D"
GID = "GROUP_X"
M_A = "AAAAAAAA1111222233334444555566AA"
M_B = "BBBBBBBB1111222233334444555566BB"


def make_bot():
    b = botmod.WaitBot.__new__(botmod.WaitBot)
    b.cfg = {
        "group_full_message": {"enabled": True, "reply": False, "remember": True},
        "group_members": {"enabled": True},
        "commands": {"enabled": True, "prefixes": ["/", "#"], "admin_openids": [ADMIN]},
        "mute": {"enabled": True, "auto": True, "threshold": 6, "window_seconds": 60,
                 "duration_seconds": 600, "notice": True, "protect_admins": True,
                 "use_qq_api": False},
        "reply": "请稍等",
    }
    b.reply_text = "请稍等"
    b.last_error = None
    b.contacts = botmod.OrderedDict()
    b.mute = mutemod.MuteManager(b.cfg)
    b.nicks = botmod.NickBook({"enabled": True, "persist": False}, botmod.BASE_DIR)
    b.groups = botmod.GroupBook({"enabled": True, "persist": False}, botmod.BASE_DIR)
    b.commands = botmod.CommandRouter(b, b.cfg["commands"])
    b._seen_ids = botmod.OrderedDict()

    class FakeHandover:
        def matches(self, text):
            return False

        def feed(self, *a, **k):
            pass

        def active(self):
            return {}

        def remaining(self, key):
            return 0

    b.handover = FakeHandover()
    b._handover_tasks = set()
    b._scheduled = []
    b._schedule_event = lambda coro, name, *a: b._scheduled.append((name, a))

    class FakeApi:
        def __init__(self):
            self.calls = []

    b.api = FakeApi()
    return b


def group_msg(member, content, mid):
    return {"id": mid, "content": content, "group_openid": GID,
            "author": {"member_openid": member}}


async def main():
    print("\n[1] 群里两人各说几句（都没 @ 机器人）")
    b = make_bot()
    await b.on_group_message_create(group_msg(M_A, "今天吃什么", "MSG_1"))
    await b.on_group_message_create(group_msg(M_B, "我想吃火锅", "MSG_2"))
    await b.on_group_message_create(group_msg(M_A, "那走吧", "MSG_3"))

    items = b.mute.recent("group:" + GID)
    check("列表里有 2 个人", len(items) == 2, len(items))
    names = {i["key"]: i for i in items}
    check("M_A 在列表里", "group:%s:%s" % (GID, M_A) in names)
    check("M_B 在列表里", "group:%s:%s" % (GID, M_B) in names)
    check("M_A 计数 2 条", names["group:%s:%s" % (GID, M_A)]["count"] == 2)

    print("\n[2] 管理员在群里发 /禁言 看列表")
    text = await b.mute_command("group:%s:%s" % (GID, ADMIN), "")
    print("  ---- 回复 ----")
    for line in text.splitlines():
        print("   " + line)
    check("列出了 2 个序号", "1)" in text and "2)" in text, text)
    check("标注了发言条数", "发了" in text)

    print("\n[3] /禁言 1 600 真的禁掉")
    out = await b.mute_command("group:%s:%s" % (GID, ADMIN), "1 600")
    print("   " + out)
    check("回复说已处理", "已处理" in out, out)

    target = b.mute.resolve("group:%s:%s" % (GID, ADMIN), 1)
    check("序号 1 解析到了人", target is not None)
    left = b.mute.remaining(target["key"])
    check("禁言生效（剩 > 590 秒）", left > 590, left)
    check("禁言的是列表里第 1 个人", target["key"] in (("group:%s:%s" % (GID, M_A)),
                                                       ("group:%s:%s" % (GID, M_B))))

    print("\n[4] 被禁言的人再说话 → 机器人不理")
    victim = target["key"]
    victim_openid = victim.split(":")[2]
    before = len(b._scheduled)
    await b._reply_fixed(GroupMessage(b.api, "MSG_9",
                                      group_msg(victim_openid, "放我出来", "MSG_9")),
                         "QQ群")
    check("被禁言的人得不到回复", len(b._scheduled) == before, b._scheduled[before:])

    print("\n[5] /解禁 1")
    out = await b.unmute_command("group:%s:%s" % (GID, ADMIN), "1")
    print("   " + out)
    check("回复说已解除", "已解除" in out, out)
    check("禁言确实没了", b.mute.remaining(victim) == 0)

    print("\n[6] 单聊里也能禁言这个群的人（跨群）")
    b2 = make_bot()
    await b2.on_group_message_create(group_msg(M_A, "你好", "MSG_1"))
    await b2.on_group_message_create(group_msg(M_B, "在的", "MSG_2"))
    out = await b2.mute_command("c2c:" + ADMIN, "")
    print("  ---- 单聊里看到的列表 ----")
    for line in out.splitlines():
        print("   " + line)
    check("单聊里能看到群里的人", "群" in out and "1)" in out, out)
    out2 = await b2.mute_command("c2c:" + ADMIN, "1 600")
    check("单聊里能禁言成功", "已处理" in out2, out2)

    print("\n[7] 刷屏自动禁言仍然只对 @ 消息生效")
    b3 = make_bot()
    for i in range(20):
        await b3.on_group_message_create(group_msg(M_A, "刷屏%d" % i, "MSG_%d" % i))
    check("全量模式下刷 20 条不会被自动禁言",
          b3.mute.remaining("group:%s:%s" % (GID, M_A)) == 0)


asyncio.run(main())

print("\n" + "=" * 50)
print("通过 %d 项，失败 %d 项" % (len(OK), len(BAD)))
if BAD:
    for n in BAD:
        print("  失败：" + n)
    sys.exit(1)
