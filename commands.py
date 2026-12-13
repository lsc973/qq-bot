# -*- coding: utf-8 -*-
"""群内 / 单聊指令：不改文件、不重启，直接在 QQ 里调整机器人。

默认前缀是 "/"，可用 config.json 的 commands.prefix 改。

安全：如果 commands.admin_openids 填了 openid，那么**只有名单里的人**能用
（自己的 openid 可以从 logs/bot.log 里查到，格式是 "用户 XXXX | 收到消息"）。
留空 = 所有人都能用（不建议在公开群里这么干）。
"""

import logging

log = logging.getLogger("qqbot")

HELP_TEXT = (
    "可用指令：\n"
    "  /状态          看当前模型、概率、记忆条数\n"
    "  /概率 40       把命中概率改成 40%\n"
    "  /模型          列出可选的模型\n"
    "  /模型 3        切到第 3 个模型\n"
    "  /清空          清空我记住的对话\n"
    "  /禁言          看最近出现过的人（带序号）\n"
    "  /禁言 1 600    把 1 号禁言 600 秒（省略秒数就 10 分钟）\n"
    "  /禁言 @某人    直接禁言被 @ 的人，不用管序号\n"
    "  /禁言 <openid> 600  直接报 openid 禁言\n"
    "  /解禁 1        解除 1 号的禁言\n"
    "  /禁言列表      看当前谁被禁言\n"
    "  /昵称          看都认出了哪些人\n"
    "  /昵称 <openid> 查某个 openid 叫什么\n"
    "  /群名          看都认出了哪些群\n"
    "  /群名 <openid> 查某个群叫什么\n"
    "  /重载          重新读取 config.json / config.local.json\n"
    "  /帮助          显示这份说明\n"
    "\n"
    "（/模型、/概率 只在本次运行有效，重启后恢复配置文件里的值）"
)

ALIASES = {
    "帮助": "help", "help": "help", "h": "help", "?": "help",
    "状态": "status", "status": "status",
    "概率": "prob", "prob": "prob", "probability": "prob", "p": "prob",
    "模型": "model", "model": "model", "m": "model",
    "清空": "clear", "clear": "clear", "reset": "clear",
    "重载": "reload", "reload": "reload",
    "禁言": "mute", "mute": "mute", "禁言列表": "mutelist", "mutelist": "mutelist",
    "解禁": "unmute", "unmute": "unmute",
    "昵称": "whois", "whois": "whois", "名字": "whois", "nick": "whois",
    "群名": "gname", "gname": "gname", "群名字": "gname", "group": "gname",
}

# 这些指令需要管理员权限（没配白名单时所有人都能用）
ADMIN_ONLY = {"mute", "unmute", "mutelist"}


class CommandRouter:
    def __init__(self, bot, cfg: dict):
        self.bot = bot
        c = cfg.get("commands") or {}
        self.enabled = bool(c.get("enabled", True))

        # 支持单个前缀（"/"）或一组前缀（["/", "#"]）
        raw = c.get("prefixes")
        if raw is None:
            raw = c.get("prefix")
        if raw is None:
            raw = "/"
        if isinstance(raw, str):
            raw = [raw]

        # 保序去重（配置里谁在前谁就是主前缀），再稳定地按长度降序排
        # ——长度排序是为了让 "##" 优先于 "#"，同时不打乱等长前缀的先后
        ordered = []
        for item in raw:
            p = str(item).strip()
            if p and p not in ordered:
                ordered.append(p)
        ordered.sort(key=len, reverse=True)

        self.prefixes = ordered or ["/"]
        self.prefix = self.prefixes[0]           # 显示用的主前缀

        admins = c.get("admin_openids") or []
        self.admin_openids = {str(a).strip() for a in admins if str(a).strip()}
        # 配了白名单 = 只有名单里的人能用（所有指令都管）；没配 = 所有人可用
        self.require_auth = bool(self.admin_openids)
        self.open_to_all = not self.admin_openids

    # ------------------------------------------------------------------ #
    def _hit(self, text: str):
        """返回命中的前缀；没命中返回 None。"""
        for p in self.prefixes:
            if text.startswith(p):
                return p
        return None

    def matches(self, text: str) -> bool:
        return self.enabled and bool(text) and self._hit(text) is not None

    def parse(self, text: str):
        prefix = self._hit(text)
        if not prefix:
            return "", ""
        body = text[len(prefix):].strip()
        if not body:
            return "", ""
        parts = body.split(None, 1)
        name = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        return ALIASES.get(name, name), arg

    def allowed(self, sender: str) -> bool:
        return (not self.require_auth) or (sender in self.admin_openids)

    def is_admin(self, sender: str) -> bool:
        """配了名单就只认名单；没配时"所有人都是管理员"。"""
        return (not self.require_auth) or (sender in self.admin_openids)

    # ------------------------------------------------------------------ #
    async def handle(self, message, identity: str, sender: str, text: str):
        """处理一条指令，返回要回复的文字；返回 None 表示不用回。"""
        name, arg = self.parse(text)

        # 权限先判：配了白名单就只认名单里的人，连 /帮助 都不给
        if not self.allowed(sender):
            log.warning("拒绝指令 %r：%s 不在 admin_openids 里", name, sender)
            return "没有权限用这个指令。"

        if name == "help":
            return HELP_TEXT + "\n当前可用前缀：%s" % " ".join(self.prefixes)

        if name not in ("status", "clear", "prob", "model", "reload",
                        "mute", "unmute", "mutelist", "whois", "gname"):
            return "不认识的指令：%s%s\n\n%s" % (self.prefix, name or "", HELP_TEXT)

        # 禁言类指令更敏感：即使名单没配也要求是管理员
        if name in ADMIN_ONLY and not self.is_admin(sender):
            log.warning("拒绝 %s：%s 不是管理员", name, sender)
            return "只有管理员能用这个指令。"

        try:
            if name == "status":
                return self.bot.status_text(identity)
            if name == "clear":
                return self.bot.clear_memory(identity)
            if name == "prob":
                return self.bot.set_probability(arg)
            if name == "model":
                return await self.bot.switch_model(arg)
            if name == "reload":
                return await self.bot.reload_config()
            if name == "mute":
                return await self.bot.mute_command(
                    identity, arg, mentions=getattr(message, "mentions", None) or [])
            if name == "unmute":
                return await self.bot.unmute_command(identity, arg)
            if name == "mutelist":
                return self.bot.mute_list(identity)
            if name == "whois":
                return self.bot.whois_command(arg)
            if name == "gname":
                return await self.bot.gname_command(arg)
        except Exception as exc:      # 指令出错不能把机器人搞崩
            log.exception("处理指令 %s 时出错", name)
            return "指令执行失败：%r" % (exc,)

        return None
