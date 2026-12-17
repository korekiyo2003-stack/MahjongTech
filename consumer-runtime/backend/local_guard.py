"""本机访问守卫（2026-12-12）。

8780 只监听 127.0.0.1，但浏览器里打开的任何网页都能向 127.0.0.1 发请求：
  - 跨站 POST（表单、text/plain 的 fetch）不需要预检，会直接执行；
  - DNS 重绑定能让外部网页以「同源」身份读写本机接口。
这里在所有路由之前统一检查（HTTP 和 WebSocket 都管），不改任何已有路由：
  1. Host 头必须是 127.0.0.1 / localhost / [::1] / *.localhost（挡 DNS 重绑定）；
  2. 带 Origin 时必须是本机页面、控制台（tauri）或实时监控终端（rlc://app）；
  3. 浏览器标了 Sec-Fetch-Site: cross-site 又没有本机 Origin 的请求一律拒绝（挡 <img>/<form> 这类跨站请求）。
没有 Origin 的本机程序（控制台 Rust、PowerShell、curl、脚本）不受影响。
额外放行的 Origin 可以用环境变量 RIICHI_ALLOWED_ORIGINS（逗号分隔）补充。
被拒绝的请求记在 logs/local_guard.log。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import urlsplit

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
EXTRA_ORIGINS = {"rlc://app", "tauri://localhost"} | {
    o.strip().rstrip("/") for o in os.environ.get("RIICHI_ALLOWED_ORIGINS", "").split(",") if o.strip()
}
# CORSMiddleware 用的同一套规则（正则）
LOCAL_ORIGIN_REGEX = r"^(https?://(127\.0\.0\.1|localhost|\[::1\]|[a-z0-9-]+\.localhost)(:\d+)?|rlc://app|tauri://localhost)$"

_LOG = Path(__file__).resolve().parents[1] / "logs" / "local_guard.log"
_last_log = 0.0
_suppressed = 0


def _hostname(value: str) -> str:
    v = value.strip().lower()
    if v.startswith("["):  # [::1]:8780
        return v[1 : v.find("]")] if "]" in v else v
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v


def host_ok(host: Optional[str]) -> bool:
    if not host:  # HTTP/1.0 等没有 Host 的请求只可能来自本机程序
        return True
    h = _hostname(host)
    return h in LOCAL_HOSTS or h.endswith(".localhost")


def origin_ok(origin: Optional[str]) -> bool:
    if origin is None:
        return True
    o = origin.strip().rstrip("/")
    if o in EXTRA_ORIGINS:
        return True
    try:
        u = urlsplit(o)
    except ValueError:
        return False
    h = (u.hostname or "").lower()
    return u.scheme in ("http", "https") and (h in LOCAL_HOSTS or h.endswith(".localhost"))


def check(host: Optional[str], origin: Optional[str], fetch_site: Optional[str]) -> Optional[str]:
    """返回拒绝原因；None 表示放行。"""
    if not host_ok(host):
        return f"Host {host!r} 不是本机地址"
    if not origin_ok(origin):
        return f"Origin {origin!r} 不是本机页面"
    if origin is None and (fetch_site or "").lower() == "cross-site":
        return "跨站请求（Sec-Fetch-Site: cross-site）且没有本机 Origin"
    return None


def _log(kind: str, path: str, reason: str) -> None:
    global _last_log, _suppressed
    now = time.time()
    if now - _last_log < 1.0:  # 被刷请求时每秒最多记一条
        _suppressed += 1
        return
    try:
        _LOG.parent.mkdir(parents=True, exist_ok=True)
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {kind} {path} 拒绝：{reason}"
        if _suppressed:
            line += f"（之前 1 秒内另有 {_suppressed} 条）"
        with _LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        _last_log, _suppressed = now, 0
    except OSError:
        pass


def _header(headers: Iterable, name: bytes) -> Optional[str]:
    for k, v in headers:
        if k.lower() == name:
            return v.decode("latin-1")
    return None


class LocalGuard:
    """纯 ASGI 中间件：HTTP 和 WebSocket 都经过它。放在最外层。"""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        kind = scope.get("type")
        if kind in ("http", "websocket"):
            hs = scope.get("headers") or []
            reason = check(_header(hs, b"host"), _header(hs, b"origin"), _header(hs, b"sec-fetch-site"))
            if reason:
                _log(kind, scope.get("path", ""), reason)
                if kind == "http":
                    body = json.dumps({"error": "forbidden", "detail": f"本机接口拒绝了这个请求：{reason}"}, ensure_ascii=False).encode("utf-8")
                    await send({"type": "http.response.start", "status": 403,
                                "headers": [(b"content-type", b"application/json; charset=utf-8"), (b"content-length", str(len(body)).encode())]})
                    await send({"type": "http.response.body", "body": body})
                else:
                    msg = await receive()
                    if msg.get("type") == "websocket.connect":
                        await send({"type": "websocket.close", "code": 1008})
                return
        await self.app(scope, receive, send)


def self_test() -> None:
    cases = [
        (("127.0.0.1:8780", None, None), True),
        (("localhost:8780", "http://localhost:5173", "same-site"), True),
        (("127.0.0.1:8780", "http://tauri.localhost", "cross-site"), True),
        (("127.0.0.1:8780", "rlc://app", None), True),
        (("[::1]:8780", None, None), True),
        (("evil.example:8780", None, None), False),               # DNS 重绑定
        (("127.0.0.1:8780", "https://evil.example", "cross-site"), False),
        (("127.0.0.1:8780", "null", "cross-site"), False),         # 沙箱 iframe
        (("127.0.0.1:8780", None, "cross-site"), False),           # <img src=...>
        (("127.0.0.1.evil.example", None, None), False),
        (("localhost.evil.example:80", "http://localhost.evil.example", None), False),
    ]
    bad = [(args, want) for args, want in cases if (check(*args) is None) != want]
    assert re.match(LOCAL_ORIGIN_REGEX, "http://127.0.0.1:8780") and not re.match(LOCAL_ORIGIN_REGEX, "https://evil.example")
    print(json.dumps({"ok": not bad, "cases": len(cases), "failed": [list(a) for a, _ in bad]}, ensure_ascii=False))


if __name__ == "__main__":
    self_test()
