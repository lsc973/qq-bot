# -*- coding: utf-8 -*-
"""群名簿：把 group_openid 换成「读书分享会」这种看得懂的群名。

为什么需要它
------------
群会话 key 是 group:<32位openid>:<32位openid>，日志里两个串挨在一起，
根本看不出是哪个群。平台其实给了群名，但只在**一个接口**里给：

    GET /v2/groups/{group_openid}/info      30 QPM
    -> {"group_openid", "group_name", "group_finger_memo",
        "group_class_text", "group_tags", "group_member_num"}

注意这个接口文档上写着「该接口仅白名单机器人可用」（错误码 11253），
但实测本机器人**能直接调用成功**（AppID 1905768070，2026-10-24 验证）。
所以这里做了容错：调不通就当没有群名，显示退回 openid 短串，不影响回复。

什么时候去查
------------
只在**第一次见到某个群**时查一次，结果落盘（logs/groups.json），
之后重启直接读文件，不再调接口 —— 免得撞 30 QPM 的限制。
"""

import json
import logging
import time
from pathlib import Path

log = logging.getLogger("qqbot")


class GroupBook:
    """group_openid -> 群名 的内存表，可选落盘。

    和 nicks.py 的 NickBook 是一套设计，只是存的东西不一样。
    """

    def __init__(self, cfg: dict = None, base_dir: Path = None):
        self._names: dict = {}          # gid -> {"name": str, "ts": float, "seq": int}
        self._seq = 0
        self._dirty = False
        self._last_save = 0.0
        self._tried: set = set()        # 查过但没查到的群，别反复打接口
        self.base_dir = Path(base_dir) if base_dir else Path(__file__).resolve().parent
        self.apply(cfg or {})
        if self.persist:
            self.load()

    # ------------------------------------------------------------------ #
    def apply(self, cfg: dict) -> None:
        cfg = cfg or {}
        self.enabled = bool(cfg.get("enabled", True))
        self.persist = bool(cfg.get("persist", True))
        self.fetch = bool(cfg.get("fetch", True))
        self.max_entries = max(10, int(cfg.get("max_entries", 500) or 500))
        self.save_interval = float(cfg.get("save_interval", 30) or 30)
        name = str(cfg.get("file") or "groups.json").strip() or "groups.json"
        self.path = self.base_dir / "logs" / name

    # ------------------------------------------------------------------ #
    def remember(self, gid: str, name: str) -> bool:
        """记下「这个群叫这个名字」。返回是否真的更新了。"""
        if not self.enabled:
            return False
        gid = str(gid or "").strip()
        name = str(name or "").strip()
        if not gid or not name or gid == "unknown":
            return False
        if len(name) > 40:
            name = name[:40] + "…"

        old = self._names.get(gid)
        if old and old.get("name") == name:
            self._seq += 1
            old["ts"] = time.time()
            old["seq"] = self._seq
            return False

        self._seq += 1
        self._names[gid] = {"name": name, "ts": time.time(), "seq": self._seq}
        self._dirty = True
        self._evict()
        if old is None:
            log.debug("[群名] 新记下 %s… = %s", gid[:8], name)
        else:
            log.debug("[群名] %s… 改名：%s -> %s", gid[:8], old.get("name"), name)
        return True

    def _evict(self) -> None:
        over = len(self._names) - self.max_entries
        if over <= 0:
            return
        stale = sorted(self._names.items(),
                       key=lambda kv: (kv[1].get("ts", 0), kv[1].get("seq", 0)))
        for gid, _ in stale[:over]:
            self._names.pop(gid, None)
        log.debug("[群名] 超过 %d 条，淘汰了 %d 个", self.max_entries, over)

    # ------------------------------------------------------------------ #
    def get(self, gid: str) -> str:
        """查群名；没有就返回空串。"""
        if not self.enabled:
            return ""
        item = self._names.get(str(gid or "").strip())
        return str(item.get("name") or "") if item else ""

    def label(self, gid: str, fallback: str = "") -> str:
        return self.get(gid) or fallback

    def forget(self, gid: str) -> bool:
        return self._names.pop(str(gid or "").strip(), None) is not None

    def known(self, gid: str) -> bool:
        return bool(self.get(gid))

    def should_fetch(self, gid: str) -> bool:
        """这个群要不要去调接口查名字。

        条件：开着、还没查到、这次运行里也没查过（失败过的就别反复打）。
        """
        if not (self.enabled and self.fetch):
            return False
        gid = str(gid or "").strip()
        if not gid or gid == "unknown":
            return False
        if gid in self._names or gid in self._tried:
            return False
        return True

    def mark_tried(self, gid: str) -> None:
        self._tried.add(str(gid or "").strip())

    def top(self, limit: int = 10) -> list:
        rows = sorted(self._names.items(),
                      key=lambda kv: (kv[1].get("ts", 0), kv[1].get("seq", 0)),
                      reverse=True)
        return [(gid, item.get("name", "")) for gid, item in rows[:limit]]

    def stats(self) -> dict:
        return {"known": len(self._names), "persist": self.persist}

    def stats_text(self) -> str:
        if not self.enabled:
            return "关闭"
        bits = ["已认出 %d 个群" % len(self._names)]
        bits.append("记到 %s" % self.path.name if self.persist else "只在内存里，重启就忘")
        return "，".join(bits)

    def active(self) -> bool:
        return self.enabled

    # ------------------------------------------------------------------ #
    # 落盘
    # ------------------------------------------------------------------ #
    def load(self) -> int:
        """读回上次记下的群名；文件不存在/坏了都当空表。"""
        try:
            if not self.path.is_file():
                return 0
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:
            log.debug("[群名] 读取 %s 失败：%r", self.path.name, exc)
            return 0

        if isinstance(raw, dict) and isinstance(raw.get("names"), dict):
            names = raw["names"]
        else:
            names = raw
        if not isinstance(names, dict):
            return 0

        now = time.time()
        for gid, item in names.items():
            self._seq += 1
            if isinstance(item, str):
                self._names[str(gid)] = {"name": item, "ts": now, "seq": self._seq}
            elif isinstance(item, dict) and item.get("name"):
                self._names[str(gid)] = {
                    "name": str(item["name"]),
                    "ts": float(item.get("ts") or now),
                    "seq": int(item.get("seq") or self._seq),
                }
        self._evict()
        if self._names:
            log.info("[群名] 已载入 %d 个已知群名（%s）", len(self._names), self.path.name)
        return len(self._names)

    def save(self, force: bool = False) -> bool:
        if not self.persist or not self._dirty:
            return False
        now = time.time()
        if not force and now - self._last_save < self.save_interval:
            return False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"updated": now, "names": self._names}
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
            tmp.replace(self.path)
            self._dirty = False
            self._last_save = now
            return True
        except Exception as exc:
            log.debug("[群名] 保存失败：%r", exc)
            return False

    def clear(self) -> int:
        n = len(self._names)
        self._names.clear()
        self._dirty = True
        return n
