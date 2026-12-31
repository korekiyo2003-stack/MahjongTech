"""本地服务控制面板 API（挂在当前消费端服务上）。

  GET  /api/services/status            {"services": [...], "overall", "checked_at"}
  POST /api/services/{name}/start      name = mortal | research | relay，返回操作后的全部状态
  POST /api/services/{name}/stop
  GET  /api/mode                       {"mode": "human"|"auto", "relay_running": bool}
  POST /api/mode  {"mode": "human"}    把中继重启成只加载皮肤；"auto" 返回 403
  GET  /api/logs/{service}             SSE，data = {"ts","service","level","message"}

状态来自三个服务各自的健康接口。可选脚本仅提供进程信息。

自动模式和拟人参数（/api/prefs）不在这里提供，见 AUTO_REFUSED。
"""
from __future__ import annotations

from backend.service_health import faults

import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import psutil
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

# ---------------------------------------------------------------- 路径（全部动态定位到消费端数据目录与当前运行目录）
_DATA_HOME = Path(os.environ.get("MAHJONGTECH_HOME") or (Path(os.environ.get("LOCALAPPDATA", ".")) / "MahjongTech" / "Consumer"))
_APP_ROOT = Path(__file__).resolve().parents[1]
STATUS_SCRIPT = Path(os.environ.get("PANEL_STATUS_SCRIPT") or (_DATA_HOME / "status_script.ps1"))
RELAY_PROJECT = _APP_ROOT.parent / "relay"
CORE = RELAY_PROJECT
LOGS = _DATA_HOME / "logs"
VENV_PY = Path(sys.executable)
VENV_PYW = Path(sys.executable)
SERVICE_PY = RELAY_PROJECT / "relay.py"


def _silent_venv_py() -> Path:
    return VENV_PY

RELAY_OUT = LOGS / "relay.log"
RELAY_ERR = LOGS / "relay.log"
DATA_DIR = _DATA_HOME / "relay"
UNITY_NOTICE = "Unity 客户端模式，使用只读安全提示模式"

from backend.hud_config import CFG, SERVICE, MONITOR, PROXY, MORTAL_URL
from backend.managed_services import ManagedServices, ServiceError
from backend.service_health import StatusCache

NAMES = ("mortal", "research", "relay")

NO_WINDOW = subprocess.CREATE_NO_WINDOW
DETACH = NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP | 0x01000000  # CREATE_BREAKAWAY_FROM_JOB

AUTO_REFUSED = (
    "控制面板不提供自动模式：它会让 Mortal 在真人对局里替你出牌。"
    "面板启动中继时一律是真人模式（--no-exec-bridge，只加载皮肤）。"
)

LOG_SOURCES: Dict[str, List[tuple]] = {
    "mortal": [(LOGS / "mortal_sidecar.log", "INFO")],
    "research": [(LOGS / "local_research_service.log", "INFO"),
                 (LOGS / "local_research_service.stderr.log", "ERROR")],
    "relay": [(CORE / "mhm.log", "INFO"), (RELAY_ERR, "ERROR")],
}
KEEP_DEBUG = os.environ.get("PANEL_LOG_DEBUG") == "1"  # mhm.log 每秒都有 DEBUG 心跳


class PanelError(Exception):
    pass


def _metadata(rows):
    """Optional legacy listener details cannot override HTTP readiness."""
    if not STATUS_SCRIPT.is_file():
        return rows
    try:
        proc = subprocess.run(["powershell", "-NoProfile", "-File", str(STATUS_SCRIPT),
                               "-Compress", "-HttpTimeoutSec", "2"],
                              capture_output=True, timeout=5, creationflags=NO_WINDOW)
        raw = proc.stdout.decode("utf-8-sig", "replace")
        report = json.loads(raw[raw.index("{"):])
        listeners = {int(s["port"]): s.get("listener") or {} for s in report["services"]}
        return [dict(row, **{key: listeners.get(row["port"], {}).get(key)
                             for key in ("pid", "started_at")}) for row in rows]
    except (KeyError, TypeError, ValueError, AttributeError, OSError, subprocess.SubprocessError):
        return rows


def _inspect_playwright_session(data_dir: Path = DATA_DIR) -> Dict[str, Any]:
    try:
        from backend.majsoul_adapter import check_playwright_session

        return check_playwright_session(data_dir)
    except Exception:
        if not data_dir.is_dir():
            return {
                "exists": False,
                "reusable": False,
                "data_dir": str(data_dir),
                "entries": [],
                "reason": "data_dir_missing",
            }
        try:
            entries = [p.name for p in data_dir.iterdir() if not p.name.startswith(".")]
        except OSError:
            entries = []
        return {
            "exists": True,
            "reusable": bool(entries),
            "data_dir": str(data_dir),
            "entries": sorted(entries)[:20],
            "reason": "reusable_session_found" if entries else "data_dir_empty",
        }


def execution_channel_payload(
    data_dir: Optional[Path] = None,
    target_layer: Optional[str] = None,
    enable_os_input: Optional[bool] = None,
    executor_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """解析当前交互执行通道类型（CDP / Win32 沙盒化 / 队列）与 Playwright 会话可用性。"""
    pw = _inspect_playwright_session(data_dir or DATA_DIR)

    detected_target = target_layer or "auto"
    detected_os_input = enable_os_input if enable_os_input is not None else True
    detected_executor = executor_mode
    try:
        procs = _service_py_procs(local_research=False)
        if procs:
            cmd = procs[0].info.get("cmdline") or []
            if target_layer is None and "--target-layer" in cmd[:-1]:
                detected_target = cmd[cmd.index("--target-layer") + 1]
            if enable_os_input is None and "--no-os-input" in cmd:
                detected_os_input = False
            if detected_executor is None:
                if "--no-exec-bridge" in cmd:
                    detected_executor = "skins_only"
                elif "--executor" in cmd[:-1]:
                    detected_executor = cmd[cmd.index("--executor") + 1]
                else:
                    detected_executor = "dry_run"
    except Exception as exc:
        faults.record("panel.channel_lookup", exc)

    if detected_target == "playwright" or (detected_target == "auto" and pw.get("reusable")):
        channel_type = "cdp"
        channel_label = "CDP"
        notice = "检测到 core/data 可复用浏览器会话，target_layer=auto 优先使用 Playwright / CDP"
    elif (
        detected_target in ("click_queue", "virtual")
        or not detected_os_input
        or detected_executor in ("dry_run", "simulator")
    ):
        channel_type = "queue"
        channel_label = "队列"
        notice = "点击队列模式（未启用 OS 键鼠注入）"
    else:
        channel_type = "win32_sandbox"
        channel_label = "Win32 沙盒化"
        notice = UNITY_NOTICE

    return {
        "channel_type": channel_type,
        "channel_label": channel_label,
        "target_layer": detected_target,
        "executor_mode": detected_executor or "auto",
        "os_input": bool(detected_os_input),
        "has_playwright_session": bool(pw.get("reusable")),
        "core_data_exists": bool(pw.get("exists")),
        "data_dir": pw.get("data_dir"),
        "playwright_session": pw,
        "notice": notice,
    }


status_cache = StatusCache(MORTAL_URL, MONITOR, lambda: PROXY)


def services_payload(force=False, cache=status_cache):
    report = cache.get(force)
    return {**report, "services": _metadata(report["services"]),
            "execution_channel": execution_channel_payload()}


# ---------------------------------------------------------------- 进程
def _service_py_procs(local_research: bool) -> List[psutil.Process]:
    target = os.path.normcase(str(SERVICE_PY))
    found = []
    for p in psutil.process_iter(["pid", "cmdline"]):
        try:
            cmd = p.info.get("cmdline") or []
            script = next((a for a in cmd[1:] if a.lower().endswith("service.py")), None)
            if not script:
                continue
            if not os.path.isabs(script):  # C# 启动器用相对路径 + cwd=core
                script = os.path.join(p.cwd(), script)
            if os.path.normcase(os.path.abspath(script)) != target:
                continue
            if ("--local-research" in cmd) != local_research:
                continue
            if local_research:
                mp = cmd[cmd.index("--monitor-port") + 1] if "--monitor-port" in cmd[:-1] else str(MONITOR)
                if mp != str(MONITOR):
                    continue  # 其他端口上的测试实例不归面板管
            found.append(p)
        except psutil.Error:
            continue
    return found


def _kill_tree(procs: List[psutil.Process]) -> None:
    every: Dict[int, psutil.Process] = {}
    for p in procs:
        try:
            every[p.pid] = p
            for c in p.children(recursive=True):
                every[c.pid] = c
        except psutil.Error:
            pass
    for p in every.values():
        try:
            p.terminate()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(list(every.values()), timeout=4)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass


def _spawn(args: List[str], out: Path, err: Path, truncate: bool = False) -> subprocess.Popen:
    LOGS.mkdir(parents=True, exist_ok=True)
    mode = "wb" if truncate else "ab"
    with open(out, mode) as out_f, open(err, mode) as err_f:
        kw = dict(cwd=str(CORE), stdin=subprocess.DEVNULL, stdout=out_f, stderr=err_f,
                  close_fds=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        try:
            return subprocess.Popen(args, creationflags=DETACH, **kw)
        except OSError:  # 所在作业不允许 breakaway
            return subprocess.Popen(args, creationflags=NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP, **kw)


dependencies = ManagedServices(_DATA_HOME, SERVICE, CFG.get("dependencies", {}))


def start_mortal() -> None:
    dependencies.start("mortal")


def stop_mortal() -> None:
    dependencies.stop("mortal")


def start_research() -> None:
    dependencies.start("research")


def stop_research() -> None:
    dependencies.stop("research")


import threading as _threading
_relay_paused = _threading.Event()
_relay_mutex = _threading.RLock()

def recover_relay_if_missing():
    with _relay_mutex:
        if _relay_paused.is_set() or _service_py_procs(local_research=False):
            return False
        _spawn([str(_silent_venv_py()), "-u", "-X", "utf8", str(SERVICE_PY), "--no-exec-bridge"],
               RELAY_OUT, RELAY_ERR, truncate=False)
        return True

def start_relay_human() -> None:
    with _relay_mutex:
        _relay_paused.clear()
        _start_relay_human()

def _start_relay_human() -> None:
    """只按真人模式启动：--no-exec-bridge，只加载皮肤，不接 Mortal。"""
    if _service_py_procs(local_research=False):
        return
    # 截断日志，让状态脚本看到的 "Start mitmdump" 一定是这次启动写的
    p = _spawn([str(_silent_venv_py()), "-u", "-X", "utf8", str(SERVICE_PY), "--no-exec-bridge"], RELAY_OUT, RELAY_ERR,
               truncate=True)
    # local 模式会弹 windows-redirector 的管理员授权，这里只确认进程没立刻退出；
    # 日志（刚截断过）里出现 Start mitmdump 就说明已经起来了，不必等满 6 秒
    for _ in range(24):
        time.sleep(0.25)
        if p.poll() is not None:
            tail = RELAY_OUT.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1:] or [""]
            raise PanelError(f"中继启动后退出（exit {p.returncode}）{('：' + tail[0]) if tail[0] else ''}")
        if relay_log_ready():
            return


def relay_log_ready() -> bool:
    """和 Test-LocalServices.ps1 同一判据：relay_skins.out.log 里有 Start mitmdump（只读尾部 64 KB）"""
    try:
        with open(RELAY_OUT, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 65536))
            return b"Start mitmdump" in f.read()
    except OSError:
        return False


def stop_relay() -> None:
    with _relay_mutex:
        _relay_paused.set()
        _kill_tree(_service_py_procs(local_research=False))


ACTIONS = {
    ("mortal", "start"): start_mortal, ("mortal", "stop"): stop_mortal,
    ("research", "start"): start_research, ("research", "stop"): stop_research,
    ("relay", "start"): start_relay_human, ("relay", "stop"): stop_relay,
}
_locks = {n: threading.Lock() for n in NAMES}


# ---------------------------------------------------------------- 日志
_LINE = re.compile(r"^(?:(\d{4}-\d{2}-\d{2}) )?(\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)\s*\|\s*([A-Za-z]+)\s*\|\s?(.*)$")
_LEVELS = {"TRACE": "DEBUG", "DEBUG": "DEBUG", "INFO": "INFO", "SUCCESS": "INFO", "WARN": "WARNING",
           "WARNING": "WARNING", "ERROR": "ERROR", "CRITICAL": "ERROR", "FATAL": "ERROR"}


class _Tail:
    def __init__(self, service: str, path: Path, default: str, backlog_bytes: int):
        self.service, self.path, self.default = service, path, default
        self.level = default
        self.rest = b""
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        self.pos = max(0, size - backlog_bytes)
        self.skip_first = self.pos > 0  # 从文件中间开始，第一行不完整

    def read(self) -> List[Dict[str, str]]:
        try:
            size = self.path.stat().st_size
        except OSError:
            return []
        if size < self.pos:  # 截断/轮转
            self.pos, self.rest = 0, b""
        if size == self.pos:
            return []
        with open(self.path, "rb") as f:
            f.seek(self.pos)
            chunk = f.read(min(size - self.pos, 1 << 20))
        self.pos += len(chunk)
        lines = (self.rest + chunk).split(b"\n")
        self.rest = lines.pop()
        if self.skip_first and lines:
            lines, self.skip_first = lines[1:], False
        out = []
        for raw in lines:
            text = raw.decode("utf-8", "replace").rstrip("\r")
            if text.strip():
                e = self._parse(text)
                if e["level"] != "DEBUG" or KEEP_DEBUG:
                    out.append(e)
        return out

    def _parse(self, text: str) -> Dict[str, str]:
        now = datetime.now()
        m = _LINE.match(text)
        if m:
            date, clock, lvl, msg = m.groups()
            self.level = _LEVELS.get(lvl.upper(), self.default)
            return {"ts": f"{date or now.date().isoformat()}T{clock.replace(',', '.')}",
                    "service": self.service, "level": self.level, "message": msg}
        lvl = self.level  # 续行（traceback 等）沿用上一行的级别
        if lvl in ("DEBUG", "INFO") and re.search(r"\bTraceback\b|\b\w+Error\b|\bException\b", text):
            lvl = "ERROR"
        return {"ts": now.isoformat(timespec="milliseconds"), "service": self.service, "level": lvl, "message": text}


# ---------------------------------------------------------------- 路由
class ModeReq(BaseModel):
    mode: str


# ---------------------------------------------------------------- 来源校验
# app 的 CORS 是 allow_origins=["*"]，浏览器里任何网页都能向 127.0.0.1:8780 发 POST。
# 会启停进程的路由（start / stop，以及会重启中继的 POST /mode）只接受本机页面发来的请求。
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _is_local_url(value: str) -> bool:
    try:
        u = urlsplit(value)
        return u.scheme in ("http", "https") and (u.hostname or "").lower() in _LOCAL_HOSTS
    except ValueError:
        return False


def require_local_origin(request: Request) -> None:
    """浏览器发 POST 一定带 Origin（沙箱 iframe 等是 "null"）；没有 Origin 时看 Referer。
    两个都没有说明不是浏览器（curl、PowerShell、本机脚本），放行——服务只监听 127.0.0.1，
    能连进来的本机进程本来就能直接启停这些进程。"""
    origin = request.headers.get("origin")
    if origin is not None:
        if not _is_local_url(origin):
            raise HTTPException(403, f"拒绝来自 {origin} 的请求：启停操作只接受 127.0.0.1 / localhost 的页面")
        return
    referer = request.headers.get("referer")
    if referer is not None and not _is_local_url(referer):
        raise HTTPException(403, "拒绝请求：Referer 不是 127.0.0.1 / localhost")


LOCAL_ONLY = [Depends(require_local_origin)]


# ── 皮肤显示开关（中继 mhmp.yaml base 段；中继按文件修改时间热加载，不必重启）──
MHMP_YAML = CORE / "mhmp.yaml"
TABLES_JSON = CORE / "majsoul_tables.json"
ACCOUNT_DIR = CORE / "account"
SKIN_FLAGS = ("hide_male", "random_star_char")
_male_cache: Dict[str, Any] = {"mtime": None, "ids": frozenset()}


def require_local_or_companion(request: Request) -> None:
    """同 require_local_origin，另外放行实时监控终端（Electron，页面 origin 为 rlc://app）。"""
    origin = request.headers.get("origin")
    if origin is not None and origin.rstrip("/") == "rlc://app":
        return
    require_local_origin(request)


class SkinsReq(BaseModel):
    hide_male: Optional[bool] = None
    random_star_char: Optional[bool] = None


def _male_ids() -> frozenset:
    try:
        mtime = TABLES_JSON.stat().st_mtime
    except OSError:
        return frozenset()
    if _male_cache["mtime"] != mtime:
        rows = json.loads(TABLES_JSON.read_text(encoding="utf-8"))["tables"]["item_definition_character"]
        _male_cache.update(mtime=mtime, ids=frozenset(int(r["id"]) for r in rows if r.get("sex") == 2))
    return _male_cache["ids"]


def skins_payload(cache=status_cache) -> Dict[str, Any]:
    text = MHMP_YAML.read_text(encoding="utf-8")
    flags = {}
    for key in SKIN_FLAGS:
        m = re.search(rf"^  {key}:\s*(true|false)", text, re.M | re.I)
        flags[key] = bool(m and m.group(1).lower() == "true")
    male = _male_ids()
    stars: List[int] = []
    for f in sorted(ACCOUNT_DIR.glob("*.json")):
        try:
            stars = json.loads(f.read_text(encoding="utf-8"))["characterinfo"].get("character_sort") or []
            break
        except Exception:
            continue
    return {
        **flags,
        "male_count": len(male),
        "star_total": len(stars),
        "star_female": sum(1 for c in stars if int(c) not in male),
        "relay_running": next(row for row in cache.get()["services"] if row["name"] == "relay")["status"] == "running",
    }


def set_skin_flags(req: SkinsReq) -> None:
    text = MHMP_YAML.read_text(encoding="utf-8")
    for key in SKIN_FLAGS:
        val = getattr(req, key)
        if val is None:
            continue
        line = f"  {key}: {'true' if val else 'false'}"
        if re.search(rf"^  {key}:", text, re.M):
            text = re.sub(rf"^  {key}:[^#\n]*", line + " ", text, count=1, flags=re.M)
        else:
            text = re.sub(r"^(base:\s*\n)", rf"\1{line}\n", text, count=1, flags=re.M)
    tmp = MHMP_YAML.with_suffix(".yaml.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, MHMP_YAML)


def build_control_router(cache=status_cache) -> APIRouter:

    def _service(name, force=False):
        return next(row for row in cache.get(force)["services"] if row["name"] == name)

    r = APIRouter(prefix="/api", tags=["control-panel"])

    def _check(name: str) -> None:
        if name not in NAMES:
            raise HTTPException(404, f"没有服务 {name}，可选：{', '.join(NAMES)}")

    def _act(name: str, action: str) -> Dict[str, Any]:
        _check(name)
        with _locks[name]:
            try:
                ACTIONS[(name, action)]()
            except (PanelError, ServiceError) as e:
                raise HTTPException(500, str(e))
        return services_payload(force=True, cache=cache)

    @r.get("/services/status")
    def services_status(force: bool = False) -> Dict[str, Any]:
        try:
            return services_payload(force, cache)
        except Exception as e:
            raise HTTPException(500, f"状态检查失败：{e}")

    @r.get("/channel")
    def get_channel() -> Dict[str, Any]:
        try:
            return execution_channel_payload()
        except Exception as e:
            raise HTTPException(500, f"通道检查失败：{e}")

    @r.post("/services/{name}/start", dependencies=LOCAL_ONLY)
    def service_start(name: str) -> Dict[str, Any]:
        return _act(name, "start")

    @r.post("/services/{name}/stop", dependencies=LOCAL_ONLY)
    def service_stop(name: str) -> Dict[str, Any]:
        return _act(name, "stop")

    @r.get("/mode")
    def get_mode() -> Dict[str, Any]:
        relay = _service("relay")
        return {"mode": relay.get("mode", "human"), "relay_running": relay["status"] == "running"}

    @r.post("/mode", dependencies=LOCAL_ONLY)
    def set_mode(req: ModeReq) -> Dict[str, Any]:
        if req.mode == "auto":
            raise HTTPException(403, AUTO_REFUSED)
        if req.mode != "human":
            raise HTTPException(400, "mode 只能是 human")
        with _locks["relay"]:
            if _service("relay", force=True).get("mode") == "auto":
                try:
                    stop_relay()
                    start_relay_human()
                except PanelError as e:
                    raise HTTPException(500, str(e))
        relay = _service("relay", force=True)
        return {"mode": relay.get("mode", "human"), "relay_running": relay["status"] == "running"}

    @r.get("/skins")
    def get_skins() -> Dict[str, Any]:
        try:
            return skins_payload(cache)
        except Exception as e:
            raise HTTPException(500, f"读取皮肤开关失败：{e}")

    @r.post("/skins", dependencies=[Depends(require_local_or_companion)])
    def post_skins(req: SkinsReq) -> Dict[str, Any]:
        with _locks["relay"]:
            try:
                set_skin_flags(req)
            except Exception as e:
                raise HTTPException(500, f"写入 mhmp.yaml 失败：{e}")
        return skins_payload(cache)

    @r.get("/logs/{service}")
    async def logs(service: str, request: Request, backlog: int = 200) -> StreamingResponse:
        _check(service)
        tails = [_Tail(service, p, lvl, 32_768) for p, lvl in LOG_SOURCES[service]]

        async def gen():
            yield "retry: 3000\n\n"
            first = True
            idle = 0.0
            while not await request.is_disconnected():
                batch = []
                for t in tails:
                    batch.extend(t.read())
                if first:
                    batch, first = batch[-max(0, backlog):], False
                    if service == "relay":
                        ch = execution_channel_payload()
                        if not ch.get("has_playwright_session") and not any(
                            UNITY_NOTICE in item.get("message", "") for item in batch
                        ):
                            batch.append({
                                "ts": datetime.now().isoformat(timespec="milliseconds"),
                                "service": "relay",
                                "level": "INFO",
                                "message": UNITY_NOTICE,
                            })
                batch.sort(key=lambda e: e["ts"])
                for e in batch:
                    yield f"data: {json.dumps(e, ensure_ascii=False)}\n\n"
                idle = 0.0 if batch else idle + 0.3
                if idle >= 15:
                    yield ": ping\n\n"
                    idle = 0.0
                await asyncio.sleep(0.3)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    return r
