"""Read-only MahjongTech consumer checks. No account data or event payload is printed."""
import argparse
import hashlib
import json
import os
import re
from http.client import HTTPException
from pathlib import Path
import sys
from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler

ROOT = Path(__file__).resolve().parents[1]


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


HTTP = build_opener(ProxyHandler({}), LocalOnly())
READY = re.compile(r"^ensure_hud_backend \| 悬浮窗后端 :(\d{1,5}) \(pid (\d{1,10})\) 就绪", re.M)


def desktop_endpoint(home):
    # Read the current desktop log first, then its one rotated predecessor.
    for name in ("chain.log", "chain.old.log"):
        try:
            text = (home / "logs" / name).read_text("utf-8-sig", errors="replace")
        except OSError:
            continue
        hits = READY.findall(text)
        if hits:
            port, pid = map(int, hits[-1])
            if 1024 <= port <= 65535 and 0 < pid <= 0xffffffff:
                return port, pid
            return None
    return None


class HudUnavailable(Exception):
    def __init__(self, attempts):
        self.attempts = attempts
        super().__init__("HUD unavailable")


def resolve_hud(home, configured, explicit=None):
    if explicit is not None:
        candidates = [(explicit, None, "argument")]
    elif os.getenv("RIICHI_PORT"):
        candidates = [(configured, None, "environment")]
    else:
        desktop = desktop_endpoint(home)
        candidates = [(*desktop, "desktop")] if desktop else []
        if not desktop or desktop[0] != configured:
            candidates.append((configured, None, "config"))
    attempts = []
    for port, pid, source in candidates:
        attempt = dict(port=port, source=source)
        attempts.append(attempt)
        if not 1 <= port <= 65535:
            attempt["reason"] = "invalid_port"
            continue
        base = f"http://127.0.0.1:{port}"
        try:
            health = read_json(base + "/api/health")
        except (OSError, HTTPException, ValueError) as exc:
            attempt["reason"] = type(exc).__name__
            continue
        if not isinstance(health, dict) or not valid_service(health, port):
            attempt["reason"] = "unexpected_service"
            continue
        if pid is not None and health["pid"] != pid:
            if port != configured:
                attempt["reason"] = "stale_pid"
                continue
            # A manually restarted backend can still own the configured port.
            source = "config"
        return base, health, source
    raise HudUnavailable(attempts)


def read_json(url):
    with HTTP.open(url, timeout=4) as res:
        return json.load(res)

def valid_service(health, port):
    return (health.get("service") == "riichi-consumer-app"
            and health.get("product") == "mahjongtech-consumer"
            and health.get("status") == "ok" and health.get("port") == port
            and type(health.get("pid")) is int and health["pid"] > 0
            and health.get("profile") == (os.getenv("RIICHI_PROFILE", "").strip() or "default"))


def link_status(link, bridge, relay_running):
    # A missing window is expected on cold startup. Never promote a stale table.
    standby = link == "no_window" and bridge.get("game_window_detected") is False
    connected = (bridge.get("game_window_detected") is True
                 and link in ("idle", "live"))
    ready = bool(relay_running and bridge.get("proxy_alive") and bridge.get("relay_connected") is True
                 and (standby or connected))
    return dict(link_ok=ready, standby=standby, data_live=ready and link == "live")


def deployment_status(expected, package, files):
    # Only resolve paths from the source tree. Manifest keys are data, not paths to open.
    try:
        manifest = json.loads((package.parent / "hud-files.json").read_text("utf-8-sig"))
    except (OSError, ValueError):
        manifest = None
    if not isinstance(manifest, dict):
        manifest = {}

    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None

    drift = []
    expected_manifest = {}
    for path in files:
        source = digest(expected / path)
        installed = digest(package / path)
        if source is None or source != installed:
            drift.append(str(path))
        expected_manifest["consumer-runtime/" + path.as_posix()] = installed
    return drift, bool(manifest and manifest == expected_manifest and all(expected_manifest.values()))


def source_versions():
    import ast
    root = ROOT / "desktop"
    version = json.loads((root / "package.json").read_text("utf-8-sig"))["version"]
    toml = (root / "src-tauri/Cargo.toml").read_text("utf-8")
    cargo = re.search(r'(?m)^version\s*=\s*"([^"]+)"', toml)
    script = (ROOT / "consumer-runtime/backend/script_api.py").read_text("utf-8-sig")
    contract = next((node.value.value for node in ast.parse(script).body if isinstance(node, ast.Assign)
                     and isinstance(node.value, ast.Constant)
                     and any(getattr(x, "id", None) == "CONTRACT_VERSION" for x in node.targets)), None)
    return dict(version=version, contract=contract, desktop_matches=bool(cargo and cargo[1] == version))


def compatibility(expected, health, state):
    version = health.get("version")
    contract = health.get("contract_version")
    same_contract = bool(contract and contract == expected["contract"] == state.get("contract_version"))
    return dict(version_status="unverified" if not version else "match" if version == expected["version"] else "different",
                contract_status="unverified" if not contract or not state.get("contract_version") or not expected["contract"]
                                else "match" if same_contract else "different",
                version=version, expected_version=expected["version"], contract=contract,
                expected_contract=expected["contract"], contract_matches=same_contract,
                desktop_matches=expected["desktop_matches"],
                version_matches=bool(version and version == expected["version"]))


def model_status(current, mortal, link_issue=None):
    selected = current.get("id")
    card = next((c for c in current.get("available_models") or [] if isinstance(c, dict)
                 and c.get("id") == selected), {})
    backend = current.get("backend")
    state = current.get("model_state", "unverified")
    problem = link_issue or current.get("issue") or current.get("config_warning")
    if not selected or card.get("runnable") is not True or problem:
        state = "unavailable"
    elif current.get("fallback"):
        state = "fallback"
    elif backend == "http" and state not in ("unavailable", "fallback"):
        state = "healthy" if mortal is True else ("unverified" if mortal is None else "unavailable")
    elif state == "responded" and not current.get("last_engine"):
        state = "unverified"
    elif backend != "local" or state not in ("responded", "unavailable", "fallback"):
        state = "unverified"
    return dict(model_backend=backend, model_state=state, model_issue=problem,
                model_ok=state in ("healthy", "responded"), last_engine=current.get("last_engine"))


def preflight(home):
    """Offline only. No listener probes, process launches or registry writes."""
    runtime = ROOT / "consumer-runtime"
    if str(runtime) not in sys.path:
        sys.path.insert(0, str(runtime))
    from backend.hud_config import load
    from backend.managed_services import ManagedServices
    from backend.service_health import hud_assets_ready
    cfg = load()
    service = cfg["service"]
    chain = ManagedServices(home, service, cfg.get("dependencies", {})).preflight(offline=True)
    versions = source_versions()
    assets = hud_assets_ready(runtime / "dist-hud")
    return dict(ok=bool(chain["ok"] and assets and versions["desktop_matches"] and versions["contract"]),
                offline=True, hud_assets=assets, versions=versions, startup=chain,
                ports={k:service[k] for k in ("mortal_port", "monitor_port", "proxy_port", "port")})


def check(home, port=None):
    package = home/"app"/"consumer-runtime"
    expected = ROOT/"consumer-runtime"
    files = [p.relative_to(expected) for p in (expected/"backend").glob("*.py") if not p.name.startswith("test_")]
    files += [Path(p) for p in ("dist-hud/hud-build.json","monitor_config.json","dist-hud/index.html","vendor/mhm_bridge/convert.py","vendor/mhm_bridge/majsoul2mjai.py","vendor/mortal_integration/mortal_client.py","config.yaml")]
    for name in re.findall(r'/hud/(assets/[a-zA-Z0-9_.-]+)',(expected/"dist-hud/index.html").read_text("utf-8")):
        files.append(Path("dist-hud")/name)
    drift, manifest_ok = deployment_status(expected, package, files)
    if str(expected) not in sys.path:
        sys.path.insert(0, str(expected))
    from backend.hud_config import load
    SERVICE = load()["service"]
    from backend.service_health import StatusCache, hud_assets_ready
    from urllib.parse import urlsplit
    try:
        base, health, source = resolve_hud(home, SERVICE["port"], port)
    except HudUnavailable as exc:
        return dict(ok=False, runtime_ok=False, data_live=False, failure="hud_unavailable",
                    attempts=exc.attempts, configured_port=SERVICE["port"],
                    package_present=package.is_dir())
    state=read_json(base+"/state")
    quota=read_json(base+"/api/monitor/auto-next").get("auto_next") or {}
    link=state.get("hud_link") or {}
    current=state.get("live_model") or {}
    models=[m["id"] for m in (current.get("available_models") or []) if isinstance(m, dict) and m.get("id") and m.get("runnable")]
    actual_port=health.get("relay_port")
    checks={"max_games":quota.get("max_games"), "auto_next_enabled":quota.get("enabled"), "files_checked":len(files),"drift":drift,"hud_assets":health.get("hud_assets_ok"),
            "service_port":health["port"],"relay_port":actual_port,"link":link.get("state"),
            "mode":(state.get("monitor") or {}).get("execution_mode"),"models":models,"selected":current.get("id"),
            "model_issue":link.get("model_issue"),"mortal":False}
    versions = compatibility(source_versions(), health, state)
    checks["versions"] = versions
    checks["ports_match"] = (health.get("monitor_port") == SERVICE["monitor_port"]
                             and health.get("model_port") == SERVICE["mortal_port"]
                             and actual_port == SERVICE["proxy_port"])
    checks["manifest_ok"] = manifest_ok
    checks["deployment_matches"] = not drift and manifest_ok
    checks["installed_assets"] = hud_assets_ready(package / "dist-hud")
    checks["event_age_s"] = link.get("event_age_s")
    checks["service_pid"] = health["pid"]
    checks["resources"] = health.get("resources") or {"status": "unverified"}
    checks["fault_history"] = health.get("fault_history") or {}
    checks["settings_error"] = health.get("settings_error")
    checks["preferences_read_failed"] = health.get("preferences_read_failed", False)
    checks["preferences_write_failed"] = health.get("preferences_write_failed", False)
    checks["watcher_failed"] = health.get("watcher_failed", False)
    checks["hud_push_pending"] = health.get("hud_push_pending", False)
    checks["model_status_error"] = health.get("model_status_error", False)
    checks["configured_port"] = SERVICE["port"]
    checks["port_source"] = source
    checks["port_changed"] = health["port"] != SERVICE["port"]
    checks["dependencies"] = {}
    if type(actual_port) is not int or not 1 <= actual_port <= 65535:
        relay_ok = False
        checks["failure"] = "relay_port_unverified"
    elif urlsplit(SERVICE["mortal_url"]).hostname in ("127.0.0.1", "localhost", "::1"):
        snapshot = StatusCache(SERVICE["mortal_url"], SERVICE["monitor_port"], lambda: actual_port).get()
        checks["dependencies"] = {row["name"]: {"port":row["port"], "status":row["status"]}
                                  for row in snapshot["services"]}
        checks["mortal"] = checks["dependencies"]["mortal"]["status"] == "running"
        relay_ok = checks["dependencies"]["relay"]["status"] == "running"
    else:
        checks["mortal"] = None
        relay_ok = bool((state.get("majsoul_bridge") or {}).get("proxy_alive"))
    checks.update(link_status(checks["link"], state.get("majsoul_bridge") or {}, relay_ok))
    checks.update(model_status(current, checks["mortal"], link.get("model_issue")))
    checks["runtime_ok"] = bool(checks["hud_assets"] and checks["installed_assets"] and relay_ok
                                and checks["model_ok"] and checks["link_ok"] and versions["contract_matches"])
    final = read_json(base + "/api/health")
    if (not isinstance(final, dict) or not valid_service(final, health["port"])
            or any(final.get(k) != health.get(k) for k in ("pid", "relay_port", "hud_assets_ok", "model_port",
                    "monitor_port", "version", "contract_version", "session_id"))
            or (health.get("session_id") and health["session_id"] != state.get("session_id"))):
        checks.update(runtime_ok=False, link_ok=False, data_live=False, failure="hud_changed")
    checks["ok"] = bool(not checks["settings_error"] and not checks["preferences_read_failed"]
                        and not checks["watcher_failed"] and not checks["preferences_write_failed"]
                        and not checks["model_status_error"] and not checks["hud_push_pending"]
                        and checks["runtime_ok"] and checks["deployment_matches"] and checks["ports_match"]
                        and versions["desktop_matches"] and versions["version_matches"])
    return checks

def regression():
    """Run a fixed set of isolated checks. Never discover tests targeting a live HUD."""
    import subprocess
    import tempfile
    suites = ("model_selection", "hud_services", "continuation", "service_launch",
              "continuation_vision", "hud_doctor", "runtime_recovery", "pack")
    reports = {}
    for name in suites:
        args = ["pack.py", "--check"] if name == "pack" else [f"test_{name}.py"]
        with tempfile.TemporaryDirectory() as tmp:
            env = {k: v for k, v in os.environ.items() if not k.startswith("RIICHI_")
                   and k not in ("MORTAL_URL", "MAHJONGTECH_VERSION")}
            env.update(MAHJONGTECH_HOME=tmp, RIICHI_PROFILE="test", RIICHI_AUTO_HUD="0",
                       RIICHI_MODELS=str(Path(tmp) / "models"), MODELS_DIR=str(Path(tmp) / "models"))
            try:
                result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(ROOT / "tools" / args[0]),
                                         *args[1:]], cwd=ROOT, env=env, stdout=sys.stderr, timeout=90)
                reports[name] = result.returncode == 0
            except subprocess.TimeoutExpired:
                reports[name] = False
    return dict(ok=all(reports.values()), suites=reports)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--home",type=Path,default=Path(os.getenv("MAHJONGTECH_HOME") or Path(os.getenv("LOCALAPPDATA","."))/"MahjongTech"/"Consumer"))
    parser.add_argument("--port",type=int)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--regression", action="store_true", help="运行隔离回归与打包检查")
    mode.add_argument("--preflight", action="store_true", help="仅离线检查本机启动所需文件与配置")
    args=parser.parse_args()
    try:
        if args.regression:
            status = regression()
        else:
            status = preflight(args.home) if args.preflight else check(args.home, args.port)
    except ValueError as exc:
        status = dict(ok=False, failure="invalid_value", message=str(exc))
    except Exception as exc:
        status={"ok":False,"failure":type(exc).__name__}
    print(json.dumps(status,ensure_ascii=False,indent=2))
    sys.exit(0 if status['ok'] else 1)

