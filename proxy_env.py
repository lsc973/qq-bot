# -*- coding: utf-8 -*-
"""HTTP/HTTPS 代理支持（aiohttp 默认 trust_env=False，不能指望它自动读环境变量）。

- 只给 QQ 平台的 HTTP 接口和 WebSocket 会话显式传 proxy=...。
- 本地模型地址（127.0.0.1 / localhost / ::1）永远不走代理。
- 环境变量不合法时忽略，不影响直连。
- 不记录代理地址里的账号密码。
"""

from __future__ import annotations

import ipaddress
import os
from urllib.parse import urlsplit

PROXY_VARS = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")


def proxy_from_env() -> str:
    """取代理地址；环境变量没设或格式不对返回空串。"""
    for name in PROXY_VARS:
        val = (os.environ.get(name) or "").strip()
        if val:
            try:
                parts = urlsplit(val)
                if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
                    continue
                return val
            except ValueError:
                continue
    return ""


def is_loopback(url: str) -> bool:
    """是不是本机地址（本地模型不走代理）。"""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def proxy_for(url: str) -> str | None:
    """给 QQ 平台用：有代理且不是本机地址时返回代理地址，否则 None。"""
    if is_loopback(url):
        return None
    return proxy_from_env() or None


def describe_proxy() -> str:
    """给日志用：把代理地址里的密码抹掉。"""
    val = proxy_from_env()
    if not val:
        return "直连"
    try:
        p = urlsplit(val)
        host = p.hostname or "?"
        port = (":%d" % p.port) if p.port else ""
        auth = " (带认证)" if p.username or p.password else ""
        return "%s://%s%s%s" % (p.scheme, host, port, auth)
    except Exception:
        return "(代理地址格式异常)"
