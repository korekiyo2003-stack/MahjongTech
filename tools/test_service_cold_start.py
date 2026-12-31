"""Opt-in local smoke test for the real inference service and simulator Monitor."""
import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import sys
from urllib.request import build_opener, ProxyHandler


def run(args):
    root = Path(__file__).resolve().parents[1]
    runtime = root / "consumer-runtime"
    home = args.home.resolve()
    home.mkdir(parents=True, exist_ok=False)
    core = args.core.resolve()
    private = home / "research/core"
    private.mkdir(parents=True)
    shutil.copy2(core / "service.py", private)
    shutil.copytree(core / "mortal_integration", private / "mortal_integration",
                    ignore=shutil.ignore_patterns("__pycache__", "*.bak*", "*.log"))
    os.environ["PYTHONPATH"] = str(core)
    settings = dict(engine=str(args.engine.resolve()), research_core=str(private),
                    relay_python=str(core / "venv/Scripts/python.exe"), distro=args.distro, timeout=45)
    (home / "services.local.json").write_text(json.dumps(settings), encoding="utf-8")
    for key in list(os.environ):
        if key.startswith("RIICHI_") or key == "MORTAL_URL":
            del os.environ[key]
    os.environ.update(MAHJONGTECH_HOME=str(home), RIICHI_PROFILE="test", RIICHI_AUTO_HUD="0")
    reserved = []
    for name in ("MORTAL_PORT","MONITOR_PORT","PROXY_PORT","PORT"):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        reserved.append(sock)
        os.environ["RIICHI_" + name] = str(sock.getsockname()[1])
    sys.path[:0] = [str(runtime), str(runtime / "vendor"), str(root / "relay")]
    from backend import control_panel as panel
    pair = panel.dependencies
    assert pair.home == home
    http = build_opener(ProxyHandler({}))
    for sock in reserved[:2]:
        sock.close()
    print("isolated", pair.endpoints, flush=True)
    try:
        panel.start_research()
        ids = {name: proc.pid for name, proc in pair.children.items()}
        assert list(ids) == ["mortal","research"], ids
        with http.open(pair.endpoints["research"], timeout=4) as res:
            health = json.load(res)
        assert health["service_running"] and health["mortal"]["ok"], health
        print("cold start ready", ids, health["mortal"].get("engine"), flush=True)
        panel.start_mortal()
        panel.start_research()
        assert ids == {name: proc.pid for name, proc in pair.children.items()}
        print("repeat start reused PIDs", flush=True)
        from backend.managed_services import ManagedServices, ServiceError
        other = ManagedServices(home, panel.SERVICE, {})
        other.start("research")
        assert not other.children
        try:
            other.stop("research")
        except ServiceError:
            pass
        else:
            raise AssertionError("external service stop should be refused")
        assert all(proc.poll() is None for proc in pair.children.values())
        print("external services preserved", flush=True)
        try:
            panel.stop_mortal()
        except ServiceError:
            pass
        else:
            raise AssertionError("Monitor still depends on Mortal")
        assert pair._status("mortal") == "running"
        panel.stop_research()
        panel.stop_mortal()
    finally:
        pair.close()
        for sock in reserved:
            sock.close()
    for name in pair.endpoints:
        assert pair._status(name) == "stopped", name
    print("owned services stopped PASS")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("home", "engine", "core"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--distro", required=True)
    run(parser.parse_args())
