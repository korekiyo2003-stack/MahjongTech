"""Runtime diagnostics, safe file writes and dependency health checks."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import http.client
from pathlib import Path
import re
import json
import threading
import time
from urllib.parse import urlsplit


class FaultHistory:
    """Bounded diagnostic history. Never retain exception text or payloads."""
    def __init__(self):
        self.lock = threading.Lock()
        self.rows = {}

    def record(self, source, error):
        now = time.monotonic()
        kind = type(error).__name__
        with self.lock:
            if source not in self.rows and len(self.rows) >= 64:
                self.rows.pop(next(iter(self.rows)))
            row = self.rows.setdefault(source, dict(count=0))
            emit = (row.get("error") != kind or "recovered" in row
                    or now - row.get("logged", -60) >= 60)
            row.pop("recovered", None)
            row.update(error=kind, count=row["count"] + 1, failed=now)
            if emit:
                row["logged"] = now
        if emit:
            import logging
            logging.getLogger(__name__).warning("HUD %s failed (%s)", source, kind)

    def recovered(self, source):
        with self.lock:
            if source in self.rows:
                self.rows[source].setdefault("recovered", time.monotonic())

    def snapshot(self):
        with self.lock:
            now = time.monotonic()
            return {name: dict(error=r["error"], count=r["count"],
                               age_s=round(now-r["failed"], 1), recovery_observed="recovered" in r)
                    for name, r in self.rows.items()}


faults = FaultHistory()


def atomic_text(path, text, *, create_only=False):
    """Publish complete files, preserving the original on a failed write."""
    import os
    from tempfile import NamedTemporaryFile
    path.parent.mkdir(parents=True, exist_ok=True)
    f = NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", suffix=".tmp",
                           mode="w", encoding="utf-8", delete=False)
    tmp = Path(f.name)
    try:
        with f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if create_only and os.name == "nt":
            # Windows rename fails if the destination exists, even in a race.
            # The temporary file is on the same volume. No hard link needed.
            os.rename(tmp, path)
        elif create_only:
            os.link(tmp, path)
        else:
            os.replace(tmp, path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError as exc:
            faults.record("files.cleanup", exc)


def migrate_json(source, target):
    if target.is_file() or not source.exists():
        return
    text = source.read_text(encoding="utf-8-sig")
    if not isinstance(json.loads(text), dict):
        raise ValueError("Expected JSON object")
    try:
        atomic_text(target, text, create_only=True)
    except FileExistsError:
        if not target.is_file():
            raise


class ResourceMonitor:
    """One hour of backend-only samples. Health requests never probe the OS."""
    interval = 30
    # Growth over the hourly low, sustained across three consecutive polls.
    growth_limits = {"rss_mb": 256, "threads": 32, "handles": 256, "fds": 256}

    def __init__(self, process_factory):
        self.factory = process_factory
        self.history = deque(maxlen=3600 // self.interval + 1)
        self.failures = 0
        self.error = None
        self.alerts = []
        self.lock = threading.Lock()

    def sample(self):
        try:
            process = self.factory()
            counters = dict(rss_mb=round(process.memory_info().rss / 1e6, 2),
                            threads=process.num_threads())
            if hasattr(process, "num_handles"):
                counters["handles"] = process.num_handles()
            elif hasattr(process, "num_fds"):
                counters["fds"] = process.num_fds()
            cpu = process.cpu_times()
            seconds = cpu.user + cpu.system
        except Exception as exc:
            with self.lock:
                self.failures += 1
                self.error = type(exc).__name__
            return
        with self.lock:
            now = time.monotonic()
            while self.history and now - self.history[0][0] > 3600:
                self.history.popleft()
            self.history.append((now, counters, seconds))
            self.error = None
            previous = self.alerts
            self.alerts = []
            if len(self.history) >= 4 and now - self.history[-3][0] <= 2.5 * self.interval:
                for key, limit in self.growth_limits.items():
                    if not all(key in self.history[-i][1] for i in (1, 2, 3)):
                        continue
                    low = min(row[key] for _, row, _ in self.history if key in row)
                    if min(self.history[-i][1][key] for i in (1, 2, 3)) - low >= limit:
                        self.alerts.append(key)
            if self.alerts and self.alerts != previous:
                import logging
                logging.getLogger(__name__).warning("HUD sustained resource growth: %s", self.alerts)

    def snapshot(self):
        with self.lock:
            result = dict(alerts=[], samples=len(self.history), failures=self.failures, error=self.error,
                          status="disabled" if self.factory is None else "error" if self.error else "pending")
            if not self.history:
                return result
            then, first, _ = self.history[0]
            now, last, cpu = self.history[-1]
            age = time.monotonic() - now
            if not self.error:
                result["status"] = "stale" if age > 2 * self.interval else "ok"
            if result["status"] == "ok":
                result["alerts"] = list(self.alerts)
            result.update(age_s=round(age, 1), window_s=round(now - then, 1), current=dict(last),
                          delta={k: round(last[k] - first[k], 2) for k in last.keys() & first.keys()})
            if len(self.history) > 1:
                prev, _, before = self.history[-2]
                if now > prev and cpu >= before:
                    result["cpu_percent"] = round(100 * (cpu - before) / (now - prev), 2)
            return result

    async def run(self):
        import asyncio
        if self.factory is None:
            return
        while True:
            await asyncio.to_thread(self.sample)
            await asyncio.sleep(self.interval)


def model_ready(data, port):
    return classify("mortal", data) and data.get("port", port) == port


def classify(name, data):
    if not isinstance(data, dict):
        return False
    if name == "mortal":
        return (data.get("status") == "ok" and str(data.get("engine", "")).lower().startswith("mortal")
                and all(data.get(key, True) is True for key in ("ok", "ready", "model_loaded"))
                and not data.get("error"))
    if name == "research":
        upstream = data.get("mortal")
        return (data.get("service_running") is True and isinstance(upstream, dict)
                and upstream.get("ok", True) is True)
    if name == "relay":
        return data.get("ok") is True and data.get("service") in ("mahjongtech-relay", "1728729701-relay")
    return False


# Windows can spend ~2 seconds retrying a refused loopback connection.
def probe(name, url, timeout=2.8):
    target = urlsplit(url)
    secure = target.scheme == "https"
    port = target.port or (443 if secure else 80)
    conn = (http.client.HTTPSConnection if secure else http.client.HTTPConnection)(
        target.hostname, port, timeout=timeout)
    item = dict(name=name, port=port, status="error", pid=None, started_at=None)
    start = time.monotonic()
    try:
        conn.request("GET", target.path, headers={"Connection": "close"})
        response = conn.getresponse()
        if response.status != 200:
            item["message"] = f"健康检查 HTTP {response.status}"
        else:
            payload = response.read(65537)
            if len(payload) > 65536:
                raise ValueError("oversized health response")
            data = json.loads(payload)
            if not classify(name, data):
                item["message"] = "服务标识不匹配或尚未就绪"
            elif data.get("port", port) != port:
                item["message"] = "服务报告端口与连接端口不一致"
            else:
                item["status"] = "running"
                if name == "relay":
                    hooks = data.get("hooks")
                    item["mode"] = "auto" if isinstance(hooks, list) and "ExecBridge" in hooks else "human"
    except ConnectionRefusedError:
        item.update(status="stopped", message="连接被拒绝")
    except TimeoutError:
        item["message"] = "健康检查超时"
    except (ValueError, OSError, http.client.HTTPException, RecursionError) as exc:
        item["message"] = "健康检查失败 " + type(exc).__name__
    finally:
        conn.close()
    item["latency_ms"] = round(1000 * (time.monotonic() - start), 1)
    return item


def relay_url(host, port):
    if not re.fullmatch(r"[A-Za-z0-9_.:-]+", host):
        raise ValueError("Invalid relay host")
    address = f"[{host}]" if ":" in host else host
    return f"http://{address}:{int(port)}/api/health"


def hud_assets_ready(root: Path) -> bool:
    try:
        index = (root / "index.html").read_text("utf-8")
        refs = set(re.findall(r'/hud/(assets/[a-zA-Z0-9_.-]+)', index))
        if not all(any(name.endswith(ext) for name in refs) for ext in (".js", ".css")):
            return False
        stamp = root / "hud-build.json"
        manifest = json.loads(stamp.read_text("utf-8")) if stamp.exists() else None
        for name in refs | {"index.html"}:
            data = (root / name).read_bytes()
            if not data:
                return False
            if manifest is not None:
                digest = hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()
                if not isinstance(manifest, dict) or manifest.get("consumer-runtime/dist-hud/" + name) != digest:
                    return False
        return True
    except (OSError, ValueError):
        return False


class StatusCache:
    """One snapshot per runtime. Never serve an old port or expired success."""
    def __init__(self, mortal_url, monitor_port, relay_port, ttl=2.0):
        self.mortal_url = mortal_url
        self.monitor_port = monitor_port
        self.relay_port = relay_port
        self.ttl = ttl
        self.lock = threading.Lock()
        self.report = None
        self.until = 0
        self.endpoint = None

    def _model_url(self):
        return self.mortal_url() if callable(self.mortal_url) else self.mortal_url

    def get(self, force=False):
        with self.lock:
            endpoint = self.relay_port()
            url = self._model_url()
            key = (endpoint, url)
            host, port = endpoint if isinstance(endpoint, tuple) else ("127.0.0.1", endpoint)
            if not force and self.report and key == self.endpoint and time.monotonic() < self.until:
                return self.report
            endpoints = [
                ("mortal", url.rstrip("/") + "/health"),
                ("research", f"http://127.0.0.1:{self.monitor_port}/api/health"),
                ("relay", relay_url(host, port)),
            ]
            with ThreadPoolExecutor(max_workers=3, thread_name_prefix="panel-health") as pool:
                pending = [pool.submit(probe, *endpoint) for endpoint in endpoints]
                rows = [f.result() for f in pending]
            if self._model_url() != url:
                rows[0].update(status="error", message="模型服务地址已切换，等待刷新")
                rows[0].pop("mode", None)
            if self.relay_port() != endpoint:
                rows[-1].update(status="error", message="中继端口已切换，等待刷新")
                rows[-1].pop("mode", None)
            states = {item["status"] for item in rows}
            overall = "healthy" if states == {"running"} else "down" if states == {"stopped"} else "degraded"
            self.report = dict(services=rows, overall=overall, checked_at=datetime.now(timezone.utc).isoformat())
            self.endpoint = key
            self.until = time.monotonic() + self.ttl
            return self.report
