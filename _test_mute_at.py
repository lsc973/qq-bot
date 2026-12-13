# -*- coding: utf-8 -*-
"""禁言「还没说过话的人」—— @ 认人 + 直接报 openid。

背景：QQ 没有「查群成员列表」的接口（实测 /v2/groups/{gid}/members 返回
11253 应用无接口访问权限），所以没说过话的人只能从三个时机拿到 openid：
  1. 他自己进群（GROUP_MEMBER_ADD）
  2. 他自己说话（@ 机器人 / 群消息全量模式）
  3. 群里有人 @ 他（消息的 mentions 字段）← 这个脚本重点验证第 3 条
"""
import sys, os, asyncio, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "libs"))

import bot as botmod
import mute as mutemod
import commands as cmdmod
from botpy import message as bmsg

PASS = 0
FAIL = 0


def check(label, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[OK] %s" % label)
    else:
        FAIL += 1
        print("[FAIL] %s   %s" % (label, extra))


GID = "4C7B6F3478EE8DBCF8F10CBC12831D35"
ME = "CB8A131007DA25729330DA8B327F432D"
OTHER = "AABBCCDDEEFF00112233445566778899"
THIRD = "11223344556677889900AABBCCDDEEFF"


class FakeMention:
    def __init__(self, member_openid, username=""):
        self.member_openid = member_openid
        self.username = username


class FakeMsg:
    def __init__(self, content, mentions=None, gid=GID):
        self.id = "MSG_%d" % int(time.time() * 1000)
        self.content = content
        self.group_openid = gid
        self.mentions = mentions or []
        self.author = type("A", (), {"member_openid": ME, "username": "我"})()


def make_bot():
    b = botmod.WaitBot.__new__(botmod.WaitBot)
    cfg = botmod.load_config()
    b.cfg = cfg
    b.reply_text = "请稍等"
    b.mute = mutemod.MuteManager(dict(cfg["mute"], duration_seconds=600))
    b.nicks = botmod.NickBook({"enabled": True, "persist": False}, botmod.BASE_DIR)
    b.groups = botmod.GroupBook({"enabled": False}, botmod.BASE_DIR)
    b.contacts = botmod.OrderedDict()
    b.last_error = None
    b._seen_ids = botmod.OrderedDict()
    b._handover_tasks = set()
    b.commands = cmdmod.CommandRouter(b, {"commands": {"prefixes": ["/"], "admin_openids": []}})
    b.handover = type("H", (), {
        "matches": lambda self, t: False, "feed": lambda *a, **k: None,
        "active": lambda self: [], "remaining": lambda *a: 0,
    })()
    return b


# ==================================================================== #
print("=" * 68)
print("一、mentions 里的 openid + 昵称都能拿到")
print("=" * 68)

b = make_bot()
msg = FakeMsg("/禁言 600", mentions=[
    FakeMention(OTHER, "老王"),
    FakeMention(THIRD, "小李"),
])
n = b._learn_mentions(msg, "QQ群", GID)
check("@ 里认出 2 个人", n == 2, "got %r" % n)
check("老王进了进群名单", b.mute.known(GID, OTHER))
check("小李也进了", b.mute.known(GID, THIRD))
check("昵称簿也记了老王", b.nicks.get(OTHER) == "老王")
check("昵称簿也记了小李", b.nicks.get(THIRD) == "小李")

rows = b.mute.recent("group:" + GID)
names = [mutemod.short_who(r["who"]) for r in rows]
check("列表里能看到老王", "老王" in names, names)
check("列表里能看到小李", "小李" in names, names)
check("都没发过言", all(r["spoken"] is False for r in rows), rows)


# ==================================================================== #
print()
print("=" * 68)
print("二、/禁言 @某人 —— 不用管序号")
print("=" * 68)

b = make_bot()
calls = []


async def fake_do_mute(key, who, seconds, scene, gid, member):
    calls.append({"key": key, "who": who, "seconds": seconds, "member": member})
    b.mute.mute(key, who, seconds)
    return True, ""


b._do_mute = fake_do_mute
msg = FakeMsg("/禁言 600", mentions=[FakeMention(OTHER, "老王")])
out = asyncio.run(b.mute_command("group:%s:%s" % (GID, ME), "600",
                                mentions=msg.mentions))
check("真的调了禁言", len(calls) == 1, calls)
check("禁的是老王", calls and calls[0]["member"] == OTHER, calls)
check("600 秒", calls and calls[0]["seconds"] == 600.0, calls)
check("回复里有老王", "老王" in out, out)
check("回复说已生效", "已生效" in out, out)
check("mute 里老王被禁言", b.mute.remaining("group:%s:%s" % (GID, OTHER)) > 590)


# ==================================================================== #
print()
print("=" * 68)
print("三、/禁言 <openid> —— 直接报 openid")
print("=" * 68)

b = make_bot()
calls = []
b._do_mute = fake_do_mute
out = asyncio.run(b.mute_command("group:%s:%s" % (GID, ME), "%s 300" % OTHER))
check("调了禁言", len(calls) == 1, calls)
check("禁的是这个 openid", calls and calls[0]["member"] == OTHER, calls)
check("300 秒", calls and calls[0]["seconds"] == 300.0, calls)
check("回复里有 openid 前缀", OTHER[:8] in out, out)
check("mute 生效", b.mute.remaining("group:%s:%s" % (GID, OTHER)) > 290)


# ==================================================================== #
print()
print("=" * 68)
print("四、单聊里直接报 openid 要给出提示（不知道是哪个群）")
print("=" * 68)

b = make_bot()
calls = []
b._do_mute = fake_do_mute
out = asyncio.run(b.mute_command("c2c:%s" % ME, "%s 300" % OTHER))
check("没调禁言", len(calls) == 0, calls)
check("提示去群里 @", "群里" in out or "@" in out, out)


# ==================================================================== #
print()
print("=" * 68)
print("五、序号用法没被破坏（回归）")
print("=" * 68)

b = make_bot()
calls = []
b._do_mute = fake_do_mute
b.mute.note("group:%s:%s" % (GID, OTHER), "群 %s | 老王" % GID)
b.mute.note("group:%s:%s" % (GID, THIRD), "群 %s | 小李" % GID)
asyncio.run(b.mute_command("group:%s:%s" % (GID, ME), ""))   # 先锁快照
out = asyncio.run(b.mute_command("group:%s:%s" % (GID, ME), "1 120"))
check("序号 1 能禁", len(calls) == 1, calls)
check("120 秒", calls and calls[0]["seconds"] == 120.0, calls)
check("序号用法没崩", "序号" not in out or "已处理" in out or "生效" in out, out)


# ==================================================================== #
print()
print("=" * 68)
print("六、@ 认人之后能按序号禁言")
print("=" * 68)

b = make_bot()
calls = []
b._do_mute = fake_do_mute
b._learn_mentions(FakeMsg("hi", mentions=[FakeMention(OTHER, "老王")]), "QQ群", GID)
listing = asyncio.run(b.mute_command("group:%s:%s" % (GID, ME), ""))
check("列表里有老王", "老王" in listing, listing)
check("标了没发过言", "没发过言" in listing, listing)
out = asyncio.run(b.mute_command("group:%s:%s" % (GID, ME), "1 600"))
check("按序号 1 能禁", len(calls) == 1, calls)
check("禁的是老王", calls and calls[0]["member"] == OTHER, calls)


# ==================================================================== #
print()
print("=" * 68)
print("七、重复 @ 同一个人不会重复计数")
print("=" * 68)

b = make_bot()
msg = FakeMsg("hi", mentions=[FakeMention(OTHER, "老王")])
n1 = b._learn_mentions(msg, "QQ群", GID)
n2 = b._learn_mentions(msg, "QQ群", GID)
check("第一次是新面孔", n1 == 1, n1)
check("第二次不是", n2 == 0, n2)
check("名单里还是 1 个人", len(b.mute.recent("group:" + GID)) == 1)


# ==================================================================== #
print()
print("=" * 68)
print("八、@ 里没有 member_openid 时安全跳过")
print("=" * 68)

b = make_bot()
n = b._learn_mentions(FakeMsg("hi", mentions=[FakeMention("", "空")]), "QQ群", GID)
check("空 openid 不记", n == 0, n)
n = b._learn_mentions(FakeMsg("hi", mentions=None), "QQ群", GID)
check("没有 mentions 不炸", n == 0, n)
n = b._learn_mentions(FakeMsg("hi", mentions=[FakeMention(OTHER)]), "QQ群", "")
check("没有群 openid 不记", n == 0, n)
n = b._learn_mentions(FakeMsg("hi", mentions=[FakeMention(OTHER)]), "QQ单聊", GID)
check("单聊不记", n == 0, n)


# ==================================================================== #
print()
print("=" * 68)
print("九、没有昵称时仍能禁言（只有 openid）")
print("=" * 68)

b = make_bot()
calls = []
b._do_mute = fake_do_mute
b._learn_mentions(FakeMsg("hi", mentions=[FakeMention(OTHER)]), "QQ群", GID)
asyncio.run(b.mute_command("group:%s:%s" % (GID, ME), ""))   # 先锁快照
out = asyncio.run(b.mute_command("group:%s:%s" % (GID, ME), "1 60"))
check("没昵称也能禁", len(calls) == 1, calls)
check("用 openid 前缀称呼", OTHER[:8] in out or "成员" in out, out)


# ==================================================================== #
print()
print("=" * 68)
print("十、mute.learn / known 接口")
print("=" * 68)

mm = mutemod.MuteManager({"enabled": True, "persist": False})
check("learn 新面孔返回 True", mm.learn(GID, OTHER, name="老王") is True)
check("再 learn 返回 False", mm.learn(GID, OTHER, name="老王") is False)
check("known 认得", mm.known(GID, OTHER) is True)
check("known 不认得别人", mm.known(GID, THIRD) is False)
check("说过话的也算 known", (mm.note("group:%s:%s" % (GID, THIRD), "小李"),
                            mm.known(GID, THIRD))[1] is True)
check("空参数不记", mm.learn("", OTHER) is False)
check("空 openid 不记", mm.learn(GID, "") is False)
check("joined 是 learn 的别名", mm.joined(GID, "DEADBEEF" * 4, name="阿三") is None)


# ==================================================================== #
print()
print("=" * 68)
print("十一、@ 的人说过话后就从「进群名单」挪走")
print("=" * 68)

b = make_bot()
b._learn_mentions(FakeMsg("hi", mentions=[FakeMention(OTHER, "老王")]), "QQ群", GID)
check("先在进群名单", len(b.mute.joined_list("group:" + GID)) == 1)
b.mute.note("group:%s:%s" % (GID, OTHER), "群 %s | 老王" % GID)
check("说话后从进群名单移除", len(b.mute.joined_list("group:" + GID)) == 0)
check("但还在最近名单", len(b.mute.recent("group:" + GID)) == 1)


# ==================================================================== #
print()
print("=" * 68)
print("十二、回复文案检查")
print("=" * 68)

b = make_bot()
calls = []
b._do_mute = fake_do_mute
msg = FakeMsg("/禁言 600", mentions=[FakeMention(OTHER, "老王"), FakeMention(THIRD, "小李")])
out = asyncio.run(b.mute_command("group:%s:%s" % (GID, ME), "600",
                                mentions=msg.mentions))
check("说了处理 2 人", "2 人" in out, out)
check("两个人都在回复里", "老王" in out and "小李" in out, out)
check("说了 10 分钟", "10" in out, out)
check("两处禁言都生效", len(calls) == 2, calls)


print()
print("=" * 68)
print("结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
print("=" * 68)
sys.exit(1 if FAIL else 0)
