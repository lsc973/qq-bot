# -*- coding: utf-8 -*-
"""Ollama 自动拉起：start.bat 启动时如果 Ollama 没跑，就执行 ollama serve。

不真的起 Ollama，全部用假对象验证判断逻辑和调用路径。
"""
import sys, os, asyncio, subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "libs"))

import local_llm as lm

PASS = 0
FAIL = 0


def check(label, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[OK] %s" % label)
    else:
        FAIL += 1
        print("[FAIL] %s   %s" % (label, extra))


class FakeProc:
    def __init__(self, returncode=None):
        self.returncode = returncode

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.returncode = -9


# ==================================================================== #
print("=" * 68)
print("一、地址识别：什么算 Ollama")
print("=" * 68)

check("11434 端口算", lm._looks_like_ollama("http://127.0.0.1:11434/v1") is True)
check("localhost:11434 算", lm._looks_like_ollama("http://localhost:11434/v1") is True)
check("域名带 ollama 算", lm._looks_like_ollama("http://ollama.lan:8080/v1") is True)
check("8080 不算", lm._looks_like_ollama("http://127.0.0.1:8080/v1") is False)
check("deepseek 不算", lm._looks_like_ollama("https://api.deepseek.com/v1") is False)
check("空串不算", lm._looks_like_ollama("") is False)
check("大小写无关", lm._looks_like_ollama("HTTP://127.0.0.1:11434/V1") is True)


# ==================================================================== #
print()
print("=" * 68)
print("二、找 ollama 可执行文件")
print("=" * 68)

real = lm.find_ollama_exe()
print("  本机找到：%r" % real)
if real:
    check("路径存在", os.path.isfile(real))
    check("是 ollama", "ollama" in os.path.basename(real).lower())
else:
    check("没找到时不抛异常，返回空串", real == "", real)


# ==================================================================== #
print()
print("=" * 68)
print("三、auto_ollama 默认开启，可关闭")
print("=" * 68)

m = lm.LocalModel({"base_url": "http://127.0.0.1:11434/v1", "model": "x"})
check("默认开着", m.auto_ollama is True)
check("默认没指定 exe", m.ollama_exe == "")

m2 = lm.LocalModel({"auto_ollama": False})
check("可以关掉", m2.auto_ollama is False)

m3 = lm.LocalModel({"ollama_exe": "C:/x/ollama.exe"})
check("可以指定路径", m3.ollama_exe == "C:/x/ollama.exe")

m4 = lm.LocalModel({})
m4.apply({"auto_ollama": False})
check("apply 能关掉", m4.auto_ollama is False)
m4.apply({"auto_ollama": True})
check("apply 能开回来", m4.auto_ollama is True)


# ==================================================================== #
print()
print("=" * 68)
print("四、_spawn_ollama 的前置判断")
print("=" * 68)

# 关掉 auto_ollama → 直接不干
m = lm.LocalModel({"auto_ollama": False, "base_url": "http://127.0.0.1:11434/v1"})
called = []
lm.subprocess.Popen = lambda *a, **k: called.append(a) or FakeProc()
ok = asyncio.run(m._spawn_ollama())
check("关掉后不执行", ok is False)
check("没调 Popen", len(called) == 0, called)

# 地址不是 Ollama → 直接不干
m = lm.LocalModel({"auto_ollama": True, "base_url": "http://127.0.0.1:8080/v1"})
called.clear()
ok = asyncio.run(m._spawn_ollama())
check("非 Ollama 地址不执行", ok is False)
check("没调 Popen", len(called) == 0, called)

# 地址是 Ollama，但找不到 exe
m = lm.LocalModel({"auto_ollama": True, "base_url": "http://127.0.0.1:11434/v1"})
m.ollama_exe = ""       # 强制走 find_ollama_exe
saved_find = lm.find_ollama_exe
lm.find_ollama_exe = lambda: ""
called.clear()
ok = asyncio.run(m._spawn_ollama())
check("找不到 exe 返回 False", ok is False)
check("没调 Popen", len(called) == 0, called)
lm.find_ollama_exe = saved_find


# ==================================================================== #
print()
print("=" * 68)
print("五、_spawn_ollama 真的执行 ollama serve")
print("=" * 68)

m = lm.LocalModel({"auto_ollama": True, "base_url": "http://127.0.0.1:11434/v1"})
m.ollama_exe = "C:/fake/ollama.exe"
called.clear()

# 前两次探不通（模拟刚起来返回 500），之后探通
probe_results = []


async def fake_probe_ok(base_url):
    probe_results.append(base_url)
    return len(probe_results) >= 2


m.probe_ok = fake_probe_ok


async def fake_list_models(base_url):
    return ["deepseek-r1:1.5b-32k"]


m.list_models = fake_list_models
lm.OLLAMA_BOOT_TIMEOUT = 5
ok = asyncio.run(m._spawn_ollama())
check("执行成功了", ok is True, ok)
check("调了 Popen", len(called) == 1, called)
check("命令是 ollama serve", called and called[0][0] == ["C:/fake/ollama.exe", "serve"], called)
check("探测了 2 次", len(probe_results) == 2, probe_results)
check("用的是 11434", probe_results and "11434" in probe_results[0], probe_results)
check("记下了进程", isinstance(m._ollama_proc, FakeProc))


# ==================================================================== #
print()
print("=" * 68)
print("六、ollama serve 启动即退出（端口被占 / 已在跑）")
print("=" * 68)

m = lm.LocalModel({"auto_ollama": True, "base_url": "http://127.0.0.1:11434/v1"})
m.ollama_exe = "C:/fake/ollama.exe"


def popen_dies(*a, **k):
    return FakeProc(returncode=1)


lm.subprocess.Popen = popen_dies


async def always_fail(base_url):
    raise OSError("refused")


m.list_models = always_fail


async def probe_never(base_url):
    return False


m.probe_ok = probe_never
ok = asyncio.run(m._spawn_ollama())
check("进程死了返回 False", ok is False)
check("记下了退出码", m._ollama_proc is not None and m._ollama_proc.returncode == 1)


# ==================================================================== #
print()
print("=" * 68)
print("七、超时也返回 False")
print("=" * 68)

m = lm.LocalModel({"auto_ollama": True, "base_url": "http://127.0.0.1:11434/v1"})
m.ollama_exe = "C:/fake/ollama.exe"
lm.subprocess.Popen = lambda *a, **k: FakeProc()
lm.OLLAMA_BOOT_TIMEOUT = 2
m.list_models = always_fail
m.probe_ok = probe_never
ok = asyncio.run(m._spawn_ollama())
check("超时返回 False", ok is False)


# ==================================================================== #
print()
print("=" * 68)
print("八、detect() 里：显式地址连不上 → 拉 Ollama → 连上")
print("=" * 68)

m = lm.LocalModel({
    "enabled": True,
    "base_url": "http://127.0.0.1:11434/v1",
    "model": "deepseek-r1:1.5b-32k",
    "auto_ollama": True,
})
m.ollama_exe = "C:/fake/ollama.exe"
lm.subprocess.Popen = lambda *a, **k: FakeProc()
lm.OLLAMA_BOOT_TIMEOUT = 5

state = {"spawned": False, "calls": 0}


async def detect_probe(base_url):
    state["calls"] += 1
    if state["spawned"]:
        return ["deepseek-r1:1.5b-32k"]
    raise OSError("refused")


m.list_models = detect_probe


async def fake_spawn(base_url=""):
    state["spawned"] = True
    return True


m._spawn_ollama = fake_spawn
ok = asyncio.run(m.detect())
check("detect 成功", ok is True, ok)
check("拉起了 Ollama", state["spawned"] is True)
check("reachable 置真", m.reachable is True)


# ==================================================================== #
print()
print("=" * 68)
print("九、detect() 里：拉不起来 → 返回 False 并给出提示")
print("=" * 68)

m = lm.LocalModel({
    "enabled": True,
    "base_url": "http://127.0.0.1:11434/v1",
    "model": "x",
    "auto_ollama": True,
})
m.ollama_exe = "C:/fake/ollama.exe"


async def always_fail2(base_url):
    raise OSError("refused")


m.list_models = always_fail2


async def spawn_fail(base_url=""):
    return False


m._spawn_ollama = spawn_fail
ok = asyncio.run(m.detect())
check("detect 失败", ok is False)
check("reachable 置假", m.reachable is False)


# ==================================================================== #
print()
print("=" * 68)
print("十、非 Ollama 地址不会误触发 ollama serve")
print("=" * 68)

m = lm.LocalModel({
    "enabled": True,
    "base_url": "http://127.0.0.1:8080/v1",
    "model": "x",
    "auto_ollama": True,
})
m.list_models = always_fail2
touched = []


async def spawn_spy(base_url=""):
    touched.append(base_url)
    return False


m._spawn_ollama = spawn_spy
ok = asyncio.run(m.detect())
check("detect 失败", ok is False)
check("没去拉 Ollama", len(touched) == 0, touched)


# ==================================================================== #
print()
print("=" * 68)
print("十一、自动探测模式：Ollama 没跑也会先拉一次")
print("=" * 68)

m = lm.LocalModel({"enabled": True, "base_url": "", "model": "", "auto_ollama": True})
m.ollama_exe = "C:/fake/ollama.exe"
lm.subprocess.Popen = lambda *a, **k: FakeProc()
lm.OLLAMA_BOOT_TIMEOUT = 5

seen = {"ollama": 0}


async def scan_probe(base_url):
    if "11434" in base_url:
        seen["ollama"] += 1
        raise OSError("refused")
    raise OSError("refused")


m.list_models = scan_probe
spawned = []


async def spawn_ok(base_url=""):
    spawned.append(base_url)
    return True


m._spawn_ollama = spawn_ok
ok = asyncio.run(m.detect())
check("拉过一次", len(spawned) == 1, spawned)
check("拉的是 11434", spawned and "11434" in spawned[0], spawned)
check("没探到服务就返回 False", ok is False, ok)


# ==================================================================== #
print()
print("=" * 68)
print("十二、close() 会关掉自己拉起的 Ollama")
print("=" * 68)

m = lm.LocalModel({})
proc = FakeProc()
m._ollama_proc = proc
asyncio.run(m.close())
check("进程被 terminate", proc.returncode == 0, proc.returncode)

m2 = lm.LocalModel({})
m2._ollama_proc = None
asyncio.run(m2.close())
check("没有进程也不炸", True)


# ==================================================================== #
print()
print("=" * 68)
print("十三、启动 ollama serve 不弹黑窗（DETACHED_PROCESS 会害死人）")
print("=" * 68)
# 背景：ollama.exe 是控制台程序（PE subsystem=3）。它启动后会再派生
# llama-server.exe（同样是控制台程序）。如果父进程用 DETACHED_PROCESS
# 启动 ollama，ollama 就完全没有控制台；它派生 llama-server 时 Windows
# 只能新建一个**可见**控制台 -> 黑窗。所以必须只给 CREATE_NO_WINDOW。

src = open(os.path.join(HERE, "local_llm.py"), encoding="utf-8").read()

check("代码里不再拼 DETACHED_PROCESS",
      "creationflags |= 0x00000008" not in src
      and "0x00000008      # DETACHED" not in src)
check("CREATE_NO_WINDOW 还在",
      "0x08000000" in src)
check("给了 startupinfo 隐藏窗口",
      "STARTF_USESHOWWINDOW" in src and "wShowWindow = 0" in src)

# 实测两处 Popen 的 creationflags 值
captured = []


class _Cap:
    def poll(self):
        return None

    def terminate(self):
        pass

    def kill(self):
        pass

    def wait(self, timeout=None):
        return 0

    @property
    def returncode(self):
        return 0


def _cap_popen(*a, **kw):
    captured.append(kw)
    return _Cap()


async def _boot():
    m = lm.LocalModel({"base_url": "http://127.0.0.1:11434/v1",
                       "auto_ollama": True, "ollama_exe": __import__("sys").executable})
    m._ollama_proc = None
    m.probe_ok = lambda target: _true()          # 立刻「就绪」
    m.list_models = lambda target: _ids()
    return await m._spawn_ollama("http://127.0.0.1:11434/v1")


async def _true():
    return True


async def _ids():
    return ["m1"]


orig_popen = lm.subprocess.Popen
lm.subprocess.Popen = _cap_popen
try:
    ok = asyncio.run(_boot())
finally:
    lm.subprocess.Popen = orig_popen

check("_spawn_ollama 成功", ok is True, ok)
check("调了一次 Popen", len(captured) == 1, len(captured))
if captured:
    flags = captured[0].get("creationflags", 0)
    check("flags 里没有 DETACHED_PROCESS", not (flags & 0x00000008), hex(flags))
    check("flags 里有 CREATE_NO_WINDOW", bool(flags & 0x08000000), hex(flags))
    si = captured[0].get("startupinfo")
    check("带了 startupinfo", si is not None)
    if si is not None:
        check("startupinfo 是隐藏窗口", si.wShowWindow == 0, si.wShowWindow)
print()
print("=" * 68)
print("结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
print("=" * 68)
sys.exit(1 if FAIL else 0)
