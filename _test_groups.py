# -*- coding: utf-8 -*-
"""群名簿（groups.py）与「群名显示」的测试。

用法：
    python _test_groups.py

不需要启动机器人，也不连 QQ —— 接口调用全部用假的。
"""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "libs"))

import bot as botmod
from groups import GroupBook
from mute import group_key

PASS = 0
FAIL = 0


def check(name, ok, extra=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print("  [OK] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s   %s" % (name, extra))


def eq(name, got, want):
    check(name, got == want, "got=%r want=%r" % (got, want))


# --------------------------------------------------------------------------- #
# 临时目录：不用 tempfile.mkdtemp —— 沙箱不允许在它建的目录里再建子目录
# --------------------------------------------------------------------------- #
_TMP_ROOT = HERE / "_tmp_groups"
_TMP_ROOT.mkdir(parents=True, exist_ok=True)
_RUN_TAG = "%d_%d" % (os.getpid(), int(time.time()) % 100000)
_seq = 0


def mktmp(prefix="d"):
    global _seq
    _seq += 1
    d = _TMP_ROOT / ("%s_%s_%03d" % (prefix, _RUN_TAG, _seq))
    d.mkdir(parents=True, exist_ok=True)
    return d


GID = "4C7B6F3478EE8DBCF8F10CBC12831D35"
GID2 = "AAAAAAAA1111BBBB2222CCCC3333DDDD"
MEMBER = "CB8A131007DA25729330DA8B327F432D"


def make_book(**kw):
    cfg = {"enabled": True, "persist": False, "fetch": True}
    cfg.update(kw)
    return GroupBook(cfg, mktmp("book"))


print("=" * 70)
print("1) 基本读写")
print("=" * 70)
g = make_book()
eq("初始是空的", g.get(GID), "")
check("初始 known() 为假", not g.known(GID))
check("remember 成功", g.remember(GID, "读书分享会"))
eq("查得到", g.get(GID), "读书分享会")
eq("label 有名字时用名字", g.label(GID), "读书分享会")
eq("label 没名字时用兜底", g.label(GID2, "未知"), "未知")
check("known() 为真", g.known(GID))
eq("重复记同一个名字返回 False", g.remember(GID, "读书分享会"), False)
check("改名返回 True", g.remember(GID, "新群名"))
eq("名字已更新", g.get(GID), "新群名")

print()
print("=" * 70)
print("2) 参数校验")
print("=" * 70)
g = make_book()
eq("空 gid 不记", g.remember("", "名字"), False)
eq("空名字不记", g.remember(GID, ""), False)
eq("unknown 不记", g.remember("unknown", "名字"), False)
eq("纯空格不记", g.remember(GID, "   "), False)
eq("什么都没记下", len(g.top(10)), 0)
g.remember(GID, "一二三四五六七八九十一二三四五六七八九十一二三四五六七八九十一二三四五六七八九十超出")
check("超长名字被截断", len(g.get(GID)) <= 41, len(g.get(GID)))

print()
print("=" * 70)
print("3) 关闭 enabled 后什么都不做")
print("=" * 70)
g = make_book(enabled=False)
eq("remember 返回 False", g.remember(GID, "读书分享会"), False)
eq("get 返回空串", g.get(GID), "")
check("active() 为假", not g.active())
check("should_fetch 为假", not g.should_fetch(GID))
eq("stats_text 是关闭", g.stats_text(), "关闭")

print()
print("=" * 70)
print("4) should_fetch：查过的不再查")
print("=" * 70)
g = make_book()
check("新群该查", g.should_fetch(GID))
g.mark_tried(GID)
check("标记后不再查", not g.should_fetch(GID))
g2 = make_book(fetch=False)
check("fetch 关掉就不查", not g2.should_fetch(GID))
g3 = make_book()
g3.remember(GID, "已知的群")
check("已知群不用查", not g3.should_fetch(GID))

print()
print("=" * 70)
print("5) 上限淘汰")
print("=" * 70)
g = make_book(max_entries=10)
for i in range(15):
    g.remember("GID%03d" % i, "群%d" % i)
eq("只留 10 个", len(g.top(100)), 10)
check("留下的是最后记的", g.get("GID014") == "群14", g.top(3))
eq("最早那个被淘汰", g.get("GID000"), "")

print()
print("=" * 70)
print("6) 落盘与读取")
print("=" * 70)
d = mktmp("persist")
g = GroupBook({"enabled": True, "persist": True, "fetch": True}, d)
g.remember(GID, "读书分享会")
g.remember(GID2, "第二个群")
check("save 成功", g.save(force=True))
check("文件存在", (d / "logs" / "groups.json").is_file())
raw = json.loads((d / "logs" / "groups.json").read_text(encoding="utf-8"))
check("文件里是 names 包着的", isinstance(raw.get("names"), dict), list(raw))
g2 = GroupBook({"enabled": True, "persist": True, "fetch": True}, d)
eq("重启后读得回", g2.get(GID), "读书分享会")
eq("第二个也在", g2.get(GID2), "第二个群")
eq("载入条数对", len(g2.top(10)), 2)

# 坏文件不能崩
bad = mktmp("bad")
(bad / "logs").mkdir(parents=True, exist_ok=True)
(bad / "logs" / "groups.json").write_text("{这不是 json", encoding="utf-8")
g3 = GroupBook({"enabled": True, "persist": True}, bad)
eq("坏文件当空表", len(g3.top(10)), 0)

# 裸 dict 格式也要认
plain = mktmp("plain")
(plain / "logs").mkdir(parents=True, exist_ok=True)
(plain / "logs" / "groups.json").write_text(
    json.dumps({GID: "裸格式群名"}), encoding="utf-8")
g4 = GroupBook({"enabled": True, "persist": True}, plain)
eq("裸 dict 也读得回", g4.get(GID), "裸格式群名")

print()
print("=" * 70)
print("7) top / stats / stats_text")
print("=" * 70)
g = make_book()
g.remember("G1", "第一个")
time.sleep(0.01)
g.remember("G2", "第二个")
top = g.top(10)
eq("最新的排最前", top[0][1], "第二个")
eq("条数对", len(top), 2)
eq("stats.known", g.stats()["known"], 2)
check("stats_text 提到条数", "2" in g.stats_text(), g.stats_text())

print()
print("=" * 70)
print("8) group_label 与 display_who")
print("=" * 70)


def make_bot(**kw):
    """造一个只带显示相关属性的空壳机器人。"""
    b = botmod.WaitBot.__new__(botmod.WaitBot)
    b.cfg = botmod.load_config()
    b.groups = GroupBook(dict({"enabled": True, "persist": False, "fetch": True}, **kw),
                         mktmp("bot"))
    b.nicks = botmod.NickBook({"enabled": True, "persist": False}, botmod.BASE_DIR)
    b.commands = botmod.CommandRouter(
        b, {"commands": {"prefixes": ["/", "#"], "admin_openids": []}})
    return b


b = make_bot()
eq("没有群名时 label", b.group_label(GID), "群 4C7B6F34…")
b.groups.remember(GID, "读书分享会")
eq("有群名时 label", b.group_label(GID), "群「读书分享会」")
eq("空 gid 的 label", b.group_label(""), "群 unknown")

raw_who = "群 %s | 成员 %s" % (GID, MEMBER[:8])
eq("display_who 有群名没人名",
   b.display_who("group:%s:%s" % (GID, MEMBER), raw_who, "QQ群"),
   "群「读书分享会」 | 成员 %s" % MEMBER[:8])

b.nicks.remember(MEMBER, "小明")
eq("display_who 群名 + 昵称",
   b.display_who("group:%s:%s" % (GID, MEMBER), raw_who, "QQ群"),
   "群「读书分享会」 | 小明")

eq("display_who 单聊",
   b.display_who("c2c:%s" % MEMBER, "用户 %s" % MEMBER, "QQ单聊"),
   "用户 小明")

# 群名关掉、昵称开着 → 群还是 openid 短串，但人名是昵称
b2 = make_bot()
b2.groups.enabled = False
b2.nicks.remember(MEMBER, "小明")
out = b2.display_who("group:%s:%s" % (GID, MEMBER), raw_who, "QQ群")
check("群名关掉时人名仍是昵称", "小明" in out, out)
check("群名关掉时群仍是 openid", "4C7B6F34" in out, out)

# 两个都关掉 → 原样返回
b3 = make_bot()
b3.groups.enabled = False
b3.nicks.enabled = False
eq("都关掉时原样返回",
   b3.display_who("group:%s:%s" % (GID, MEMBER), raw_who, "QQ群"), raw_who)

print()
print("=" * 70)
print("9) _label 在列表里的显示")
print("=" * 70)
b = make_bot()
b.groups.remember(GID, "读书分享会")
b.nicks.remember(MEMBER, "小明")
item = {"key": group_key(GID, MEMBER), "who": "群 %s | 小明" % GID,
        "spoken": True, "count": 3}
eq("群内列表只说人名", b._label(item, False), "小明")
eq("跨群列表带群名", b._label(item, True), "群「读书分享会」 的成员 小明")

item2 = dict(item, spoken=False)
check("没发言的人有标注", "刚进群" in b._label(item2, False), b._label(item2, False))

# who 是空的（比如进群事件）也不能崩
item3 = {"key": group_key(GID, MEMBER), "who": "", "spoken": False}
label3 = b._label(item3, True)
check("who 为空时不崩且带群名", "读书分享会" in label3, label3)

print()
print("=" * 70)
print("10) _qq_group_name / _learn_group（接口用假的）")
print("=" * 70)


class FakeHttp:
    def __init__(self, data=None, exc=None):
        self.data = data
        self.exc = exc
        self.calls = []

    async def request(self, route, **kw):
        self.calls.append((route.method, route.url))
        if self.exc:
            raise self.exc
        return self.data


class FakeApi:
    def __init__(self, http):
        self._http = http


async def run_api_tests():
    # 10a) 正常拿到群名
    b = make_bot()
    b.api = FakeApi(FakeHttp({"group_openid": GID, "group_name": "读书分享会",
                              "group_member_num": 9}))
    name = await b._qq_group_name(GID)
    eq("接口返回群名", name, "读书分享会")
    eq("请求路径对", b.api._http.calls[0][1],
       "https://api.sgroup.qq.com/v2/groups/%s/info" % GID)

    # 10b) 接口报错 → 空串，不抛
    b = make_bot()
    b.api = FakeApi(FakeHttp(exc=RuntimeError("11253 应用无接口访问权限")))
    eq("接口报错返回空串", await b._qq_group_name(GID), "")

    # 10c) 返回体缺字段 → 空串
    b = make_bot()
    b.api = FakeApi(FakeHttp({"group_openid": GID}))
    eq("没 group_name 返回空串", await b._qq_group_name(GID), "")

    # 10d) 空 gid 不打接口
    b = make_bot()
    b.api = FakeApi(FakeHttp({"group_name": "X"}))
    eq("空 gid 直接返回", await b._qq_group_name(""), "")
    eq("没发请求", len(b.api._http.calls), 0)

    # 10e) _learn_group 正常路径 + 缓存
    b = make_bot()
    b.api = FakeApi(FakeHttp({"group_name": "读书分享会"}))
    eq("第一次查出来", await b._learn_group(GID), "读书分享会")
    eq("记下来了", b.groups.get(GID), "读书分享会")
    eq("第二次走缓存", await b._learn_group(GID), "读书分享会")
    eq("只打了 1 次接口", len(b.api._http.calls), 1)

    # 10f) 查不到也标记，别反复打
    b = make_bot()
    b.api = FakeApi(FakeHttp(exc=RuntimeError("boom")))
    eq("查不到返回空", await b._learn_group(GID), "")
    eq("第二次也是空", await b._learn_group(GID), "")
    eq("只试了 1 次", len(b.api._http.calls), 1)

    # 10g) 空 gid 不打接口
    b = make_bot()
    b.api = FakeApi(FakeHttp({"group_name": "X"}))
    eq("空 gid 返回空", await b._learn_group(""), "")
    eq("空 gid 没打接口", len(b.api._http.calls), 0)


asyncio.run(run_api_tests())

print()
print("=" * 70)
print("11) /群名 指令")
print("=" * 70)


async def run_cmd_tests():
    b = make_bot()
    b.api = FakeApi(FakeHttp({"group_name": "读书分享会"}))

    out = await b.gname_command("")
    check("空列表时有提示", "还没认到群" in out, out)

    await b._learn_group(GID)
    out = await b.gname_command("")
    check("列表里有群名", "读书分享会" in out, out)
    check("列表里有 openid", GID in out, out)

    out = await b.gname_command(GID)
    check("按 openid 查得到", "读书分享会" in out, out)

    # 没缓存的当场查
    b2 = make_bot()
    b2.api = FakeApi(FakeHttp({"group_name": "新群"}), )
    out = await b2.gname_command(GID2)
    check("没缓存时当场查", "新群" in out, out)
    eq("查完记下来了", b2.groups.get(GID2), "新群")

    # 查不到要说清楚
    b3 = make_bot()
    b3.api = FakeApi(FakeHttp(exc=RuntimeError("nope")))
    out = await b3.gname_command(GID)
    check("查不到有提示", "查不到" in out, out)

    # 功能关掉
    b4 = make_bot()
    b4.groups.enabled = False
    out = await b4.gname_command(GID)
    check("关掉时有提示", "关掉" in out, out)

    # fetch 关掉
    b5 = make_bot(fetch=False)
    out = await b5.gname_command(GID)
    check("fetch 关掉有提示", "关掉" in out, out)


asyncio.run(run_cmd_tests())

print()
print("=" * 70)
print("12) 指令路由认得 /群名")
print("=" * 70)
b = make_bot()
b.api = FakeApi(FakeHttp({"group_name": "读书分享会"}))
router = b.commands
for text in ("/群名", "#群名", "/gname", "/群名字"):
    check("认得出 %r" % text, router.matches(text))
    eq("%r 解析成 gname" % text, router.parse(text)[0], "gname")

import commands as cmdmod
check("帮助里有 /群名", "/群名" in cmdmod.HELP_TEXT)
check("别名表里有 群名", cmdmod.ALIASES.get("群名") == "gname")

print()
print("=" * 70)
print("13) 配置默认值")
print("=" * 70)
cfg = botmod.load_config()
eq("groups 段存在", isinstance(cfg.get("groups"), dict), True)
for k in ("enabled", "fetch", "persist", "max_entries", "file", "save_interval"):
    check("配置里有 %s" % k, k in cfg["groups"])
eq("默认 enabled", cfg["groups"]["enabled"], True)
eq("默认 fetch", cfg["groups"]["fetch"], True)

print()
print("=" * 70)
print("结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
print("=" * 70)
sys.exit(0 if FAIL == 0 else 1)
