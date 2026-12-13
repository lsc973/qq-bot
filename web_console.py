# -*- coding: utf-8 -*-
"""Web 控制台 —— 浏览器里的 QQ 模拟器。

机器人跑起来后，用浏览器打开 http://127.0.0.1:8787 就能像在 QQ 里一样聊天：

  * 左边选「你是谁」（单聊 / 某个群）
  * 中间是聊天窗口，直接打字就是发消息，机器人照常回复
  * `/状态` `/概率` `/模型` `/禁言` 这些指令跟 QQ 里完全一样
  * 右上角能看到模型、概率、运行时长
  * 底部日志抽屉能看实时日志（不用去翻 logs/bot.log）

它走的就是真实的 `_reply_fixed()`，所以限速、冷却、记忆、静音全都真实生效。

默认只监听 127.0.0.1（只有本机能访问）。想给别人看就把 host 改成 0.0.0.0，
并且**一定要设 token**，否则谁都能操作你的机器人。
"""

import collections
import json
import logging
import re
import time
from pathlib import Path

try:
    from aiohttp import web
except Exception:                                    # pragma: no cover
    web = None

from console_chat import FakeMessage

log = logging.getLogger("qqbot")

WEB_DIR = Path(__file__).resolve().parent / "web"
LOG_DIR = Path(__file__).resolve().parent / "logs"

# 日志行形如：[2026-10-20 13:46:57] [INFO] 消息内容
_LINE_HEAD = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]\s*\[(\w+)\]\s?(.*)$")

# 单次搜索最多扫这么多命中，防止超大日志拖死服务
MAX_SCAN_HITS = 5000


def _line_time(line: str) -> str:
    m = _LINE_HEAD.match(line)
    return m.group(1) if m else ""


def _line_level(line: str) -> str:
    m = _LINE_HEAD.match(line)
    return m.group(2) if m else ""


def _line_msg(line: str) -> str:
    m = _LINE_HEAD.match(line)
    return m.group(3) if m else line


# --------------------------------------------------------------------------- #
# 日志环形缓冲：给前端的日志抽屉用
# --------------------------------------------------------------------------- #
class LogRing(logging.Handler):
    def __init__(self, capacity: int = 2000):
        super().__init__(logging.INFO)
        self.buf = collections.deque(maxlen=capacity)
        self.seq = 0

    def emit(self, record):
        try:
            self.seq += 1
            self.buf.append({
                "n": self.seq,
                "t": time.strftime("%H:%M:%S", time.localtime(record.created)),
                "date": time.strftime("%Y-%m-%d", time.localtime(record.created)),
                "level": record.levelname,
                "msg": record.getMessage(),
            })
        except Exception:
            pass

    def search(self, keyword: str = "", level: str = "", limit: int = 300,
               days: int = 0):
        """在内存缓冲里搜。返回 (命中列表, 总命中数)。

        keyword 支持多个词（空格分隔），要求全部出现（AND）。
        level   只保留该级别（空 = 全部）；也接受 "WARN" 这种简写。
        days    >0 时只搜最近 N 天（需要缓冲里还留着，重启会清空）。
        """
        words = [w.lower() for w in (keyword or "").split() if w.strip()]
        want = (level or "").strip().upper()
        if want == "WARN":
            want = "WARNING"
        if want == "ERR":
            want = "ERROR"

        cutoff_date = ""
        if days > 0:
            cutoff_date = time.strftime(
                "%Y-%m-%d", time.localtime(time.time() - days * 86400))

        hits = []
        for item in self.buf:
            if want and item["level"] != want:
                continue
            if cutoff_date and item.get("date", "") < cutoff_date:
                continue
            if words:
                low = item["msg"].lower()
                if not all(w in low for w in words):
                    continue
            hits.append(item)

        total = len(hits)
        if limit > 0:
            hits = hits[-limit:]        # 保留最近的 N 条
        return hits, total


# --------------------------------------------------------------------------- #
# Web 控制台
# --------------------------------------------------------------------------- #
class WebConsole:
    def __init__(self, client, cfg: dict = None):
        cfg = cfg or {}
        self.client = client
        self.host = str(cfg.get("host") or "127.0.0.1")
        self.port = int(cfg.get("port") or 8787)
        self.token = str(cfg.get("token") or "").strip()
        self.enabled = bool(cfg.get("enabled", True))

        admins = ((getattr(client, "cfg", {}) or {}).get("commands") or {}).get(
            "admin_openids") or []
        self.me = admins[0] if admins else "WEB_USER"
        self.scene = "QQ单聊"
        self.group = ""

        self.runner = None
        self.url = ""
        self.ring = LogRing()
        self._installed = False

    # ------------------------------------------------------------------ #
    async def start(self) -> bool:
        if not self.enabled:
            return False
        if web is None:
            log.warning("没装 aiohttp，Web 控制台起不来（pip install aiohttp）")
            return False

        if not self._installed:
            logging.getLogger().addHandler(self.ring)
            self._installed = True

        app = web.Application()
        app.add_routes([
            web.get("/", self._index),
            web.get("/api/state", self._api_state),
            web.post("/api/say", self._api_say),
            web.post("/api/identity", self._api_identity),
            web.post("/api/push", self._api_push),
            web.get("/api/logs", self._api_logs),
            web.get("/api/search", self._api_search),
        ])

        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()

        # 端口被占就往后找一个能用的
        last_err = None
        for offset in range(10):
            port = self.port + offset
            try:
                site = web.TCPSite(self.runner, self.host, port)
                await site.start()
                self.port = port
                break
            except OSError as exc:
                last_err = exc
                continue
        else:
            log.error("Web 控制台端口都被占用（试了 %d-%d）：%s",
                      self.port, self.port + 9, last_err)
            await self.runner.cleanup()
            self.runner = None
            return False

        shown = "127.0.0.1" if self.host in ("0.0.0.0", "::") else self.host
        self.url = "http://%s:%d/" % (shown, self.port)
        if self.token:
            self.url += "?token=" + self.token

        log.info("Web 控制台已启动：%s", self.url)
        if self.host not in ("127.0.0.1", "localhost"):
            if self.token:
                log.info("已监听 %s（外部可访问，已启用 token 校验）", self.host)
            else:
                log.warning(
                    "已监听 %s 但**没设 token** —— 同网段的人都能操作你的机器人！"
                    "建议在 config.json 里加 web_console.token", self.host,
                )
        return True

    async def stop(self) -> None:
        if self.runner is not None:
            try:
                await self.runner.cleanup()
            except Exception:
                pass
            self.runner = None
        if self._installed:
            try:
                logging.getLogger().removeHandler(self.ring)
            except Exception:
                pass
            self._installed = False

    # ------------------------------------------------------------------ #
    def _ok(self, data: dict) -> "web.Response":
        return web.json_response(
            data, dumps=lambda o: json.dumps(o, ensure_ascii=False)
        )

    def _authed(self, request) -> bool:
        if not self.token:
            return True
        given = request.query.get("token") or request.headers.get("X-Token") or ""
        return given == self.token

    def _deny(self):
        return self._ok({"error": "token 不对，地址后面加上 ?token=你的token"})

    # ------------------------------------------------------------------ #
    async def _index(self, request):
        page = WEB_DIR / "index.html"
        if not page.is_file():
            return web.Response(text="找不到 web/index.html", status=500)
        return web.Response(
            body=page.read_bytes(),
            content_type="text/html",
            charset="utf-8",
        )

    # ------------------------------------------------------------------ #
    def _state(self) -> dict:
        bot = self.client
        m = getattr(bot, "model", None)
        contacts = list(getattr(bot, "contacts", {}).values())
        contacts.sort(key=lambda x: x.get("ts", 0), reverse=True)
        last = getattr(bot, "last_error", None) or None
        nicks = getattr(bot, "nicks", None)
        groups = getattr(bot, "groups", None)

        def _who(c):
            """会话列表里显示的名字：优先群名/昵称簿，退回记下的 who。"""
            key = c.get("key", "")
            raw = c.get("who", "")
            bits = key.split(":")
            nick_on = nicks is not None and getattr(nicks, "active", lambda: False)()
            grp_on = groups is not None and getattr(groups, "active", lambda: False)()

            if bits[0] == "group" and len(bits) >= 3:
                gname = groups.get(bits[1]) if grp_on else ""
                head = ("群「%s」" % gname) if gname else ("群 %s" % bits[1][:8] + "…")
                tail = (nicks.get(bits[2]) if nick_on else "") or ""
                if not tail:
                    tail = raw.split("|")[-1].strip() if "|" in raw else raw
                return ("%s | %s" % (head, tail)) if tail else head
            if bits[0] == "c2c" and len(bits) >= 2:
                name = nicks.get(bits[1]) if nick_on else ""
                if name:
                    return "用户 %s" % name
            return raw

        return {
            "me": self.me,
            "scene": self.scene,
            "group": self.group,
            "model": getattr(m, "model", "") or "",
            "base_url": getattr(m, "base_url", "") or "",
            "probability": round(getattr(m, "probability", 0) * 100, 1),
            "ready": bool(getattr(m, "ready", False)),
            "uptime": int(time.time() - getattr(bot, "started_at", time.time())),
            "nicks": (nicks.stats() if nicks is not None else {"known": 0, "persist": False}),
            "groups": (groups.stats() if groups is not None else {"known": 0, "persist": False}),
            "last_error": ({"time": last.get("time", ""),
                            "detail": last.get("detail", "")}
                           if last else None),
            "contacts": [
                {"key": c.get("key", ""), "scene": c.get("scene", ""),
                 "who": _who(c), "time": c.get("time", "")}
                for c in contacts[:30]
            ],
        }

    async def _api_state(self, request):
        if not self._authed(request):
            return self._deny()
        return self._ok(self._state())

    # ------------------------------------------------------------------ #
    async def _api_identity(self, request):
        if not self._authed(request):
            return self._deny()
        try:
            data = await request.json()
        except Exception:
            data = {}

        # reset：清空身份，回到默认（白名单第一个人 / 单聊）
        if data.get("reset"):
            admins = ((getattr(self.client, "cfg", {}) or {}).get("commands") or {}).get(
                "admin_openids") or []
            self.me = admins[0] if admins else "WEB_USER"
            self.scene = "QQ单聊"
            self.group = ""
            return self._ok(self._state())

        me = str(data.get("me") or "").strip()
        scene = str(data.get("scene") or "").strip()
        group = str(data.get("group") or "").strip()
        key = str(data.get("key") or "").strip()

        # 选了一个已有会话 → 直接从 key 里拆出身份
        if key:
            bits = key.split(":")
            if bits[0] == "group" and len(bits) >= 3:
                scene, group, me = "QQ群", bits[1], bits[2]
            elif bits[0] == "c2c" and len(bits) >= 2:
                scene, group, me = "QQ单聊", "", bits[1]

        # 群聊必须两个 ID 都有：群 openid + 成员 openid
        if scene == "QQ群" and group and not (me or self.me):
            return self._ok({
                "error": "群聊需要「群 openid」和「用户 openid」两个 ID",
            })

        if me:
            self.me = me
        if scene in ("QQ单聊", "QQ群"):
            self.scene = scene
        if self.scene == "QQ单聊":
            self.group = ""
        elif group:
            self.group = group
        elif not self.group:
            # 想进群却没给群号 → 保持单聊
            self.scene = "QQ单聊"

        return self._ok(self._state())

    # ------------------------------------------------------------------ #
    async def _api_say(self, request):
        if not self._authed(request):
            return self._deny()
        try:
            data = await request.json()
        except Exception:
            data = {}

        text = str(data.get("text") or "").strip()
        if not text:
            return self._ok({"replies": [], "elapsed": 0, "note": "空消息"})

        group = self.group if self.scene == "QQ群" else ""
        msg = FakeMessage(text, self.me, group)

        started = time.monotonic()
        error = ""
        try:
            await self.client._reply_fixed(msg, self.scene)
        except Exception as exc:
            log.exception("Web 控制台处理消息出错")
            error = str(exc)
        elapsed = time.monotonic() - started

        replies = [str(r) for r in msg.replies]
        return self._ok({
            "replies": replies,
            "elapsed": round(elapsed, 2),
            "error": error,
            "blocked": (not replies and not error),
            "state": self._state(),
        })

    # ------------------------------------------------------------------ #
    async def _api_push(self, request):
        if not self._authed(request):
            return self._deny()
        try:
            data = await request.json()
        except Exception:
            data = {}

        text = str(data.get("text") or "").strip()
        if not text:
            return self._ok({"ok": False, "error": "内容为空"})

        key = (("group:%s:%s" % (self.group, self.me))
               if self.scene == "QQ群" else ("c2c:%s" % self.me))
        passive = self.client._passive_credential(key, consume=False) if hasattr(
            self.client, "_passive_credential") else None
        ok, err = await self.client.push_message(key, text)
        return self._ok({
            "ok": ok, "error": err, "key": key,
            "mode": "passive" if passive else "active",
            "modeText": ("被动回复（不占主动消息额度）" if passive
                         else "主动消息（受频控限制）"),
        })

    # ------------------------------------------------------------------ #
    async def _api_logs(self, request):
        if not self._authed(request):
            return self._deny()
        try:
            since = int(request.query.get("since") or 0)
        except ValueError:
            since = 0
        lines = [x for x in list(self.ring.buf) if x["n"] > since]
        return self._ok({"lines": lines, "next": self.ring.seq})

    # ------------------------------------------------------------------ #
    async def _api_search(self, request):
        """搜日志。

        查询参数：
            q       关键词，空格分隔多个词（AND）
            level   级别过滤（ERROR / WARNING / INFO …，空 = 全部）
            days    只搜最近 N 天（0 = 全部）
            source  buffer（内存缓冲，默认）/ file（日志文件）/ both
            limit   最多返回多少条（默认 300）
        """
        if not self._authed(request):
            return self._deny()

        q = (request.query.get("q") or "").strip()
        level = (request.query.get("level") or "").strip()
        source = (request.query.get("source") or "buffer").strip().lower()
        try:
            days = int(request.query.get("days") or 0)
        except ValueError:
            days = 0
        try:
            limit = int(request.query.get("limit") or 300)
        except ValueError:
            limit = 300
        limit = max(1, min(limit, 2000))

        out = []

        if source in ("buffer", "both"):
            # limit 传 0 = 不截断，才能算真实命中总数
            hits, _t = self.ring.search(q, level, 0, days)
            for h in hits:
                out.append({
                    "n": h["n"],
                    "time": "%s %s" % (h.get("date", ""), h["t"]),
                    "level": h["level"],
                    "msg": h["msg"],
                    "src": "buffer",
                })

        if source in ("file", "both"):
            # 0 = 不截断，才能算出真实命中总数
            out.extend(self._search_files(q, level, days, 0))

        # 文件结果和缓冲结果可能重叠，按时间排一下
        out.sort(key=lambda x: x.get("time", ""))
        total = len(out)            # 真实命中总数
        if len(out) > limit:
            out = out[-limit:]      # 只回最近 N 条，但 total 不缩水

        return self._ok({
            "q": q,
            "level": level,
            "days": days,
            "source": source,
            "total": total,
            "shown": len(out),
            "lines": out,
        })

    # ------------------------------------------------------------------ #
    def _search_files(self, q: str, level: str, days: int, limit: int) -> list:
        """在 logs/*.log 里搜（含按天切分的历史文件）。

        limit = 0 表示不截断（用来算命中总数）。
        """
        log_dir = LOG_DIR
        if not log_dir.is_dir():
            return []

        words = [w.lower() for w in (q or "").split() if w.strip()]
        want = (level or "").strip().upper()
        if want == "WARN":
            want = "WARNING"
        if want == "ERR":
            want = "ERROR"

        cutoff = 0.0
        if days > 0:
            cutoff = time.time() - days * 86400

        hits = []
        try:
            files = sorted(log_dir.glob("*.log"))
        except OSError:
            return []

        for path in files:
            try:
                if cutoff and path.stat().st_mtime < cutoff:
                    continue
                with path.open("r", encoding="utf-8", errors="replace") as fp:
                    for line in fp:
                        line = line.rstrip("\n")
                        if not line:
                            continue
                        if want and ("[%s]" % want) not in line:
                            continue
                        if words:
                            low = line.lower()
                            if not all(w in low for w in words):
                                continue
                        hits.append({
                            "n": 0,
                            "time": _line_time(line),
                            "level": _line_level(line),
                            "msg": line,
                            "src": path.name,
                        })
                        if len(hits) >= MAX_SCAN_HITS:
                            # 防御：超大日志别把内存吃光，到上限就停
                            break
            except OSError:
                continue

        return hits if limit <= 0 else hits[-limit:]
