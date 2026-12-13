# -*- coding: utf-8 -*-
"""把 QQ 接口的报错翻译成人话。

botpy 报错长这样，直接打在日志里，又长又难懂：

    [botpy] 接口请求异常，请求连接: https://api.sgroup.qq.com/v2/groups/xxx/messages,
    错误代码: 400, 返回内容: {'message': '主动消息失败, 无权限', 'code': 40034105,
    'err_code': 40034105, 'trace_id': '83dd...'}, trace_id:83dd...

更麻烦的是它抛出来的 ServerError 里**只有 message 一个字段**，code 和 trace_id
全丢了。所以这里两头一起收：

  * 解析异常自己的文本（能拿到 message）
  * 用 CaptureBotpy 临时挂一个 handler 到 botpy 的 logger 上，把那一行日志里的
    code / trace_id 抠出来

拼成一段「哪里错了 + 为什么 + 怎么办」的说明。
"""

import logging
import re

# --------------------------------------------------------------------------- #
# 错误码 -> 人话
# --------------------------------------------------------------------------- #
# 说明写的是「平台为什么拒绝」，不是「代码哪里写错了」——这些都是 QQ 侧的规则。
#
# 【重要事实】主动消息是允许的，但有前置条件。
# 官方文档（2026-07-21 更新）：
#   https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/overview.html
# 「主动消息：无任何条件。机器人主动触达用户，用户可在客户端关闭「允许主动发送」
#   开关，关闭后主动消息将发送失败。」
#
# 群聊主动消息的实际门槛：
#   1. 群管理员要在手机 QQ 的群设置里打开「机器人主动在群内发言」
#      —— 这个开关默认是开的，但可以关掉
#   2. 频控：Bot 维度 60/qpm（未认证 30/qpm），单关系维度 20/qpm，
#      每个群 1 天最多接收 1000 条
#   3. 用户可以关「允许主动发送」，关了就一律失败
#
# 所以 40034105「主动消息发送失败，无权限」= 上面某一条不满足，
# 最常见的是第 1 条（群里那个开关被关了）或机器人权限设置没开。
#
# 注：旧版 send.md 里写着「主动推送能力于 2025 年 4 月 21 日起不再提供」，
# 那份是过时文档，与现行概述页和接口页矛盾，以现行文档为准。
ACTIVE_MSG_RULES = (
    "主动消息是可以发的，但群里需要管理员在群设置里打开\n"
    "「机器人主动在群内发言」开关（默认开启，可被关掉）。\n"
    "频控：群聊 Bot 维度 60/qpm（未认证 30/qpm），单群 20/qpm、每天 1000 条；\n"
    "单聊 10/qps、每用户 20/qpm、每天 1000 条。\n"
    "用户也可以在 QQ 客户端关掉「允许主动发送」，关掉后主动消息一律失败。"
)

CODE_HINTS = {
    # ---- 主动消息 ----
    40034100: (
        "主动消息发得太频繁，超过频控了。",
        ACTIVE_MSG_RULES
        + "\n降低发送频率，或者等配额恢复再发。",
    ),
    40034105: (
        "主动消息没有权限：多半是群里那个「机器人主动在群内发言」开关被关了。",
        "按顺序排查：\n"
        "  1. 群管理员在手机 QQ 里打开 群设置 →「机器人主动在群内发言」\n"
        "     （这个开关默认是开的，但可以被关掉）\n"
        "  2. 确认机器人还在群里，且账号侧有主动消息能力\n"
        "  3. 确认对方没在客户端关掉「允许主动发送」\n"
        "\n"
        + ACTIVE_MSG_RULES
        + "\n"
        "\n本机器人的处理：窗口内优先走被动回复（不占额度、不受这个开关影响），\n"
        "超出窗口才退回主动消息。所以看到这条报错，说明当时不在被动回复窗口内。",
    ),
    40034101: (
        "机器人不在这个群里。",
        "把机器人重新拉进群再发。",
    ),
    40034128: (
        "被动回复的时间或次数用超了。",
        "被动回复有硬窗口：群聊 5 分钟内、单聊 60 分钟内，每条消息最多回 5 次。\n"
        "超了就会退回主动消息 —— 那要占主动消息额度，还受群开关限制。\n"
        "本机器人会自动判断：窗口内走被动回复，超出窗口退回主动消息。",
    ),
    # ---- 回复用到的 msg_id / event_id ----
    40034005: (
        "回复用的 msg_id 已经过期了。",
        "被动回复必须在收到消息后 5 分钟内（群聊）发出，超时就作废。\n"
        "这也是把模型 timeout 压在 300 秒以内的原因。",
    ),
    304103: (
        "回复用的 msg_id 已经过期了。",
        "收到消息后要尽快回，群聊窗口只有 5 分钟。",
    ),
    40034024: (
        "msg_id 无效，或者不是发给这个机器人的。",
        "msg_id 必须来自本机器人收到的事件，别拿别处的 ID 来回复。",
    ),
    40034025: (
        "event_id 无效。",
        "event_id 必须来自本机器人收到的事件。",
    ),
    40034026: (
        "event_id 已过期。",
        "收到事件后要尽快回。",
    ),
    40034027: (
        "这种事件不支持回复消息。",
        "只有 INTERACTION_CREATE / GROUP_ADD_ROBOT / GROUP_MSG_RECEIVE 等事件能回。",
    ),
    # ---- 消息内容 ----
    40054005: (
        "这条消息被判定成重复发送了。",
        "同一个 msg_id + msg_seq 只能发一次。换个 msg_seq 重发就行"
        "（机器人已经会自动用 msg_seq=2 重试一次）。",
    ),
    40054001: (
        "参数不对。",
        "通常是群 openid / 用户 openid 填错了，或者 msg_type 和内容不匹配。",
    ),
    40054002: (
        "机器人被禁言了。",
        "群管理把机器人禁言了，等解禁，或者让管理员放出来。",
    ),
    40054003: (
        "机器人不是这个群的成员。",
        "机器人被移出群了，重新拉进去。",
    ),
    40054007: (
        "消息太长了，超过平台上限。",
        "把内容截短一点再发。",
    ),
    40054010: (
        "消息里有链接（URL），但没在后台登记过。",
        "QQ 不允许机器人随便发 URL。要去 q.qq.com 后台 → 开发设置 → 消息URL配置\n"
        "把这个域名登记进去，否则带链接的消息一律发不出去。",
    ),
    40054016: (
        "机器人已下线。",
        "开放平台里机器人被下架或停用了，去后台看状态。",
    ),
    22006: (
        "msg_type 和内容对不上。",
        "msg_type=0 要配 content，=2 要配 markdown，=7 要配 media。",
    ),
    22009: (
        "消息发送超频。",
        "降低发送频率，或者把 rate_limit 调小。",
    ),
    # ---- 群 / 会话 ----
    11298: (
        "群不存在，或者机器人不在这个群里。",
        "确认群 openid 没填错，并且机器人已经被拉进那个群。",
    ),
    11244: (
        "没有权限操作这个会话。",
        "机器人可能被移出群了，或者这个 openid 不属于当前机器人"
        "（openid 是「每个机器人一份」的，换个机器人就对不上了）。",
    ),
    # ---- 通用 ----
    304023: (
        "当前是沙箱环境。",
        "沙箱只能给配置过的测试成员发消息，正式用要关掉 sandbox。",
    ),
    40093002: (
        "接口调用太频繁，被限流了。",
        "降低发送频率，或者把 rate_limit 调小一点。",
    ),
}

# 只拿到文字、没有 code 时，靠关键词兜底。
# 顺序有讲究：越具体的放前面（「主动消息」要在「无权限」之前）
MESSAGE_HINTS = [
    ("主动消息", 40034105),
    ("msg_id已过期", 40034005),
    ("msg_id 已过期", 40034005),
    ("已过期", 40034005),
    ("去重", 40054005),
    ("msgseq", 40054005),
    ("被禁言", 40054002),
    ("禁言", 40054002),
    ("不是群成员", 40054003),
    ("非群成员", 40034101),
    ("超频", 22009),
    ("频率", 40093002),
    ("限流", 40093002),
    ("太长", 40054007),
    ("URL", 40054010),
    ("下线", 40054016),
    ("无权限", 40034105),
    ("不存在", 11298),
]

_BOTPY_RE = re.compile(
    r"错误代码:\s*(?P<status>\d+).*?返回内容:\s*(?P<content>\{.*?\}),\s*trace_id:\s*(?P<trace>[0-9a-zA-Z]+)",
    re.S,
)
_CODE_RE = re.compile(r"'code':\s*(\d+)")
_MSG_RE = re.compile(r"'message':\s*'([^']*)'")
_ERRCODE_RE = re.compile(r"'err_code':\s*(\d+)")


def parse_botpy_log(text: str) -> dict:
    """从 botpy 打的那行错误日志里抠出 status / code / message / trace_id。"""
    out = {"status": None, "code": None, "message": "", "trace_id": ""}
    if not text:
        return out

    m = _BOTPY_RE.search(text)
    if m:
        out["status"] = int(m.group("status"))
        out["trace_id"] = m.group("trace")
        body = m.group("content")
        mc = _CODE_RE.search(body) or _ERRCODE_RE.search(body)
        if mc:
            out["code"] = int(mc.group(1))
        mm = _MSG_RE.search(body)
        if mm:
            out["message"] = mm.group(1)
        return out

    # 没有完整结构，能捞多少捞多少
    mc = _CODE_RE.search(text) or _ERRCODE_RE.search(text)
    if mc:
        out["code"] = int(mc.group(1))
    mm = _MSG_RE.search(text)
    if mm:
        out["message"] = mm.group(1)
    return out


def hint_for(code=None, message: str = "") -> tuple:
    """返回 (一句话结论, 详细建议)。找不到就返回通用兜底。"""
    if code and code in CODE_HINTS:
        return CODE_HINTS[code]

    low = (message or "").lower()
    for word, mapped in MESSAGE_HINTS:
        if word in message or word in low:
            if mapped in CODE_HINTS:
                return CODE_HINTS[mapped]

    return (
        "QQ 平台拒绝了这次请求。",
        "上面有原始返回内容，可以对照 QQ 开放平台的错误码文档看。",
    )


def explain(code=None, message: str = "", trace_id: str = "",
            action: str = "") -> str:
    """拼成一段给人看的说明。action 是「当时在干什么」，比如「主动发送」。"""
    short, detail = hint_for(code, message)

    head = action or "请求"
    lines = ["%s失败：%s" % (head, short)]

    raw = []
    if code:
        raw.append("错误码 %d" % code)
    if message:
        raw.append("平台原话「%s」" % message)
    if raw:
        lines.append("  " + "，".join(raw))

    for para in detail.split("\n"):
        lines.append("  " + para)

    if trace_id:
        lines.append("  trace_id：%s（找官方排查时报这个）" % trace_id)
    return "\n".join(lines)


def from_exception(exc: Exception, records=None, action: str = "") -> str:
    """把一次失败拼成说明。records 是 CaptureBotpy 抓到的日志文本。"""
    message = str(exc) or exc.__class__.__name__
    code = None
    trace_id = ""

    for text in (records or []):
        info = parse_botpy_log(text)
        if info.get("code"):
            code = info["code"]
        if info.get("message") and not message:
            message = info["message"]
        if info.get("trace_id"):
            trace_id = info["trace_id"]
        if code and trace_id:
            break

    # 异常文本里有时就带着 code（我们自己的包装）
    if code is None:
        mc = re.search(r"\b(4\d{7}|1\d{4})\b", message)
        if mc:
            try:
                code = int(mc.group(1))
            except ValueError:
                pass

    return explain(code=code, message=message, trace_id=trace_id, action=action)


def one_line(text: str) -> str:
    """把多行说明压成一行，给普通日志用。"""
    first = (text or "").split("\n", 1)[0].strip()
    return first or "未知错误"


# --------------------------------------------------------------------------- #
# 抓 botpy 自己打的那行错误日志
# --------------------------------------------------------------------------- #
class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.lines = []

    def emit(self, record):
        try:
            self.lines.append(record.getMessage())
        except Exception:
            pass


class CaptureBotpy:
    """临时挂到 botpy 的 logger 上，收它打出来的报错文本。

        cap = CaptureBotpy()
        with cap:
            await api.post_group_message(...)
        # 出错后 cap.texts 里有原始报错
    """

    LOGGER = "botpy"

    def __init__(self):
        self._handler = _Capture()

    def __enter__(self):
        logging.getLogger(self.LOGGER).addHandler(self._handler)
        return self

    def __exit__(self, *exc_info):
        try:
            logging.getLogger(self.LOGGER).removeHandler(self._handler)
        except Exception:
            pass
        return False

    @property
    def texts(self) -> list:
        return list(self._handler.lines)

    def clear(self):
        self._handler.lines.clear()
