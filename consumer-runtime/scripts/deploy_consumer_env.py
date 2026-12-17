"""One-click Detached Consumer Environment Deployer for RIICHI-CONSUMER-APP.

Spawns every component completely detached from any terminal via Win32_Process.Create
(owned by WMI WmiPrvSE, immune to terminal close / Job Object teardown):
  1. Mortal v3 sidecar (:8790 in WSL2 Ubuntu-24.04) with auto `wsl --shutdown` self-heal
  2. Monitor LocalResearchService (:8795)
  3. RIICHI-CONSUMER-APP backend (:8780, serves /api/*, /hud/, auto-supervises Floating HUD)
  4. 1728729701 relay (:7878, single-instance; matches developer riichi_chain.py:
     default --no-exec-bridge with KinHook + ConsumerTelemetryHook ONLY so :8780 is the
     sole click executor and two bots never fight over the mouse cursor; pass
     --with-exec-bridge only if explicitly running standalone ExecBridge without :8780)
  5. Optional Mahjong Soul game client (--with-game)
  6. Floating HUD (tools/floating_hud.py) + Original Visual HUD (RiichiHudOverlay.exe)
  7. Optional Consumer Desktop App (消费端.exe, --with-consumer-app)
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

APP_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = APP_ROOT / "backend"
LOGS_DIR = APP_ROOT / "logs"
FLOATING_HUD = APP_ROOT / "tools" / "floating_hud.py"

VENV_PY = Path(r"D:\AImajon\RIICHI-LAB\.venv\Scripts\python.exe")
VENV_PYW = Path(r"D:\AImajon\RIICHI-LAB\.venv\Scripts\pythonw.exe")
RELAY_PYW = Path(r"D:\LocalAI\1728729701\core\venv\Scripts\pythonw.exe")
RELAY_SVC = Path(r"D:\LocalAI\1728729701\core\service.py")
RELAY_LOGS = Path(r"D:\LocalAI\1728729701\logs")
GAME_EXE = Path(r"D:\SteamLibrary\steamapps\common\MahjongSoul\Jantama_MahjongSoul.exe")
ORIG_HUD_EXE = Path(r"D:\AImajon\hud-shell\release\RiichiHudOverlay-win32-x64\RiichiHudOverlay.exe")
CONSUMER_APP_EXE = Path(r"D:\AImajon-work\mahjongtech-081-handoff\delivery\消费端.exe")
CONSUMER_APP_FALLBACK = Path(r"D:\AImajon-work\mahjongtech-081-handoff\delivery\麻将科技-0.8.1-候选.exe")
CONSUMER_APP_HOME = Path(r"D:\AImajon-work\mahjongtech-081-handoff\demo-081-464213da")


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_port(port: int, timeout_sec: float = 25.0) -> bool:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if port_open(port):
            return True
        time.sleep(0.5)
    return False


def http_get(url: str, timeout: float = 3.0) -> Optional[Dict[str, Any]]:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=timeout) as r:
            if getattr(r, "status", 200) != 200:
                return None
            return json.loads(r.read().decode("utf-8", errors="replace"))
    except Exception:
        return None


def http_post(url: str, body: Dict[str, Any], timeout: float = 6.0) -> Optional[Dict[str, Any]]:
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


def wait_http_ok(url: str, timeout_sec: float = 25.0) -> Optional[Dict[str, Any]]:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        res = http_get(url, timeout=2.5)
        if isinstance(res, dict):
            return res
        time.sleep(0.6)
    return None


def _wmi_spawn(cmd: str, cwd: str, show_window: int = 0) -> int:
    ps = (
        f"$s = New-CimInstance -ClassName Win32_ProcessStartup -Property @{{ ShowWindow = [uint16]{show_window} }} -ClientOnly; "
        f"$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{{ CommandLine = '{cmd.replace(chr(39), chr(39)*2)}'; CurrentDirectory = '{cwd}'; ProcessStartupInformation = $s }}; "
        f"Write-Output $r.ProcessId"
    )
    out = subprocess.check_output(
        ["powershell", "-NoProfile", "-Command", ps],
        text=True,
        creationflags=0x08000000,
    ).strip()
    return int(out) if out.isdigit() else 0


def _wmi_spawn_ps(ps_body: str, cwd: str, show_window: int = 0) -> int:
    enc = base64.b64encode(ps_body.encode("utf-16le")).decode("ascii")
    return _wmi_spawn(
        f"powershell.exe -NoProfile -WindowStyle Hidden -EncodedCommand {enc}",
        cwd,
        show_window=show_window,
    )


def _kill_relay_only() -> None:
    ps = (
        "$c = Get-NetTCPConnection -LocalPort 7878 -State Listen -ErrorAction SilentlyContinue; "
        "foreach ($x in $c) { Stop-Process -Id $x.OwningProcess -Force -ErrorAction SilentlyContinue }; "
        "Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^python' -and $_.CommandLine -match '1728729701\\\\core\\\\service\\.py' -and $_.CommandLine -notmatch '--local-research' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=False, creationflags=0x08000000)
    time.sleep(1.0)


def _start_mortal_with_self_heal() -> Dict[str, Any]:
    h = http_get("http://127.0.0.1:8790/health", timeout=2.5)
    if h and h.get("status") == "ok":
        return {"already_running": True, "health": h}

    def _launch_once() -> int:
        subprocess.run(
            ["wsl.exe", "-d", "Ubuntu-24.04", "--", "pkill", "-KILL", "-f", "mortal_engine/server.py"],
            check=False,
            creationflags=0x08000000,
        )
        mortal_cmd = (
            'wsl.exe -d Ubuntu-24.04 -- bash -lc '
            '"PYTHONPATH=/mnt/d/AImajon/RIICHI-LAB/services/mortal_engine '
            'exec /mnt/d/AImajon/RIICHI-LAB/services/mortal_engine/.wsl_venv/bin/python '
            '/mnt/d/AImajon/RIICHI-LAB/services/mortal_engine/server.py '
            '>>/mnt/d/LocalAI/1728729701/logs/mortal_sidecar.log 2>&1"'
        )
        return _wmi_spawn(mortal_cmd, str(APP_ROOT))

    pid_m = _launch_once()
    h = wait_http_ok("http://127.0.0.1:8790/health", 25.0)
    if h and h.get("status") == "ok":
        return {"started": True, "pid": pid_m, "wsl_shutdown_healed": False, "health": h}

    # Auto self-heal: wsl --shutdown then retry once
    subprocess.run(["wsl.exe", "--shutdown"], check=False, creationflags=0x08000000)
    time.sleep(3.5)
    pid_m2 = _launch_once()
    h2 = wait_http_ok("http://127.0.0.1:8790/health", 35.0)
    return {
        "started": bool(h2 and h2.get("status") == "ok"),
        "pid": pid_m2,
        "wsl_shutdown_healed": True,
        "health": h2,
    }


def cmd_down(port: int, with_game: bool = False, no_relay: bool = False) -> Dict[str, Any]:
    ports_to_stop = sorted({8780, 8790, 8795, port} | (set() if no_relay else {7878}))
    ps_parts = [
        f"foreach ($p in @({','.join(str(p) for p in ports_to_stop)})) {{ "
        f"$c = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue; "
        f"foreach ($x in $c) {{ Stop-Process -Id $x.OwningProcess -Force -ErrorAction SilentlyContinue }} }}",
        "Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^python' -and $_.CommandLine -match 'floating_hud\\.py" + ("" if no_relay else "|service\\.py") + "' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }",
        "Get-Process -Name 'RiichiHudOverlay' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue",
        "wsl.exe -d Ubuntu-24.04 -- pkill -f 'mortal_engine/server.py' 2>$null",
    ]
    if with_game:
        ps_parts.append("Get-Process -Name 'Jantama_MahjongSoul' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue")
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", "; ".join(ps_parts)],
        check=False,
        creationflags=0x08000000,
    )
    time.sleep(2.0)
    return {
        "stopped_ports": {str(p): (not port_open(p)) for p in ports_to_stop},
        "status": cmd_status(port),
    }


def cmd_status(port: int) -> Dict[str, Any]:
    ms = http_get(f"http://127.0.0.1:{port}/api/majsoul/status") or {}
    skins = http_get(f"http://127.0.0.1:{port}/api/skins") or {}
    hud = http_get(f"http://127.0.0.1:{port}/api/floating-hud/status") or {}
    mortal_h = http_get("http://127.0.0.1:8790/health", timeout=2.0) or {}
    mon_h = http_get("http://127.0.0.1:8795/api/health", timeout=2.0) or {}
    relay_h = http_get("http://127.0.0.1:7878/api/health", timeout=2.0) or {}
    return {
        "mortal_8790": bool(mortal_h.get("status") == "ok"),
        "monitor_8795": bool(mon_h),
        "backend_port": port,
        "backend_alive": port_open(port),
        "compat_8780_alive": port_open(8780),
        "proxy_7878": port_open(7878),
        "proxy_7878_health": relay_h if relay_h else None,
        "execution_backend": ms.get("execution_backend"),
        "game_window_detected": bool(ms.get("game_window_detected")),
        "bridge_connected": bool((ms.get("majsoul_bridge") or {}).get("connected")),
        "skins_loaded": bool(skins),
        "floating_hud_running": bool(hud.get("running")),
        "floating_hud_pid": hud.get("pid"),
    }


def cmd_up(
    port: int,
    with_game: bool,
    with_hud: bool,
    with_orig_hud: bool = True,
    no_relay: bool = False,
    relay_port: int = 7878,
    skins_only: bool = False,
    with_exec_bridge: bool = False,
    with_consumer_app: bool = False,
) -> Dict[str, Any]:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    RELAY_LOGS.mkdir(parents=True, exist_ok=True)
    results: Dict[str, Any] = {"port": port, "steps": {}}

    # 1. Mortal :8790 (with auto wsl --shutdown self-heal)
    results["steps"]["mortal"] = _start_mortal_with_self_heal()

    # 2. Monitor LocalResearchService :8795 (detached)
    if port != 8795:
        mon_ok = http_get("http://127.0.0.1:8795/api/health", timeout=2.0)
        if mon_ok:
            results["steps"]["monitor_8795"] = "already_running"
        else:
            mon_out = RELAY_LOGS / "monitor_8795.out.log"
            mon_err = RELAY_LOGS / "monitor_8795.err.log"
            pid_mon = _wmi_spawn(
                f'cmd.exe /c "{RELAY_PYW} -u -X utf8 {RELAY_SVC} --local-research --mode Analysis --executor majsoul --monitor-port 8795 > {mon_out} 2> {mon_err}"',
                str(RELAY_SVC.parent),
            )
            ok_mon = wait_http_ok("http://127.0.0.1:8795/api/health", 25.0) is not None
            results["steps"]["monitor_8795"] = {"started": ok_mon, "pid": pid_mon}

    # 3. Primary Backend :port (detached, auto-supervises Floating HUD)
    if http_get(f"http://127.0.0.1:{port}/api/health", timeout=2.0):
        results["steps"]["backend"] = "already_running"
    else:
        out_log = LOGS_DIR / f"backend-{port}.out.log"
        err_log = LOGS_DIR / f"backend-{port}.err.log"
        auto_hud_val = "0"
        pid = _wmi_spawn(
            f'cmd.exe /c "set RIICHI_PORT={port} && set RIICHI_AUTO_HUD={auto_hud_val} && set PYTHONPATH={APP_ROOT};D:\\AImajon\\RIICHI-LAB && {VENV_PY} -m uvicorn backend.server:app --host 127.0.0.1 --port {port} > {out_log} 2> {err_log}"',
            str(APP_ROOT),
        )
        ok = wait_http_ok(f"http://127.0.0.1:{port}/api/health", 30.0) is not None
        results["steps"]["backend"] = {"started": ok, "pid": pid}

    # 4. Relay :7878 (single-instance; developer architecture: --no-exec-bridge so :8780 is sole click owner)
    if no_relay:
        results["steps"]["proxy_7878"] = {"skipped": True, "relay_port": relay_port}
    else:
        want_eb = bool(with_exec_bridge and not skins_only)
        cur_health = http_get(f"http://127.0.0.1:{relay_port}/api/health", timeout=2.0)
        already_good = bool(
            cur_health
            and cur_health.get("ok") is True
            and bool(cur_health.get("exec_bridge_attached")) == want_eb
        )
        if already_good:
            results["steps"]["proxy_7878"] = {"already_running": True, "health": cur_health}
        else:
            _kill_relay_only()
            ingest = f"http://127.0.0.1:{port}/api/monitor/ingest"
            mode_flag = "--executor majsoul" if want_eb else "--no-exec-bridge"
            out_r = RELAY_LOGS / ("relay_exec.out.log" if want_eb else "relay_telemetry.out.log")
            err_r = RELAY_LOGS / ("relay_exec.err.log" if want_eb else "relay_telemetry.err.log")
            pid_r = _wmi_spawn(
                f'cmd.exe /c "set CONSUMER_MONITOR_INGEST_URL={ingest} && {RELAY_PYW} -u -X utf8 {RELAY_SVC} {mode_flag} > {out_r} 2> {err_r}"',
                str(RELAY_SVC.parent),
            )
            rh = wait_http_ok(f"http://127.0.0.1:{relay_port}/api/health", 25.0)
            results["steps"]["proxy_7878"] = {
                "started": bool(rh and rh.get("ok")),
                "pid": pid_r,
                "mode": "exec_bridge" if want_eb else "telemetry_relay",
                "single_click_owner": None if want_eb else f"http://127.0.0.1:{port}",
                "ingest_url": ingest,
                "health": rh,
            }

    # 5. Game client (check real Jantama_MahjongSoul.exe PID, never fooled by non-game window titles)
    if with_game:
        def _game_pid_running() -> int:
            try:
                out = subprocess.check_output(
                    ["tasklist", "/FI", "IMAGENAME eq Jantama_MahjongSoul.exe", "/FO", "CSV", "/NH"],
                    text=True,
                    timeout=3,
                    creationflags=0x08000000,
                )
                for line in out.splitlines():
                    parts = [x.strip('"') for x in line.split(",")]
                    if len(parts) >= 2 and parts[0].lower() == "jantama_mahjongsoul.exe" and parts[1].isdigit():
                        return int(parts[1])
            except Exception:
                pass
            return 0

        existing_gpid = _game_pid_running()
        if existing_gpid:
            results["steps"]["game"] = {"already_running": True, "pid": existing_gpid}
        else:
            game_exe = GAME_EXE
            if not game_exe.exists():
                for cand in (
                    Path(r"D:\SteamLibrary\steamapps\common\MahjongSoul\Jantama_MahjongSoul.exe"),
                    Path(r"C:\Program Files (x86)\Steam\steamapps\common\MahjongSoul\Jantama_MahjongSoul.exe"),
                    Path(r"D:\AImajon\Jantama_MahjongSoul.exe"),
                ):
                    if cand.exists():
                        game_exe = cand
                        break
            if game_exe.exists():
                ps_game = (
                    f"$env:SteamAppId='1329410'; $env:SteamGameId='1329410'; "
                    f"Start-Process -FilePath '{game_exe}' -ArgumentList '--proxy=127.0.0.1:{relay_port}' -WorkingDirectory '{game_exe.parent}'"
                )
                pid_g = _wmi_spawn_ps(ps_game, str(game_exe.parent), show_window=1)
                wait_deadline = time.time() + 12.0
                real_gpid = 0
                steam_fb = False
                while time.time() < wait_deadline:
                    real_gpid = _game_pid_running()
                    if real_gpid:
                        break
                    if not steam_fb and time.time() > wait_deadline - 7.0:
                        steam_fb = True
                        try:
                            os.startfile("steam://rungameid/1329410")  # type: ignore[attr-defined]
                        except OSError:
                            pass
                    time.sleep(0.8)
                results["steps"]["game"] = {
                    "started": bool(real_gpid or pid_g > 0),
                    "launcher_pid": pid_g,
                    "game_pid": real_gpid or None,
                    "steam_fallback": steam_fb,
                }
            else:
                results["steps"]["game"] = {"started": False, "error": f"missing {game_exe}"}

    # 6. Connect bridge & ensure execution_backend=majsoul + execution_mode=real
    conn = http_post(f"http://127.0.0.1:{port}/api/majsoul/connect", {"host": "127.0.0.1", "port": relay_port})
    bk = http_post(f"http://127.0.0.1:{port}/api/majsoul/backend", {"mode": "majsoul"})
    em = http_post(f"http://127.0.0.1:{port}/api/monitor/execution-mode", {"execution_mode": "real"})
    results["steps"]["connect"] = {
        "ok": bool((conn or {}).get("connected")),
        "status": (conn or {}).get("status"),
        "execution_backend": (bk or {}).get("execution_backend"),
        "execution_mode": (em or {}).get("execution_mode"),
    }

    # 7. Legacy white mini floating HUD disabled (superseded by full-featured RiichiHudOverlay.exe)
    results["steps"]["floating_hud"] = {"disabled": True, "reason": "superseded_by_RiichiHudOverlay"}

    # 8. Original Visual HUD (RiichiHudOverlay.exe -> :port/hud/)
    if with_hud and with_orig_hud and ORIG_HUD_EXE.exists():
        pid_h = _wmi_spawn(
            f'"{ORIG_HUD_EXE}" --no-tray --url=http://127.0.0.1:{port}/hud/',
            str(ORIG_HUD_EXE.parent),
            show_window=1,
        )
        results["steps"]["orig_hud_overlay"] = {"started": pid_h > 0, "pid": pid_h, "url": f"http://127.0.0.1:{port}/hud/"}

    # 9. Consumer Desktop App (消费端.exe)
    if with_consumer_app:
        target_exe = CONSUMER_APP_EXE if CONSUMER_APP_EXE.exists() else CONSUMER_APP_FALLBACK
        if target_exe.exists():
            ps_app = (
                f"$env:MAHJONGTECH_HOME='{CONSUMER_APP_HOME}'; "
                f"Start-Process -FilePath '{target_exe}' -WorkingDirectory '{target_exe.parent}'"
            )
            pid_app = _wmi_spawn_ps(ps_app, str(target_exe.parent), show_window=0)
            results["steps"]["consumer_app"] = {"started": pid_app > 0, "launcher_pid": pid_app, "exe": str(target_exe)}
        else:
            results["steps"]["consumer_app"] = {"started": False, "error": f"missing {target_exe}"}

    results["status"] = cmd_status(port)
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description="One-click Detached RIICHI Consumer Environment Deployer")
    ap.add_argument("action", choices=["up", "down", "status"], default="status", nargs="?")
    ap.add_argument("--port", type=int, default=8780)
    ap.add_argument("--with-game", action="store_true")
    ap.add_argument("--with-hud", action="store_true")
    ap.add_argument("--no-orig-hud", action="store_true")
    ap.add_argument("--no-relay", action="store_true")
    ap.add_argument("--skins-only", action="store_true", help="Alias for default --no-exec-bridge relay mode")
    ap.add_argument("--with-exec-bridge", action="store_true", help="Opt-in standalone ExecBridge on :7878 (disabled by default to prevent dual mouse control with :8780)")
    ap.add_argument("--with-consumer-app", action="store_true", help="Also launch detached 消费端.exe")
    ap.add_argument("--relay-port", type=int, default=7878)
    args = ap.parse_args()
    if args.action == "status":
        print(json.dumps(cmd_status(args.port), ensure_ascii=False, indent=2))
        return 0
    if args.action == "down":
        print(json.dumps(cmd_down(args.port, with_game=args.with_game, no_relay=args.no_relay), ensure_ascii=False, indent=2))
        return 0
    out = cmd_up(
        args.port,
        with_game=args.with_game,
        with_hud=args.with_hud,
        with_orig_hud=(not args.no_orig_hud),
        no_relay=args.no_relay,
        relay_port=args.relay_port,
        skins_only=args.skins_only,
        with_exec_bridge=args.with_exec_bridge,
        with_consumer_app=args.with_consumer_app,
    )
    print(json.dumps(out, ensure_ascii=False, indent=2))
    st = out["status"]
    ok = st["backend_alive"] and st["mortal_8790"] and st["monitor_8795"] and (args.no_relay or st["proxy_7878"])
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
