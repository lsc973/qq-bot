# -*- coding: utf-8 -*-
"""机器人运行时的控制台 —— **这个窗口就是 QQ**。

直接打字 = 以「你」的身份给机器人发一条消息，机器人照常回复。
`/状态` `/概率` `/模型` `/禁言` `/解禁` 这些指令跟 QQ 里**完全一样**，
因为走的就是同一个 `_reply_fixed()` —— 限速、冷却、记忆、静音全都生效。

以 `:` 开头的是本地管理命令（选人、切会话、主动发送）。
QQ 里没有这些，所以单独用 `:` 前缀，绝不会跟 QQ 指令打架。

    :list          看最近的会话（带序号）
    :as <序号>      扮演第 N 个会话里的那个人
    :g <群openid>   切到某个群
    :c <用户openid> 切到某个单聊
    :me <openid>    直接指定"我"是谁
    :info          看当前扮演谁
    :send <内容>    以机器人身份发到当前会话（真发到 QQ；窗口内走被动回复）
    :quit          退出机器人
"""

import asyncio
import logging
import sys
import threading

from console_chat import FakeMessage

log = logging.getLogger("qqbot")

HELP = """\
  直接打字 = 以你的身份发一条 QQ 消息，机器人照常回复
  /开头的 = QQ 指令，跟 QQ 里一模一样（/状态 /概率 /模型 /禁言 …）

  本地管理命令（QQ 里没有）：
    :list            看最近的会话（带序号）
    :as <序号>        扮演第 N 个会话里的那个人
    :g <群openid>     切到某个群
    :c <用户openid>   切到某个单聊
    :me <openid>      直接指定"我"是谁
    :info            看当前扮演谁
    :send <内容>      以机器人身份发到当前会话（真发到 QQ；窗口内走被动回复）
    :quit            退出机器人
"""


class ConsoleSender:
    """在机器人跑着的时候，把控制台变成 QQ。"""

    def __init__(self, client, cfg: dict = None):
        cfg = cfg or {}
        self.client = client
        self.enabled = bool(cfg.get("enabled", True))
        self.allow_send = bool(cfg.get("allow_send", True))
        self._thread = None
        self._stop = threading.Event()

        admins = ((getattr(client, "cfg", {}) or {}).get("commands") or {}).get(
            "admin_openids") or []
        self.me = admins[0] if admins else "CONSOLE_USER"
        self.scene = "QQ单聊"
        self.group = ""

    # ------------------------------------------------------------------ #
    def start(self) -> bool:
        """起一个后台线程读控制台。返回是否真的起来了。"""
        if not self.enabled or not self.allow_send:
            return False
        try:
            if not sys.stdin or not sys.stdin.isatty():
                # 服务模式（systemd / 重定向）下没有交互终端，别抢 stdin
                log.debug("stdin 不是终端，控制台不启用")
                return False
        except Exception:
            return False

        self._thread = threading.Thread(
            target=self._read_loop, name="console-qq", daemon=True
        )
        self._thread.start()
        return True

    # ------------------------------------------------------------------ #
    def _read_loop(self) -> None:
        # 等事件循环真正跑起来，否则 run_coroutine_threadsafe 会失败
        loop = getattr(self.client, "loop", None)
        waited = 0.0
        while loop is None or not loop.is_running():
            if self._stop.wait(0.2):
                return
            waited += 0.2
            if waited > 30:
                log.debug("事件循环 30 秒还没起来，控制台放弃")
                return
            loop = getattr(self.client, "loop", None)

        self._print_ready()

        while not self._stop.is_set():
            try:
                line = input("你 > ")
            except (EOFError, KeyboardInterrupt):
                return
            except Exception:
                return

            line = (line or "").replace("\ufeff", "").replace("\u200b", "")
            if not line.strip():
                continue

            try:
                fut = asyncio.run_coroutine_threadsafe(
                    self.handle_line(line.strip()), loop
                )
                fut.result(timeout=180)      # 等它做完，保证输出顺序不乱
            except Exception as exc:
                print("  [错误] %r" % (exc,))

    def _print_ready(self) -> None:
        print()
        print("  " + "-" * 62)
        print("  控制台已就绪 —— 这个窗口就是 QQ")
        print("    直接打字 = 以你的身份发消息，机器人照常回复")
        print("    /状态 /概率 /模型 /禁言 … 跟 QQ 里一模一样")
        print("    :help  看本地管理命令（选人、切群、主动发送）")
        print("  " + "-" * 62)
        self._info()

    # ------------------------------------------------------------------ #
    async def handle_line(self, line: str) -> None:
        low = line.lower()

        if low in (":help", ":?", ":h"):
            print(HELP)
            return

        if low in (":quit", ":q", ":exit"):
            print("  正在退出机器人 ...")
            self._stop.set()
            await self._shutdown()
            return

        if low in (":list", ":ls", ":l"):
            self._show_list()
            return

        if low in (":info", ":i"):
            self._info()
            return

        if low.startswith(":as "):
            self._do_as(line)
            return

        if low.startswith(":g "):
            arg = line.split(None, 1)[1].strip()
            self.scene, self.group = "QQ群", arg
            self._info()
            return

        if low.startswith(":c "):
            arg = line.split(None, 1)[1].strip()
            self.scene, self.group, self.me = "QQ单聊", "", arg
            self._info()
            return

        if low.startswith(":me "):
            self.me = line.split(None, 1)[1].strip()
            self._info()
            return

        if low.startswith(":send "):
            await self._do_send(line.split(None, 1)[1])
            return

        if line.startswith(":"):
            print("  不认识的本地命令，输入 :help 看用法。")
            return

        # ---------------- 其余全部当作一条 QQ 消息 ----------------
        await self._simulate(line)

    # ------------------------------------------------------------------ #
    async def _simulate(self, text: str) -> None:
        """把一行文字当成 QQ 消息，走真实的处理流程。"""
        group = self.group if self.scene == "QQ群" else ""
        msg = FakeMessage(text, self.me, group)

        before = getattr(self.client, "last_error", None)
        await self.client._reply_fixed(msg, self.scene)

        if msg.replies:
            for reply in msg.replies:
                lines = str(reply).splitlines() or [""]
                print("机器人 > %s" % lines[0])
                for ln in lines[1:]:
                    print("         %s" % ln)
        else:
            print("         （没有回复 —— 跟 QQ 一样：可能被限速 / 冷却 / 静音挡掉了）")

        # 发送失败会记在 client.last_error 上，这里显式打出来
        err = getattr(self.client, "last_error", None)
        if err and err is not before and not msg.replies:
            print()
            for ln in str(err.get("detail", "")).splitlines():
                print("     %s" % ln)

    # ------------------------------------------------------------------ #
    def _contacts(self) -> list:
        items = list(getattr(self.client, "contacts", {}).values())
        items.sort(key=lambda x: x.get("ts", 0), reverse=True)
        return items

    def _display_who(self, item: dict) -> str:
        """会话列表里的名字：优先群名/昵称簿，退回记下的 who。"""
        key = item.get("key", "")
        raw = item.get("who", "")
        nicks = getattr(self.client, "nicks", None)
        groups = getattr(self.client, "groups", None)
        nick_on = nicks is not None and getattr(nicks, "active", lambda: False)()
        grp_on = groups is not None and getattr(groups, "active", lambda: False)()

        bits = key.split(":")
        if bits[0] == "group" and len(bits) >= 3:
            gname = groups.get(bits[1]) if grp_on else ""
            head = ("群「%s」" % gname) if gname else ("群 %s…" % bits[1][:8])
            tail = (nicks.get(bits[2]) if nick_on else "") or ""
            if not tail:
                tail = raw.split("|")[-1].strip() if "|" in raw else raw
            return ("%s | %s" % (head, tail)) if tail else head
        if bits[0] == "c2c" and len(bits) >= 2:
            name = nicks.get(bits[1]) if nick_on else ""
            if name:
                return "用户 %s" % name
        return raw

    def _show_list(self) -> None:
        items = self._contacts()
        if not items:
            print("  还没有会话记录（等有人给机器人发条消息，或者用 :g / :c 直接指定）")
            return

        print()
        print("  最近的会话：")
        for idx, item in enumerate(items[:20], start=1):
            print("  %2d) %-6s %s   %s"
                  % (idx, item.get("scene", ""), self._display_who(item),
                     item.get("time", "")))
        nicks = getattr(self.client, "nicks", None)
        groups = getattr(self.client, "groups", None)
        if (nicks is not None and getattr(nicks, "active", lambda: False)()) or \
                (groups is not None and getattr(groups, "active", lambda: False)()):
            print()
            if nicks is not None and getattr(nicks, "active", lambda: False)():
                print("  %s" % nicks.stats_text())
            if groups is not None and getattr(groups, "active", lambda: False)():
                print("  %s" % groups.stats_text())
        print()
        print("  扮演其中一个人：:as <序号>")
        print()

    def _do_as(self, line: str) -> None:
        parts = line.split(None, 1)
        if len(parts) < 2:
            print("  用法：:as <序号>（先 :list 看）")
            return
        try:
            idx = int(parts[1].strip())
        except ValueError:
            print("  序号要是数字")
            return

        items = self._contacts()
        if not 1 <= idx <= len(items):
            print("  序号超出范围（现在有 %d 个）" % len(items))
            return

        item = items[idx - 1]
        bits = str(item.get("key") or "").split(":")
        if bits[0] == "group" and len(bits) >= 3:
            self.scene, self.group, self.me = "QQ群", bits[1], bits[2]
        elif bits[0] == "c2c" and len(bits) >= 2:
            self.scene, self.group, self.me = "QQ单聊", "", bits[1]
        else:
            print("  这个会话看不懂：%s" % item.get("key"))
            return
        self._info()

    def _info(self) -> None:
        print("  [现在你是] %s   |   %s%s"
              % (self.me,
                 self.scene,
                 ("  群 %s" % self.group) if self.group else ""))

    # ------------------------------------------------------------------ #
    async def _do_send(self, text: str) -> None:
        if not self.allow_send:
            print("  主动发消息被配置关掉了（console.allow_send = false）")
            return
        if not text.strip():
            print("  内容不能为空")
            return

        key = (("group:%s:%s" % (self.group, self.me))
               if self.scene == "QQ群" else ("c2c:%s" % self.me))
        # 说明一下这条会走哪种方式：窗口内走被动回复（不占额度），窗口外退回主动消息。
        passive = self.client._passive_credential(key, consume=False) if hasattr(
            self.client, "_passive_credential") else None
        if passive:
            mode = "被动回复（不占主动消息额度）"
            print("  正在以机器人身份发到 %s —— %s ..." % (key, mode))
        else:
            mode = "主动消息（受频控限制）"
            print("  正在以机器人身份发到 %s —— %s ..." % (key, mode))
            print("  提示：不在被动回复窗口内，会走主动消息。群里需要管理员在")
            print("        群设置里打开「机器人主动在群内发言」，否则会报 40034105。")
        before = getattr(self.client, "last_error", None)
        ok, err = await self.client.push_message(key, text)
        if ok:
            print("  ✔ 已发送（%s）：%s" % (mode, text))
        else:
            print("  ✘ 没有发出去")
            for ln in str(err).splitlines():
                print("     %s" % ln)
            if getattr(self.client, "last_error", None) is not before:
                print()

    async def _shutdown(self) -> None:
        try:
            await self.client.close()
        except Exception:
            pass
        try:
            self.client.loop.call_soon_threadsafe(self.client.loop.stop)
        except Exception:
            pass
