# -*- coding: utf-8 -*-
"""进程互锁（三个进程互相守护）。

设计：
    guard_a.py  --守护-->  bot.py
    guard_b.py  --守护-->  guard_a.py
    bot.py      --守护-->  guard_b.py

三个进程之间通过 logs/watchdog/ 下的小文件交换信息（pid、心跳时间戳），
不需要 socket、不需要额外依赖，跨平台（Windows / Linux / macOS）都能跑。

规则：
  1. 每个守护者每隔 POLL 秒检查一次自己负责的进程；
     进程不在了，就把它重新拉起来。
  2. 每个守护者每隔 HEARTBEAT 秒写一次自己的心跳文件。
  3. 一个守护者如果发现「我正在守护的对象」已经连续 STALE 秒没有心跳，
     并且它的进程还活着——认为它卡死了（僵住但没退出），就杀掉它再拉起。
  4. 心跳超过 STALE 秒没有更新，也当作它已经不在了，直接拉起一个新的。
     被守护者自己启动时看到已有守卫在跑，会安静退出（不重复启动）。

用法：
    python watchdog.py --list      看当前三个进程的状态
    python watchdog.py --stop      按「先停守卫，再停主程序」的顺序优雅停掉
    python watchdog.py --status    同 --list

正常启动（./start.sh 或 start.bat）会自动进入互锁模式：
    guard_a.py  守护  bot.py
    guard_b.py  守护  guard_a.py
    bot.py      守护  guard_b.py
"""

from __future__ import annotations

import atexit
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WD_DIR = ROOT / "logs" / "watchdog"
LOG_DIR = ROOT / "logs"

# 角色定义：每个角色负责守护谁
ROLES = {
    "bot": {"script": "bot.py", "guards": "guard_b"},
    "guard_a": {"script": "guard_a.py", "guards": "bot"},
    "guard_b": {"script": "guard_b.py", "guards": "guard_a"},
}

# bot.py 怎么被拉起（start.sh 会用 --interlock 标志；这里给一个默认）
BOT_EXTRA_ARGS = ["--interlock"]

POLL = 2.0          # 检查间隔（秒）
HEARTBEAT = 5.0     # 心跳写入间隔（秒）
STALE = 20.0        # 心跳超过多少秒算失联
GRACE = 8.0         # 刚拉起的进程给它多少秒预热，期间不算失联
KILL_WAIT = 5.0     # 杀掉卡死进程后等它退出的秒数


def _now() -> float:
    return time.time()


def wd_dir() -> Path:
    WD_DIR.mkdir(parents=True, exist_ok=True)
    return WD_DIR


def _mark_my_pid(role: str) -> None:
    """把「哪个进程算这个角色」记录下来（用于防重复启动）。

    只靠心跳文件不够：guard 正在运行、但心跳文件被删或还没写时，
    也应该认出它已经在了。所以另外存一个 <role>.owner（当前 pid）。
    """
    try:
        (wd_dir() / ("%s.owner" % role)).write_text(str(int(os.getpid())), encoding="utf-8")
    except OSError:
        pass


def _owner_pid(role: str) -> int | None:
    try:
        return int((wd_dir() / ("%s.owner" % role)).read_text(encoding="utf-8").strip())
    except Exception:
        return None


def already_running(role: str) -> bool:
    """这个角色是否已经有别的进程在跑（pid 文件或 owner 文件指向一个活进程）。"""
    for name in ("%s.pid" % role, "%s.owner" % role):
        try:
            pid = int((wd_dir() / name).read_text(encoding="utf-8").strip())
        except Exception:
            continue
        if pid and pid != os.getpid() and pid_alive(pid):
            return True
    return False


def _on_exit() -> None:
    """本进程退出时，清掉自己留下的角色标记（避免下一个启动者误以为还在跑）。"""
    for role in ("bot", "guard_a", "guard_b"):
        for name in ("%s.pid" % role, "%s.owner" % role, "%s.hb" % role):
            p = wd_dir() / name
            try:
                if p.is_file() and int(p.read_text(encoding="utf-8").strip()) == os.getpid():
                    p.unlink()
            except Exception:
                pass


atexit.register(_on_exit)


def pid_file(role: str) -> Path:
    return wd_dir() / ("%s.pid" % role)


def hb_file(role: str) -> Path:
    return wd_dir() / ("%s.hb" % role)


def read_pid(role: str) -> int | None:
    try:
        return int(pid_file(role).read_text(encoding="utf-8").strip())
    except Exception:
        return None


def read_hb(role: str) -> float | None:
    try:
        return float(hb_file(role).read_text(encoding="utf-8").strip())
    except Exception:
        return None


def write_pid(role: str, pid: int) -> None:
    try:
        pid_file(role).write_text(str(int(pid)), encoding="utf-8")
    except OSError:
        pass


def write_hb(role: str) -> None:
    try:
        hb_file(role).write_text(repr(_now()), encoding="utf-8")
    except OSError:
        pass


def clear_role(role: str) -> None:
    for p in (pid_file(role), hb_file(role)):
        try:
            p.unlink()
        except OSError:
            pass
    try:
        (wd_dir() / ("%s.owner" % role)).unlink()
    except OSError:
        pass


# --------------------------------------------------------------------------- #
# 进程存活判断（跨平台）
# --------------------------------------------------------------------------- #
def pid_alive(pid: int | None) -> bool:
    """这个 pid 还活着吗？"""
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not h:
                return False
            try:
                code = ctypes.c_ulong()
                if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return False
                return code.value == STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def kill_pid(pid: int) -> None:
    """尽力杀掉一个进程（先温和后强硬）。"""
    if not pid or pid <= 0:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
            )
        except Exception:
            pass
        return
    try:
        os.kill(int(pid), signal.SIGTERM)
    except OSError:
        return
    deadline = _now() + KILL_WAIT
    while _now() < deadline:
        if not pid_alive(pid):
            return
        time.sleep(0.2)
    try:
        os.kill(int(pid), signal.SIGKILL)
    except OSError:
        pass


def is_alive_and_fresh(role: str, grace_until: float | None = None) -> bool:
    """这个角色现在健康吗？pid 活着，且心跳没过期（或还在预热期内）。"""
    pid = read_pid(role)
    if not pid_alive(pid):
        return False
    hb = read_hb(role)
    if hb is None:
        # 没有心跳文件：刚拉起还在预热，或者老版本没写心跳
        if grace_until is not None and _now() < grace_until:
            return True
        return False
    if _now() - hb > STALE:
        return False
    return True


def is_hung(role: str) -> bool:
    """进程还活着，但心跳已经过期很久 —— 卡死（比如被 SIGSTOP 冻结）。"""
    pid = read_pid(role)
    if not pid_alive(pid):
        return False
    hb = read_hb(role)
    if hb is None:
        return True
    return _now() - hb > STALE


# --------------------------------------------------------------------------- #
# 启动子进程
# --------------------------------------------------------------------------- #
def spawn(role: str, extra_args: list[str] | None = None) -> subprocess.Popen | None:
    """拉起指定角色。返回 Popen，失败返回 None。"""
    info = ROLES.get(role)
    if not info:
        return None
    script = str(ROOT / info["script"])
    if not Path(script).is_file():
        print("[watchdog] 找不到脚本：%s" % script, file=sys.stderr)
        return None
    cmd = [sys.executable, script]
    if role == "bot":
        cmd += BOT_EXTRA_ARGS
    if extra_args:
        cmd += list(extra_args)
    log_path = LOG_DIR / ("%s.out.log" % role)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with open(log_path, "ab") as log_fp:
            kwargs = {
                "cwd": str(ROOT),
                "stdout": log_fp,
                "stderr": subprocess.STDOUT,
                "stdin": subprocess.DEVNULL,
            }
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                kwargs["start_new_session"] = True
            proc = subprocess.Popen(cmd, **kwargs)
        write_pid(role, proc.pid)
        if role != "bot":
            # 守护者一启动就把自己登记为 owner（bot 的 owner 由 bot.py 自己写）
            try:
                (wd_dir() / ("%s.owner" % role)).write_text(str(proc.pid), encoding="utf-8")
            except OSError:
                pass
        return proc
    except Exception as exc:
        print("[watchdog] 拉起 %s 失败：%r" % (role, exc), file=sys.stderr)
        return None


# --------------------------------------------------------------------------- #
# 状态查看 / 停止
# --------------------------------------------------------------------------- #
def _fmt_ts(ts: float | None) -> str:
    if ts is None:
        return "-"
    age = _now() - ts
    if age < 1:
        return "刚刚"
    if age < 60:
        return "%.0f 秒前" % age
    return "%.1f 分钟前" % (age / 60)


def list_status() -> int:
    """打印三个角色的状态，返回 0=都在跑，1=有不在跑的。"""
    print("进程互锁状态（guard_a -> bot -> guard_b -> guard_a）")
    print("")
    all_ok = True
    for role in ("guard_a", "bot", "guard_b"):
        pid = read_pid(role)
        alive = pid_alive(pid)
        hb = read_hb(role)
        fresh = alive and (hb is not None and _now() - hb <= STALE)
        if not alive:
            all_ok = False
        if alive and fresh:
            mark = "OK"
        elif alive:
            mark = "存活但心跳过期（可能卡死，会被自动重启）"
            all_ok = False
        else:
            mark = "未运行"
        print("  %-8s pid=%-8s 心跳=%-12s %s" % (
            role, pid if pid else "-", _fmt_ts(hb), mark))
    return 0 if all_ok else 1


def stop_all() -> int:
    """按安全顺序停掉所有守护者和主程序。

    顺序：先停 guard_a、guard_b（它们不再拉起别人），再停 bot。
    """
    order = ["guard_a", "guard_b", "bot"]
    for role in order:
        pid = read_pid(role)
        if pid and pid_alive(pid):
            kill_pid(pid)
            print("  已停止 %s (pid=%s)" % (role, pid))
        clear_role(role)
    print("全部停止")
    return 0


# --------------------------------------------------------------------------- #
# 闭环启动：拉起 guard_a（它会拉起 bot，bot 会拉起 guard_b）
# --------------------------------------------------------------------------- #
def ensure_running() -> int:
    """互锁模式入口：确保 guard_a 在跑；没有就拉起它。

    链路：guard_a --守护--> bot --守护--> guard_b --守护--> guard_a
    任何一环退出，它的上游都会把它拉回来。
    """
    pid = read_pid("guard_a")
    if already_running("guard_a"):
        hb = read_hb("guard_a")
        if hb is not None and _now() - hb <= STALE:
            print("互锁已在运行（guard_a pid=%s）" % pid)
            return 0
        # 进程在但心跳过期：杀掉重来
        kill_pid(pid)
        clear_role("guard_a")
    proc = spawn("guard_a")
    if proc is None:
        print("拉起 guard_a 失败", file=sys.stderr)
        return 1
    # 等一小会儿确认 guard_a 真的活下来（它可能因为脚本错误立刻退出）
    time.sleep(1.0)
    if not pid_alive(proc.pid):
        print("guard_a 启动后立刻退出了，看 logs/guard_a.out.log", file=sys.stderr)
        return 1
    print("已启动互锁：guard_a(pid=%s) -> bot -> guard_b -> guard_a" % proc.pid)
    return 0


# --------------------------------------------------------------------------- #
# 命令行入口
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--list" in argv or "--status" in argv:
        return list_status()
    if "--stop" in argv:
        return stop_all()
    if "--start" in argv or "--ensure" in argv:
        return ensure_running()
    if "--help" in argv or "-h" in argv:
        print(__doc__)
        return 0
    print("用法：python watchdog.py [--start|--list|--status|--stop]")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
