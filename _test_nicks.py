# -*- coding: utf-8 -*-
"""昵称功能测试：openid -> 昵称。

跑法（在 qqbot 目录下）：
    set PYTHONPATH=libs
    python _test_nicks.py
"""

import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "libs"))

import bot as botmod
import mute as mutemod
from nicks import NickBook

PASS = 0
FAIL = 0


def ok(title, cond=True, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ %s%s" % (title, ("  " + extra) if extra else ""))
    else:
        FAIL += 1
        print("  ✗ %s%s" % (title, ("  " + extra) if extra else ""))


def eq(title, got, want):
    ok(title, got == want, "" if got == want else "got=%r want=%r" % (got, want))


_TMP_ROOT = HERE / "_tmp_nicks"
_TMP_ROOT.mkdir(parents=True, exist_ok=True)
_tmp_seq = 0
_run_tag = "%d_%d" % (os.getpid(), int(time.time()) % 100000)


def _mkdtmp(prefix="d"):
    """沙箱里 tempfile.mkdtemp 建的目录 ACL 太紧，再建子目录会被拒，改用普通 mkdir。"""
    global _tmp_seq
    _tmp_seq += 1
    d = _TMP_ROOT / ("%s_%s_%03d" % (prefix, _run_tag, _tmp_seq))
    d.mkdir(parents=True, exist_ok=True)
    return d


def tmp_book(**kw):
    """造一个不落盘到真实 logs 的昵称簿。"""
    d = _mkdtmp("book")
    cfg = {"enabled": True, "persist": False}
    cfg.update(kw)
    return NickBook(cfg, d), d


# --------------------------------------------------------------------------- #
print("\n=== 1. botpy 把 username 丢掉了（证明必须打补丁）===")
from botpy import message as bmsg

g_user = bmsg.GroupMessage._User({"member_openid": "M1", "username": "小明"})
eq("补丁前 GroupMessage._User 没有 username 属性", hasattr(g_user, "username"), False)
eq("member_openid 还在", g_user.member_openid, "M1")

c_user = bmsg.C2CMessage._User({"user_openid": "U1", "username": "小红"})
eq("补丁前 C2CMessage._User 也没有 username", hasattr(c_user, "username"), False)

# --------------------------------------------------------------------------- #
print("\n=== 2. 打补丁之后 username 保住了 ===")
bot = botmod.WaitBot.__new__(botmod.WaitBot)
bot.cfg = {"nicks": {"enabled": True}}
ok("_patch_botpy_nickname 返回 True", bot._patch_botpy_nickname() is True)

g_user2 = bmsg.GroupMessage._User({"member_openid": "M1", "username": "小明"})
eq("GroupMessage 有 username 了", getattr(g_user2, "username", None), "小明")
c_user2 = bmsg.C2CMessage._User({"user_openid": "U1", "username": "小红"})
eq("C2CMessage 有 username 了", getattr(c_user2, "username", None), "小红")
eq("member_openid 没被破坏", g_user2.member_openid, "M1")
eq("user_openid 没被破坏", c_user2.user_openid, "U1")

# 幂等：再打一次不会重复包
ok("重复打补丁返回 False", bot._patch_botpy_nickname() is False)
g_user3 = bmsg.GroupMessage._User({"member_openid": "M1", "username": "小明"})
eq("打完两次 username 仍然正确", g_user3.username, "小明")

# 没有 username 时是空串，不是 AttributeError
g_empty = bmsg.GroupMessage._User({"member_openid": "M2"})
eq("没有 username 时是空串", g_empty.username, "")

# --------------------------------------------------------------------------- #
print("\n=== 3. message_identity 用昵称显示 ===")
from botpy import message as bmsg2


class FakeGroupMsg:
    def __init__(self, gid, member, username=""):
        self.group_openid = gid
        self.author = bmsg2.GroupMessage._User(
            {"member_openid": member, "username": username})
        self.content = "hi"
        self.id = "MSG1"


class FakeC2CMsg:
    def __init__(self, uid, username=""):
        self.author = bmsg2.C2CMessage._User(
            {"user_openid": uid, "username": username})
        self.content = "hi"
        self.id = "MSG2"


k, w = botmod.message_identity(FakeGroupMsg("GID1", "MID1", "小明"), "QQ群")
eq("群 key 仍是 group:群:成员", k, "group:GID1:MID1")
eq("群 who 显示昵称", w, "群 GID1 | 小明")

k, w = botmod.message_identity(FakeGroupMsg("GID1", "MID1"), "QQ群")
eq("没有昵称时退回「成员 openid」", w, "群 GID1 | 成员 MID1")

k, w = botmod.message_identity(FakeC2CMsg("UID1", "小红"), "QQ单聊")
eq("单聊 key 仍是 c2c:用户", k, "c2c:UID1")
eq("单聊 who 显示昵称", w, "用户 小红")

k, w = botmod.message_identity(FakeC2CMsg("UID1"), "QQ单聊")
eq("单聊没昵称时显示 openid", w, "用户 UID1")

# author_name 本身
eq("author_name 取到昵称", botmod.author_name(FakeGroupMsg("G", "M", "阿强")), "阿强")
eq("author_name 没昵称时为空串", botmod.author_name(FakeGroupMsg("G", "M")), "")


class NoAuthor:
    pass


eq("没有 author 属性时不炸", botmod.author_name(NoAuthor()), "")

# --------------------------------------------------------------------------- #
print("\n=== 4. NickBook 基本读写 ===")
nb, _d = tmp_book()
eq("初始是空的", nb.get("M1"), "")
eq("记下小明", nb.remember("M1", "小明"), True)
eq("查得到", nb.get("M1"), "小明")
eq("同名再记返回 False（没变化）", nb.remember("M1", "小明"), False)
eq("改名返回 True", nb.remember("M1", "小明2"), True)
eq("改成新名字", nb.get("M1"), "小明2")
eq("不认识的人返回空串", nb.get("NOPE"), "")
eq("label 兜底", nb.label("NOPE", "路人"), "路人")
eq("label 有名字时用名字", nb.label("M1", "路人"), "小明2")
eq("忘了这个人", nb.forget("M1"), True)
eq("忘掉后查不到", nb.get("M1"), "")
eq("重复忘返回 False", nb.forget("M1"), False)

eq("空 openid 不记", nb.remember("", "谁"), False)
eq("空名字不记", nb.remember("M9", ""), False)
eq("unknown 不记", nb.remember("unknown", "谁"), False)

long_name = "名" * 40
nb.remember("M_LONG", long_name)
eq("超长名字截断到 33 字", len(nb.get("M_LONG")), 33)
ok("截断后有省略号", nb.get("M_LONG").endswith("…"))

# 关掉之后什么都不记
nb_off, _ = tmp_book(enabled=False)
eq("关掉后不记", nb_off.remember("M1", "小明"), False)
eq("关掉后查不到", nb_off.get("M1"), "")

# --------------------------------------------------------------------------- #
print("\n=== 5. NickBook 上限与淘汰 ===")
nb2, _ = tmp_book(max_entries=10)
for i in range(15):
    nb2.remember("M%02d" % i, "人%d" % i)
eq("只留 10 个", nb2.stats()["known"], 10)
ok("最早的 M00 被淘汰", nb2.get("M00") == "")
ok("最新的 M14 还在", nb2.get("M14") == "人14")
eq("min(max_entries) 下限是 10", tmp_book(max_entries=1)[0].max_entries, 10)

# top 按最近活跃排序
nb3, _ = tmp_book()
nb3.remember("A", "甲")
nb3.remember("B", "乙")
nb3.remember("C", "丙")
names = [n for _o, n in nb3.top(2)]
eq("top(2) 返回最近的两个", names, ["丙", "乙"])

# --------------------------------------------------------------------------- #
print("\n=== 6. NickBook 落盘与读取 ===")
d6 = _mkdtmp("persist")
nb4 = NickBook({"enabled": True, "persist": True, "save_interval": 0}, d6)
nb4.remember("M1", "小明")
nb4.remember("M2", "小红")
ok("save 成功", nb4.save(force=True) is True)
ok("文件存在", (d6 / "logs" / "nicks.json").is_file())

nb5 = NickBook({"enabled": True, "persist": True}, d6)
eq("重启后读回来 M1", nb5.get("M1"), "小明")
eq("重启后读回来 M2", nb5.get("M2"), "小红")
eq("数量对", nb5.stats()["known"], 2)

# 坏文件不炸
(d6 / "logs" / "bad.json").write_text("{ 这不是 json", encoding="utf-8")
nb6 = NickBook({"enabled": True, "persist": True, "file": "bad.json"}, d6)
eq("坏文件当空表", nb6.stats()["known"], 0)

# 兼容裸 dict 格式
import json
(d6 / "logs" / "flat.json").write_text(
    json.dumps({"M7": "老王"}, ensure_ascii=False), encoding="utf-8")
nb7 = NickBook({"enabled": True, "persist": True, "file": "flat.json"}, d6)
eq("兼容 openid -> 名字 的扁平格式", nb7.get("M7"), "老王")

# clear
eq("clear 返回清掉的条数", nb5.clear(), 2)
eq("clear 之后空了", nb5.stats()["known"], 0)

# --------------------------------------------------------------------------- #
print("\n=== 7. mute.rename 把旧 who 刷成昵称 ===")
mm = mutemod.MuteManager({"enabled": True})
mm.remember("group:G1:M1", "群 G1 | 成员 M1")
mm.remember("group:G2:M1", "群 G2 | 成员 M1")
mm.remember("c2c:M1", "用户 M1")
eq("改名改了 3 处", mm.rename("M1", "小明"), 3)

rows = mm.recent_all()
names = sorted(r["who"] for r in rows)
# 按 Unicode 码点排序：用(U+7528) < 群(U+7FA4)
eq("三个会话的 who 都变成昵称", names,
   ["用户 小明", "群 G1 | 小明", "群 G2 | 小明"])

eq("别人的不受影响", mm.rename("M9", "无关"), 0)
eq("空名字不动", mm.rename("M1", ""), 0)
eq("已经是这个名字就返回 0", mm.rename("M1", "小明"), 0)

# 进群名单里的也要刷
mm2 = mutemod.MuteManager({"enabled": True})
mm2.joined("G1", "M_NEW")
rows = mm2.joined_list("group:G1")
eq("进群的人先显示 openid", rows[0]["who"], "群成员 M_NEW…")
mm2.rename("M_NEW", "新来的")
rows = mm2.joined_list("group:G1")
eq("知道名字后刷成昵称", rows[0]["who"], "新来的")

# group_who / _swap_name 单元
eq("group_who 带名字", mutemod.group_who("G1", "M1", "小明"), "群 G1 | 小明")
eq("group_who 不带名字", mutemod.group_who("G1", "M1"), "群 G1 | 成员 M1…")
eq("_swap_name 保留群前缀", mutemod._swap_name("群 G1 | 成员 M1", "小明"), "群 G1 | 小明")
eq("_swap_name 用户前缀", mutemod._swap_name("用户 M1", "小明"), "用户 小明")
eq("_swap_name 裸串", mutemod._swap_name("M1", "小明"), "小明")

# --------------------------------------------------------------------------- #
print("\n=== 8. joined() 支持传昵称 ===")
mm3 = mutemod.MuteManager({"enabled": True})
mm3.joined("G1", "M1", name="小明")
eq("进群时直接带昵称", mm3.joined_list("group:G1")[0]["who"], "群 G1 | 小明")
mm3.joined("G1", "M2")
eq("不传昵称还是 openid", mm3.joined_list("group:G1")[0]["who"], "群成员 M2…")

# --------------------------------------------------------------------------- #
print("\n=== 9. _learn_nick 走通：学昵称 -> 存簿 -> 刷 mute ===")


class FakeBot(botmod.WaitBot):
    def __init__(self):
        self.cfg = {"nicks": {"enabled": True, "persist": False}}
        self.nicks = NickBook({"enabled": True, "persist": False}, HERE)
        self.groups = botmod.GroupBook({"enabled": True, "persist": False}, HERE)
        self.mute = mutemod.MuteManager({"enabled": True})


fb = FakeBot()
msg = FakeGroupMsg("G1", "M1", "小明")
fb.mute.remember("group:G1:M1", "群 G1 | 成员 M1")
eq("学到昵称", fb._learn_nick(msg, "QQ群"), "小明")
eq("昵称进簿了", fb.nicks.get("M1"), "小明")
eq("mute 里的 who 也被刷了", fb.mute.recent_all()[0]["who"], "群 G1 | 小明")

# 没昵称的消息什么都不改
msg2 = FakeGroupMsg("G1", "M2")
eq("没昵称返回空串", fb._learn_nick(msg2, "QQ群"), "")
eq("没昵称不记", fb.nicks.get("M2"), "")

# display_who：消息里没带 username 时从簿里查
eq("display_who 从簿里补名字",
   fb.display_who("group:G1:M1", "群 G1 | 成员 M1", "QQ群"), "群 G1 | 小明")
eq("display_who 查不到就原样返回",
   fb.display_who("group:G1:M9", "群 G1 | 成员 M9", "QQ群"), "群 G1 | 成员 M9")
eq("display_who 单聊",
   fb.display_who("c2c:M1", "用户 M1", "QQ单聊"), "用户 小明")

# 关掉昵称功能时 display_who 不改
fb_off = FakeBot()
fb_off.nicks = NickBook({"enabled": False}, HERE)
fb_off.groups = botmod.GroupBook({"enabled": False}, HERE)
eq("关掉后 display_who 原样返回",
   fb_off.display_who("group:G1:M1", "群 G1 | 成员 M1", "QQ群"), "群 G1 | 成员 M1")

# --------------------------------------------------------------------------- #
print("\n=== 10. /昵称 指令 ===")
fb2 = FakeBot()


class FakeCommands:
    prefix = "/"


fb2.commands = FakeCommands()

out = fb2.whois_command("")
ok("空表时提示先让人说话", "还没认到人" in out, out.replace("\n", " / ")[:60])

fb2.nicks.remember("M1", "小明")
fb2.nicks.remember("M2", "小红")
out = fb2.whois_command("")
ok("列出认得的人", "小明" in out and "小红" in out)
ok("带用法提示", "用法" in out)

out = fb2.whois_command("M1")
ok("查单个：显示名字", "小明" in out, out)
out = fb2.whois_command("NOT_THERE")
ok("查不到时给提示", "不认识" in out, out)

# --------------------------------------------------------------------------- #
print("\n=== 11. 配置默认值 ===")
eq("DEFAULT_NICKS.enabled", botmod.DEFAULT_NICKS["enabled"], True)
eq("DEFAULT_NICKS.persist", botmod.DEFAULT_NICKS["persist"], True)
eq("DEFAULT_NICKS.max_entries", botmod.DEFAULT_NICKS["max_entries"], 2000)

cfg = botmod.load_config()
ok("load_config 里有 nicks 段", "nicks" in cfg)
eq("默认开着", cfg["nicks"]["enabled"], True)

# --------------------------------------------------------------------------- #
print("\n" + "=" * 50)
print("通过 %d 项，失败 %d 项" % (PASS, FAIL))
sys.exit(0 if FAIL == 0 else 1)
