# -*- coding: utf-8 -*-
"""昵称簿：把 openid 换成「小明」这种看得懂的名字。

为什么需要它
------------
QQ 群的 member_openid / 单聊的 user_openid 都是 32 位十六进制串，
日志里密密麻麻全是这种串，人根本分不清谁是谁。

好消息是：QQ 的消息事件里 author 对象**本来就带 username（用户昵称）**。
坏消息是：botpy 1.2.1 把 username 丢掉了 ——
    GroupMessage._User.__init__  只读 member_openid
    C2CMessage._User.__init__    只读 user_openid
所以 bot.py 在 on_ready 里替换了这两个事件的解析函数，把 username 补回去
（见 WaitBot._hook_extra_events），再交给这里存起来。

数据从哪来
----------
  1. 有人在群里 @机器人 / 私聊机器人 —— 消息事件里的 author.username
  2. 群里任何人说话（开了「获取群内全部消息」）—— 同上
  3. 有人进群 —— 群成员事件里**没有** username，只能先记 openid

拿不到昵称的时候（比如刚进群的人、或者平台没下发 username），
显示会退回「成员 A1B2C3D4…」这种短 openid，不会变成空白。
"""

import json
import logging
import time
from pathlib import Path

log = logging.getLogger("qqbot")


class NickBook:
    """openid -> 昵称 的内存表，可选落盘。

    只记「最近见过的人」，上限 max_entries，超了淘汰最久没说话的，
    免得跑几个月之后 JSON 长到几兆。
    """

    def __init__(self, cfg: dict = None, base_dir: Path = None):
        self._names: dict = {}          # openid -> {"name": str, "ts": float, "seq": int}
        self._seq = 0                   # 单调递增的序号，用来稳定排序
        self._dirty = False
        self._last_save = 0.0
        self.base_dir = Path(base_dir) if base_dir else Path(__file__).resolve().parent
        self.apply(cfg or {})
        if self.persist:
            self.load()

    # ------------------------------------------------------------------ #
    def apply(self, cfg: dict) -> None:
        cfg = cfg or {}
        self.enabled = bool(cfg.get("enabled", True))
        self.persist = bool(cfg.get("persist", True))
        self.max_entries = max(10, int(cfg.get("max_entries", 2000) or 2000))
        self.save_interval = float(cfg.get("save_interval", 30) or 30)
        name = str(cfg.get("file") or "nicks.json").strip() or "nicks.json"
        self.path = self.base_dir / "logs" / name

    # ------------------------------------------------------------------ #
    def remember(self, openid: str, name: str) -> bool:
        """记下「这个 openid 叫这个名字」。返回是否真的更新了。

        名字没变就不写，避免每次消息都触发落盘。
        """
        if not self.enabled:
            return False
        openid = str(openid or "").strip()
        name = str(name or "").strip()
        if not openid or not name or openid == "unknown":
            return False
        # 太长的名字截一下，日志会换行
        if len(name) > 32:
            name = name[:32] + "…"

        old = self._names.get(openid)
        if old and old.get("name") == name:
            self._seq += 1
            old["ts"] = time.time()
            old["seq"] = self._seq
            return False

        self._seq += 1
        self._names[openid] = {"name": name, "ts": time.time(), "seq": self._seq}
        self._dirty = True
        self._evict()
        if old is None:
            log.debug("[昵称] 新记下 %s… = %s", openid[:8], name)
        else:
            log.debug("[昵称] %s… 改名：%s -> %s", openid[:8], old.get("name"), name)
        return True

    def _evict(self) -> None:
        over = len(self._names) - self.max_entries
        if over <= 0:
            return
        # 按最后活跃时间淘汰最久没出现的（同一秒内用 seq 决定先后）
        stale = sorted(self._names.items(),
                       key=lambda kv: (kv[1].get("ts", 0), kv[1].get("seq", 0)))
        for openid, _ in stale[:over]:
            self._names.pop(openid, None)
        log.debug("[昵称] 超过 %d 条，淘汰了最久没出现的 %d 个", self.max_entries, over)

    # ------------------------------------------------------------------ #
    def get(self, openid: str) -> str:
        """查昵称；没有就返回空串。"""
        if not self.enabled:
            return ""
        item = self._names.get(str(openid or "").strip())
        return str(item.get("name") or "") if item else ""

    def label(self, openid: str, fallback: str = "") -> str:
        """昵称，没有就用调用方给的兜底。"""
        return self.get(openid) or fallback

    def forget(self, openid: str) -> bool:
        return self._names.pop(str(openid or "").strip(), None) is not None

    def top(self, limit: int = 10) -> list:
        """最近活跃的几个人，[(openid, name), ...]。"""
        rows = sorted(self._names.items(),
                      key=lambda kv: (kv[1].get("ts", 0), kv[1].get("seq", 0)),
                      reverse=True)
        return [(openid, item.get("name", "")) for openid, item in rows[:limit]]

    def stats(self) -> dict:
        return {"known": len(self._names), "persist": self.persist}

    def stats_text(self) -> str:
        """给日志用的一句话描述。"""
        if not self.enabled:
            return "关闭"
        bits = ["已认出 %d 个人" % len(self._names)]
        bits.append("记到 %s" % self.path.name if self.persist else "只在内存里，重启就忘")
        return "，".join(bits)

    def active(self) -> bool:
        return self.enabled

    # ------------------------------------------------------------------ #
    # 落盘
    # ------------------------------------------------------------------ #
    def load(self) -> int:
        """读回上次记下的昵称；文件不存在/坏了都当空表。"""
        try:
            if not self.path.is_file():
                return 0
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:
            log.debug("[昵称] 读取 %s 失败：%r", self.path.name, exc)
            return 0

        # 两种格式都认：{"updated":.., "names":{...}} 和裸的 {"openid": "名字"}
        if isinstance(raw, dict) and isinstance(raw.get("names"), dict):
            names = raw["names"]
        else:
            names = raw
        if not isinstance(names, dict):
            return 0

        now = time.time()
        for openid, item in names.items():
            self._seq += 1
            if isinstance(item, str):
                self._names[str(openid)] = {"name": item, "ts": now, "seq": self._seq}
            elif isinstance(item, dict) and item.get("name"):
                self._names[str(openid)] = {
                    "name": str(item["name"]),
                    "ts": float(item.get("ts") or now),
                    "seq": int(item.get("seq") or self._seq),
                }
        self._evict()
        if self._names:
            log.info("[昵称] 已载入 %d 个已知昵称（%s）", len(self._names), self.path.name)
        return len(self._names)

    def save(self, force: bool = False) -> bool:
        """写回磁盘。默认按 save_interval 节流，force=True 立刻写。"""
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
            tmp.replace(self.path)     # 原子替换，写一半断电也不会坏
            self._dirty = False
            self._last_save = now
            return True
        except Exception as exc:
            log.debug("[昵称] 保存失败：%r", exc)
            return False

    def clear(self) -> int:
        n = len(self._names)
        self._names.clear()
        self._dirty = True
        return n
