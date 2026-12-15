# -*- coding: utf-8 -*-
"""进程互锁守护者（guard_a / guard_b 共用一套代码）。

    guard_a.py  守护 bot.py
    guard_b.py  守护 guard_a.py

两者逻辑完全一样，只是「守护对象」不同，靠本文件名区分。
真正的守护逻辑都在 watchdog.py 里；bot.py 里也内嵌了一份，用于守护 guard_b.py。

行为：
  - 每 POLL 秒检查一次被守护进程是否存活
  - 被守护进程不在 / 心跳超时 → 杀掉残留 → 重新拉起
  - 每 HEARTBEAT 秒写一次自己的心跳
  - 收到 SIGTERM/SIGINT → 安静退出（不再拉起被守护进程）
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

# 自己是哪一个角色（guard_a 和 guard_b 的代码完全一样，靠文件名区分）
ME = Path(__file__).resolve().stem
if ME not in ("guard_a", "guard_b"):
    # 被当成普通脚本运行（比如重命名了），默认按 guard_a 处理
    ME = "guard_a"
TARGET = wd.ROLES[ME]["guards"]
# guard_b 负责守护 guard_a：启动时如果 guard_a 还没起来，立刻拉一次
IS_GUARD_B = (ME == "guard_b")

_stop = False


def _on_signal(signum, frame):
    global _stop
    _stop = True


def main() -> int:
    # 已经在跑就不重复启动（看 pid 文件 + owner 文件，心跳文件可能刚被删）
    if wd.already_running(ME):
        old = wd.read_pid(ME)
        print("[%s] 已在运行（pid=%s），本进程退出" % (ME, old), flush=True)
        return 0

    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    wd.LOG_DIR.mkdir(parents=True, exist_ok=True)
    wd._mark_my_pid(ME)
    wd.write_pid(ME, os.getpid())
    wd.write_hb(ME)
    print("[%s] 启动，守护 %s（pid=%s）" % (ME, TARGET, os.getpid()), flush=True)

    last_hb = 0.0
    last_check = 0.0
    grace_until = 0.0
    # guard_b 是「反向守卫」：它由 bot.py 拉起，所以启动时 guard_a 一般已经在跑；
    # 如果不在，这里立刻把它拉起来，形成闭环。
    if IS_GUARD_B and not wd.already_running(TARGET):
        print("[%s] %s 不在运行，立即拉起" % (ME, TARGET), flush=True)
        wd.spawn(TARGET)
        grace_until = time.time() + wd.GRACE

    while not _stop:
        now = time.time()

        # 心跳（被外部 SIGSTOP 冻结后恢复时，最后心跳会变旧，这里刷新一次）
        if now - last_hb >= wd.HEARTBEAT or (last_hb and now - last_hb > 3 * wd.HEARTBEAT):
            wd.write_hb(ME)
            last_hb = now

        # 检查被守护者
        if now - last_check >= wd.POLL:
            last_check = now
            # 进程刚从 SIGSTOP 恢复：系统时钟跳了一大段，说明它被冻结过。
            # 冻结期间心跳不会更新，别误判卡死，给它一个预热窗口。
            if last_hb and now - last_hb > wd.STALE:
                grace_until = max(grace_until, now + wd.GRACE)
            pid = wd.read_pid(TARGET)
            alive = wd.pid_alive(pid)
            if not alive:
                # pid 文件可能缺失/过期，用 owner 文件再确认一次（防重复拉起）
                opid = wd._owner_pid(TARGET)
                if wd.pid_alive(opid):
                    pid, alive = opid, True
            hb = wd.read_hb(TARGET)
            stale = (hb is None) or (now - hb > wd.STALE)

            if alive and not stale:
                pass  # 健康
            elif alive and stale and now >= grace_until:
                # 进程活着但心跳过期：卡死了
                print("[%s] %s 心跳过期（pid=%s），判定卡死，重启" % (ME, TARGET, pid), flush=True)
                wd.kill_pid(pid)
                wd.clear_role(TARGET)
                grace_until = time.time() + wd.GRACE
                wd.spawn(TARGET)
            elif alive and stale and now < grace_until:
                pass  # 刚拉起还在预热，给点时间
            else:
                # 进程不在
                if pid:
                    print("[%s] %s 已退出（pid=%s），拉起" % (ME, TARGET, pid), flush=True)
                else:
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
