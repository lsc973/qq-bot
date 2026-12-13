# -*- coding: utf-8 -*-
"""滑动窗口限速器（asyncio 版）。

用途：
  * 发送限速 —— 机器人在 QQ 里每秒最多发几条消息，避免触发平台频率限制被封
  * 入站限速 —— 每秒最多处理几条收到的消息，超出的直接忽略（防刷屏）
  * 每用户冷却 —— 同一个用户 N 秒内只能被回复一次，其余直接不回

语义：任意 1 秒窗口内最多放行 limit 次。
  limit <= 0  表示不限速
  acquire()   排队等待，超过 timeout 返回 False（调用方决定放弃）
  try_acquire() 不等待，拿不到就返回 False
"""

import asyncio
import logging
import time
from collections import deque

log = logging.getLogger("qqbot")

WINDOW = 1.0


class RateLimiter:
    def __init__(self, limit: float, name: str = "limiter"):
        self.limit = float(limit or 0)
        self.name = name
        self._times: deque = deque()
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ #
    @property
    def enabled(self) -> bool:
        return self.limit > 0

    def _trim(self, now: float) -> None:
        while self._times and now - self._times[0] >= WINDOW:
            self._times.popleft()

    @property
    def pending(self) -> int:
        """当前 1 秒窗口内已经放行了几次。"""
        self._trim(time.monotonic())
        return len(self._times)

    # ------------------------------------------------------------------ #
    async def acquire(self, timeout: float = 15.0) -> bool:
        """排队取一个配额；等太久就放弃并返回 False。"""
        if not self.enabled:
            return True

        deadline = time.monotonic() + max(float(timeout or 0), 0.0)
        async with self._lock:                       # 锁保证 FIFO，不会插队
            while True:
                now = time.monotonic()
                self._trim(now)
                if len(self._times) < self.limit:
                    self._times.append(now)
                    return True

                wait = WINDOW - (now - self._times[0])
                if time.monotonic() + wait > deadline:
                    log.warning(
                        "[%s] 排队等待超过 %.1f 秒，放弃本次发送（上限 %.1f 条/秒）",
                        self.name, timeout, self.limit,
                    )
                    return False
                await asyncio.sleep(max(wait, 0.02))

    def try_acquire(self) -> bool:
        """不排队，拿不到就返回 False。"""
        if not self.enabled:
            return True
        now = time.monotonic()
        self._trim(now)
        if len(self._times) < self.limit:
            self._times.append(now)
            return True
        return False


class CooldownLimiter:
    """每个 key 单独计时：同一个 key 在 window 秒内只放行一次。

    用于「每个用户 5 秒最多一条」这种按人限流。
      window <= 0  表示不限
      check(key)   返回 (是否放行, 还需等待的秒数)；放行时会记录时间戳
      reset(key)   清掉某个 key（或全部）的计时
    """

    MAX_KEYS = 20000        # 超过这个量就清理已过期的 key，防止字典无限增长

    def __init__(self, window: float, name: str = "每用户冷却"):
        self.window = float(window or 0)
        self.name = name
        self._last: dict = {}

    @property
    def enabled(self) -> bool:
        return self.window > 0

    @property
    def tracked(self) -> int:
        return len(self._last)

    def check(self, key: str):
        if not self.enabled:
            return True, 0.0

        now = time.monotonic()
        last = self._last.get(key)
        if last is not None:
            elapsed = now - last
            if elapsed < self.window:
                return False, self.window - elapsed

        self._last[key] = now
        self._prune(now)
        return True, 0.0

    def _prune(self, now: float) -> None:
        if len(self._last) <= self.MAX_KEYS:
            return
        for k in [k for k, t in self._last.items() if now - t >= self.window]:
            self._last.pop(k, None)

    def reset(self, key: str = None) -> None:
        if key is None:
            self._last.clear()
        else:
            self._last.pop(key, None)
