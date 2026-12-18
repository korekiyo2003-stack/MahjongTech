"""Portable, safe MahjongTech Consumer HUD backend helper.

Fixes P0-01, P0-03, P0-04, P1-07, P1-09:
  - Discovers MahjongTech's own managed Python 3.12 sandbox first (zero hardcoded D:\ paths).
  - Never calls `wsl --shutdown` and never kills unrelated processes by port or broad filename.
  - Records only processes spawned by this script in `owned_pids.json` with exe path verification.
  - Verifies `/api/health` product identity (`service == "riichi-consumer-app"`).
  - Never requests `execution_mode = "real"` or clears emergency stop; always starts read-only.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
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
PID_FILE = APP_ROOT / "consumer.pid"
EXPECTED_SERVICE = "riichi-consumer-app"


def discover_python() -> Optional[Path]:
    """Resolve Python in priority order: MAJON managed sandbox -> current interpreter -> local venv -> PATH."""
    candidates: List[Path] = [
        DATA_HOME / "runtime" / "python.exe",
        Path(sys.executable),
        APP_ROOT / ".venv" / "Scripts" / "python.exe",
    ]
    found = shutil.which("python")
    if found:
        candidates.append(Path(found))
    for cand in candidates:
        if cand and cand.is_file():
            return cand.resolve()
    return None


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


def http_post(url: str, body: Dict[str, Any], timeout: float = 5.0) -> Optional[Dict[str, Any]]:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", errors="replace"))
    except Exception:
        return None


def is_our_backend(health: Optional[Dict[str, Any]]) -> bool:
    return isinstance(health, dict) and health.get("status") == "ok" and health.get("service") == EXPECTED_SERVICE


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


def _process_exe(pid: int) -> Optional[str]:
    try:
        import psutil  # type: ignore
        return psutil.Process(pid).exe()
    except Exception:
        return None


def _stop_owned_only(role: Optional[str] = None) -> List[int]:
    """Stop ONLY processes explicitly recorded as owned by MahjongTech whose exe path matches."""
    records = _load_owned()
    kept: List[Dict[str, Any]] = []
    stopped: List[int] = []
    for rec in records:
        if role and rec.get("role") != role:
            kept.append(rec)
            continue
        pid = int(rec.get("pid") or 0)
        exp_exe = str(rec.get("exe") or "").lower()
        if pid <= 0:
            continue
        actual = (_process_exe(pid) or "").lower()
        if exp_exe and actual and actual != exp_exe:
            # PID reused by an unrelated process — NEVER kill it
            continue
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=0x08000000,
                check=False,
            )
            stopped.append(pid)
        except Exception:
            pass
    _save_owned(kept)
    if not kept and PID_FILE.exists():
        try:
            PID_FILE.unlink()
        except OSError:
            pass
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
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    h = http_get(f"http://127.0.0.1:{port}/api/health", timeout=1.5)
    if is_our_backend(h):
        # Always sync current relay port without switching execution_mode
        http_post(f"http://127.0.0.1:{port}/api/majsoul/connect", {"host": "127.0.0.1", "port": relay_port})
        return {"ok": True, "already_running": True, "port": port, "health": h}

    if port_open(port):
        # P0-04 & P1-07: Never kill an unrelated process holding the port
        return {
            "ok": False,
            "error": "port_occupied_by_other",
            "port": port,
            "message": f"端口 {port} 已被其他程序占用，未结束外部进程。请更换可用端口后重试。",
        }

    py = discover_python()
    if py is None:
        return {
            "ok": False,
            "error": "python_missing",
            "message": "未找到可用的 Python 运行环境，请在麻将科技「环境管理中心」一键安装。",
        }

    out_log = LOGS_DIR / f"backend-{port}.out.log"
    err_log = LOGS_DIR / f"backend-{port}.err.log"
    env = os.environ.copy()
    env["RIICHI_PORT"] = str(port)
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
            [str(py), "-c", boot],
            cwd=str(APP_ROOT),
            env=env,
            stdout=f_out,
            stderr=f_err,
            creationflags=0x08000000 | 0x00000200,
        )

    records = [r for r in _load_owned() if r.get("role") != "hud_backend"]
    records.append({
        "role": "hud_backend",
        "pid": proc.pid,
        "exe": str(py),
        "port": port,
        "started_ms": int(time.time() * 1000),
    })
    _save_owned(records)
    try:
        PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    except OSError:
        pass

    deadline = time.time() + 25.0
    health = None
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        cand = http_get(f"http://127.0.0.1:{port}/api/health", timeout=1.5)
        if is_our_backend(cand):
            health = cand
            break
        time.sleep(0.4)

    if not health:
        return {
            "ok": False,
            "error": "backend_start_timeout",
            "pid": proc.pid,
            "port": port,
            "err_log": str(err_log),
        }

    # Sync actual relay port; NEVER force real execution mode (P0-03)
    http_post(f"http://127.0.0.1:{port}/api/majsoul/connect", {"host": "127.0.0.1", "port": relay_port})
    return {"ok": True, "started": True, "pid": proc.pid, "port": port, "health": health}


def main() -> int:
    ap = argparse.ArgumentParser(description="MahjongTech Consumer Backend Helper (portable & safe)")
    ap.add_argument("action", choices=["up", "down", "status"])
    ap.add_argument("--port", type=int, default=8780)
    ap.add_argument("--relay-port", type=int, default=7878)
    args = ap.parse_args()

    if args.action == "status":
        res = cmd_status(args.port, args.relay_port)
    elif args.action == "down":
        res = cmd_down(args.port)
    else:
        res = cmd_up(args.port, args.relay_port)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
