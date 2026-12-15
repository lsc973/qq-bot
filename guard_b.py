# -*- coding: utf-8 -*-
"""进程互锁守护者 guard_b（守护 guard_a）。

guard_a 和 guard_b 的代码完全一样，靠文件名区分角色：
    guard_a.py -> 守护 bot.py
    guard_b.py -> 守护 guard_a.py
"""

from __future__ import annotations

import os
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import watchdog as wd  # noqa: E402

ME = Path(__file__).resolve().stem
if ME not in ("guard_a", "guard_b"):
    ME = "guard_a"
TARGET = wd.ROLES[ME]["guards"]
IS_GUARD_B = (ME == "guard_b")

_stop = False


def _on_signal(signum, frame):
    global _stop
    _stop = True


def main() -> int:
    if wd.is_alive_and_fresh(ME):
        old = wd.read_pid(ME)
        if old and old != os.getpid():
            print("[%s] 已在运行（pid=%s），本进程退出" % (ME, old))
            return 0

    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    wd.LOG_DIR.mkdir(parents=True, exist_ok=True)
    wd.write_pid(ME, os.getpid())
    wd.write_hb(ME)
    print("[%s] 启动，守护 %s（pid=%s）" % (ME, TARGET, os.getpid()), flush=True)

    last_hb = 0.0
    last_check = 0.0
    grace_until = 0.0

    if IS_GUARD_B and not wd.pid_alive(wd.read_pid(TARGET)):
        print("[%s] %s 不在运行，立即拉起" % (ME, TARGET), flush=True)
        wd.spawn(TARGET)
        grace_until = time.time() + wd.GRACE

    while not _stop:
        now = time.time()
        if now - last_hb >= wd.HEARTBEAT:
            wd.write_hb(ME)
            last_hb = now
        if now - last_check >= wd.POLL:
            last_check = now
            pid = wd.read_pid(TARGET)
            alive = wd.pid_alive(pid)
            hb = wd.read_hb(TARGET)
            stale = (hb is None) or (now - hb > wd.STALE)
            if alive and not stale:
                pass
            elif alive and stale and now >= grace_until:
                print("[%s] %s 心跳过期（pid=%s），判定卡死，重启" % (ME, TARGET, pid), flush=True)
                wd.kill_pid(pid)
                wd.clear_role(TARGET)
                grace_until = time.time() + wd.GRACE
                wd.spawn(TARGET)
            else:
                if not alive and pid:
                    print("[%s] %s 已退出（pid=%s），拉起" % (ME, TARGET, pid), flush=True)
                elif not alive:
                    print("[%s] %s 不在运行，拉起" % (ME, TARGET), flush=True)
                wd.clear_role(TARGET)
                grace_until = time.time() + wd.GRACE
                wd.spawn(TARGET)
        time.sleep(0.2)

    print("[%s] 收到退出信号，停止" % ME, flush=True)
    try:
        wd.clear_role(ME)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
