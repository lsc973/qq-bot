# -*- coding: utf-8 -*-
"""群成员事件测试：进群时抓 openid，能不能真的记下来、能不能被 /禁言 用上。"""
import asyncio
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "libs"))

import botpy
from mute import MuteManager, group_key, scope_of

PASS = 0
FAIL = 0


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ %s" % name)
    else:
        FAIL += 1
        print("  ✗ %s  %s" % (name, extra))


def eq(name, got, want):
    ok(name, got == want, "得到 %r，期望 %r" % (got, want))


# --------------------------------------------------------------------------- #
print("\n=== 1. intent 位 1<<24 ===")
import bot as botmod

intents = botmod.build_intents(["public_messages", "group_member_event"])
ok("1<<24 已置位", (intents.value & (1 << 24)) == (1 << 24), hex(intents.value))
ok("public_messages 也在", (intents.value & 0x2000000) == 0x2000000, hex(intents.value))
eq("1<<24 就是 16777216", 1 << 24, 16777216)

intents2 = botmod.build_intents(["public_messages"])
ok("不写就不加这个位", (intents2.value & (1 << 24)) == 0, hex(intents2.value))

intents3 = botmod.build_intents(["group_member_events"])
ok("复数写法也认", (intents3.value & (1 << 24)) == (1 << 24), hex(intents3.value))

# --------------------------------------------------------------------------- #
print("\n=== 2. config 会自动加 intent ===")
cfg = botmod.load_config()
ok("group_members.enabled 默认开", cfg["group_members"]["enabled"] is True)
ok("intents 里自动出现 group_member_event",
   "group_member_event" in cfg["intents"], cfg["intents"])
ok("原有 intents 没被冲掉",
   "public_messages" in cfg["intents"] and "public_guild_messages" in cfg["intents"],
   cfg["intents"])

# --------------------------------------------------------------------------- #
print("\n=== 3. MuteManager.joined / left ===")
m = MuteManager({})
m.joined("G1", "M_ALICE")
m.joined("G1", "M_BOB")
rows = m.joined_list(scope_of(group_key("G1", "M_ALICE")))
eq("记下 2 个人", len(rows), 2)
ok("都是未发言", all(r["spoken"] is False for r in rows))
ok("key 拼对了", rows[0]["key"] in ("group:G1:M_ALICE", "group:G1:M_BOB"), rows[0]["key"])

eq("退群删掉 1 个", m.left("G1", "M_ALICE"), True)
eq("重复退群返回 False", m.left("G1", "M_ALICE"), False)
eq("只剩 1 个", len(m.joined_list("group:G1")), 1)

m.joined("", "X")
m.joined("G1", "")
eq("空参数不记录", len(m.joined_list("group:G1")), 1)

# --------------------------------------------------------------------------- #
print("\n=== 4. 说过话的人从「刚进群」挪到「最近发言」 ===")
m2 = MuteManager({})
m2.joined("G2", "M_CAROL")
eq("先在进群名单", len(m2.joined_list("group:G2")), 1)
eq("最近名单里也看得到（带未发言标记）", len(m2.recent("group:G2")), 1)
ok("标记为未发言", m2.recent("group:G2")[0]["spoken"] is False)

m2.note(group_key("G2", "M_CAROL"), "群 G2 | 成员 M_CAROL")
eq("说完话后进群名单空了", len(m2.joined_list("group:G2")), 0)
rows = m2.recent("group:G2")
eq("最近名单里还有 1 个", len(rows), 1)
ok("标记为已发言", rows[0]["spoken"] is True)
eq("计数为 1", rows[0]["count"], 1)
ok("不重复出现", len(rows) == 1, rows)

# --------------------------------------------------------------------------- #
print("\n=== 5. 跨群列表（单聊里管别的群）===")
m3 = MuteManager({})
m3.joined("GA", "M_X")
m3.joined("GB", "M_Y")
m3.note(group_key("GA", "M_Z"), "群 GA | 成员 M_Z")
flat = m3.recent_all()
eq("3 个人都出现", len(flat), 3)
ok("有未发言的", any(r["spoken"] is False for r in flat))
ok("有已发言的", any(r["spoken"] is True for r in flat))
ok("序号从 1 连续", [r["index"] for r in flat] == [1, 2, 3], [r["index"] for r in flat])

# --------------------------------------------------------------------------- #
print("\n=== 6. 进群的人能被禁言 ===")
m4 = MuteManager({})
m4.joined("GC", "M_NEW")
items = m4.snapshot("c2c:ADMIN", m4.recent_all())
eq("列表里有 1 个", len(items), 1)
target = m4.resolve("c2c:ADMIN", 1)
ok("能解析到", target is not None)
eq("key 对", target["key"], "group:GC:M_NEW")
m4.mute(target["key"], target["who"], 600)
ok("真的禁言了", m4.remaining("group:GC:M_NEW") > 590)
eq("active 里能看到", len(m4.active()), 1)
eq("active 里的 who 不为空", m4.active()[0]["who"] != "", True)

# --------------------------------------------------------------------------- #
print("\n=== 7. 上限与淘汰 ===")
m5 = MuteManager({})
for i in range(60):
    m5.joined("GD", "M%03d" % i)
eq("默认最多留 50 个", len(m5.joined_list("group:GD")), 50)
ok("留的是最后进的", "M059" in m5.joined_list("group:GD")[0]["key"], m5.joined_list("group:GD")[0]["key"])

st = m5.stats()
eq("stats 有 joined_scopes", st["joined_scopes"], 1)
eq("stats 有 joined_total", st["joined_total"], 50)

# --------------------------------------------------------------------------- #
print("\n=== 8. 事件派发（模拟 botpy 收到 GROUP_MEMBER_ADD）===")
captured = []


class FakeBot(botmod.WaitBot):
    def __init__(self):
        self.cfg = {
            "group_members": {"enabled": True},
            "group_full_message": {"enabled": False},
            "nicks": {"enabled": True, "persist": False},
        }
        self._connection = type("C", (), {"state": type("S", (), {"parsers": {}})()})()
        self.mute = MuteManager({})
        self.nicks = botmod.NickBook({"persist": False}, botmod.BASE_DIR)
        self.groups = botmod.GroupBook({"persist": False}, botmod.BASE_DIR)

    def _schedule_event(self, coro, name, *args, **kwargs):
        captured.append((name, args))
        loop = asyncio.get_running_loop()
        return loop.create_task(coro(*args, **kwargs))


async def run_dispatch():
    b = FakeBot()
    ok("hook 成功", b._hook_extra_events() is True)
    parsers = b._connection.state.parsers
    ok("注册了 group_member_add", "group_member_add" in parsers)
    ok("注册了 group_member_remove", "group_member_remove" in parsers)

    # 模拟网关送来一个 GROUP_MEMBER_ADD
    parsers["group_member_add"]({
        "t": "GROUP_MEMBER_ADD",
        "d": {"timestamp": 1784276757, "group_openid": "GID_AAA", "member_openid": "MID_BBB"},
    })
    await asyncio.sleep(0.05)
    eq("派发到 on_group_member_add", captured[0][0], "on_group_member_add")
    eq("openid 记进 mute 了", len(b.mute.joined_list("group:GID_AAA")), 1)
    eq("key 正确", b.mute.joined_list("group:GID_AAA")[0]["key"], "group:GID_AAA:MID_BBB")

    # 退群
    parsers["group_member_remove"]({
        "t": "GROUP_MEMBER_REMOVE",
        "d": {"timestamp": 1784276759, "group_openid": "GID_AAA", "member_openid": "MID_BBB"},
    })
    await asyncio.sleep(0.05)
    eq("派发到 on_group_member_remove", captured[1][0], "on_group_member_remove")
    eq("退群后名单空了", len(b.mute.joined_list("group:GID_AAA")), 0)

    # 脏数据不能炸
    parsers["group_member_add"]({"d": None})
    parsers["group_member_add"]({})
    await asyncio.sleep(0.05)
    ok("空 payload 不抛异常", True)

    # 没 connection 时要能优雅返回 False
    b2 = FakeBot()
    b2._connection = None
    eq("没有 connection 时返回 False", b2._hook_extra_events(), False)


asyncio.run(run_dispatch())

# --------------------------------------------------------------------------- #
print("\n=== 9. botpy 自己确实没有这个事件（证明必须手动挂）===")
import inspect
from botpy.connection import ConnectionState

names = [n for n in dir(ConnectionState) if n.startswith("parse_")]
ok("botpy 没有 parse_group_member_add", "parse_group_member_add" not in names)
ok("botpy 有 parse_group_add_robot", "parse_group_add_robot" in names)
ok("botpy Intents 里没有 group_member_event",
   "group_member_event" not in botpy.Intents.VALID_FLAGS)
eq("1<<24 没被别的位占用", (1 << 24) in botpy.Intents.VALID_FLAGS.values(), False)

# --------------------------------------------------------------------------- #
print("\n" + "=" * 50)
print("通过 %d 项，失败 %d 项" % (PASS, FAIL))
sys.exit(0 if FAIL == 0 else 1)
