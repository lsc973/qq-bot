# -*- coding: utf-8 -*-
"""验证 Web 控制台的 /api/state 会把最近一次发送失败带出去。不启服务器。

跑：python _test_web_state.py
"""
import io
import sys
import time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from web_console import WebConsole   # noqa: E402

ok = 0
fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  [OK] %s" % name)
    else:
        fail += 1
        print("  [FAIL] %s %s" % (name, extra))


class FakeModel:
    model = "qwen2.5:7b-16k"
    base_url = "http://127.0.0.1:11434/v1"
    probability = 1.0
    ready = True


class FakeClient:
    cfg = {"commands": {"admin_openids": ["CB8A131007DA25729330DA8B327F432D"]}}
    model = FakeModel()
    started_at = time.time() - 125
    contacts = {}
    last_error = None


client = FakeClient()
wc = WebConsole(client, {"enabled": False})

print("=== 1. 没有错误时 ===")
s = wc._state()
print("  last_error = %r" % (s["last_error"],))
check("last_error 为 None", s["last_error"] is None)
check("模型名带出来了", s["model"] == "qwen2.5:7b-16k")
check("概率 100", s["probability"] == 100.0)
check("uptime > 100", s["uptime"] > 100)

print()
print("=== 2. 有错误时 ===")
client.last_error = {
    "ts": time.time(),
    "time": "2026-10-23 13:33:02",
    "where": "QQ群 成员 CB8A13…",
    "action": "主动发送",
    "detail": "发送失败：主动消息发不出去：QQ 平台已于 2025-04-21 下线主动推送能力。\n  错误码 40034105",
}
s = wc._state()
print("  last_error = %r" % (s["last_error"],))
check("带出来了", s["last_error"] is not None)
check("有 time", s["last_error"]["time"] == "2026-10-23 13:33:02")
check("有 detail", "40034105" in s["last_error"]["detail"])
check("只暴露 time/detail 两个字段", set(s["last_error"]) == {"time", "detail"})

print()
print("=== 3. 清掉后 ===")
client.last_error = None
s = wc._state()
check("又变回 None", s["last_error"] is None)

print()
print("通过 %d 项，失败 %d 项" % (ok, fail))
sys.exit(1 if fail else 0)
