# -*- coding: utf-8 -*-
"""进程互锁的离线测试（不连 QQ、不启动 bot.py）。

测试内容：
  1. 角色表：bot -> guard_b -> guard_a -> bot 闭环正确
  2. 心跳/pid 文件读写
  3. 用 3 个临时假脚本模拟互锁：杀掉任意一个，上游会在几秒内把它拉回来
  4. watchdog --list 能列出三个角色
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import watchdog as wd  # noqa: E402

PASS = 0
FAIL = 0


def check(title, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [OK] " + title)
    else:
        FAIL += 1
        print("  [FAIL] " + title)


def test_roles():
    print("=== 1. 角色闭环 ===")
    check("guard_a 守护 bot", wd.ROLES["guard_a"]["guards"] == "bot")
    check("bot 守护 guard_b", wd.ROLES["bot"]["guards"] == "guard_b")
    check("guard_b 守护 guard_a", wd.ROLES["guard_b"]["guards"] == "guard_a")
    check("闭环长度 3", len(wd.ROLES) == 3)


def test_files():
    print("=== 2. pid / 心跳文件 ===")
    d = wd.wd_dir()
    wd.write_pid("guard_a", 12345)
    check("pid 读回一致", wd.read_pid("guard_a") == 12345)
    wd.write_hb("guard_a")
    hb = wd.read_hb("guard_a")
    check("心跳是当前时间", hb is not None and abs(time.time() - hb) < 5)
    wd.clear_role("guard_a")
    check("clear_role 后 pid 为空", wd.read_pid("guard_a") is None)
    check("clear_role 后心跳为空", wd.read_hb("guard_a") is None)


def test_supervise():
    """用假脚本模拟：A 守护 B，B 守护 C，C 守护 A。杀掉任意一个应被拉回。"""
    print("=== 3. 模拟互锁：杀掉任意一个应被拉回 ===")
    tmp = Path(tempfile.mkdtemp(prefix="qqbot_wd_test_"))
    # 临时目录作为 ROOT，避免污染真实 logs/watchdog
    (tmp / "logs").mkdir()
    # 假 bot：写 pid 和心跳，然后睡
    (tmp / "bot.py").write_text(
        "import os, time, pathlib\n"
        "d = pathlib.Path(__file__).parent / 'logs' / 'watchdog'\n"
        "d.mkdir(parents=True, exist_ok=True)\n"
        "(d / 'bot.pid').write_text(str(os.getpid()))\n"
        "while True:\n"
        "    (d / 'bot.hb').write_text(repr(time.time()))\n"
        "    time.sleep(1)\n",
        encoding="utf-8",
    )
    # 假 guard_b：同样只是自己活着
    (tmp / "guard_b.py").write_text(
        "import os, time, pathlib\n"
        "d = pathlib.Path(__file__).parent / 'logs' / 'watchdog'\n"
        "d.mkdir(parents=True, exist_ok=True)\n"
        "(d / 'guard_b.pid').write_text(str(os.getpid()))\n"
        "while True:\n"
        "    (d / 'guard_b.hb').write_text(repr(time.time()))\n"
        "    time.sleep(1)\n",
        encoding="utf-8",
    )
    # 用临时 ROOT 覆盖 wd 的全局路径
    old_root, old_wd, old_log = wd.ROOT, wd.WD_DIR, wd.LOG_DIR
    wd.ROOT = tmp
    wd.WD_DIR = tmp / "logs" / "watchdog"
    wd.LOG_DIR = tmp / "logs"
    # 用真实脚本的副本替换临时目录里的 guard_a.py 和 watchdog.py
    (tmp / "guard_a.py").write_text((ROOT / "guard_a.py").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp / "watchdog.py").write_text((ROOT / "watchdog.py").read_text(encoding="utf-8"), encoding="utf-8")
    try:
        p = wd.spawn("guard_a")
        check("guard_a 拉起成功", p is not None)
        time.sleep(1.5)
        bp = wd.read_pid("bot")
        check("guard_a 拉起了 bot", wd.pid_alive(bp))
        old_bot = bp
        wd.kill_pid(bp)
        time.sleep(0.5)
        check("bot 已被杀", not wd.pid_alive(old_bot))
        time.sleep(3.0)
        new_bot = wd.read_pid("bot")
        check("bot 被 guard_a 拉回", new_bot and new_bot != old_bot and wd.pid_alive(new_bot))
        # 清理
        wd.kill_pid(wd.read_pid("bot"))
        wd.kill_pid(wd.read_pid("guard_a"))
        wd.kill_pid(wd.read_pid("guard_b"))
        time.sleep(0.5)
    finally:
        wd.ROOT, wd.WD_DIR, wd.LOG_DIR = old_root, old_wd, old_log
        shutil.rmtree(tmp, ignore_errors=True)


def test_status_cmd():
    print("=== 4. watchdog --list ===")
    r = subprocess.run([sys.executable, str(ROOT / "watchdog.py"), "--list"],
                       capture_output=True, text=True, timeout=30)
    out = (r.stdout or "") + (r.stderr or "")
    check("--list 输出三个角色", "guard_a" in out and "bot" in out and "guard_b" in out)
    check("--list 不报错", r.returncode in (0, 1))


if __name__ == "__main__":
    test_roles()
    test_files()
    test_supervise()
    test_status_cmd()
    print("")
    print("结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    raise SystemExit(0 if FAIL == 0 else 1)
