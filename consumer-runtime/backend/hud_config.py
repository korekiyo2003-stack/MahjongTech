"""Portable settings for the installed consumer runtime."""
import os
import json
from pathlib import Path
from urllib.parse import urlsplit
import yaml

ROOT = Path(__file__).resolve().parents[1]
def app_version():
    override = os.getenv("MAHJONGTECH_VERSION", "").strip()
    if override:
        return override
    try:
        version = json.loads((ROOT.parent / "desktop/package.json").read_text("utf-8-sig"))["version"]
        return version if isinstance(version, str) else None
    except (OSError, KeyError, ValueError, TypeError):
        return None


def config_path():
    return Path(os.getenv("RIICHI_CONFIG") or ROOT / "config.yaml")


def _service_values(path):
    cfg = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    if not isinstance(cfg, dict) or not isinstance(cfg.get("service"), dict):
        raise ValueError("配置文件缺少 service 对象")
    return cfg


def validate_endpoint(url, timeout, service):
    import math
    if not isinstance(url, str) or not url.strip() or isinstance(timeout, bool):
        raise ValueError("模型服务地址或超时无效")
    url = url.strip().rstrip("/")
    parsed = urlsplit(url)
    if (not parsed.hostname or parsed.scheme not in ("http", "https") or parsed.port == 0
            or parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment
            or any(c.isspace() for c in url)):
        raise ValueError("模型服务地址无效")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    timeout = float(timeout)
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("模型服务超时必须是有限正数")
    ports = [service[k] for k in ("port", "monitor_port", "proxy_port")]
    if parsed.hostname in ("localhost", "127.0.0.1", "::1"):
        ports.append(port)
    if len(set(ports)) != len(ports):
        raise ValueError("服务端口冲突")
    return url, port, timeout


def load():
    path = config_path()
    cfg = _service_values(path)
    # Older external files may predate the additional service settings.
    svc = cfg["service"]
    packaged = ROOT / "config.yaml"
    if path.resolve() != packaged.resolve() and packaged.is_file():
        defaults = _service_values(packaged)["service"]
        for key in ("port", "monitor_port", "proxy_port", "mortal_port", "heartbeat_timeout_s",
                    "event_timeout_s", "core_runtime_root", "releases_root"):
            if key not in svc and key in defaults:
                svc[key] = defaults[key]
    for key in ("port", "proxy_port", "mortal_port", "monitor_port", "heartbeat_timeout_s", "event_timeout_s"):
        value = os.getenv("RIICHI_" + key.upper(), svc.get(key))
        if type(value) not in (int, str) or not str(value).strip().isdecimal() or not 1 <= int(value) <= 65535:
            raise ValueError("Invalid service parameter: " + key)
        svc[key] = int(value)
    url = os.getenv("MORTAL_URL")
    if not url and "RIICHI_MORTAL_PORT" not in os.environ:
        url = svc.get("mortal_url")
    if url is None:
        url = f"http://127.0.0.1:{svc['mortal_port']}"
    timeout = os.getenv("RIICHI_MORTAL_TIMEOUT_SEC", svc.get("mortal_timeout_sec", 5.0))
    svc["mortal_url"], svc["mortal_port"], svc["mortal_timeout_sec"] = validate_endpoint(url, timeout, svc)
    for key in ("core_runtime_root", "releases_root"):
        svc[key] = str(ROOT / os.getenv("RIICHI_" + key.upper(), svc[key]))
    return cfg


CFG = load()
SERVICE = CFG["service"]
PROXY = SERVICE["proxy_port"]
MONITOR = SERVICE["monitor_port"]
MORTAL = SERVICE["mortal_port"]
MORTAL_URL = SERVICE["mortal_url"]
