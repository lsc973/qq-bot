# -*- coding: utf-8 -*-
"""多轮对话记忆 + 最近收发记录。

ConversationMemory：按会话 key 记住最近若干轮对话（喂给模型当上下文）
ReplyJournal      ：环形缓冲，记下每一次收发（供「转人工」导出记录）

特点：
  * 纯内存，不落盘（机器人重启就清空，避免隐私长期留存）
  * 按「用户 + 群/单聊」分别记账，不同人互不串味
  * 有 TTL，太久没说话自动忘掉
  * 有总字数上限，防止把 Ollama 的上下文撑爆
  * LRU 淘汰，会话数不会无限增长
"""

import time
from collections import OrderedDict


class ConversationMemory:
    def __init__(self, enabled=True, max_turns=6, ttl_seconds=1800,
                 max_chars=4000, max_conversations=2000):
        self.enabled = bool(enabled)
        self.max_turns = int(max_turns or 0)
        self.ttl = float(ttl_seconds or 0)
        self.max_chars = int(max_chars or 0)
        self.max_conversations = int(max_conversations or 0)
        self._data = OrderedDict()      # key -> {"ts": float, "turns": [(user, assistant), ...]}

    # ------------------------------------------------------------------ #
    @property
    def active(self) -> bool:
        return self.enabled and self.max_turns > 0

    def _alive(self, entry: dict, now: float) -> bool:
        return not (self.ttl > 0 and now - entry["ts"] > self.ttl)

    # ------------------------------------------------------------------ #
    def history(self, key: str):
        """返回可以直接塞进 messages 的历史：[{"role":..,"content":..}, ...]。"""
        if not self.active:
            return []
        now = time.monotonic()
        entry = self._data.get(key)
        if not entry or not self._alive(entry, now):
            return []

        out = []
        total = 0
        # 从最近一轮往前取，控制总字数
        for user_text, assistant_text in reversed(entry["turns"]):
            chars = len(user_text) + len(assistant_text)
            if self.max_chars and out and total + chars > self.max_chars:
                break
            out.insert(0, {"role": "assistant", "content": assistant_text})
            out.insert(0, {"role": "user", "content": user_text})
            total += chars
        return out

    def add(self, key: str, user_text: str, assistant_text: str) -> None:
        """记一轮。空回复不记，免得污染上下文。"""
        if not self.active or not assistant_text:
            return
        now = time.monotonic()
        entry = self._data.get(key)
        if not entry or not self._alive(entry, now):
            entry = {"ts": now, "turns": []}
            self._data[key] = entry

        entry["ts"] = now
        entry["turns"].append((user_text, assistant_text))
        if len(entry["turns"]) > self.max_turns:
            entry["turns"] = entry["turns"][-self.max_turns:]
        self._data.move_to_end(key)
        self._prune(now)

    def clear(self, key: str) -> int:
        """清掉某个会话，返回清掉了几轮。"""
        entry = self._data.pop(key, None)
        return len(entry["turns"]) if entry else 0

    def clear_all(self) -> int:
        n = len(self._data)
        self._data.clear()
        return n

    def size(self) -> int:
        return len(self._data)

    def turns_of(self, key: str) -> int:
        entry = self._data.get(key)
        return len(entry["turns"]) if entry else 0

    # ------------------------------------------------------------------ #
    def _prune(self, now: float) -> None:
        if self.ttl > 0:
            dead = [k for k, v in self._data.items() if not self._alive(v, now)]
            for k in dead:
                self._data.pop(k, None)
        while self.max_conversations and len(self._data) > self.max_conversations:
            self._data.popitem(last=False)
