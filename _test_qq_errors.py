# -*- coding: utf-8 -*-
"""qq_errors 的自测。跑：python _test_qq_errors.py"""
import io
import logging
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from qq_errors import (CaptureBotpy, explain, from_exception, hint_for,
                       one_line, parse_botpy_log)

logging.basicConfig(level=logging.WARNING, format="%(name)s %(levelname)s %(message)s")
# 测试里往 botpy logger 塞假日志，别让它冒泡到 stderr 干扰输出
logging.getLogger("botpy").propagate = False

RAW = (
    "[botpy] 接口请求异常，请求连接: "
    "https://api.sgroup.qq.com/v2/groups/ABC/messages, 错误代码: 400, "
    "返回内容: {'message': '主动消息失败, 无权限', 'code': 40034105, "
    "'err_code': 40034105, 'trace_id': '83dd7065'}, trace_id:83dd7065"
)


class FakeErr(Exception):
    pass


ok = 0
fail = 0


def check(name, cond):
    global ok, fail
    if cond:
        ok += 1
        print("  [OK] %s" % name)
    else:
        fail += 1
        print("  [FAIL] %s" % name)


print("=== 1. 解析 botpy 日志 ===")
info = parse_botpy_log(RAW)
print("  %r" % (info,))
check("status=400", info["status"] == 400)
check("code=40034105", info["code"] == 40034105)
check("message", info["message"] == "主动消息失败, 无权限")
check("trace_id", info["trace_id"] == "83dd7065")

print()
print("=== 2. CaptureBotpy 抓日志 ===")
cap = CaptureBotpy()
with cap:
    logging.getLogger("botpy").error(RAW)
check("抓到 1 行", len(cap.texts) == 1)

detail = from_exception(FakeErr("主动消息失败, 无权限"), cap.texts, action="主动发送")
print()
print(detail)
print()
check("含错误码", "40034105" in detail)
check("含 trace_id", "83dd7065" in detail)
check("含建议", "被动回复" in detail)

print()
print("=== 3. 只给异常文本（没有 code）===")
d2 = from_exception(FakeErr("主动消息失败, 无权限"), None, action="回复")
print(d2)
check("关键词兜底命中", "主动消息" in d2)
check("说清是群里开关", "机器人主动在群内发言" in d2)
check("给出频控数字", "60/qpm" in d2)
check("提到用户侧开关", "允许主动发送" in d2)
check("不再写「已下线」", "下线" not in d2)
check("不再写 2025-04-21", "2025-04-21" not in d2)
check("不再写「没开通能力」", "没开通主动消息能力" not in d2)
check("说了先试被动回复", "被动回复" in d2)

print()
print("=== 4. 完全未知错误 ===")
d3 = from_exception(FakeErr("Connection reset by peer"), None, action="回复")
print(d3)
check("有兜底文案", "QQ 平台拒绝" in d3)

print()
print("=== 5. 其它错误码 ===")
for code, word in [(40054005, "重复"), (40093002, "限流"), (11298, "群不存在")]:
    short, _ = hint_for(code, "")
    print("  %d -> %s" % (code, short))
    check("%d 命中「%s」" % (code, word), word in short)

print()
print("=== 5b. 按官方错误码表核对（之前写错的几个）===")
cases = [
    (40054002, "禁言", "机器人被禁言"),
    (40054003, "不是这个群的成员", "机器人不是群成员"),
    (40054007, "太长", "消息长度超限"),
    (40054010, "URL", "不允许发 URL"),
    (40054016, "下线", "机器人已下线"),
    (40034100, "频控", "主动消息超频"),
    (40034101, "不在这个群里", "机器人非群成员"),
    (40034128, "时间或次数", "被动回复超时/超次数"),
    (40034005, "过期", "msg_id 过期"),
    (304103, "过期", "msg_id 过期（旧码）"),
]
for code, word, name in cases:
    short, _ = hint_for(code, "")
    print("  %-9s %s" % (code, short))
    check("%s 命中「%s」" % (name, word), word in short)

print()
print("=== 5c. 关键词兜底不能串味 ===")
# 「主动消息失败, 无权限」不能因为含「无权限」就被当成 11244
short, _ = hint_for(None, "主动消息失败, 无权限")
print("  -> %s" % short)
check("优先命中主动消息", "主动消息" in short)
check("说清是群里开关", "机器人主动在群内发言" in short)
check("没串成 11244", "操作这个会话" not in short)
# 「机器人被禁言」要能识别
short, _ = hint_for(None, "机器人被禁言")
check("禁言能识别", "禁言" in short)

print()
print("=== 6. one_line ===")
line = one_line(detail)
print("  %s" % line)
check("只有一行", "\n" not in line)

print()
print("通过 %d 项，失败 %d 项" % (ok, fail))
sys.exit(1 if fail else 0)
