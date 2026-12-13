# -*- coding: utf-8 -*-
"""测试：群消息全量模式（GROUP_MESSAGE_CREATE）

背景：用户在手机 QQ 群设置里打开了「机器人可获取的群聊消息范围 → 获取群内全部消息」，
平台开始推送 GROUP_MESSAGE_CREATE，但 botpy 1.2.1 没有这个事件的解析器，
日志一直刷 `_parser unknown event group_message_create.`。

跑法：
  python _test_group_full.py
"""
import asyncio
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "libs"))

import bot as botmod
import mute as mutemod
from botpy.message import GroupMessage

OK = []
BAD = []


def check(name, cond, extra=""):
    if cond:
        OK.append(name)
        print("  OK   %s" % name)
    else:
        BAD.append(name)
        print("  FAIL %s %s" % (name, extra))


def make_bot(cfg=None):
    """造一个不连网的空壳机器人。"""
    b = botmod.WaitBot.__new__(botmod.WaitBot)
    b.cfg = cfg or {
        "group_full_message": {"enabled": True, "reply": False, "remember": True},
        "group_members": {"enabled": True},
        "commands": {"enabled": True, "prefixes": ["/", "#"], "admin_openids": []},
    }
    b.reply_text = "请稍等"
    b.last_error = None
    b.contacts = botmod.OrderedDict()
    b.mute = mutemod.MuteManager(b.cfg)
    b.nicks = botmod.NickBook({"enabled": True, "persist": False}, botmod.BASE_DIR)
    b.groups = botmod.GroupBook({"enabled": True, "persist": False}, botmod.BASE_DIR)
    b.dispatched = []
    b._scheduled = []

    def _schedule_event(coro, name, *args):
        b._scheduled.append((name, args))
        # 不真跑，只记录（coro 是 async 函数，不是已创建的协程对象）

    b._schedule_event = _schedule_event
    return b


def payload(member="MEMBER_1", content="你好", gid="GROUP_X", mid="MSG_1"):
    return {
        "id": mid,
        "content": content,
        "group_openid": gid,
        "author": {"member_openid": member},
    }


# ---------------------------------------------------------------- #
print("\n[1] _hook_extra_events 注册 group_message_create")


class FakeState:
    def __init__(self):
        self.parsers = {}


class FakeConn:
    def __init__(self):
        self.state = FakeState()


b = make_bot()
b._connection = FakeConn()
ok = b._hook_extra_events()
check("返回 True", ok is True)
check("注册了 group_message_create", "group_message_create" in b._connection.state.parsers)
check("注册了 group_member_add", "group_member_add" in b._connection.state.parsers)
check("注册了 group_member_remove", "group_member_remove" in b._connection.state.parsers)

# 关掉全量模式就不该注册
b2 = make_bot({"group_full_message": {"enabled": False}, "group_members": {"enabled": True}})
b2._connection = FakeConn()
b2._hook_extra_events()
check("关闭时不注册 group_message_create",
      "group_message_create" not in b2._connection.state.parsers)
check("关闭时仍注册进群事件",
      "group_member_add" in b2._connection.state.parsers)


# ---------------------------------------------------------------- #
print("\n[2] 收到 GROUP_MESSAGE_CREATE 的完整链路")

b = make_bot()
b._connection = FakeConn()
b._hook_extra_events()
parse = b._connection.state.parsers["group_message_create"]

# 模拟平台推送的整包
parse({"t": "GROUP_MESSAGE_CREATE", "d": payload(member="M_A", content="大家好")})
check("派发到 on_group_message_create",
      len(b._scheduled) == 1 and b._scheduled[0][0] == "on_group_message_create",
      b._scheduled)

data = b._scheduled[0][1][0]
check("传过去的 data 是 dict", isinstance(data, dict))
check("data 带 member_openid", data["author"]["member_openid"] == "M_A")

# 空 / 坏数据不能抛
b._scheduled.clear()
parse({})
parse({"d": None})
parse({"d": "字符串不是 dict"})
check("空数据不派发", len(b._scheduled) == 0)


# ---------------------------------------------------------------- #
print("\n[3] on_group_message_create 只记人不回复")


async def run_handler(bot, data):
    await bot.on_group_message_create(data)


b = make_bot()
b.api = object()
asyncio.run(run_handler(b, payload(member="M_A", content="大家好", mid="MSG_A")))

check("mute 记下了这个人", len(b.mute.recent("group:GROUP_X")) == 1)
item = b.mute.recent("group:GROUP_X")[0]
check("key 是 group:GROUP_X:M_A", item["key"] == "group:GROUP_X:M_A", item["key"])
check("标记为已发言", item.get("spoken") is True)
check("会话索引也记了", "group:GROUP_X:M_A" in b.contacts)
check("记下了 msg_id（能被动回复）",
      b.contacts["group:GROUP_X:M_A"]["msg_id"] == "MSG_A")
check("默认不回复（reply=False）", b._scheduled == [])

# 同一人再说一句：还是一个人，但计数变 2
asyncio.run(run_handler(b, payload(member="M_A", content="再说一句", mid="MSG_A2")))
items = b.mute.recent("group:GROUP_X")
check("还是 1 个人", len(items) == 1, len(items))
check("计数变成 2", items[0]["count"] == 2, items[0]["count"])

# 另一个人
asyncio.run(run_handler(b, payload(member="M_B", content="我也在", mid="MSG_B")))
check("现在 2 个人", len(b.mute.recent("group:GROUP_X")) == 2)

# 两个人能被禁言（这是这个功能的最终目的）
snap = b.mute.snapshot("c2c:ADMIN", b.mute.recent_all())
check("快照里有 2 个", len(snap) == 2)
target = b.mute.resolve("c2c:ADMIN", 1)
check("序号 1 能解析到人", target is not None and target["key"].startswith("group:GROUP_X:"))
b.mute.mute(target["key"], target["who"], 600)
check("禁言生效", b.mute.remaining(target["key"]) > 590)


# ---------------------------------------------------------------- #
print("\n[4] 打开 reply=true 才会真的走回复")


b = make_bot({"group_full_message": {"enabled": True, "reply": True, "remember": True},
              "group_members": {"enabled": True},
              "commands": {"enabled": True, "prefixes": ["/"], "admin_openids": []}})
b.api = object()
called = []
b._reply_fixed = lambda message, scene: _fake_reply(called, message, scene)


async def _fake_reply(sink, message, scene):
    sink.append((scene, getattr(message, "content", "")))


asyncio.run(run_handler(b, payload(member="M_A", content="在吗", mid="MSG_C")))
check("reply=true 时调用 _reply_fixed", len(called) == 1, called)
check("scene 是 QQ群", called and called[0][0] == "QQ群")
check("内容传对了", called and called[0][1] == "在吗")


# ---------------------------------------------------------------- #
print("\n[5] 机器人自己发的消息不回推给自己")


b = make_bot({"group_full_message": {"enabled": True, "reply": True, "remember": True},
              "group_members": {"enabled": True},
              "commands": {"enabled": True, "prefixes": ["/"], "admin_openids": []}})
b.api = object()
called = []
b._reply_fixed = lambda message, scene: _fake_reply(called, message, scene)

self_payload = payload(member="BOT", content="我是机器人", mid="MSG_SELF")
self_payload["author"]["bot"] = True
asyncio.run(run_handler(b, self_payload))
check("机器人自己发的消息不回复", len(called) == 0, called)


# ---------------------------------------------------------------- #
print("\n[6] 全量模式关掉后直接忽略")


b = make_bot({"group_full_message": {"enabled": False}, "group_members": {"enabled": True}})
b.api = object()
asyncio.run(run_handler(b, payload(member="M_A", content="你好")))
check("关闭时什么都不记", len(b.mute.recent("group:GROUP_X")) == 0)
check("关闭时不进会话索引", "group:GROUP_X:M_A" not in b.contacts)


# ---------------------------------------------------------------- #
print("\n[7] 群消息和 @消息 共用同一个 key（不会变成两个人）")


b = make_bot()
b.api = object()
asyncio.run(run_handler(b, payload(member="M_A", content="普通消息", mid="MSG_1")))
# @机器人 走的是 on_group_at_message_create → _reply_fixed，同一个人同一个群
key_full, who_full = botmod.message_identity(
    GroupMessage(b.api, "MSG_2", payload(member="M_A", content="@机器人 你好")), "QQ群")
check("全量消息的 key", "group:GROUP_X:M_A" in b.contacts)
check("@消息的 key 相同", key_full == "group:GROUP_X:M_A", key_full)
check("who 也一致", who_full == "群 GROUP_X | 成员 M_A" or "M_A" in who_full, who_full)


# ---------------------------------------------------------------- #
print("\n[8] mute.remember 不触发自动静音")


mm = mutemod.MuteManager({"enabled": True, "auto": True, "threshold": 3,
                          "window_seconds": 60, "duration_seconds": 600})
for i in range(20):
    mm.remember("group:G:M1", "成员 M1")
check("刷 20 条也没被静音", mm.remaining("group:G:M1") == 0)
check("但记进了最近名单", len(mm.recent("group:G")) == 1)

# 对比：note() 该静音还是会静音
muted = False
for i in range(3):
    just, secs = mm.note("group:G:M2", "成员 M2")
    if just:
        muted = True
check("note() 到阈值会静音", muted is True)


# ---------------------------------------------------------------- #
print("\n[9] 配置：默认值 + 合并")


cfg = botmod.load_config()
check("cfg 里有 group_full_message", "group_full_message" in cfg)
check("默认 enabled=True", cfg["group_full_message"]["enabled"] is True)
check("默认 reply=False", cfg["group_full_message"]["reply"] is False)
check("默认 remember=True", cfg["group_full_message"]["remember"] is True)
check("intents 里有 public_messages（全量消息靠它）",
      "public_messages" in cfg["intents"], cfg["intents"])
check("intents 里有 group_member_event",
      "group_member_event" in cfg["intents"], cfg["intents"])


# ---------------------------------------------------------------- #
print("\n" + "=" * 50)
print("通过 %d 项，失败 %d 项" % (len(OK), len(BAD)))
if BAD:
    for n in BAD:
        print("  失败：%s" % n)
    sys.exit(1)
