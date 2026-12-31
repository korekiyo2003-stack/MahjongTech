"""Run isolated HUD tests with a fake window and no game or desktop input."""
import argparse
import json
import os
from pathlib import Path
import socket
import shutil
import runpy
import secrets
import subprocess
import sys
import time
from urllib.request import build_opener, ProxyHandler

ROOT = Path(__file__).resolve().parents[1]
START_TIMEOUT = 90  # Allow native scientific libraries to cold-start during a simultaneous desktop build.


def serve():
    runtime = Path.cwd()
    sys.path[:0] = [str(runtime), str(runtime / "vendor")]
    import backend.majsoul_adapter as adapter

    fixture = runtime / "window-test.json"

    def window(*args, **kwargs):
        pid, hwnd = json.loads(fixture.read_text(encoding="utf-8"))
        return dict(hwnd=hwnd, pid=pid, detected=bool(hwnd), visible=bool(hwnd),
                    title="HUD test" if hwnd else "")

    adapter.detect_game_window = adapter.get_game_window_info = window
    def block_input(*args, **kwargs):
        (runtime / "unexpected-input").touch()
        raise AssertionError("HUD tests must not interact with a real window")

    for name in ("_send_input_mouse", "_send_win32_click", "_send_win32_background_click",
                 "_send_win32_wheel", "_send_win32_drag", "click_viewport_xy",
                 "scroll_viewport_xy", "drag_viewport_xy"):
        setattr(adapter.InteractionLayerBridge, name, block_input)
    adapter.RealClientExecutor._capture_live_client_rgb = adapter.RealClientExecutor._capture_native_rgb = block_input
    from backend.server import app
    rt = app.state.runtime
    if rt.profile != "test" or rt.monitor.config.execution_mode != "simulation":
        raise RuntimeError("Simulation profile required")
    runpy.run_path(str(ROOT / "desktop/src-tauri/src/hud_boot.py"), run_name="__main__")


def verify_doctor(home, env, proc, port):
    # Simulate the desktop switching away from an occupied preferred port.
    logs = home / "logs"
    logs.mkdir(exist_ok=True)
    record = logs / "chain.log"
    if record.exists():
        raise RuntimeError("Unexpected log in the private test home")
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        preferred = occupied.getsockname()[1]
        occupied.listen()
        config = home / "doctor.yaml"
        import yaml
        settings = yaml.safe_load((ROOT / "consumer-runtime/config.yaml").read_text("utf-8-sig"))
        settings["service"]["port"] = preferred
        config.write_text(yaml.safe_dump(settings), encoding="utf-8")
        doctor_env = dict(env, RIICHI_CONFIG=str(config))
        del doctor_env["RIICHI_PORT"]
        record.write_text(f"ensure_hud_backend | 悬浮窗后端 :{port} (pid {proc.pid}) 就绪，用时 100 ms\n",
                          encoding="utf-8")
        # The lab has a custom package directory and stopped model services.
        # Only endpoint discovery and the running process are expected to match.
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(ROOT / "tools/hud_doctor.py")],
                                env=doctor_env, capture_output=True, timeout=45)
        status = json.loads(result.stdout)
        if (status.get("service_pid") != proc.pid or status.get("service_port") != port
                or status.get("configured_port") != preferred or status.get("port_source") != "desktop"
                or status.get("failure") or status.get("ok") or not status.get("port_changed")):
            raise RuntimeError(f"Unexpected HUD diagnostic: {status}")
        occupied.setblocking(False)
        try:
            conn, _ = occupied.accept()
        except BlockingIOError:
            pass
        else:
            conn.close()
            raise AssertionError("Doctor contacted the unrelated listener")
        print("HUD port fallback PASS", preferred, port)


def verify_identity(port, secret):
    """Check the real relay/HUD handshake using only a synthetic heartbeat."""
    sys.path[:0] = [str(ROOT / "relay"), str(ROOT / "relay/vendor")]
    from mhm.hook.telemetry import ConsumerTelemetryHook

    # Don't start the forwarder's background thread or connect a game.
    hook = ConsumerTelemetryHook()
    hook._port = port
    hook._key = b"a-different-session"
    try:
        hook._post("heartbeat", {"active": False}, 3)
    except ConnectionError:
        pass
    else:
        raise AssertionError("An unrelated session was trusted")
    hook._key = secret.encode("ascii")
    assert hook._post("heartbeat", {"active": False}, 3)["ok"]
    print("HUD session handshake PASS")


def run(args):
    if not args.native_only:
        from test_hud_reconnect import run as check
    home = args.home.resolve()
    models = args.models.resolve() if args.models else home / "models"
    if args.models and (not (models / "_engines/registry.py").is_file() or not (models / "active.json").is_file()):
        raise ValueError("Provide a complete test model library")
    if (models.parent / "monitor_config.json").exists() or models == (Path(os.getenv("LOCALAPPDATA", ".")) / "MahjongTech/Consumer/models").resolve():
        raise ValueError("Use a separate test copy of models")
    home.mkdir(parents=True, exist_ok=False)
    # Exercise the desktop working-directory contract with a path unsafe for code interpolation.
    app = home / "测试路径 O'Brien"
    runtime = app / "consumer-runtime"
    ignore = shutil.ignore_patterns("__pycache__", ".venv", "*.pid", "*.bak*", "user_prefs.json", "account", "logs")
    for folder in ("consumer-runtime", "relay", "study"):
        shutil.copytree(ROOT / folder, app / folder, ignore=ignore)
    env = {k:v for k,v in os.environ.items() if not k.startswith("RIICHI_")
           and k not in ("MORTAL_URL", "HUD_PANEL_DIST", "MT_HUD_CONTROL", "MT_HUD_SESSION", "PYTHONPATH", "PYTHONHOME")}
    env.update(RIICHI_PROFILE="test", RIICHI_AUTO_HUD="0", MAHJONGTECH_HOME=str(home),
               RIICHI_MODELS=str(models), MODELS_DIR=str(models), RIICHI_HEARTBEAT_TIMEOUT_S="5",
               RIICHI_EVENT_TIMEOUT_S="3", OMP_NUM_THREADS="1", JAVA_TOOL_OPTIONS="-XX:ActiveProcessorCount=2",
               MAHJONGTECH_VERSION=json.loads((ROOT / "desktop/package.json").read_text("utf-8-sig"))["version"],
               STUDY_DATA=str(home / "study"), REPLAYS_DIR=str(home / "replays"), RELAY_DATA=str(home / "relay"))
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    class TestRelay(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/hud/?pane=all":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<title>Previous HUD</title>")
                return
            if self.path != "/api/health":
                self.send_error(404)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(dict(ok=True, port=self.server.server_port,
                                            service="mahjongtech-relay", hooks=[])).encode())

        def log_message(self, *args):
            pass

    relay = ThreadingHTTPServer(("127.0.0.1", 0), TestRelay)
    threading.Thread(target=relay.serve_forever, daemon=True).start()
    env["RIICHI_PROXY_PORT"] = str(relay.server_port)
    ports = []
    try:
        for key in ("PORT", "MORTAL_PORT", "MONITOR_PORT"):
            sock = socket.socket()
            ports.append(sock)
            sock.bind(("127.0.0.1", 0))
            env["RIICHI_" + key] = str(sock.getsockname()[1])
        port = int(env["RIICHI_PORT"])
        ports[0].close()
        http = build_opener(ProxyHandler({}))
        script = (ROOT / "desktop/src-tauri/src/hud_boot.py").read_text(encoding="utf-8")
        # Match the desktop venv launch contract so proc.pid is Uvicorn's actual PID.
        exe = str(args.python.resolve())
        backend_env = env.copy()
        if os.name == "nt":
            base = subprocess.check_output([exe, "-I", "-B", "-X", "utf8", "-c",
                    "import sys; print(sys._base_executable)"], timeout=10, env=env, encoding="utf-8").strip()
            if Path(base) != Path(exe):
                backend_env["__PYVENV_LAUNCHER__"] = exe
                exe = base
        python = [exe, "-I", "-B", "-X", "utf8"]
        cmd = [*python, "-c", script, "--check"]
        opts = dict(cwd=runtime, env=backend_env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        started = time.monotonic()
        subprocess.run(cmd, check=True, timeout=START_TIMEOUT, **opts)
        print(f"desktop preflight PASS in {time.monotonic()-started:.1f}s")
        def set_window(pid, hwnd):
            temp = runtime / "window-test.tmp"
            temp.write_text(json.dumps([pid, hwnd]), encoding="utf-8")
            temp.replace(runtime / "window-test.json")

        set_window(4241, 4242)
        secret = secrets.token_hex(32)
        proc = subprocess.Popen([*python, str(Path(__file__).resolve()), "--serve"], stdin=subprocess.PIPE,
                                **{**opts, "env": dict(backend_env, MT_HUD_SESSION=secret, MT_HUD_CONTROL="stdin")})
        try:
            started = time.monotonic()
            while time.monotonic() - started < START_TIMEOUT:
                if proc.poll() is not None:
                    raise RuntimeError("Test backend failed to start")
                try:
                    with http.open(f"http://127.0.0.1:{port}/api/health", timeout=5) as response:
                        health = json.load(response)
                except OSError:
                    time.sleep(.25)
                    continue
                if (health["pid"] != proc.pid or health["port"] != port
                        or health["product"] != "mahjongtech-consumer"
                        or health["relay_port"] != relay.server_port or not health["hud_assets_ok"]):
                    raise RuntimeError("Unexpected backend")
                print(f"backend ready in {time.monotonic()-started:.1f}s")
                verify_doctor(home, env, proc, port)
                if not args.native_only:
                    check(port, set_window=set_window)
                verify_identity(port, secret)
                if args.desktop_tests:
                    # Exercise the real WebView only against the verified simulation backend.
                    native_env = dict(env, MAHJONGTECH_HUD_TEST_PORT=str(port),
                                      MAHJONGTECH_HUD_PREVIOUS_TEST_PORT=str(relay.server_port))
                    test = "tests::live_hud_window_and_acl"
                    result = subprocess.run([str(args.desktop_tests.resolve()), "--ignored", "--exact", test, "--nocapture"],
                                            cwd=runtime, env=native_env, capture_output=True, timeout=60)
                    if (result.returncode or b"HUD_LAYOUT_CYCLE_OK" not in result.stdout
                            or b"HUD_PORT_CHANGED_OK" not in result.stdout):
                        error = (result.stdout + result.stderr).decode("utf-8", "replace")
                        raise RuntimeError(f"Native window test failed: {error[-1200:]}")
                    print("native HUD port change PASS", relay.server_port, port)
                    print("native HUD layout PASS")
                break
            else:
                raise TimeoutError("Test backend not ready")
        finally:
            try:
                if proc.poll() is None:
                    proc.stdin.write(b"!")
                    proc.stdin.flush()
                    proc.wait(timeout=6)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                proc.wait(timeout=10)
                proc.stdin.close()
        assert not (runtime / "unexpected-input").exists(), "A real input path was called"
        print("Desktop stop pipe and simulation isolation PASS")
        # A damaged private copy must fail the same preflight.
        with (runtime / "dist-hud/index.html").open("a", encoding="utf-8") as f:
            f.write("<!-- integrity test -->")
        broken = subprocess.run(cmd, capture_output=True, timeout=START_TIMEOUT, **opts)
        if not broken.returncode or "HUD 页面或资源损坏" not in broken.stderr.decode("utf-8", "replace"):
            raise AssertionError("Expected HUD asset integrity failure")
        print("corrupt assets rejected PASS")
    finally:
        relay.shutdown()
        relay.server_close()
        for sock in ports:
            sock.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["--serve"]:
        serve()
    else:
        parser = argparse.ArgumentParser()
        for name in ("python", "home"):
            parser.add_argument("--" + name, required=True, type=Path)
        parser.add_argument("--models", type=Path, help="Optional isolated copy of a private model library")
        parser.add_argument("--desktop-tests", type=Path, help="Local Rust test executable")
        parser.add_argument("--native-only", action="store_true", help="Run the native HUD checks without Playwright")
        args = parser.parse_args()
        if args.native_only and not args.desktop_tests:
            parser.error("--native-only requires --desktop-tests")
        run(args)
