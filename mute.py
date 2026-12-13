# -*- coding: utf-8 -*-
"""刷屏静音：某个人一直发消息时，机器人不再理他，同时尽量真的把他禁言。

两层：
  1. QQ 官方群禁言 —— POST /v2/groups/{group_openid}/restrict_chat_setting
     机器人必须是**群管理员**，否则接口会拒绝（这时只有第 2 层生效）。
  2. 机器人级静音 —— 忽略他的消息，效果上就是不回了。这层永远有效。

两种触发方式：
  1. 自动：窗口时间内发够 threshold 条，自动静音 duration 秒
  2. 手动：管理员用 /禁言 指令

状态只在内存里，重启就清空 —— 静音本来就是临时的。
"""

import time
from collections import OrderedDict, deque


def scope_of(key: str) -> str:
    """会话 key -> 作用域。

    group:<群id>:<成员id> -> group:<群id>   （同一个群里的人聚在一起）
    c2c:<用户id>          -> c2c:<用户id>
    """
    if key.startswith("group:"):
        parts = key.split(":", 2)
        if len(parts) >= 3:
            return "group:" + parts[1]
    return key


def short_who(who: str, limit: int = 24) -> str:
    """把「群 xxx | 成员 yyy」缩成好显示的样子。"""
    if not who:
        return "未知"
    part = who.split("|")[-1].strip()
    return part if len(part) <= limit else part[:limit] + "…"


def describe(key: str, who: str = "", width: int = 8) -> str:
    """跨群场景下显示「群 XXX… 的 小明」，比光看 openid 清楚。

    who 的格式是「群 xxx | 成员 yyy」或「群 xxx | 小明」（带昵称时），
    取最后一段当名字；没有名字才退回用 key 里的 member_openid。
    """
    bits = (key or "").split(":")
    name = (who or "").split("|")[-1].strip()
    if bits and bits[0] == "group" and len(bits) >= 3:
        if name:
            return "群 %s… 的 %s" % (bits[1][:width], name)
        return "群 %s… 的成员 %s…" % (bits[1][:width], bits[2][:width])
    return short_who(who)


def parse_target(key: str) -> tuple:
    """从会话 key 里抠出 (group_openid, member_openid)。单聊时两者都空。"""
    bits = (key or "").split(":")
    if len(bits) >= 3 and bits[0] == "group":
        return bits[1], bits[2]
    return "", ""


def group_key(group_openid: str, member_openid: str) -> str:
    """拼出群会话 key（和 bot.py 里 _reply_fixed 用的是同一套规则）。"""
    return "group:%s:%s" % (group_openid or "", member_openid or "")


def group_who(group_openid: str, member_openid: str, name: str = "") -> str:
    """拼出「群 xxx | 小明」这种显示串（和 bot.py 里 message_identity 一致）。"""
    person = str(name or "").strip() or ("成员 " + (member_openid or "")[:8] + "…")
    return "群 %s | %s" % (group_openid or "", person)


def _swap_name(who: str, name: str) -> str:
    """把 who 里的人名那段换成 name，保留「群 xxx |」这种前缀。"""
    who = str(who or "")
    name = str(name or "").strip()
    if not name:
        return who
    if "|" in who:
        return who.rsplit("|", 1)[0] + "| " + name
    if who.startswith("用户 "):
        return "用户 " + name
    return name


class MuteManager:
    def __init__(self, cfg: dict = None):
        self._until: dict = {}          # key -> 到期时间
        self._hits: dict = {}           # key -> deque[时间戳]
        self._recent: dict = {}         # scope -> OrderedDict(key -> {who, count, ts})
        self._joined: dict = {}         # scope -> OrderedDict(key -> {who, ts}) 进群但还没说过话
        self._snapshots: dict = {}      # viewer -> {ts, items, ttl}
        self.apply(cfg or {})

    def apply(self, cfg: dict) -> None:
        """运行时更新参数（/重载 用），已静音的人不受影响。"""
        cfg = cfg or {}
        self.enabled = bool(cfg.get("enabled", True))
        self.auto = bool(cfg.get("auto", True))
        self.threshold = max(1, int(cfg.get("threshold", 6) or 6))
        self.window = float(cfg.get("window_seconds", 60) or 60)
        self.duration = float(cfg.get("duration_seconds", 600) or 600)
        self.notice = bool(cfg.get("notice", True))
        self.max_keep = max(1, int(cfg.get("max_keep", 50) or 50))
        self.max_cached = max(1, int(cfg.get("max_cached", 500) or 500))

    # ------------------------------------------------------------------ #
    def remaining(self, key: str) -> float:
        """还要静音多少秒（0 = 没被静音）。"""
        if not self.enabled:
            return 0.0
        until = self._until.get(key)
        if not until:
            return 0.0
        left = until - time.time()
        if left <= 0:
            self._until.pop(key, None)
            return 0.0
        return left

    # ------------------------------------------------------------------ #
    def remember(self, key: str, who: str):
        """只把这个人记进「最近发言人」名单，不累加刷屏计数、不触发自动静音。

        用在「群消息全量模式」：群里每个人说话都推过来，目的是认 openid，
        不能因为人家正常聊天就把人禁言。
        """
        now = time.time()
        scope = scope_of(key)
        bucket = self._recent.setdefault(scope, OrderedDict())
        item = bucket.get(key)
        if item is None:
            item = {"who": who, "count": 0, "ts": now}
            bucket[key] = item
        item["count"] += 1
        item["ts"] = now
        bucket.move_to_end(key)
        while len(bucket) > 20:
            bucket.popitem(last=False)

        # 说过话的人就从「刚进群」名单里挪走，免得两边都存着
        jb = self._joined.get(scope)
        if jb and key in jb:
            jb.pop(key, None)

    def note(self, key: str, who: str):
        """记一次发言，返回 (是否刚触发自动静音, 静音秒数)。

        只统计"没被静音时"的发言；已经在静音里的人不重复累加。
        """
        if not self.enabled:
            return False, 0.0

        now = time.time()
        scope = scope_of(key)

        # 记录最近发言人（给 /禁言 用序号选择）
        bucket = self._recent.setdefault(scope, OrderedDict())
        item = bucket.get(key)
        if item is None:
            item = {"who": who, "count": 0, "ts": now}
            bucket[key] = item
        item["count"] += 1
        item["ts"] = now
        bucket.move_to_end(key)
        while len(bucket) > 20:
            bucket.popitem(last=False)

        # 说过话的人就从「刚进群」名单里挪走，免得两边都存着
        jb = self._joined.get(scope)
        if jb and key in jb:
            jb.pop(key, None)

        if not self.auto:
            return False, 0.0

        dq = self._hits.setdefault(key, deque())
        dq.append(now)
        while dq and now - dq[0] > self.window:
            dq.popleft()

        if len(dq) >= self.threshold:
            dq.clear()
            self.mute(key, who, self.duration)
            return True, self.duration

        return False, 0.0

    # ------------------------------------------------------------------ #
    def mute(self, key: str, who: str, seconds: float = None) -> float:
        secs = float(self.duration if seconds is None else seconds)
        secs = max(1.0, secs)
        self._until[key] = time.time() + secs
        self._hits.pop(key, None)
        return secs

    def unmute(self, key: str) -> bool:
        had = key in self._until
        self._until.pop(key, None)
        self._hits.pop(key, None)
        return had

    def clear(self, key: str) -> None:
        self.unmute(key)

    # ------------------------------------------------------------------ #
    # 昵称：把存着的 who 从「成员 A1B2C3D4…」换成「小明」
    # ------------------------------------------------------------------ #
    def rename(self, member_openid: str, name: str) -> int:
        """知道某人的昵称后，把所有地方存的 who 刷成昵称。返回改了几处。

        who 里可能带着群信息（「群 XXX | 成员 YYY」），只换人名那一段，
        群那一段保持原样 —— 否则跨群列表里就分不清是哪个群的人了。
        """
        name = str(name or "").strip()
        member_openid = str(member_openid or "").strip()
        if not name or not member_openid:
            return 0
        n = 0
        # _recent / _joined 都是 scope -> OrderedDict(key -> item) 两层结构
        for outer in (self._recent, self._joined):
            for _scope, bucket in outer.items():
                for key, item in bucket.items():
                    if not isinstance(item, dict):
                        continue
                    if key.rsplit(":", 1)[-1] != member_openid:
                        continue
                    old = str(item.get("who") or "")
                    new = _swap_name(old, name)
                    if new != old:
                        item["who"] = new
                        n += 1
        return n

    # ------------------------------------------------------------------ #
    # 认人：知道 openid、但对方还没说过话
    # ------------------------------------------------------------------ #
    def learn(self, group_openid: str, member_openid: str, name: str = "",
              limit: int = None) -> bool:
        """记下一个「知道 openid、但还没说过话」的人。返回是否是新记录。

        三个来源都用这份名单：
          1. 进群事件（GROUP_MEMBER_ADD）—— 只有 openid，没有昵称
          2. 群里有人 @ 他（消息的 mentions 字段）—— openid + 昵称都有
          3. 管理员直接把 openid 报给机器人

        这样 /禁言 列表里就能挑到他，不用等他自己开口。
        """
        if not group_openid or not member_openid:
            return False
        if limit is None:
            limit = getattr(self, "max_keep", 50)
        scope = "group:" + group_openid
        bucket = self._joined.setdefault(scope, OrderedDict())
        key = group_key(group_openid, member_openid)
        is_new = key not in bucket
        who = group_who(group_openid, member_openid, name) if name \
            else "群成员 " + member_openid[:8] + "…"
        bucket[key] = {"who": who, "ts": time.time()}
        bucket.move_to_end(key)
        while len(bucket) > limit:
            bucket.popitem(last=False)
        # 群数量也要封顶，否则加过的群多了内存一直涨
        cap = getattr(self, "max_cached", 500)
        while len(self._joined) > cap:
            oldest = next(iter(self._joined))
            if oldest == scope:
                break                    # 别把刚写的这个群删了
            self._joined.pop(oldest, None)
        return is_new

    def known(self, group_openid: str, member_openid: str) -> bool:
        """这个人是不是已经在名单里（说过的也算）。"""
        if not group_openid or not member_openid:
            return False
        scope = "group:" + group_openid
        key = group_key(group_openid, member_openid)
        return key in (self._recent.get(scope) or {}) or key in (self._joined.get(scope) or {})

    def joined(self, group_openid: str, member_openid: str, limit: int = None,
               name: str = "") -> None:
        """记下一个刚进群的成员（learn 的别名，语义更明确）。"""
        self.learn(group_openid, member_openid, name=name, limit=limit)

    def left(self, group_openid: str, member_openid: str) -> bool:
        """成员退群，从「进群名单」里删掉。返回是否真的删掉了。"""
        if not group_openid or not member_openid:
            return False
        scope = "group:" + group_openid
        bucket = self._joined.get(scope) or {}
        return bucket.pop(group_key(group_openid, member_openid), None) is not None

    def joined_list(self, scope: str) -> list:
        """某个群里「进过群但还没发过言」的人（按进群时间倒序）。"""
        bucket = self._joined.get(scope) or {}
        spoken = self._recent.get(scope) or {}
        out = []
        for key, item in reversed(list(bucket.items())):
            if key in spoken:
                continue                 # 已经说过话了，走 _recent 那条路
            out.append({
                "key": key,
                "who": item["who"],
                "ts": item["ts"],
                "spoken": False,
                "count": 0,
                "left": self.remaining(key),
                "scope": scope,
            })
        return out

    # ------------------------------------------------------------------ #
    def recent(self, scope: str) -> list:
        """某个作用域里最近出现过的人（说过的 + 刚进群的），按时间倒序，带序号。"""
        rows = []
        bucket = self._recent.get(scope) or {}
        for key, item in bucket.items():
            rows.append({
                "key": key,
                "who": item["who"],
                "count": item["count"],
                "ts": item["ts"],
                "spoken": True,
                "left": self.remaining(key),
                "scope": scope,
            })
        rows.extend(self.joined_list(scope))
        rows.sort(key=lambda x: x["ts"], reverse=True)
        out = []
        for idx, item in enumerate(rows, start=1):
            out.append(dict(item, index=idx))
        return out

    def recent_all(self, limit: int = 20) -> list:
        """**跨群**的最近出现过的人，按时间倒序。

        单聊里要管某个群的群成员时用这个——机器人拿不到对方的 QQ 号，
        只能靠这份全局列表给管理员挑人。
        """
        flat = []
        for scope, bucket in self._recent.items():
            for key, item in bucket.items():
                flat.append({
                    "key": key,
                    "who": item["who"],
                    "count": item["count"],
                    "ts": item["ts"],
                    "spoken": True,
                    "left": self.remaining(key),
                    "scope": scope,
                })
        for scope in self._joined:
            flat.extend(self.joined_list(scope))
        flat.sort(key=lambda x: x["ts"], reverse=True)
        out = []
        for idx, item in enumerate(flat[:limit], start=1):
            out.append(dict(item, index=idx))
        return out

    # ------------------------------------------------------------------ #
    # 序号快照：列表和操作之间可能有人说话，序号会漂，所以先锁一份
    # ------------------------------------------------------------------ #
    def snapshot(self, viewer: str, items: list, ttl: float = 300) -> list:
        self._snapshots[viewer] = {"ts": time.time(), "items": list(items), "ttl": ttl}
        return items

    def resolve(self, viewer: str, index: int):
        """按快照解析序号；快照过期或越界返回 None。"""
        snap = self._snapshots.get(viewer)
        if not snap:
            return None
        if time.time() - snap["ts"] > snap["ttl"]:
            self._snapshots.pop(viewer, None)
            return None
        if 1 <= index <= len(snap["items"]):
            return snap["items"][index - 1]
        return None

    def active(self) -> list:
        """当前所有被静音的人（带序号，方便 /解禁 <序号>）。"""
        now = time.time()
        dead = [k for k, v in self._until.items() if v <= now]
        for k in dead:
            self._until.pop(k, None)

        rows = sorted(self._until.items(), key=lambda kv: kv[1])
        out = []
        for idx, (key, until) in enumerate(rows, start=1):
            who = ""
            scope = scope_of(key)
            rec = (self._recent.get(scope) or {}).get(key)
            if rec:
                who = rec.get("who") or ""
            else:
                rec = (self._joined.get(scope) or {}).get(key)
                if rec:
                    who = rec.get("who") or ""
            out.append({
                "index": idx,
                "key": key,
                "who": who,
                "left": until - now,
            })
        return out

    def snapshot_count(self, viewer: str) -> int:
        """当前快照里有几个人（0 = 没快照或已过期）。"""
        snap = self._snapshots.get(viewer)
        if not snap or time.time() - snap["ts"] > snap["ttl"]:
            return 0
        return len(snap["items"])

    def stats(self) -> dict:
        return {
            "muted": len(self.active()),
            "recent_scopes": len(self._recent),
            "joined_scopes": len(self._joined),
            "joined_total": sum(len(b) for b in self._joined.values()),
        }
