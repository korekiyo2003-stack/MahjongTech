"""Portable, safe MahjongTech Consumer HUD backend helper.

Only launch a verified Python 3.12 x64 environment. Match process handles,
image paths and creation times before stopping any recorded child.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

APP_ROOT = Path(__file__).resolve().parents[1]
VENDOR_ROOT = APP_ROOT / "vendor"
DATA_HOME = Path(
    os.environ.get("MAHJONGTECH_HOME")
    or (Path(os.environ.get("LOCALAPPDATA", str(APP_ROOT))) / "MahjongTech" / "Consumer")
)
LOGS_DIR = DATA_HOME / "logs"
OWNED_PIDS_FILE = DATA_HOME / "owned_pids.json"
EXPECTED_SERVICE = "riichi-consumer-app"


def _probe_python() -> dict:
    """Inspect only the dependencies used by the standalone HUD."""
    import importlib
    import sysconfig

    if (sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 12)
            or sysconfig.get_platform() != "win-amd64"):
        return {"error": "需要 CPython 3.12 x64"}
    from importlib.metadata import PackageNotFoundError, version

    lock = APP_ROOT.parent / "desktop/src-tauri/runtime/packages.json"
    if lock.is_file():
        pins = json.loads(lock.read_text("utf-8-sig"))
        group = set(pins["groups"]["hud"])
        missing = []
        for dep in pins["files"]:
            name = dep["name"]
            # monitor.py also imports the relay's protobuf event definitions.
            if dep["file"] not in group and name != "protobuf":
                continue
            try:
                actual = version(name)
            except PackageNotFoundError:
                actual = None
            if actual != dep["version"]:
                missing.append(f"{name}=={dep['version']}")
        if missing:
            return {"error": f"缺少或版本不符 {len(missing)} 项，含 " + "、".join(missing[:5]),
                    "missing": missing}

    for module in ("fastapi", "uvicorn", "psutil", "onnxruntime", "riichienv", "numpy",
                   "scipy.special", "PIL.Image", "yaml", "google.protobuf", "requests", "websockets"):
        try:
            importlib.import_module(module)
        except Exception as exc:
            return {"error": f"无法加载 {module} ({type(exc).__name__})"}
    return {"base": sys._base_executable}


def discover_python(errors: Optional[List[str]] = None) -> Optional[tuple[Path, Path]]:
    """Probe candidates without installing packages or touching a user's environment."""
    candidates = [DATA_HOME / "runtime" / "python.exe"]
    if os.environ.get("MAHJONGTECH_PYTHON"):
        candidates.append(Path(os.environ["MAHJONGTECH_PYTHON"]))
    candidates.extend([APP_ROOT.parent / ".venv/Scripts/python.exe", APP_ROOT / ".venv/Scripts/python.exe",
                       Path(sys.executable)])
    candidates.extend(Path(p) for p in os.environ.get("MT_PYTHON_CANDIDATES", "").split(os.pathsep) if p)
    candidates.extend(Path(d) / "python.exe" for d in os.get_exec_path() if d)
    for cand in dict.fromkeys(candidates):
        if (not cand.is_absolute() or str(cand).startswith("\\\\") or cand.suffix.lower() != ".exe"
                or "windowsapps" in str(cand).lower() or not cand.is_file()):
            continue
        try:
            check = subprocess.run([str(cand), "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()),
                                    "--probe-python"], capture_output=True, timeout=60,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if check.returncode == 0 and check.stdout.strip():
                report = json.loads(check.stdout.decode("utf-8").splitlines()[-1])
                if "error" in report:
                    if errors is not None:
                        errors.append(report["error"])
                    continue
                base = Path(report["base"])
                if base.is_absolute() and base.is_file():
                    return cand.absolute(), base
        except subprocess.TimeoutExpired:
            if errors is not None:
                errors.append("检测超时")
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def check_environment() -> dict:
    errors = []
    choice = discover_python(errors)
    if choice is None:
        if "检测超时" in errors:
            return {"ok": False, "error": "python_probe_timeout",
                    "message": "Python 依赖检测超过 60 秒，未能确认环境状态。请在系统空闲时重新检测。"}
        detail = next((e for e in errors if "CPython" not in e), "未找到兼容的 CPython 3.12 x64")
        return {"ok": False, "error": "python_missing",
                "message": f"{detail}。请按 README 安装后端依赖，或将 MAHJONGTECH_PYTHON 指向已有虚拟环境的 python.exe。"}
    sys.path.insert(0, str(APP_ROOT))
    try:
        from backend.service_health import hud_assets_ready
        ready = hud_assets_ready(APP_ROOT / "dist-hud")
    finally:
        sys.path.pop(0)
    if not ready:
        return {"ok": False, "error": "hud_assets_missing",
                "message": "HUD 页面或资源缺失，请从源码根目录运行 .\\desktop\\build.ps1 -Verify。"}
    return {"ok": True, "python": str(choice[0]), "base": str(choice[1]), "hud_assets_ok": True}


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind((host, port))
            return False
    except OSError:
        return True


def http_get(url: str, timeout: float = 2.5) -> Optional[Dict[str, Any]]:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=timeout) as r:
            if getattr(r, "status", 200) != 200:
                return None
            return json.loads(r.read().decode("utf-8", errors="replace"))
    except Exception:
        return None


def is_our_backend(health: Optional[Dict[str, Any]]) -> bool:
    return (isinstance(health, dict) and health.get("status") == "ok"
            and health.get("service") == EXPECTED_SERVICE and health.get("product") == "mahjongtech-consumer"
            and health.get("profile") == (os.environ.get("RIICHI_PROFILE") or "default"))


def _load_owned() -> List[Dict[str, Any]]:
    if not OWNED_PIDS_FILE.exists():
        return []
    try:
        data = json.loads(OWNED_PIDS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_owned(records: List[Dict[str, Any]]) -> None:
    DATA_HOME.mkdir(parents=True, exist_ok=True)
    OWNED_PIDS_FILE.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")


def _started_filetime(handle: int) -> int:
    import ctypes
    times = [ctypes.c_uint64() for _ in range(4)]
    if not ctypes.windll.kernel32.GetProcessTimes(ctypes.c_void_p(handle), *map(ctypes.byref, times)):
        raise ctypes.WinError()
    return times[0].value


def _stop_owned_only(role: Optional[str] = None) -> List[int]:
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kept, stopped = [], []
    for rec in _load_owned():
        if not isinstance(rec, dict) or rec.get("role") != "hud_backend" or (role and rec.get("role") != role):
            kept.append(rec)
            continue
        pid, exe, born = rec.get("pid"), rec.get("exe"), rec.get("created_filetime")
        if type(pid) is not int or not 4 < pid <= 0xffffffff or not exe or not born:
            continue
        # Query, validate and terminate through ONE handle, even if the PID is recycled.
        raw = kernel.OpenProcess(0x1001, False, pid)
        if not raw:
            continue
        handle = wintypes.HANDLE(raw)
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if not kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                continue
            if os.path.normcase(buf.value) != os.path.normcase(exe) or _started_filetime(raw) != born:
                continue
            if kernel.TerminateProcess(handle, 0):
                stopped.append(pid)
            else:
                kept.append(rec)
        except (OSError, TypeError):
            kept.append(rec)
        finally:
            kernel.CloseHandle(handle)
    _save_owned(kept)
    return stopped


def cmd_status(port: int, relay_port: int = 7878) -> Dict[str, Any]:
    h = http_get(f"http://127.0.0.1:{port}/api/health", timeout=2.0)
    ours = is_our_backend(h)
    listening = port_open(port)
    return {
        "backend_port": port,
        "port_listening": listening,
        "backend_ready": ours,
        "port_conflict": listening and not ours,
        "relay_port": relay_port,
        "relay_listening": port_open(relay_port),
        "health": h if ours else None,
        "owned_pids": _load_owned(),
    }


def cmd_down(port: int) -> Dict[str, Any]:
    stopped = _stop_owned_only()
    time.sleep(0.5)
    return {"stopped_owned_pids": stopped, "status": cmd_status(port)}


def cmd_up(port: int, relay_port: int = 7878) -> Dict[str, Any]:
    if not (1024 <= port <= 65535 and 1024 <= relay_port <= 65535) or port == relay_port:
        return {"ok": False, "error": "invalid_ports", "message": "后端和中继必须使用不同端口，范围为 1024 到 65535。"}
    h = http_get(f"http://127.0.0.1:{port}/api/health", timeout=1.5)
    if is_our_backend(h):
        if h.get("relay_port") != relay_port:
            return {"ok": False, "error": "existing_relay_mismatch", "port": port,
                    "message": "后端已在运行，中继端口不同。请先关闭原后端。"}
        if h.get("port") != port or h.get("hud_assets_ok") is not True:
            return {"ok": False, "error": "existing_backend_unready", "message": "已有后端的端口或 HUD 页面未通过检测。"}
        return {"ok": True, "already_running": True, "port": port, "health": h}

    if port_open(port):
        # P0-04 & P1-07: Never kill an unrelated process holding the port
        return {
            "ok": False,
            "error": "port_occupied_by_other",
            "port": port,
            "message": f"端口 {port} 已被其他程序占用，未结束外部进程。请更换可用端口后重试。",
        }

    report = check_environment()
    if not report["ok"]:
        return report
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    out_log = LOGS_DIR / f"backend-{port}.out.log"
    err_log = LOGS_DIR / f"backend-{port}.err.log"
    py, base = Path(report["python"]), Path(report["base"])
    env = os.environ.copy()
    env.pop("MT_PYTHON_CANDIDATES", None)
    # Windows venv launchers have their own PID. Start the interpreter directly
    # with the same venv so the handle, backend PID and health response agree.
    if py != base:
        env["__PYVENV_LAUNCHER__"] = str(py)
    env["RIICHI_PORT"] = str(port)
    env["RIICHI_PROXY_PORT"] = str(relay_port)
    env["RIICHI_AUTO_HUD"] = "0"
    env["MAHJONGTECH_HOME"] = str(DATA_HOME)
    env["HUD_PANEL_DIST"] = str(APP_ROOT / "dist-hud")

    # Embeddable Python ignores PYTHONPATH, so run via a short bootstrap snippet that adds APP_ROOT & vendor.
    boot = (
        f"import sys, uvicorn; "
        f"sys.path.insert(0, {str(VENDOR_ROOT)!r}); "
        f"sys.path.insert(0, {str(APP_ROOT)!r}); "
        f"uvicorn.run('backend.server:app', host='127.0.0.1', port={int(port)}, log_level='info')"
    )
    with open(out_log, "ab") as f_out, open(err_log, "ab") as f_err:
        proc = subprocess.Popen(
            [str(base), "-I", "-B", "-X", "utf8", "-c", boot],
            cwd=str(APP_ROOT),
            env=env,
            stdout=f_out,
            stderr=f_err,
            creationflags=0x08000000 | 0x00000200,
        )

    records = [r for r in _load_owned() if isinstance(r, dict) and r.get("pid") != proc.pid]
    records.append({
        "role": "hud_backend",
        "pid": proc.pid,
        "exe": str(base),
        "port": port,
        "started_ms": int(time.time() * 1000),
        "created_filetime": _started_filetime(int(proc._handle)),
    })
    try:
        _save_owned(records)
    except OSError:
        proc.terminate()
        proc.wait(timeout=5)
        raise

    deadline = time.monotonic() + 60.0
    health = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        cand = http_get(f"http://127.0.0.1:{port}/api/health", timeout=1.5)
        if (is_our_backend(cand) and cand.get("pid") == proc.pid and cand.get("port") == port
                and cand.get("relay_port") == relay_port and cand.get("hud_assets_ok") is True):
            health = cand
            break
        time.sleep(0.4)

    if not health:
        failed = proc.poll() is not None
        if not failed:
            proc.terminate()
            proc.wait(timeout=5)
        _save_owned([r for r in records if r.get("pid") != proc.pid])
        return {
            "ok": False,
            "error": "backend_start_failed" if failed else "backend_start_timeout",
            "message": ("后端提前退出" if failed else "后端启动检查超过 60 秒") + f"，请检查端口和配置。详细日志见 {err_log}",
            "pid": proc.pid,
            "port": port,
            "err_log": str(err_log),
        }

    return {"ok": True, "started": True, "pid": proc.pid, "port": port, "health": health}


def main() -> int:
    if sys.argv[1:] == ["--probe-python"]:
        print(json.dumps(_probe_python(), ensure_ascii=False))
        return 0
    ap = argparse.ArgumentParser(description="MahjongTech Consumer Backend Helper (portable & safe)")
    ap.add_argument("action", choices=["up", "down", "status", "check"])
    ap.add_argument("--port", type=int, default=8780)
    ap.add_argument("--relay-port", type=int, default=7878)
    args = ap.parse_args()

    if args.action == "check":
        res = check_environment()
    elif args.action == "status":
        res = cmd_status(args.port, args.relay_port)
    elif args.action == "down":
        res = cmd_down(args.port)
    else:
        res = cmd_up(args.port, args.relay_port)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
