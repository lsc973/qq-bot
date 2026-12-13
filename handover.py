# -*- coding: utf-8 -*-
"""「转人工」：用户发关键词后，**往后记录 N 秒**的对话。

语义：
    用户发「转人工」→ 这一刻开始，记录这个会话接下来 60 秒内的所有收发
    （用户的每一句 + 机器人的每一句）→ 时间到自动收尾。

为什么是往后记：用户找人工，是想让真人看到**他接下来要说的内容**，
而不是他刚才说了什么。

文件落在 logs/handover/ 下，边聊边写，所以中途机器人挂了记录也还在。
"""

import logging
import re
import time
from pathlib import Path

log = logging.getLogger("qqbot")

_UNSAFE = re.compile(r"[^0-9A-Za-z_.-]")


class Handover:
    def __init__(self, cfg: dict, base_dir: Path):
        cfg = cfg or {}
        self.enabled = bool(cfg.get("enabled", True))
        self.keyword = str(cfg.get("keyword") or "转人工").strip()
        self.seconds = float(cfg.get("seconds", 60) or 60)
        self.keep_files = int(cfg.get("keep_files", 200) or 0)
        self.dir = Path(cfg.get("dir") or (Path(base_dir) / "logs" / "handover"))

        # key -> {"path": Path, "ends_at": float, "count": int, "who": str, "scene": str}
        self._windows: dict = {}

    # ------------------------------------------------------------------ #
    def matches(self, text: str) -> bool:
        """消息里带关键词就算（「我要转人工」也能触发）。"""
        return self.enabled and bool(self.keyword) and self.keyword in (text or "")

    # ------------------------------------------------------------------ #
    def start(self, key: str, who: str, scene: str, first_text: str):
        """开启一个记录窗口。

        返回 (状态, 说明)：
            ("started", path)    —— 开了新窗口
            ("busy", 剩余秒数)   —— 这个会话已经在记录了
            ("off", None)        —— 功能关掉了
        """
        if not self.enabled:
            return "off", None

        now = time.time()
        win = self._windows.get(key)
        if win and win["ends_at"] > now:
            return "busy", win["ends_at"] - now

        self.dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(now))
        safe = _UNSAFE.sub("_", key)[-48:]
        path = self.dir / ("%s_%s.md" % (stamp, safe))

        head = [
            "# 转人工记录",
            "",
            "| 项目 | 内容 |",
            "| --- | --- |",
            "| 触发时间 | %s |" % time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
            "| 场景 | %s |" % scene,
            "| 会话 | %s |" % who,
            "| 记录范围 | 触发后 %d 秒 |" % int(self.seconds),
            "",
            "---",
            "",
        ]
        try:
            path.write_text("\n".join(head), encoding="utf-8")
        except OSError as exc:
            log.error("创建转人工记录文件失败：%r", exc)
            return "off", None

        self._windows[key] = {
            "path": path,
            "ends_at": now + self.seconds,
            "count": 0,
            "who": who,
            "scene": scene,
        }
        self.feed(key, "in", first_text)      # 把「转人工」这句本身记进去
        log.info("[%s] %s | 🔔 开始记录 %d 秒 -> %s", scene, who, int(self.seconds), path)
        return "started", path

    # ------------------------------------------------------------------ #
    def feed(self, key: str, direction: str, text: str) -> bool:
        """往正在记录的窗口里追加一条；没有窗口或已过期就返回 False。"""
        win = self._windows.get(key)
        if not win:
            return False
        if time.time() > win["ends_at"]:
            return False

        body = (text or "").strip()
        if not body:
            return False

        who_txt = "用户" if direction == "in" else "机器人"
        block = "**[%s] %s**\n\n%s\n\n" % (
            time.strftime("%H:%M:%S"), who_txt,
            "> " + body.replace("\n", "\n> "),
        )
        try:
            with win["path"].open("a", encoding="utf-8") as fp:
                fp.write(block)
        except OSError as exc:
            log.warning("写转人工记录失败：%r", exc)
            return False

        win["count"] += 1
        return True

    # ------------------------------------------------------------------ #
    def close(self, key: str):
        """收尾：写结束行并移除窗口，返回 (path, 条数) 或 None。"""
        win = self._windows.pop(key, None)
        if not win:
            return None
        try:
            with win["path"].open("a", encoding="utf-8") as fp:
                fp.write("---\n\n_记录结束：%s，共 %d 条_\n" % (
                    time.strftime("%Y-%m-%d %H:%M:%S"), win["count"]))
        except OSError:
            pass
        log.info("[%s] %s | 转人工记录结束，共 %d 条 -> %s",
                 win["scene"], win["who"], win["count"], win["path"])
        self._prune()
        return win["path"], win["count"]

    def remaining(self, key: str) -> float:
        """还有多少秒结束（0 = 没在记录）。"""
        win = self._windows.get(key)
        if not win:
            return 0.0
        left = win["ends_at"] - time.time()
        return max(0.0, left)

    def active(self) -> int:
        return len(self._windows)

    # ------------------------------------------------------------------ #
    def _prune(self) -> None:
        """只保留最近 keep_files 个记录文件。"""
        if self.keep_files <= 0:
            return
        try:
            files = sorted(self.dir.glob("*.md"))
            for old in files[: max(0, len(files) - self.keep_files)]:
                try:
                    old.unlink()
                except OSError:
                    pass
        except Exception as exc:
            log.debug("清理旧的转人工记录失败：%r", exc)
