"""Mahjong Soul Client & Execution Backend Adapter (1728729701 <-> RIICHI-CONSUMER-APP / Research).

职责：
  1. 挂载并驱动 1728729701 协议桥接组件：
     - mhm.addons（mitmproxy 消息队列）
     - mhm.majsoul2mjai.MajsoulBridge（雀魂 protobuf <-> MJAI 事件转换）
     - mhm.action.Action（16x9 逻辑坐标映射表 LOCATION）
  2. 提供标准执行后端 `MajsoulExecutor`（继承 `BaseExecutor`，可注册至
     ActionDispatcher / LocalResearchService / ExecBridge / Consumer Backend）：
     把决策结果（DecisionResult 或 action_key）转换为精确 16x9 + 视口像素 +
     屏幕坐标指令 `CoordinateCommand`，并回写到交互层（Playwright Page /
     mhm.action.click_list / Win32 客户端窗口 / 回调总线）。
  3. 保留并升级 `AIDispatchExecutor`，支持全活跃 flow 轮询与闭环回写。


"""

from __future__ import annotations

from backend.service_health import faults, atomic_text

import ctypes
import ctypes.wintypes as wintypes
import json
import logging
import os
from backend.hud_config import PROXY
import re
import sys
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from functools import cmp_to_key
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple

_DATA_HOME = Path(os.environ.get("MAHJONGTECH_HOME") or (Path(os.environ.get("LOCALAPPDATA", ".")) / "MahjongTech" / "Consumer"))
CORE_1728 = Path(__file__).resolve().parents[2] / "relay"
DEFAULT_PLAYWRIGHT_DATA_DIR = _DATA_HOME / "relay"
if CORE_1728.is_dir() and str(CORE_1728) not in sys.path:
    sys.path.insert(0, str(CORE_1728))

_logger = logging.getLogger("majsoul_adapter")
_input_guard = threading.local()

def _before_down():
    fn = getattr(_input_guard,"check",None)
    if fn:
        fn()
        active = getattr(_input_guard,"active",None)
        if active and not active():
            raise RuntimeError("Action epoch expired before mouse down")


from mhm_bridge import action as action_mod  # noqa: E402
from mhm_bridge.action import ACTION2TYPE, ACTION_PIORITY, LOCATION, Action, get_click_list  # noqa: E402
from mhm_bridge.convert import MS_TILE_2_MJAI_TILE  # noqa: E402
from mhm_bridge.majsoul2mjai import MajsoulBridge, compare_pai  # noqa: E402
from mortal_integration.decision_engine import (  # noqa: E402
    DecisionResult,
    build_call_tile_info,
    select_chi_combination,
)
from mortal_integration.execution_adapter import (  # noqa: E402
    BaseExecutor,
    ExecutionResult,
    ExecutionStatus,
    SimulatorExecutor,
)
from mortal_integration.mjai_state_engine import MJAIEventStateEngine  # noqa: E402


# ---------------------------------------------------------------- 状态与指令模型

@dataclass
class ClientBridgeState:
    """ClientBridge 对外暴露的状态快照。"""

    proxy_host: str = "127.0.0.1"
    proxy_port: int = PROXY
    relay_connected: bool = False          # WebSocket 是否已建立（addons.activated_flows 非空）
    game_window_title: str = ""
    game_pid: Optional[int] = None
    bridge_ready: bool = False             # MajsoulBridge 是否已实例化挂载
    interaction_target: str = "click_queue"
    seat: Optional[int] = None
    is_3p: bool = False
    mjai_events_seen: int = 0              # 经 bridge 产出的 MJAI 事件计数
    actions_dispatched: int = 0            # 已派发的坐标指令批次数
    commands_confirmed: int = 0
    commands_failed: int = 0
    last_mjai_event: Optional[dict] = field(default=None, repr=False)
    last_coordinate_command: Optional[dict] = field(default=None, repr=False)
    errors: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "proxy": f"{self.proxy_host}:{self.proxy_port}",
            "relay_connected": self.relay_connected,
            "game_window_title": self.game_window_title,
            "game_pid": self.game_pid,
            "bridge_ready": self.bridge_ready,
            "interaction_target": self.interaction_target,
            "seat": self.seat,
            "is_3p": self.is_3p,
            "mjai_events_seen": self.mjai_events_seen,
            "actions_dispatched": self.actions_dispatched,
            "commands_confirmed": self.commands_confirmed,
            "commands_failed": self.commands_failed,
            "last_mjai_event": self.last_mjai_event,
            "last_coordinate_command": self.last_coordinate_command,
            "errors": self.errors[-10:],
        }


@dataclass
class CoordinateCommand:
    """单条交互层坐标回写指令（对齐 mhm/playwright.py 缩放与点击语义）。"""

    command_id: str
    action: str
    mjai_type: str
    coord_16x9: Tuple[float, float]
    pixel_xy: Dict[str, float]
    scale: float
    viewport: Tuple[int, int]
    slot_label: str = ""
    screen_xy: Optional[Tuple[int, int]] = None
    delay_sec: float = 0.0
    autohu: bool = False
    target_layer: str = "click_queue"
    fallback_slot: bool = False
    dispatched: bool = False
    confirmed: bool = False
    cursor_moved: Optional[bool] = None
    cursor_restored: Optional[bool] = None
    hand_coords: Optional[List[Dict[str, Any]]] = None
    table_coord: Optional[Dict[str, Any]] = None
    call_tile: Optional[Dict[str, Any]] = None
    latency_ms: float = 0.0
    error: Optional[str] = None
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        out = {
            "command_id": self.command_id,
            "action": self.action,
            "mjai_type": self.mjai_type,
            "coord_16x9": [round(self.coord_16x9[0], 6), round(self.coord_16x9[1], 6)],
            "pixel_xy": dict(self.pixel_xy),
            "screen_xy": list(self.screen_xy) if self.screen_xy is not None else None,
            "scale": round(self.scale, 4),
            "viewport": list(self.viewport),
            "slot_label": self.slot_label,
            "delay_sec": round(self.delay_sec, 3),
            "autohu": self.autohu,
            "target_layer": self.target_layer,
            "fallback_slot": self.fallback_slot,
            "dispatched": self.dispatched,
            "confirmed": self.confirmed,
            "cursor_moved": self.cursor_moved,
            "cursor_restored": self.cursor_restored,
            "latency_ms": round(self.latency_ms, 3),
            "error": self.error,
            "timestamp": self.timestamp,
        }
        if self.hand_coords is not None:
            out["hand_coords"] = list(self.hand_coords)
        if self.table_coord is not None:
            out["table_coord"] = dict(self.table_coord)
        if self.call_tile is not None:
            out["call_tile"] = dict(self.call_tile)
        return out


# ---------------------------------------------------------------- 探测工具

_DPI_AWARE_DONE = False
_WINDOW_META_LOCK = threading.RLock()
_LAST_CLIENT_RECTS: Dict[int, Tuple[int, int, int, int]] = {}
_LAST_WINDOW_METRICS: Dict[int, Dict[str, Any]] = {}


def _ensure_dpi_aware() -> None:
    """Ensure Win32 coordinates match physical screen pixels on HiDPI displays."""
    global _DPI_AWARE_DONE
    if _DPI_AWARE_DONE or os.name != "nt":
        return
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception as exc:
        faults.record("window.dpi", exc)
    _DPI_AWARE_DONE = True


def _win32_virtual_screen_rect() -> Tuple[int, int, int, int]:
    """Return Windows virtual desktop rectangle (vx, vy, vw, vh)."""
    if os.name != "nt":
        return (0, 0, 1280, 720)
    try:
        _ensure_dpi_aware()
        u32 = ctypes.windll.user32
        vx = int(u32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
        vy = int(u32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
        vw = int(u32.GetSystemMetrics(78)) or int(u32.GetSystemMetrics(0) or 1280)
        vh = int(u32.GetSystemMetrics(79)) or int(u32.GetSystemMetrics(1) or 720)
        return (vx, vy, vw, vh)
    except Exception:
        return (0, 0, 1280, 720)


def _win32_monitor_info_for_hwnd(hwnd: int) -> Optional[Dict[str, Any]]:
    """Return display monitor rectangle for HWND (handles multi-monitor negative/offset coords)."""
    if os.name != "nt" or not hwnd:
        return None
    try:
        _ensure_dpi_aware()
        u32 = ctypes.windll.user32

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        hmon = u32.MonitorFromWindow(wintypes.HWND(int(hwnd)), 2)  # MONITOR_DEFAULTTONEAREST
        if not hmon:
            return None
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return None
        mr = mi.rcMonitor
        wr = mi.rcWork
        return {
            "left": int(mr.left),
            "top": int(mr.top),
            "right": int(mr.right),
            "bottom": int(mr.bottom),
            "width": int(mr.right - mr.left),
            "height": int(mr.bottom - mr.top),
            "work_area": [int(wr.left), int(wr.top), int(wr.right - wr.left), int(wr.bottom - wr.top)],
            "is_primary": bool(mi.dwFlags & 1),
        }
    except Exception:
        return None


def _win32_normal_rect_for_hwnd(hwnd: int) -> Optional[Tuple[int, int, int, int]]:
    """Return normal (unminimized) window rect via GetWindowPlacement when HWND is iconic."""
    if os.name != "nt" or not hwnd:
        return None
    try:
        u32 = ctypes.windll.user32

        class _WINDOWPLACEMENT(ctypes.Structure):
            _fields_ = [
                ("length", wintypes.UINT),
                ("flags", wintypes.UINT),
                ("showCmd", wintypes.UINT),
                ("ptMinPosition", wintypes.POINT),
                ("ptMaxPosition", wintypes.POINT),
                ("rcNormalPosition", wintypes.RECT),
            ]

        wp = _WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(_WINDOWPLACEMENT)
        if not u32.GetWindowPlacement(wintypes.HWND(int(hwnd)), ctypes.byref(wp)):
            return None
        rc = wp.rcNormalPosition
        w = int(rc.right - rc.left)
        h = int(rc.bottom - rc.top)
        if w > 0 and h > 0:
            return (int(rc.left), int(rc.top), w, h)
    except Exception as exc:
        faults.record("window.bounds", exc)
    return None


def enrich_window_info(win: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Attach cached/live minimization, focus, and monitor metadata to window info."""
    out = dict(win or {})
    hwnd = out.get("hwnd")
    if hwnd is not None:
        try:
            hwnd_int = int(hwnd)
        except (TypeError, ValueError):
            hwnd_int = 0
        with _WINDOW_META_LOCK:
            meta = dict(_LAST_WINDOW_METRICS.get(hwnd_int, {}))
        for key in ("minimized", "is_foreground", "monitor", "virtual_screen"):
            if key not in out and key in meta:
                out[key] = meta[key]
        if out.get("minimized") and not out.get("client_rect"):
            with _WINDOW_META_LOCK:
                cached_cr = _LAST_CLIENT_RECTS.get(hwnd_int)
            if cached_cr:
                out["client_rect"] = cached_cr
                out["x"], out["y"], out["width"], out["height"] = cached_cr
    return out


def check_proxy_alive(host: str = "127.0.0.1", port: int = PROXY) -> bool:
    """Verify the configured relay identity, including after a port change."""
    from backend.service_health import relay_url, probe
    try:
        return probe("relay", relay_url(host, port))["status"] == "running"
    except ValueError:
        return False


def _pid_process_name(pid: int) -> str:
    """Return lowercased process executable basename for a PID (psutil + Win32 QueryFullProcessImageNameW fallback)."""
    if not pid:
        return ""
    try:
        import psutil  # type: ignore

        name = (psutil.Process(int(pid)).name() or "").lower()
        if name:
            return name
    except Exception as exc:
        faults.record("window.process_lookup", exc)
    if os.name == "nt":
        try:
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if h:
                try:
                    buf = ctypes.create_unicode_buffer(512)
                    size = wintypes.DWORD(512)
                    if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                        return Path(buf.value).name.lower()
                finally:
                    k32.CloseHandle(h)
        except Exception as exc:
            faults.record("window.process_name", exc)
    return ""


def purge_stale_window_caches() -> int:
    """Drop dead HWND entries from _LAST_CLIENT_RECTS / _LAST_WINDOW_METRICS after manual game restarts."""
    if os.name != "nt":
        return 0
    removed = 0
    try:
        u32 = ctypes.windll.user32
        with _WINDOW_META_LOCK:
            for store in (_LAST_CLIENT_RECTS, _LAST_WINDOW_METRICS):
                dead = [hw for hw in list(store.keys()) if not u32.IsWindow(wintypes.HWND(int(hw)))]
                for hw in dead:
                    store.pop(hw, None)
                    removed += 1
    except Exception as exc:
        faults.record("window.cache_cleanup", exc)
    return removed


_GAME_PROCESS_KEYWORDS = ("jantama", "mahjongsoul")
_BROWSER_PROCESS_NAMES = ("msedge.exe", "chrome.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe")
_EXCLUDED_PROCESS_KEYWORDS = (
    "antigravity",
    "code.exe",
    "cursor.exe",
    "mahjongadmin",
    "mahjongtech",
    "riichidesk",
    "riichihud",
    "explorer.exe",
    "消费端",
    "麻将科技",
)
_EXACT_WEB_TITLE_KEYWORDS = ("雀魂麻將", "雀魂麻将", "mahjongsoul", "mahjong soul", "jantama", "じゃんたま", "雀魂")


def _window_class_name(hwnd_val: int) -> str:
    if os.name != "nt" or not hwnd_val:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(128)
        ctypes.windll.user32.GetClassNameW(wintypes.HWND(int(hwnd_val)), buf, 128)
        return (buf.value or "").strip()
    except Exception:
        return ""


def _is_valid_game_window(hwnd_val: int, pid_val: int, title: str, matched_pids: set[int]) -> Tuple[bool, bool]:
    """Verify whether (hwnd, pid, title) truly belongs to Mahjong Soul (native or web browser).

    Returns (is_valid, is_native_process). Rejects IDE/admin/folder/tiny-helper windows
    whose titles happen to contain 'mahjong' or '雀魂'.
    """
    if pid_val and pid_val in matched_pids:
        return True, True
    pname = _pid_process_name(pid_val)
    if pname and any(k in pname for k in _GAME_PROCESS_KEYWORDS):
        return True, True
    if pname and any(bad in pname for bad in _EXCLUDED_PROCESS_KEYWORDS):
        return False, False
    cls = _window_class_name(hwnd_val)
    tl = (title or "").lower()
    if cls == "UnityWndClass" and any(k in tl for k in _EXACT_WEB_TITLE_KEYWORDS):
        return True, True
    if pname in _BROWSER_PROCESS_NAMES and any(k in tl for k in _EXACT_WEB_TITLE_KEYWORDS):
        return True, False
    return False, False


def get_game_window_info() -> Dict[str, Any]:
    """获取雀魂游戏窗口信息与客户区矩形（Windows Win32 API，严格校验进程/窗口类防误判）。"""
    info: Dict[str, Any] = {
        "title": "",
        "pid": None,
        "hwnd": None,
        "visible": False,
        "client_rect": None,
    }
    if os.name != "nt":
        return info

    try:
        _ensure_dpi_aware()
        u32 = ctypes.windll.user32
        matched_pids: set[int] = set()
        try:
            import psutil  # type: ignore

            for p in psutil.process_iter(["pid", "name"]):
                name = (p.info.get("name") or "").lower()
                if any(k in name for k in _GAME_PROCESS_KEYWORDS):
                    matched_pids.add(int(p.info["pid"]))
        except Exception:
            try:
                import csv
                import subprocess

                out = subprocess.check_output(
                    ["tasklist", "/FI", "IMAGENAME eq Jantama_MahjongSoul.exe", "/FO", "CSV", "/NH"],
                    text=True,
                    timeout=2,
                    creationflags=0x08000000,
                )
                for row in csv.reader(out.splitlines()):
                    if len(row) >= 2 and row[1].isdigit():
                        matched_pids.add(int(row[1]))
            except Exception as exc:
                faults.record("window.process_list", exc)

        candidates: List[Tuple[bool, bool, int, bool, int, int, str]] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def _enum_cb(hwnd, _lp):
            pid = wintypes.DWORD()
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            buf = ctypes.create_unicode_buffer(256)
            u32.GetWindowTextW(hwnd, buf, 256)
            title = buf.value
            valid, is_native = _is_valid_game_window(int(hwnd), int(pid.value), title, matched_pids)
            if valid:
                vis = bool(u32.IsWindowVisible(hwnd))
                minimized = bool(u32.IsIconic(hwnd))
                cr = wintypes.RECT()
                cw, ch, area = 0, 0, 0
                if u32.GetClientRect(hwnd, ctypes.byref(cr)):
                    cw = max(0, int(cr.right - cr.left))
                    ch = max(0, int(cr.bottom - cr.top))
                    area = cw * ch
                # Reject tiny hidden/single-instance/IME helper windows (<300x200) unless minimized native game
                if not minimized and (cw < 300 or ch < 200):
                    return True
                if not vis and not minimized:
                    return True
                candidates.append((is_native, vis, area, bool(title), int(hwnd), int(pid.value), title))
            return True

        u32.EnumWindows(_enum_cb, 0)
        if candidates:
            candidates.sort(key=lambda x: (x[0], x[1], x[2] > 10000, x[2], x[3]), reverse=True)
            _, _, _, _, hwnd, pid, title = candidates[0]
            vis = bool(u32.IsWindowVisible(hwnd))
            minimized = bool(u32.IsIconic(hwnd))
            is_foreground = bool(int(u32.GetForegroundWindow() or 0) == int(hwnd))
            mon = _win32_monitor_info_for_hwnd(hwnd)
            vscr = _win32_virtual_screen_rect()
            info.update(
                {
                    "hwnd": hwnd,
                    "pid": pid,
                    "visible": vis,
                    "title": title,
                    "minimized": minimized,
                    "is_foreground": is_foreground,
                    "monitor": mon,
                    "virtual_screen": list(vscr),
                }
            )
            cr = wintypes.RECT()
            pt = wintypes.POINT(0, 0)
            wr = wintypes.RECT()
            if u32.GetWindowRect(hwnd, ctypes.byref(wr)):
                info["window_rect"] = (
                    int(wr.left),
                    int(wr.top),
                    max(0, int(wr.right - wr.left)),
                    max(0, int(wr.bottom - wr.top)),
                )
            if not minimized and u32.GetClientRect(hwnd, ctypes.byref(cr)) and u32.ClientToScreen(hwnd, ctypes.byref(pt)):
                cw, ch = int(cr.right - cr.left), int(cr.bottom - cr.top)
                if cw > 0 and ch > 0:
                    crect = (int(pt.x), int(pt.y), cw, ch)
                    info["client_rect"] = crect
                    with _WINDOW_META_LOCK:
                        _LAST_CLIENT_RECTS[hwnd] = crect
            if info.get("client_rect") is None and minimized:
                with _WINDOW_META_LOCK:
                    cached_cr = _LAST_CLIENT_RECTS.get(hwnd)
                if cached_cr is not None:
                    info["client_rect"] = cached_cr
                else:
                    norm_rc = _win32_normal_rect_for_hwnd(hwnd)
                    if norm_rc is not None:
                        info["client_rect"] = norm_rc
            with _WINDOW_META_LOCK:
                _LAST_WINDOW_METRICS[hwnd] = {
                    "minimized": minimized,
                    "is_foreground": is_foreground,
                    "monitor": mon,
                    "virtual_screen": list(vscr),
                }
        elif matched_pids:
            info["pid"] = sorted(matched_pids)[0]
    except Exception as exc:
        faults.record("window.detect", exc)
    return info


def detect_game_window(
    title_candidates: Optional[Sequence[str]] = None,
    class_name: str = "UnityWndClass",
) -> Dict[str, Any]:
    """Detect the Mahjong Soul game window using Win32 FindWindowW with EnumWindows fallback.

    Returns window handle (`hwnd`), process id, visibility, title, and client/window dimensions.
    """
    result: Dict[str, Any] = {
        "detected": False,
        "hwnd": None,
        "pid": None,
        "title": "",
        "visible": False,
        "width": 0,
        "height": 0,
        "x": 0,
        "y": 0,
        "client_rect": None,
        "window_rect": None,
        "method": "none",
    }
    if os.name != "nt":
        return result

    _ensure_dpi_aware()
    u32 = ctypes.windll.user32
    titles = list(
        title_candidates
        or (
            "Jantama_MahjongSoul",
            "雀魂麻將(MahjongSoul)",
            "雀魂麻將",
            "雀魂麻将(MahjongSoul)",
            "雀魂麻将",
            "雀魂",
            "じゃんたま -雀魂-",
            "じゃんたま",
            "MahjongSoul",
            "Mahjong Soul",
        )
    )

    def _read_hwnd_metrics(hwnd_val: int, method_name: str) -> Dict[str, Any]:
        hwnd_h = wintypes.HWND(int(hwnd_val))
        pid_dw = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd_h, ctypes.byref(pid_dw))
        buf = ctypes.create_unicode_buffer(256)
        u32.GetWindowTextW(hwnd_h, buf, 256)
        title_str = buf.value
        vis = bool(u32.IsWindowVisible(hwnd_h))
        minimized = bool(u32.IsIconic(hwnd_h))
        is_foreground = bool(int(u32.GetForegroundWindow() or 0) == int(hwnd_val))
        mon = _win32_monitor_info_for_hwnd(hwnd_val)
        vscr = _win32_virtual_screen_rect()
        cr = wintypes.RECT()
        pt = wintypes.POINT(0, 0)
        client_rect: Optional[List[int]] = None
        cw, ch, cx, cy = 0, 0, 0, 0
        if not minimized and u32.GetClientRect(hwnd_h, ctypes.byref(cr)) and u32.ClientToScreen(hwnd_h, ctypes.byref(pt)):
            cw = max(0, int(cr.right - cr.left))
            ch = max(0, int(cr.bottom - cr.top))
            cx, cy = int(pt.x), int(pt.y)
            if cw > 0 and ch > 0 and cx > -30000:
                client_rect = [cx, cy, cw, ch]
                with _WINDOW_META_LOCK:
                    _LAST_CLIENT_RECTS[int(hwnd_val)] = (cx, cy, cw, ch)
        wr = wintypes.RECT()
        window_rect: Optional[List[int]] = None
        if u32.GetWindowRect(hwnd_h, ctypes.byref(wr)):
            ww = max(0, int(wr.right - wr.left))
            wh = max(0, int(wr.bottom - wr.top))
            if ww > 0 and wh > 0:
                window_rect = [int(wr.left), int(wr.top), ww, wh]

        if client_rect is None and (minimized or cw <= 200):
            with _WINDOW_META_LOCK:
                cached_cr = _LAST_CLIENT_RECTS.get(int(hwnd_val))
            if cached_cr is not None:
                cx, cy, cw, ch = cached_cr
                client_rect = [cx, cy, cw, ch]
            else:
                norm_rc = _win32_normal_rect_for_hwnd(hwnd_val)
                if norm_rc is not None:
                    cx, cy, cw, ch = norm_rc
                    client_rect = [cx, cy, cw, ch]
                elif window_rect is not None and cw == 0:
                    cx, cy, cw, ch = window_rect

        with _WINDOW_META_LOCK:
            _LAST_WINDOW_METRICS[int(hwnd_val)] = {
                "minimized": minimized,
                "is_foreground": is_foreground,
                "monitor": mon,
                "virtual_screen": list(vscr),
            }

        measured_borders = None
        if window_rect is not None and client_rect is not None:
            wx, wy, ww, wh = window_rect
            measured_borders = {
                "left": max(0, int(cx - wx)),
                "top": max(0, int(cy - wy)),
                "right": max(0, int((wx + ww) - (cx + cw))),
                "bottom": max(0, int((wy + wh) - (cy + ch))),
            }

        win_out = {
            "detected": True,
            "hwnd": int(hwnd_val),
            "pid": int(pid_dw.value) if pid_dw.value else None,
            "title": title_str,
            "visible": vis,
            "minimized": minimized,
            "is_foreground": is_foreground,
            "width": cw,
            "height": ch,
            "x": cx,
            "y": cy,
            "client_rect": client_rect,
            "window_rect": window_rect,
            "borders": measured_borders,
            "monitor": mon,
            "virtual_screen": list(vscr),
            "method": method_name,
        }
        return win_out

    # 1. Direct Win32 FindWindowW lookup on known window titles (must pass process/class check)
    for cand in titles:
        try:
            hwnd = int(u32.FindWindowW(None, cand) or 0)
        except Exception:
            hwnd = 0
        if hwnd:
            metrics = _read_hwnd_metrics(hwnd, "FindWindowW")
            valid, _ = _is_valid_game_window(hwnd, int(metrics.get("pid") or 0), str(metrics.get("title") or ""), set())
            if valid and (metrics["visible"] or metrics["minimized"]) and (metrics["minimized"] or (metrics["width"] >= 300 and metrics["height"] >= 200)):
                return metrics

    # 2. Try UnityWndClass via FindWindowW if its title/process matches Mahjong Soul
    if class_name:
        try:
            hwnd = int(u32.FindWindowW(class_name, None) or 0)
        except Exception:
            hwnd = 0
        if hwnd:
            metrics = _read_hwnd_metrics(hwnd, "FindWindowW")
            valid, _ = _is_valid_game_window(hwnd, int(metrics.get("pid") or 0), str(metrics.get("title") or ""), set())
            if valid and (metrics["visible"] or metrics["minimized"]):
                return metrics

    # 3. Fallback to EnumWindows + strict process/class match (Jantama_MahjongSoul.exe / browser)
    enum_info = get_game_window_info()
    if enum_info.get("hwnd"):
        return _read_hwnd_metrics(int(enum_info["hwnd"]), "EnumWindows")
    if enum_info.get("pid"):
        result["pid"] = enum_info["pid"]
    return result


# ---------------------------------------------------------------- 坐标映射与手牌规范化

_PAI_ORDER = (
    "1m", "2m", "3m", "4m", "5mr", "5m", "6m", "7m", "8m", "9m",
    "1p", "2p", "3p", "4p", "5pr", "5p", "6p", "7p", "8p", "9p",
    "1s", "2s", "3s", "4s", "5sr", "5s", "6s", "7s", "8s", "9s",
    "E", "S", "W", "N", "P", "F", "C", "?",
)
_PAI_RANK = {t: i for i, t in enumerate(_PAI_ORDER)}

# 离线/无 operation_list 时使用的确定性按钮槽位（对齐 LOCATION["actions"]）
_FALLBACK_ACTION_SLOTS: Dict[str, int] = {
    "none": 0,
    "pass": 0,
    "hora": 1,
    "zimo": 1,
    "reach": 1,
    "riichi": 1,
    "pon": 2,
    "chi": 2,
    "chi_low": 2,
    "chi_mid": 2,
    "chi_high": 2,
    "daiminkan": 3,
    "ankan": 3,
    "kakan": 3,
    "kan": 3,
    "ryukyoku": 4,
    "nukidora": 4,
}


def _safe_compare_pai(p1: str, p2: str) -> int:
    r1 = _PAI_RANK.get(p1, 999)
    r2 = _PAI_RANK.get(p2, 999)
    if r1 != r2:
        return 1 if r1 > r2 else -1
    if p1 in _PAI_RANK and p2 in _PAI_RANK:
        return compare_pai(p1, p2)
    return (p1 > p2) - (p1 < p2)


def _call_restrictions(action):
    # Only the post-chi/pon discard operation lists forbidden tiles.
    if not action.get("_post_call"):
        return set()
    blocked=set()
    claimed=action.get("_claimed_pai")
    if claimed:
        blocked.add(MS_TILE_2_MJAI_TILE.get(claimed,claimed).removesuffix("r"))
    for op in action.get("operation_list") or ():
        if not isinstance(op,dict) or str(op.get("type"))!="1":
            continue
        for combo in op.get("combination") or ():
            for tile in str(combo).split("|"):
                if tile:
                    blocked.add(MS_TILE_2_MJAI_TILE.get(tile,tile).removesuffix("r"))
    return blocked


def canonicalize_hand_and_tsumo(
    hand_tiles: Sequence[str],
    tsumohai: Optional[str] = None,
) -> Tuple[List[str], str]:
    """将手牌整理为“排序后的 13 张基底手牌 + 独立摸牌 tsumohai”。"""
    hand = [str(t) for t in hand_tiles]
    tsumo = str(tsumohai) if tsumohai and tsumohai != "?" else "?"

    if tsumo != "?" and len(hand) % 3 == 2 and tsumo in hand:
        # 从右侧剔除一张 tsumohai，其余按雀魂界面顺序排序
        rev_idx = len(hand) - 1 - hand[::-1].index(tsumo)
        hand.pop(rev_idx)

    hand.sort(key=cmp_to_key(_safe_compare_pai))
    return hand, tsumo


def _normalize_consumer_action_key(action_key: str) -> str:
    """兼容 Consumer UnifiedAction.key()（如 'discard:9m:' / 'riichi::' / 'pass::' / 'ron:3p:' / 'tsumo::'）。"""
    key = (action_key or "").strip()
    if ":" not in key:
        if key in ("ron", "tsumo"):
            return "hora"
        if key == "kyushu_kyuhai":
            return "ryukyoku"
        return key
    parts = key.split(":")
    typ = parts[0]
    tile = parts[1] if len(parts) > 1 else ""
    if typ == "discard" and tile:
        return f"discard:{tile}"
    if typ in ("ron", "tsumo"):
        return "hora"
    if typ == "kyushu_kyuhai":
        return "ryukyoku"
    if typ == "chi":
        return "chi_mid"
    return typ


TABLE_DISCARD_COORDS: Dict[int, Tuple[float, float]] = {
    0: (8.0, 5.85),   # 自家牌河近期弃牌中心 (16x9)
    1: (10.55, 4.35), # 下家牌河 (16x9)
    2: (8.0, 2.85),   # 对家牌河 (16x9)
    3: (5.45, 4.35),  # 上家牌河 / 吃牌桌面目标 (16x9)
}


def _choose_candidate_index(
    combinations: Sequence[str],
    variant: Optional[str] = None,
    consumed: Optional[Sequence[str]] = None,
    called_tile: Optional[str] = None,
    hand_tiles: Optional[Sequence[str]] = None,
) -> int:
    if not combinations:
        return 0
    aka_map = {"5mr": "5m", "5pr": "5p", "5sr": "5s"}

    def _base(t: str) -> str:
        return aka_map.get(str(t), str(t))

    if consumed:
        target_sorted = sorted((str(x) for x in consumed), key=cmp_to_key(_safe_compare_pai))
        for idx, combo in enumerate(combinations):
            parts = [MS_TILE_2_MJAI_TILE.get(p, p) for p in str(combo).split("|") if p]
            if sorted(parts, key=cmp_to_key(_safe_compare_pai)) == target_sorted:
                return idx
        # Fallback for kakan/ankan where combo may be single tile ('3p') or 4x ('3p|3p|3p|3p') with aka difference
        target_bases = {_base(x) for x in consumed if x and x != "?"}
        if target_bases:
            for idx, combo in enumerate(combinations):
                parts = [MS_TILE_2_MJAI_TILE.get(p, p) for p in str(combo).split("|") if p]
                part_bases = {_base(p) for p in parts if p and p != "?"}
                if part_bases == target_bases:
                    return idx
    if called_tile:
        sel = select_chi_combination(
            variant=variant if variant in ("chi_low", "chi_mid", "chi_high") else None,
            table_tile=called_tile,
            hand_tiles=hand_tiles,
            operation_list=[{"type": 2, "combination": list(combinations)}],
            explicit_consumed=consumed,
        )
        return int(sel.get("candidate_index", 0))
    if variant in ("chi_low", "chi_mid", "chi_high") and len(combinations) > 1:
        # Note: in Mortal, chi_low means called tile is LOWEST in meld (so hand pair has HIGHEST ranks),
        # and chi_high means called tile is HIGHEST in meld (so hand pair has LOWEST ranks).
        scored = []
        for idx, combo in enumerate(combinations):
            parts = [MS_TILE_2_MJAI_TILE.get(p, p) for p in str(combo).split("|") if p]
            ranks = sorted(_PAI_RANK.get(p, 99) for p in parts)
            scored.append((tuple(ranks), idx))
        scored.sort(key=lambda x: x[0])
        if variant == "chi_high":
            return scored[0][1]
        if variant == "chi_low":
            return scored[-1][1]
        return scored[len(scored) // 2][1]
    return 0


def _resolve_action_button_slot(
    mjai_type: str,
    operation_list: Sequence[Dict[str, Any]],
) -> Tuple[int, bool, bool, List[Dict[str, Any]]]:
    """按 mhm.action.Action.click_chiponkan 优先级确定按钮槽位，缺省时回退确定性槽位。"""
    raw_key = str(mjai_type or "none").strip().lower()
    if raw_key in ("chi_low", "chi_mid", "chi_high", "chi"):
        norm_key = "chi"
        target_types: Tuple[int, ...] = (2,)
    elif raw_key in ("riichi", "reach"):
        norm_key = "reach"
        target_types = (7,)
    elif raw_key in ("hora", "zimo", "ron", "tsumo"):
        norm_key = "hora"
        target_types = (8, 9)
    elif raw_key == "kan":
        norm_key = "kan"
        target_types = (5, 6, 4)
    else:
        norm_key = raw_key
        t_code = ACTION2TYPE.get(norm_key)
        target_types = (t_code,) if t_code is not None else (0,)

    if not operation_list:
        slot = _FALLBACK_ACTION_SLOTS.get(raw_key, _FALLBACK_ACTION_SLOTS.get(norm_key, 0))
        return slot, True, False, []

    ops_temp = [dict(op) for op in operation_list]
    ops_temp.append({"type": 0, "combination": []})

    can_ankan = any(op.get("type") == 4 for op in operation_list)
    can_kakan = any(op.get("type") == 6 for op in operation_list)
    ankan_combo: List[str] = []
    for op in operation_list:
        if op.get("type") == 4:
            ankan_combo = list(op.get("combination") or [])
    if can_ankan and can_kakan:
        merged: List[Dict[str, Any]] = []
        for op in ops_temp:
            if op.get("type") == 6:
                op = dict(op)
                op["combination"] = list(op.get("combination") or []) + ankan_combo
                merged.append(op)
            elif op.get("type") != 4:
                merged.append(op)
        ops_temp = merged
        # Majsoul merges Ankan(4) and Kakan(6) onto the single Kakan/Kan button slot (type=6)
        if norm_key in ("ankan", "kakan", "kan"):
            target_types = (6, 4, 5)
    elif norm_key in ("ankan", "kakan", "daiminkan"):
        # Allow fallback to whichever kan operation actually exists in operation_list
        target_types = target_types + tuple(t for t in (5, 6, 4) if t not in target_types)

    ops_temp.sort(key=lambda x: ACTION_PIORITY[x.get("type", 0)])
    # Match preferred type order first (so 'kan'/'ankan'/'kakan' picks exact match before backup)
    for want_t in target_types:
        for idx, op in enumerate(ops_temp):
            if op.get("type") == want_t and idx < len(LOCATION["actions"]):
                return idx, False, (can_ankan and can_kakan), ops_temp

    slot = _FALLBACK_ACTION_SLOTS.get(raw_key, _FALLBACK_ACTION_SLOTS.get(norm_key, 0))
    return slot, True, (can_ankan and can_kakan), ops_temp


# ---------------------------------------------------------------- Playwright 会话与交互层通道检查

def check_playwright_session(data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """检查 core/data 下是否存在可复用的 Playwright/Chromium 浏览器会话。"""
    target_dir = Path(data_dir) if data_dir is not None else DEFAULT_PLAYWRIGHT_DATA_DIR
    if not target_dir.is_dir():
        return {
            "exists": False,
            "reusable": False,
            "data_dir": str(target_dir),
            "entries": [],
            "reason": "data_dir_missing",
        }
    try:
        entries = [p.name for p in target_dir.iterdir() if not p.name.startswith(".")]
    except OSError:
        entries = []
    session_markers = {
        "Default",
        "Profile 1",
        "Local State",
        "Cookies",
        "IndexedDB",
        "Session Storage",
        "storage_state.json",
    }
    matched = [
        name
        for name in entries
        if name in session_markers or name.endswith((".json", ".ldb", ".sqlite"))
    ]
    reusable = bool(matched) or bool(entries)
    return {
        "exists": True,
        "reusable": reusable,
        "data_dir": str(target_dir),
        "entries": sorted(entries)[:20],
        "reason": "reusable_session_found" if reusable else "data_dir_empty",
    }


# ---------------------------------------------------------------- 交互层回写通道

class InteractionLayerBridge:
    """将 16x9 坐标指令缩放并回写到真实/模拟交互层（参考 mhm/playwright.py）。"""

    VALID_TARGETS = ("auto", "playwright", "click_queue", "win32", "virtual")
    VALID_BACKGROUND_MODES = ("auto", "post_message", "send_input")

    def __init__(
        self,
        target_layer: str = "click_queue",
        viewport_width: int = 1280,
        viewport_height: int = 720,
        sync_mhm_click_list: bool = True,
        enable_os_input: bool = False,
        move_pause_sec: float = 0.0,
        click_delay_ms: int = 100,
        cursor_tolerance_px: int = 5,
        use_send_input: bool = True,
        restore_cursor: bool = True,
        background_mode: str = "auto",
        playwright_data_dir: Optional[Path] = None,
        on_command: Optional[Callable[[CoordinateCommand], None]] = None,
    ) -> None:
        if target_layer not in self.VALID_TARGETS:
            raise ValueError(f"Unsupported target_layer '{target_layer}'. Valid: {self.VALID_TARGETS}")
        if background_mode not in self.VALID_BACKGROUND_MODES:
            raise ValueError(
                f"Unsupported background_mode '{background_mode}'. Valid: {self.VALID_BACKGROUND_MODES}"
            )
        self.target_layer = target_layer
        self.viewport_width = int(viewport_width)
        self.viewport_height = int(viewport_height)
        self.sync_mhm_click_list = sync_mhm_click_list
        self.enable_os_input = enable_os_input
        self.move_pause_sec = float(move_pause_sec)
        self.click_delay_ms = int(click_delay_ms)
        self.cursor_tolerance_px = max(0, int(cursor_tolerance_px))
        self.use_send_input = bool(use_send_input)
        self.restore_cursor = bool(restore_cursor)
        self.background_mode = str(background_mode)
        self.playwright_data_dir = (
            Path(playwright_data_dir) if playwright_data_dir is not None else DEFAULT_PLAYWRIGHT_DATA_DIR
        )
        self.on_command = on_command
        # Shared by the direct executor, Monitor, and automatic navigation.
        self.input_allowed: Optional[Callable[[], bool]] = None
        self._page: Any = None
        self._lock = threading.RLock()
        self._history: Deque[CoordinateCommand] = deque(maxlen=200)
        self._stats = {
            "dispatched": 0,
            "confirmed": 0,
            "failed": 0,
            "playwright_clicks": 0,
            "win32_clicks": 0,
            "win32_background_clicks": 0,
            "win32_moves_skipped": 0,
            "win32_cursor_restored": 0,
            "win32_restore_failures": 0,
            "queue_clicks": 0,
        }

    def check_playwright_availability(self) -> Dict[str, Any]:
        return check_playwright_session(self.playwright_data_dir)

    def get_channel_info(self) -> Dict[str, Any]:
        pw = self.check_playwright_availability()
        vp = self.resolve_viewport()
        effective = self._effective_target(vp)
        win_info = vp.get("window") if isinstance(vp.get("window"), dict) else detect_game_window()
        win_detected = bool(
            vp.get("source") == "win32"
            or (isinstance(win_info, dict) and (win_info.get("detected") or win_info.get("visible")))
        )
        if effective == "playwright":
            channel_type = "cdp"
            channel_label = "CDP"
            notice = "Playwright / CDP 浏览器会话可用，优先走 Playwright 通道"
        elif effective == "win32":
            channel_type = "win32_sandbox"
            channel_label = "Win32 沙盒化"
            notice = "Unity 客户端模式，使用沙盒化 Win32 点击"
        else:
            channel_type = "queue"
            channel_label = "队列"
            notice = (
                "Unity 客户端模式，使用沙盒化 Win32 点击"
                if (not pw["reusable"] and self.enable_os_input and win_detected)
                else "点击队列模式"
            )
        return {
            "channel_type": channel_type,
            "channel_label": channel_label,
            "effective_target": effective,
            "target_layer": self.target_layer,
            "playwright_attached": self._page is not None,
            "playwright_session": pw,
            "win32_window_detected": win_detected,
            "restore_cursor": self.restore_cursor,
            "notice": notice,
        }

    def attach_playwright_page(
        self,
        page: Any,
        width: Optional[int] = None,
        height: Optional[int] = None,
    ) -> None:
        with self._lock:
            self._page = page
            if width is not None:
                self.viewport_width = int(width)
            if height is not None:
                self.viewport_height = int(height)
            self.target_layer = "playwright"

    def detach_playwright_page(self) -> None:
        with self._lock:
            self._page = None
            if self.target_layer == "playwright":
                self.target_layer = "click_queue"

    def set_target_layer(self, target_layer: str, enable_os_input: Optional[bool] = None) -> str:
        if target_layer not in self.VALID_TARGETS:
            raise ValueError(f"Unsupported target_layer '{target_layer}'. Valid: {self.VALID_TARGETS}")
        with self._lock:
            self.target_layer = target_layer
            if enable_os_input is not None:
                self.enable_os_input = bool(enable_os_input)
        return self.target_layer

    def require_input(self) -> None:
        if self.input_allowed is not None and not self.input_allowed():
            raise RuntimeError("Input disabled by read-only mode or emergency stop")

    def clear_pending_input(self) -> None:
        with self._lock:
            action_mod.click_list.clear()
            action_mod.do_autohu = False

    def _queue_input(self, command: CoordinateCommand) -> None:
        with self._lock:
            self.require_input()
            if len(action_mod.click_list) >= 256:
                del action_mod.click_list[:128]
            action_mod.click_list.append(command.coord_16x9)
            if command.autohu:
                action_mod.do_autohu = True

    def resolve_viewport(self) -> Dict[str, Any]:
        """解析当前视口尺寸与 16x9 缩放系数（对齐 playwright.py: scale = width / 16）。"""
        with self._lock:
            page = self._page
            target = self.target_layer
            vw, vh = self.viewport_width, self.viewport_height

        if page is not None:
            try:
                vp = getattr(page, "viewport_size", None)
                if isinstance(vp, dict) and vp.get("width") and vp.get("height"):
                    vw, vh = int(vp["width"]), int(vp["height"])
            except Exception as exc:
                faults.record("window.viewport", exc)
            return {
                "source": "playwright",
                "origin_x": 0.0,
                "origin_y": 0.0,
                "width": vw,
                "height": vh,
                "scale": vw / 16.0,
                "window": None,
            }

        if target == "auto" and self.check_playwright_availability().get("reusable"):
            win_probe = get_game_window_info()
            if not (win_probe and win_probe.get("visible") and win_probe.get("client_rect")):
                return {
                    "source": "playwright",
                    "origin_x": 0.0,
                    "origin_y": 0.0,
                    "width": vw,
                    "height": vh,
                    "scale": vw / 16.0,
                    "window": None,
                    "session_reusable": True,
                }

        win = enrich_window_info(get_game_window_info()) if target in ("win32", "auto") else None
        if win and (win.get("visible") or win.get("minimized")) and win.get("client_rect"):
            cx, cy, cw, ch = win["client_rect"]
            fit_w = min(float(cw), float(ch) * 16.0 / 9.0)
            fit_h = fit_w * 9.0 / 16.0
            ox = float(cx) + (float(cw) - fit_w) / 2.0
            oy = float(cy) + (float(ch) - fit_h) / 2.0
            return {
                "source": "win32",
                "origin_x": ox,
                "origin_y": oy,
                "width": int(round(fit_w)),
                "height": int(round(fit_h)),
                "scale": fit_w / 16.0,
                "window": win,
            }

        return {
            "source": "virtual" if target == "virtual" else "click_queue",
            "origin_x": 0.0,
            "origin_y": 0.0,
            "width": vw,
            "height": vh,
            "scale": vw / 16.0,
            "window": win,
        }

    def _effective_target(self, vp_info: Dict[str, Any]) -> str:
        if self.target_layer == "auto":
            if self._page is not None:
                return "playwright"
            if vp_info.get("source") == "win32" and self.enable_os_input:
                return "win32"
            if vp_info.get("source") == "playwright" or self.check_playwright_availability().get("reusable"):
                return "playwright"
            return "click_queue"
        return self.target_layer

    @staticmethod
    def _send_input_mouse(flags: int, dx: int = 0, dy: int = 0, mouse_data: int = 0) -> bool:
        """Emit one Win32 SendInput mouse event (64-bit safe INPUT union)."""
        if os.name != "nt":
            return False
        ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

        class _MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR),
            ]

        class _KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", wintypes.WORD),
                ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR),
            ]

        class _HARDWAREINPUT(ctypes.Structure):
            _fields_ = [
                ("uMsg", wintypes.DWORD),
                ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD),
            ]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [
                ("mi", _MOUSEINPUT),
                ("ki", _KEYBDINPUT),
                ("hi", _HARDWAREINPUT),
            ]

        class _INPUT(ctypes.Structure):
            _anonymous_ = ("_u",)
            _fields_ = [("type", wintypes.DWORD), ("_u", _INPUT_UNION)]

        inp = _INPUT(type=0)
        inp.mi = _MOUSEINPUT(
            dx=int(dx),
            dy=int(dy),
            mouseData=int(mouse_data) & 0xFFFFFFFF,
            dwFlags=int(flags),
            time=0,
            dwExtraInfo=0,
        )
        u32 = ctypes.windll.user32
        sent = u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
        return bool(sent == 1)

    @classmethod
    def _resolve_background_target_hwnd(cls, hwnd: int, client_x: int, client_y: int) -> Tuple[int, int, int]:
        """Resolve an inner child render HWND if present (e.g., Chromium/Unity child canvas)."""
        if os.name != "nt" or not hwnd:
            return (int(hwnd), int(client_x), int(client_y))
        try:
            u32 = ctypes.windll.user32
            top_hwnd = wintypes.HWND(int(hwnd))
            parent_rc = wintypes.RECT()
            if not u32.GetClientRect(top_hwnd, ctypes.byref(parent_rc)):
                return (int(hwnd), int(client_x), int(client_y))
            pw = max(1, int(parent_rc.right - parent_rc.left))
            ph = max(1, int(parent_rc.bottom - parent_rc.top))
            best_child: List[Tuple[int, int, int]] = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
            def _child_cb(ch, _lp):
                if not u32.IsWindow(ch):
                    return True
                cls_buf = ctypes.create_unicode_buffer(128)
                u32.GetClassNameW(ch, cls_buf, 128)
                cname = cls_buf.value.lower()
                rc = wintypes.RECT()
                if u32.GetClientRect(ch, ctypes.byref(rc)):
                    cw = int(rc.right - rc.left)
                    ch_h = int(rc.bottom - rc.top)
                    if cw >= pw * 0.7 and ch_h >= ph * 0.7:
                        score = 2 if ("renderwidgethost" in cname or "unity" in cname or "intermediate" in cname) else 1
                        best_child.append((score, cw * ch_h, int(ch)))
                return True

            u32.EnumChildWindows(top_hwnd, _child_cb, 0)
            if best_child:
                best_child.sort(reverse=True)
                target = best_child[0][2]
                return (target, int(client_x), int(client_y))
        except Exception as exc:
            faults.record("window.child_lookup", exc)
        return (int(hwnd), int(client_x), int(client_y))

    def _send_win32_background_click(
        self,
        hwnd: int,
        client_x: int,
        client_y: int,
        click_delay_ms: int = 50,
    ) -> Dict[str, Any]:
        """Deliver mouse move/down/up directly to HWND client queue via PostMessageW (no focus steal)."""
        self.require_input()
        if os.name != "nt":
            raise RuntimeError("Win32 PostMessage is only supported on Windows")
        if not hwnd:
            raise RuntimeError("Invalid HWND (0) for background Win32 click")
        u32 = ctypes.windll.user32
        hwnd_int = int(hwnd)
        if not u32.IsWindow(wintypes.HWND(hwnd_int)):
            raise RuntimeError(f"Game HWND {hwnd_int} is no longer valid")

        target_hwnd, tx, ty = self._resolve_background_target_hwnd(hwnd_int, int(client_x), int(client_y))
        lparam = wintypes.LPARAM(((int(ty) & 0xFFFF) << 16) | (int(tx) & 0xFFFF))

        WM_MOUSEMOVE = 0x0200
        WM_LBUTTONDOWN = 0x0201
        WM_LBUTTONUP = 0x0202
        MK_LBUTTON = 0x0001

        target_handle = wintypes.HWND(target_hwnd)
        self.require_input()
        ok_move = bool(u32.PostMessageW(target_handle, WM_MOUSEMOVE, wintypes.WPARAM(0), lparam))
        _before_down()
        if not hasattr(_input_guard,"receipts"): _input_guard.receipts=[]
        self.require_input()
        _input_guard.press_time=time.monotonic()
        ok_down = bool(u32.PostMessageW(target_handle, WM_LBUTTONDOWN, wintypes.WPARAM(MK_LBUTTON), lparam))
        time.sleep(max(0.015, min(0.12, float(click_delay_ms) / 1000.0)))
        ok_up = bool(u32.PostMessageW(target_handle, WM_LBUTTONUP, wintypes.WPARAM(0), lparam))
        _input_guard.receipts.append(dict(mode="post_message",down=ok_down,up=ok_up,
            xy=[int(tx),int(ty)],release_ms=round(1000*(time.monotonic()-_input_guard.press_time))))
        if not (ok_down and ok_up):
            err = ctypes.GetLastError()
            raise RuntimeError(
                f"PostMessageW background click failed (hwnd={target_hwnd}, xy=({tx},{ty}), move={ok_move}, down={ok_down}, up={ok_up}, gle={err})"
            )

        return {
            "moved": False,
            "already_near": True,
            "cursor_restored": False,
            "restore_failed": False,
            "orig_pos": None,
            "delivery_method": "post_message",
            "background": True,
            "hwnd": target_hwnd,
            "client_xy": [int(tx), int(ty)],
        }

    def _send_win32_click(
        self,
        sx: int,
        sy: int,
        hwnd: Optional[int] = None,
        cursor_tolerance_px: int = 5,
        use_send_input: bool = True,
        restore_cursor: bool = True,
        client_xy: Optional[Tuple[int, int]] = None,
        background_mode: str = "auto",
        minimized: Optional[bool] = None,
    ) -> Dict[str, Any]:
        self.require_input()
        if os.name != "nt":
            raise RuntimeError("Win32 mouse injection is only supported on Windows")
        _ensure_dpi_aware()
        u32 = ctypes.windll.user32
        mode = str(background_mode or "auto").strip().lower()
        if mode not in self.VALID_BACKGROUND_MODES:
            mode = "auto"
        if hwnd:
            hwnd_int = int(hwnd)
            is_iconic = bool(u32.IsIconic(wintypes.HWND(hwnd_int))) if minimized is None else bool(minimized)
            fg_hwnd = int(u32.GetForegroundWindow() or 0)
            is_fg = (fg_hwnd == hwnd_int) and not is_iconic
            use_bg = (mode == "post_message") or (mode == "auto" and (is_iconic or not is_fg))
            if use_bg:
                if client_xy is not None:
                    cx_rel, cy_rel = int(client_xy[0]), int(client_xy[1])
                else:
                    pt = wintypes.POINT(int(sx), int(sy))
                    if not is_iconic and u32.ScreenToClient(wintypes.HWND(hwnd_int), ctypes.byref(pt)):
                        cx_rel, cy_rel = int(pt.x), int(pt.y)
                    else:
                        cx_rel, cy_rel = int(sx), int(sy)
                return self._send_win32_background_click(hwnd_int, cx_rel, cy_rel)
            try:
                if u32.IsIconic(hwnd):
                    u32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    time.sleep(0.1)
                fg = u32.GetForegroundWindow()
                if fg != hwnd:
                    k32 = ctypes.windll.kernel32
                    fg_tid = u32.GetWindowThreadProcessId(fg, None) if fg else 0
                    cur_tid = k32.GetCurrentThreadId()
                    attached = False
                    if fg_tid and fg_tid != cur_tid:
                        attached = bool(u32.AttachThreadInput(cur_tid, fg_tid, True))
                    try:
                        u32.BringWindowToTop(hwnd)
                        u32.SetForegroundWindow(hwnd)
                    finally:
                        if attached:
                            u32.AttachThreadInput(cur_tid, fg_tid, False)
                    time.sleep(0.05)
            except Exception as exc:
                faults.record("window.uncover", exc)

        promoted_game_topmost = False
        lowered_overlays: List[Tuple[int, bool]] = []
        SWP_ZORDER_NOACT = 0x0001 | 0x0002 | 0x0010  # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE

        def _win_owner_at(px: int, py: int) -> int:
            wg = sys.modules.get("win32gui")
            if wg is not None:
                try:
                    return int(wg.WindowFromPoint((int(px), int(py))) or 0)
                except Exception:
                    return 0
            try:
                from ctypes import wintypes
                u32_local = ctypes.WinDLL("user32")
                u32_local.WindowFromPoint.argtypes = [wintypes.POINT]
                u32_local.WindowFromPoint.restype = wintypes.HWND
                return int(u32_local.WindowFromPoint(wintypes.POINT(int(px), int(py))) or 0)
            except Exception:
                return 0

        def _is_target_or_child(owner_hwnd: int) -> bool:
            if not owner_hwnd or not hwnd:
                return False
            if int(owner_hwnd) == int(hwnd):
                return True
            wg = sys.modules.get("win32gui")
            if wg is not None:
                try:
                    return bool(wg.IsChild(int(hwnd), int(owner_hwnd)))
                except Exception:
                    return False
            try:
                return bool(u32.IsChild(ctypes.c_void_p(int(hwnd)), ctypes.c_void_p(int(owner_hwnd))))
            except Exception:
                return False

        def _ensure_target_uncovered(px: int, py: int) -> None:
            nonlocal promoted_game_topmost
            if not hwnd:
                return
            try:
                owner = _win_owner_at(px, py)
                if not owner or _is_target_or_child(owner):
                    return
                if not promoted_game_topmost:
                    was_game_top = bool(int(u32.GetWindowLongW(ctypes.c_void_p(int(hwnd)), -20)) & 0x00000008)
                    if not was_game_top:
                        promoted_game_topmost = True
                # Bring game window above TOPMOST HUD overlays (e.g. RiichiHudOverlay) for the duration of the click
                u32.SetWindowPos(ctypes.c_void_p(int(hwnd)), ctypes.c_void_p(-1), 0, 0, 0, 0, SWP_ZORDER_NOACT)
                u32.BringWindowToTop(ctypes.c_void_p(int(hwnd)))
                seen_roots = {r for r, _ in lowered_overlays}
                for _ in range(4):
                    time.sleep(0.015)
                    owner = _win_owner_at(px, py)
                    if _is_target_or_child(owner):
                        break
                    cover_root = int(u32.GetAncestor(ctypes.c_void_p(int(owner)), 2) or owner)
                    if not cover_root or cover_root == int(hwnd) or cover_root in seen_roots:
                        break
                    seen_roots.add(cover_root)
                    was_top = bool(int(u32.GetWindowLongW(ctypes.c_void_p(cover_root), -20)) & 0x00000008)
                    lowered_overlays.append((cover_root, was_top))
                    # Place covering HUD/overlay directly behind game window without stealing focus
                    u32.SetWindowPos(
                        ctypes.c_void_p(cover_root),
                        ctypes.c_void_p(int(hwnd)),
                        0, 0, 0, 0,
                        SWP_ZORDER_NOACT,
                    )
                    u32.SetWindowPos(
                        ctypes.c_void_p(int(hwnd)),
                        ctypes.c_void_p(-1),
                        0, 0, 0, 0,
                        SWP_ZORDER_NOACT,
                    )
            except Exception as exc:
                faults.record("window.overlay", exc)

        if hwnd:
            _ensure_target_uncovered(int(sx), int(sy))

        MOUSEEVENTF_MOVE = 0x0001
        MOUSEEVENTF_LEFTDOWN = 0x0002
        MOUSEEVENTF_LEFTUP = 0x0004
        MOUSEEVENTF_VIRTUALDESK = 0x4000
        MOUSEEVENTF_ABSOLUTE = 0x8000

        moved = False
        clipped = False
        orig_pos = None
        cursor_restored = False
        restore_failed = False
        try:
            if getattr(_input_guard,"check",None) and any(u32.GetAsyncKeyState(k)&0x8000 for k in (1,2,4)):
                raise RuntimeError("Pointer busy: mouse button held")
            cur_pt = wintypes.POINT()
            has_cur = bool(u32.GetCursorPos(ctypes.byref(cur_pt)))
            orig_pos = (int(cur_pt.x), int(cur_pt.y)) if has_cur else None
            already_near = (
                orig_pos is not None
                and abs(orig_pos[0] - int(sx)) <= int(cursor_tolerance_px)
                and abs(orig_pos[1] - int(sy)) <= int(cursor_tolerance_px)
            )

            if not already_near:
                moved = True
                moved_ok = False
                if use_send_input:
                    vx = int(u32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
                    vy = int(u32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
                    vw = int(u32.GetSystemMetrics(78)) or int(u32.GetSystemMetrics(0))
                    vh = int(u32.GetSystemMetrics(79)) or int(u32.GetSystemMetrics(1))
                    ax = max(0, min(65535, int(round(((int(sx) - vx) * 65535.0) / max(1, vw - 1)))))
                    ay = max(0, min(65535, int(round(((int(sy) - vy) * 65535.0) / max(1, vh - 1)))))
                    self.require_input()
                    moved_ok = self._send_input_mouse(
                        MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                        dx=ax,
                        dy=ay,
                    )
                if not moved_ok:
                    self.require_input()
                    u32.SetCursorPos(int(sx), int(sy))
                # Micro-guard cursor against user's physical mouse drift only across click+dwell (~0.28s)
                if not getattr(_input_guard,"check",None) and restore_cursor and orig_pos is not None and hasattr(u32, "ClipCursor"):
                    try:
                        clip_rc = wintypes.RECT(int(sx) - 1, int(sy) - 1, int(sx) + 2, int(sy) + 2)
                        clipped = bool(u32.ClipCursor(ctypes.byref(clip_rc)))
                    except Exception:
                        clipped = False

            if moved:
                # Let Unity/FairyGUI render >=2 frames of hover/rollover before pressing down
                time.sleep(.12 if getattr(_input_guard,"hand_hover",False) else .05)
                self.require_input()
                chk_pt = wintypes.POINT()
                if u32.GetCursorPos(ctypes.byref(chk_pt)):
                    drift = max(abs(int(chk_pt.x) - int(sx)), abs(int(chk_pt.y) - int(sy)))
                    if drift > 12:
                        if getattr(_input_guard,"check",None):
                            raise RuntimeError(f"Cursor moved: expected={(sx,sy)}, actual={(chk_pt.x,chk_pt.y)}")
                        u32.SetCursorPos(int(sx), int(sy))
                    elif drift > 2:
                        # Re-snap sub-12px 4K DPI/SendInput quantization or micro-jitter without aborting valid click
                        u32.SetCursorPos(int(sx), int(sy))
                        time.sleep(0.01)

            _before_down()
            if getattr(_input_guard,"check",None):
                pt = wintypes.POINT()
                if not u32.GetCursorPos(ctypes.byref(pt)):
                    raise RuntimeError(f"Cursor moved: expected=({sx},{sy}), actual=(?,?)")
                drift_pre = max(abs(pt.x - sx), abs(pt.y - sy))
                if drift_pre > 12:
                    raise RuntimeError(f"Cursor moved: expected=({sx},{sy}), actual=({pt.x},{pt.y})")
                if drift_pre > 2:
                    u32.SetCursorPos(int(sx), int(sy))
                    time.sleep(0.01)
                    if not u32.GetCursorPos(ctypes.byref(pt)) or max(abs(pt.x - sx), abs(pt.y - sy)) > 4:
                        raise RuntimeError(f"Cursor moved: expected=({sx},{sy}), actual=({pt.x},{pt.y})")
                if hwnd and int(u32.GetForegroundWindow() or 0)!=int(hwnd):
                    raise RuntimeError("Target lost foreground before mouse down")
                if hwnd:
                    owner = _win_owner_at(int(pt.x), int(pt.y))
                    if owner and not _is_target_or_child(owner):
                        _ensure_target_uncovered(int(pt.x), int(pt.y))
                        owner = _win_owner_at(int(pt.x), int(pt.y))
                    if owner and not _is_target_or_child(owner):
                        raise RuntimeError("Another window covers the target")
            if getattr(_input_guard,"check",None) and any(u32.GetAsyncKeyState(k)&0x8000 for k in (1,2,4)):
                raise RuntimeError("Pointer busy: button held during hover")
            if not hasattr(_input_guard,"receipts"): _input_guard.receipts=[]
            self.require_input()
            _input_guard.press_time=time.monotonic()
            down_ok = self._send_input_mouse(MOUSEEVENTF_LEFTDOWN) if use_send_input else False
            if use_send_input and not down_ok and getattr(_input_guard,"check",None):
                _input_guard.press_time=None
                raise RuntimeError(f"SendInput LEFTDOWN failed (gle={ctypes.GetLastError()})")
            if not down_ok:
                self.require_input()
                u32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
            # Hold button down across >=3 frames so press state latches before release
            time.sleep(0.085)
            up_ok = self._send_input_mouse(MOUSEEVENTF_LEFTUP) if use_send_input else False
            if not up_ok:
                u32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)

            release=wintypes.POINT()
            got=bool(u32.GetCursorPos(ctypes.byref(release)))
            _input_guard.receipts.append(dict(mode="send_input" if use_send_input else "mouse_event",
                down=bool(down_ok) if use_send_input else None,up=True if up_ok else None,
                xy=[int(sx),int(sy)],released_at=[release.x,release.y] if got else None,
                foreground=not hwnd or int(u32.GetForegroundWindow() or 0)==int(hwnd),
                release_ms=round(1000*(time.monotonic()-_input_guard.press_time))))
            cursor_restored = False
            restore_failed = False
            if moved and restore_cursor and orig_pos is not None:
                # CRITICAL for FairyGUI/Unity buttons (跳过/吃碰杠/立直/荣):
                # Keep pointer stationary over button after LEFTUP for several frames
                # so onClick() sees PointerUp inside hitbox instead of mid-frame restore cancel.
                time.sleep(0.13)
        finally:
            if clipped and hasattr(u32, "ClipCursor"):
                try:
                    u32.ClipCursor(None)
                except Exception as exc:
                    faults.record("window.cursor_release", exc)
            # Immediately restore game non-topmost & HUD topmost z-order after click completes
            if promoted_game_topmost and hwnd:
                try:
                    u32.SetWindowPos(ctypes.c_void_p(int(hwnd)), ctypes.c_void_p(-2), 0, 0, 0, 0, SWP_ZORDER_NOACT)
                except Exception as exc:
                    faults.record("window.restore_order", exc)
            for cover_root, was_top in reversed(lowered_overlays):
                if was_top:
                    try:
                        u32.SetWindowPos(ctypes.c_void_p(int(cover_root)), ctypes.c_void_p(-1), 0, 0, 0, 0, SWP_ZORDER_NOACT)
                    except Exception as exc:
                        faults.record("window.restore_overlay", exc)

        if moved and restore_cursor and orig_pos is not None:
            try:
                after=wintypes.POINT()
                if not u32.GetCursorPos(ctypes.byref(after)) or max(abs(after.x-sx),abs(after.y-sy))>2:
                    pass  # The user has moved on. Do not warp the cursor back.
                elif bool(u32.SetCursorPos(orig_pos[0], orig_pos[1])):
                    cursor_restored = True
                else:
                    restore_failed = True
                    _logger.warning(
                        "Win32 SetCursorPos cursor restore failed (target=(%s,%s), orig=%s)",
                        sx,
                        sy,
                        orig_pos,
                    )
            except Exception as exc:
                restore_failed = True
                _logger.warning(
                    "Win32 cursor restore exception (target=(%s,%s), orig=%s): %s",
                    sx,
                    sy,
                    orig_pos,
                    exc,
                )

        return {
            "moved": moved,
            "already_near": already_near,
            "cursor_restored": cursor_restored,
            "restore_failed": restore_failed,
            "orig_pos": orig_pos,
            "delivery_method": "send_input" if use_send_input else "mouse_event",
            "background": False,
        }

    def _send_win32_wheel(
        self,
        sx: int,
        sy: int,
        delta_notches: int = -4,
        hwnd: Optional[int] = None,
        client_xy: Optional[Tuple[int, int]] = None,
        background_mode: str = "auto",
        minimized: Optional[bool] = None,
        restore_cursor: bool = True,
    ) -> Dict[str, Any]:
        """Scroll mouse wheel at (sx, sy) / HWND client_xy using PostMessageW or SendInput."""
        self.require_input()
        if os.name != "nt":
            raise RuntimeError("Win32 mouse wheel is only supported on Windows")
        _ensure_dpi_aware()
        u32 = ctypes.windll.user32
        notches = int(delta_notches)
        if notches == 0:
            return {"scrolled": 0, "delivery_method": "noop", "background": False}

        mode = str(background_mode or "auto").strip().lower()
        if mode not in self.VALID_BACKGROUND_MODES:
            mode = "auto"

        if hwnd:
            hwnd_int = int(hwnd)
            is_iconic = bool(u32.IsIconic(wintypes.HWND(hwnd_int))) if minimized is None else bool(minimized)
            fg_hwnd = int(u32.GetForegroundWindow() or 0)
            is_fg = (fg_hwnd == hwnd_int) and not is_iconic
            use_bg = (mode == "post_message") or (mode == "auto" and (is_iconic or not is_fg))
            if use_bg:
                cx_rel, cy_rel = (
                    (int(client_xy[0]), int(client_xy[1]))
                    if client_xy is not None
                    else (int(sx), int(sy))
                )
                target_hwnd, tx, ty = self._resolve_background_target_hwnd(hwnd_int, cx_rel, cy_rel)
                scr_pt = wintypes.POINT(int(tx), int(ty))
                if u32.ClientToScreen(wintypes.HWND(target_hwnd), ctypes.byref(scr_pt)):
                    msg_sx, msg_sy = int(scr_pt.x), int(scr_pt.y)
                else:
                    msg_sx, msg_sy = int(sx), int(sy)
                WM_MOUSEMOVE = 0x0200
                WM_MOUSEWHEEL = 0x020A
                target_handle = wintypes.HWND(target_hwnd)
                move_lp = wintypes.LPARAM(((int(ty) & 0xFFFF) << 16) | (int(tx) & 0xFFFF))
                self.require_input()
                u32.PostMessageW(target_handle, WM_MOUSEMOVE, wintypes.WPARAM(0), move_lp)
                wheel_lp = wintypes.LPARAM(((int(msg_sy) & 0xFFFF) << 16) | (int(msg_sx) & 0xFFFF))
                step_dir = 1 if notches > 0 else -1
                step_delta = (step_dir * 120) & 0xFFFF
                wp = wintypes.WPARAM(step_delta << 16)
                sent_steps = 0
                for _ in range(abs(notches)):
                    self.require_input()
                    if u32.PostMessageW(target_handle, WM_MOUSEWHEEL, wp, wheel_lp):
                        sent_steps += 1
                    time.sleep(0.025)
                return {
                    "scrolled": notches,
                    "steps_sent": sent_steps,
                    "delivery_method": "post_message",
                    "background": True,
                    "hwnd": target_hwnd,
                }
            try:
                if u32.IsIconic(hwnd_int):
                    u32.ShowWindow(hwnd_int, 9)
                    time.sleep(0.1)
                fg = u32.GetForegroundWindow()
                if fg != hwnd_int:
                    k32 = ctypes.windll.kernel32
                    fg_tid = u32.GetWindowThreadProcessId(fg, None) if fg else 0
                    cur_tid = k32.GetCurrentThreadId()
                    attached = False
                    if fg_tid and fg_tid != cur_tid:
                        attached = bool(u32.AttachThreadInput(cur_tid, fg_tid, True))
                    try:
                        u32.BringWindowToTop(hwnd_int)
                        u32.SetForegroundWindow(hwnd_int)
                    finally:
                        if attached:
                            u32.AttachThreadInput(cur_tid, fg_tid, False)
                    time.sleep(0.06)
            except Exception as exc:
                faults.record("window.wheel_focus", exc)

        MOUSEEVENTF_MOVE = 0x0001
        MOUSEEVENTF_WHEEL = 0x0800
        MOUSEEVENTF_VIRTUALDESK = 0x4000
        MOUSEEVENTF_ABSOLUTE = 0x8000

        cur_pt = wintypes.POINT()
        orig_pos = (int(cur_pt.x), int(cur_pt.y)) if u32.GetCursorPos(ctypes.byref(cur_pt)) else None
        vx = int(u32.GetSystemMetrics(76))
        vy = int(u32.GetSystemMetrics(77))
        vw = int(u32.GetSystemMetrics(78)) or int(u32.GetSystemMetrics(0))
        vh = int(u32.GetSystemMetrics(79)) or int(u32.GetSystemMetrics(1))
        ax = max(0, min(65535, int(round(((int(sx) - vx) * 65535.0) / max(1, vw - 1)))))
        ay = max(0, min(65535, int(round(((int(sy) - vy) * 65535.0) / max(1, vh - 1)))))
        self.require_input()
        moved_ok = self._send_input_mouse(
            MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
            dx=ax,
            dy=ay,
        )
        if not moved_ok:
            self.require_input()
            u32.SetCursorPos(int(sx), int(sy))
        time.sleep(0.04)

        step_dir = 1 if notches > 0 else -1
        for _ in range(abs(notches)):
            self.require_input()
            ok = self._send_input_mouse(MOUSEEVENTF_WHEEL, mouse_data=(step_dir * 120) & 0xFFFFFFFF)
            if not ok:
                self.require_input()
                u32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, (step_dir * 120) & 0xFFFFFFFF, 0)
            time.sleep(0.03)

        if restore_cursor and orig_pos is not None:
            time.sleep(0.04)
            u32.SetCursorPos(orig_pos[0], orig_pos[1])
        return {
            "scrolled": notches,
            "delivery_method": "send_input",
            "background": False,
        }

    def _send_win32_drag(
        self,
        sx0: int,
        sy0: int,
        sx1: int,
        sy1: int,
        *,
        hwnd: Optional[int] = None,
        steps: int = 10,
        duration_sec: float = 0.22,
        restore_cursor: bool = True,
    ) -> Dict[str, Any]:
        """Smooth foreground pointer drag from (sx0, sy0) to (sx1, sy1) for Unity ScrollRect lists."""
        self.require_input()
        if os.name != "nt":
            raise RuntimeError("Win32 mouse drag is only supported on Windows")
        _ensure_dpi_aware()
        u32 = ctypes.windll.user32
        if hwnd:
            hwnd_int = int(hwnd)
            try:
                if u32.IsIconic(hwnd_int):
                    u32.ShowWindow(hwnd_int, 9)
                    time.sleep(0.1)
                fg = u32.GetForegroundWindow()
                if fg != hwnd_int:
                    k32 = ctypes.windll.kernel32
                    fg_tid = u32.GetWindowThreadProcessId(fg, None) if fg else 0
                    cur_tid = k32.GetCurrentThreadId()
                    attached = False
                    if fg_tid and fg_tid != cur_tid:
                        attached = bool(u32.AttachThreadInput(cur_tid, fg_tid, True))
                    try:
                        u32.BringWindowToTop(hwnd_int)
                        u32.SetForegroundWindow(hwnd_int)
                    finally:
                        if attached:
                            u32.AttachThreadInput(cur_tid, fg_tid, False)
                    time.sleep(0.06)
            except Exception as exc:
                faults.record("window.drag_focus", exc)

        MOUSEEVENTF_MOVE = 0x0001
        MOUSEEVENTF_LEFTDOWN = 0x0002
        MOUSEEVENTF_LEFTUP = 0x0004
        MOUSEEVENTF_VIRTUALDESK = 0x4000
        MOUSEEVENTF_ABSOLUTE = 0x8000

        cur_pt = wintypes.POINT()
        orig_pos = (int(cur_pt.x), int(cur_pt.y)) if u32.GetCursorPos(ctypes.byref(cur_pt)) else None
        vx = int(u32.GetSystemMetrics(76))
        vy = int(u32.GetSystemMetrics(77))
        vw = int(u32.GetSystemMetrics(78)) or int(u32.GetSystemMetrics(0))
        vh = int(u32.GetSystemMetrics(79)) or int(u32.GetSystemMetrics(1))

        def _abs_move(x: float, y: float) -> None:
            ax = max(0, min(65535, int(round(((x - vx) * 65535.0) / max(1, vw - 1)))))
            ay = max(0, min(65535, int(round(((y - vy) * 65535.0) / max(1, vh - 1)))))
            if not self._send_input_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, dx=ax, dy=ay):
                self.require_input()
                u32.SetCursorPos(int(round(x)), int(round(y)))

        self.require_input()
        _abs_move(float(sx0), float(sy0))
        time.sleep(0.04)
        self.require_input()
        if not self._send_input_mouse(MOUSEEVENTF_LEFTDOWN):
            self.require_input()
            u32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        n_steps = max(3, int(steps))
        step_sleep = max(0.01, float(duration_sec) / float(n_steps))
        try:
            for i in range(1, n_steps + 1):
                self.require_input()
                t = i / float(n_steps)
                _abs_move(sx0 + (sx1 - sx0) * t, sy0 + (sy1 - sy0) * t)
                time.sleep(step_sleep)
        finally:
            # A stop cancels movement, but must always release an already held button.
            if not self._send_input_mouse(MOUSEEVENTF_LEFTUP):
                u32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        time.sleep(0.05)

        if restore_cursor and orig_pos is not None:
            u32.SetCursorPos(orig_pos[0], orig_pos[1])
        return {
            "dragged": [[int(sx0), int(sy0)], [int(sx1), int(sy1)]],
            "delivery_method": "send_input",
            "background": False,
        }

    def dispatch_command(self, cmd: CoordinateCommand) -> CoordinateCommand:
        """把单条坐标指令回写到目标交互层。"""
        t0 = time.perf_counter()
        vp = self.resolve_viewport()
        scale = float(vp["scale"])
        px = round(cmd.coord_16x9[0] * scale, 2)
        py = round(cmd.coord_16x9[1] * scale, 2)
        cmd.scale = scale
        cmd.viewport = (int(vp["width"]), int(vp["height"]))
        cmd.pixel_xy = {"x": px, "y": py}
        if vp.get("source") == "win32":
            cmd.screen_xy = (
                int(round(float(vp["origin_x"]) + px)),
                int(round(float(vp["origin_y"]) + py)),
            )

        effective = self._effective_target(vp)
        cmd.target_layer = effective

        try:
            self.require_input()
            if self.sync_mhm_click_list:
                self._queue_input(cmd)

            if effective == "playwright":
                if self._page is not None:
                    self.require_input()
                    self._page.mouse.move(x=px, y=py)
                    if self.move_pause_sec > 0:
                        time.sleep(self.move_pause_sec)
                    self.require_input()
                    self._page.mouse.click(x=px, y=py, delay=self.click_delay_ms)
                    if cmd.autohu:
                        try:
                            self.require_input()
                            self._page.evaluate(
                                "() => { if (typeof view !== 'undefined' && view.DesktopMgr && view.DesktopMgr.Inst) view.DesktopMgr.Inst.setAutoHule(true); }"
                            )
                        except Exception as exc:
                            faults.record("window.optional_action", exc)
                elif self.target_layer == "auto" and self.sync_mhm_click_list:
                    pass
                else:
                    raise RuntimeError("Playwright page is not attached to InteractionLayerBridge")
                with self._lock:
                    self._stats["playwright_clicks"] += 1
            elif effective == "win32":
                if self.enable_os_input and cmd.screen_xy is not None:
                    win_info = vp.get("window") if isinstance(vp.get("window"), dict) else {}
                    win_hwnd = win_info.get("hwnd")
                    click_info = self._send_win32_click(
                        cmd.screen_xy[0],
                        cmd.screen_xy[1],
                        hwnd=win_hwnd,
                        cursor_tolerance_px=self.cursor_tolerance_px,
                        use_send_input=self.use_send_input,
                        restore_cursor=self.restore_cursor,
                        client_xy=(int(round(px)), int(round(py))),
                        background_mode=self.background_mode,
                        minimized=win_info.get("minimized"),
                    )
                    cmd.cursor_moved = bool(click_info.get("moved"))
                    cmd.cursor_restored = bool(click_info.get("cursor_restored"))
                    with self._lock:
                        if click_info.get("background"):
                            self._stats["win32_background_clicks"] += 1
                        if not cmd.cursor_moved:
                            self._stats["win32_moves_skipped"] += 1
                        if cmd.cursor_restored:
                            self._stats["win32_cursor_restored"] += 1
                        if click_info.get("restore_failed"):
                            self._stats["win32_restore_failures"] += 1
                with self._lock:
                    self._stats["win32_clicks"] += 1
            else:
                with self._lock:
                    self._stats["queue_clicks"] += 1

            cmd.dispatched = True
            cmd.confirmed = True
            cmd.latency_ms = (time.perf_counter() - t0) * 1000.0
            with self._lock:
                self._stats["dispatched"] += 1
                self._stats["confirmed"] += 1
                self._history.append(cmd)
        except Exception as exc:
            cmd.dispatched = False
            cmd.confirmed = False
            cmd.error = f"{type(exc).__name__}: {exc}"
            cmd.latency_ms = (time.perf_counter() - t0) * 1000.0
            with self._lock:
                self._stats["dispatched"] += 1
                self._stats["failed"] += 1
                self._history.append(cmd)

        if self.on_command is not None:
            try:
                self.on_command(cmd)
            except Exception as exc:
                faults.record("window.command_report", exc)
        return cmd

    def dispatch_commands(self, commands: Sequence[CoordinateCommand]) -> List[CoordinateCommand]:
        results: List[CoordinateCommand] = []
        for idx, cmd in enumerate(commands):
            if idx > 0 and cmd.delay_sec > 0:
                time.sleep(min(cmd.delay_sec, 2.0))
            results.append(self.dispatch_command(cmd))
        return results

    def get_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            return [c.to_dict() for c in list(self._history)[-limit:]]

    def set_background_mode(self, mode: str) -> str:
        norm = str(mode or "auto").strip().lower()
        if norm not in self.VALID_BACKGROUND_MODES:
            raise ValueError(f"Unsupported background_mode '{mode}'. Valid: {self.VALID_BACKGROUND_MODES}")
        with self._lock:
            self.background_mode = norm
        return self.background_mode

    def get_stats(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "target_layer": self.target_layer,
                "background_mode": self.background_mode,
                "playwright_attached": self._page is not None,
                "enable_os_input": self.enable_os_input,
                "restore_cursor": self.restore_cursor,
                "sync_mhm_click_list": self.sync_mhm_click_list,
                "viewport": [self.viewport_width, self.viewport_height],
                "mhm_click_list_pending": len(get_click_list()),
                "channel": self.get_channel_info(),
                **dict(self._stats),
            }

    def click_viewport_xy(
        self,
        vx_1280: float,
        vy_720: float,
        *,
        zone: str = "direct",
        background_mode: Optional[str] = None,
        window_info: Optional[Dict[str, Any]] = None,
        client_xy_override: Optional[Tuple[float, float]] = None,
    ) -> Dict[str, Any]:
        """Click a UI point (preferring direct CV-localized client_xy_override over static viewport math)."""
        win_info = enrich_window_info(window_info or detect_game_window())
        mapped = _viewport_xy_to_window(float(vx_1280), float(vy_720), win_info, zone=zone)
        eff_bg = str(background_mode or self.background_mode or "auto").strip().lower()
        if self._page is not None and (not self.enable_os_input or self.target_layer == "playwright"):
            vp = self.resolve_viewport()
            px = (float(vx_1280) / 1280.0) * float(vp["width"])
            py = (float(vy_720) / 720.0) * float(vp["height"])
            self.require_input()
            self._page.mouse.move(x=px, y=py)
            self.require_input()
            self._page.mouse.click(x=px, y=py, delay=self.click_delay_ms)
            with self._lock:
                self._stats["playwright_clicks"] += 1
                self._stats["dispatched"] += 1
                self._stats["confirmed"] += 1
            return {
                "ok": True,
                "target": "playwright",
                "vx_1280": float(vx_1280),
                "vy_720": float(vy_720),
                "pixel_xy": [round(px, 1), round(py, 1)],
            }
        screen_xy = mapped.get("screen_xy")
        client_xy = mapped.get("client_xy")
        cv_raw_override = False
        crect = win_info.get("client_rect")
        if (
            client_xy_override is not None
            and isinstance(crect, (list, tuple))
            and len(crect) == 4
            and float(crect[2]) > 0
            and float(crect[3]) > 0
        ):
            cx_o, cy_o, cw_o, ch_o = [float(v) for v in crect]
            rcx = max(0, min(int(round(cw_o)) - 1, int(round(float(client_xy_override[0])))))
            rcy = max(0, min(int(round(ch_o)) - 1, int(round(float(client_xy_override[1])))))
            client_xy = (rcx, rcy)
            screen_xy = (int(round(cx_o + rcx)), int(round(cy_o + rcy)))
            cv_raw_override = True
        if screen_xy is None or not win_info.get("hwnd"):
            return {
                "ok": False,
                "error": "No valid Majsoul window detected for viewport click",
                "vx_1280": float(vx_1280),
                "vy_720": float(vy_720),
            }
        if not self.enable_os_input:
            return {
                "ok": False,
                "error": "OS input is disabled on InteractionLayerBridge",
                "vx_1280": float(vx_1280),
                "vy_720": float(vy_720),
                "screen_xy": list(screen_xy),
            }
        info = self._send_win32_click(
            int(screen_xy[0]),
            int(screen_xy[1]),
            hwnd=int(win_info["hwnd"]),
            cursor_tolerance_px=self.cursor_tolerance_px,
            use_send_input=self.use_send_input,
            restore_cursor=self.restore_cursor,
            client_xy=(int(client_xy[0]), int(client_xy[1])) if client_xy else None,
            background_mode=eff_bg,
            minimized=win_info.get("minimized"),
        )
        with self._lock:
            self._stats["win32_clicks"] += 1
            if info.get("background"):
                self._stats["win32_background_clicks"] += 1
            self._stats["dispatched"] += 1
            self._stats["confirmed"] += 1
        return {
            "ok": True,
            "target": "win32",
            "vx_1280": float(vx_1280),
            "vy_720": float(vy_720),
            "screen_xy": list(screen_xy),
            "client_xy": list(client_xy) if client_xy else None,
            "cv_raw_override": cv_raw_override,
            **info,
        }

    def scroll_viewport_xy(
        self,
        vx_1280: float,
        vy_720: float,
        delta_notches: int = -4,
        *,
        zone: str = "direct",
        background_mode: Optional[str] = None,
        window_info: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Scroll mouse wheel inside normalized 1280x720 UI coordinates (e.g., ranked tier/mode lists)."""
        win_info = enrich_window_info(window_info or detect_game_window())
        mapped = _viewport_xy_to_window(float(vx_1280), float(vy_720), win_info, zone=zone)
        eff_bg = str(background_mode or self.background_mode or "auto").strip().lower()
        if self._page is not None and (not self.enable_os_input or self.target_layer == "playwright"):
            vp = self.resolve_viewport()
            px = (float(vx_1280) / 1280.0) * float(vp["width"])
            py = (float(vy_720) / 720.0) * float(vp["height"])
            self.require_input()
            self._page.mouse.move(x=px, y=py)
            self.require_input()
            self._page.mouse.wheel(0, -int(delta_notches) * 120)
            return {
                "ok": True,
                "target": "playwright",
                "vx_1280": float(vx_1280),
                "vy_720": float(vy_720),
                "scrolled": int(delta_notches),
            }
        screen_xy = mapped.get("screen_xy")
        client_xy = mapped.get("client_xy")
        if screen_xy is None or not win_info.get("hwnd"):
            return {
                "ok": False,
                "error": "No valid Majsoul window detected for viewport wheel",
                "vx_1280": float(vx_1280),
                "vy_720": float(vy_720),
            }
        info = self._send_win32_wheel(
            int(screen_xy[0]),
            int(screen_xy[1]),
            delta_notches=int(delta_notches),
            hwnd=int(win_info["hwnd"]),
            client_xy=(int(client_xy[0]), int(client_xy[1])) if client_xy else None,
            background_mode=eff_bg,
            minimized=win_info.get("minimized"),
            restore_cursor=self.restore_cursor,
        )
        return {
            "ok": True,
            "target": "win32",
            "vx_1280": float(vx_1280),
            "vy_720": float(vy_720),
            "screen_xy": list(screen_xy),
            **info,
        }

    def drag_viewport_xy(
        self,
        vx0_1280: float,
        vy0_720: float,
        vx1_1280: float,
        vy1_720: float,
        *,
        zone: str = "direct",
        window_info: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Drag between two normalized 1280x720 coordinates (fallback for ScrollRect lists)."""
        win_info = enrich_window_info(window_info or detect_game_window())
        m0 = _viewport_xy_to_window(float(vx0_1280), float(vy0_720), win_info, zone=zone)
        m1 = _viewport_xy_to_window(float(vx1_1280), float(vy1_720), win_info, zone=zone)
        s0, s1 = m0.get("screen_xy"), m1.get("screen_xy")
        if s0 is None or s1 is None or not win_info.get("hwnd"):
            return {"ok": False, "error": "No valid Majsoul window detected for viewport drag"}
        if self._page is not None and (not self.enable_os_input or self.target_layer == "playwright"):
            vp = self.resolve_viewport()
            x0, y0 = (vx0_1280 / 1280.0) * float(vp["width"]), (vy0_720 / 720.0) * float(vp["height"])
            x1, y1 = (vx1_1280 / 1280.0) * float(vp["width"]), (vy1_720 / 720.0) * float(vp["height"])
            self.require_input()
            self._page.mouse.move(x0, y0)
            self.require_input()
            self._page.mouse.down()
            try:
                self.require_input()
                self._page.mouse.move(x1, y1, steps=10)
            finally:
                self._page.mouse.up()
            return {"ok": True, "target": "playwright"}
        info = self._send_win32_drag(
            int(s0[0]),
            int(s0[1]),
            int(s1[0]),
            int(s1[1]),
            hwnd=int(win_info["hwnd"]),
            restore_cursor=self.restore_cursor,
        )
        return {"ok": True, "target": "win32", **info}


# ---------------------------------------------------------------- 决策转坐标翻译器

def decision_to_coordinate_commands(
    action_str: str,
    hand_tiles: Sequence[str],
    tsumohai: Optional[str] = None,
    seat: int = 0,
    operation_list: Optional[Sequence[Dict[str, Any]]] = None,
    state_engine: Optional[MJAIEventStateEngine] = None,
    action_helper: Optional[Action] = None,
    is_new_round: bool = False,
    context: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], List[CoordinateCommand]]:
    """把 Mortal/Consumer 决策动作映射为一条或多条 16x9 坐标指令。"""
    helper = action_helper or Action()
    ctx = context or {}
    ops = list(operation_list if operation_list is not None else (ctx.get("operation_list") or helper.latest_operation_list or []))
    norm_action = _normalize_consumer_action_key(action_str)

    snap = ctx.get("decision_state_snapshot") if isinstance(ctx.get("decision_state_snapshot"), dict) else None
    last_ev = snap.get("last_event") if snap else (state_engine.last_event if state_engine else None)
    call_tile_ctx = ctx.get("call_tile") if isinstance(ctx.get("call_tile"), dict) else None
    explicit_consumed = ctx.get("consumed") or (call_tile_ctx.get("hand_tiles") if call_tile_ctx else None)

    mjai_cmd = SimulatorExecutor.map_mortal_action_to_mjai(
        norm_action,
        seat=seat,
        tsumohai=tsumohai,
        state_engine=state_engine,
        last_event=last_ev,
        hand_tiles=hand_tiles,
        operation_list=ops,
        call_tile=call_tile_ctx,
    )
    if norm_action == "hora":
        has_ron_op = any(op.get("type") == 9 for op in ops if isinstance(op, dict))
        has_zimo_op = any(op.get("type") == 8 for op in ops if isinstance(op, dict))
        if has_ron_op and not has_zimo_op:
            mjai_cmd["type"] = "hora"
        elif has_zimo_op and not has_ron_op:
            mjai_cmd["type"] = "zimo"
        elif tsumohai and tsumohai != "?":
            mjai_cmd["type"] = "zimo"

    tehai_13, tsumo = canonicalize_hand_and_tsumo(hand_tiles, tsumohai)
    commands: List[CoordinateCommand] = []

    def _make_cmd(
        mjai_type: str,
        coord_16x9: Tuple[float, float],
        slot_label: str,
        delay_sec: float = 0.0,
        autohu: bool = False,
        fallback_slot: bool = False,
        hand_coords: Optional[List[Dict[str, Any]]] = None,
        table_coord: Optional[Dict[str, Any]] = None,
        call_tile: Optional[Dict[str, Any]] = None,
    ) -> CoordinateCommand:
        return CoordinateCommand(
            command_id=str(uuid.uuid4())[:12],
            action=action_str,
            mjai_type=mjai_type,
            coord_16x9=(float(coord_16x9[0]), float(coord_16x9[1])),
            pixel_xy={"x": round(coord_16x9[0] * 80.0, 2), "y": round(coord_16x9[1] * 80.0, 2)},
            scale=80.0,
            viewport=(1280, 720),
            slot_label=slot_label,
            delay_sec=delay_sec,
            autohu=autohu,
            fallback_slot=fallback_slot,
            hand_coords=hand_coords,
            table_coord=table_coord,
            call_tile=call_tile,
        )

    def _find_tile_coord(tile: str, used_indices: Optional[set[int]] = None) -> Tuple[Tuple[float, float], str]:
        used = used_indices if used_indices is not None else set()
        if is_new_round and tsumo != "?":
            combined = sorted(tehai_13 + [tsumo], key=cmp_to_key(_safe_compare_pai))
            for cand_match in (tile,):
                for idx, cand in enumerate(combined):
                    if cand == cand_match and idx not in used:
                        used.add(idx)
                        return helper.get_pai_coord(idx, combined), f"new_round_tile[{idx}]"
        if tsumo != "?" and tile == tsumo and 13 not in used:
            used.add(13)
            return helper.get_pai_coord(13, tehai_13), "tsumohai"
        for cand_match in (tile,):
            for idx, cand in enumerate(tehai_13):
                if cand == cand_match and idx not in used:
                    used.add(idx)
                    return helper.get_pai_coord(idx, tehai_13), f"tile[{idx}]"
        for idx, cand in enumerate(tehai_13):
            if not tile and cand == "?" and idx not in used:
                used.add(idx)
                return helper.get_pai_coord(idx, tehai_13), f"unknown_tile[{idx}]"
        raise ValueError(f"Discard tile '{tile}' not found in hand {tehai_13} (tsumo={tsumo})")

    def _resolve_call_coords(call_info: Optional[Dict[str, Any]]) -> Tuple[Optional[List[Dict[str, Any]]], Optional[Dict[str, Any]]]:
        if not call_info:
            return None, None
        used: set[int] = set()
        h_coords: List[Dict[str, Any]] = []
        for tile in call_info.get("hand_tiles") or []:
            try:
                c16, lbl = _find_tile_coord(str(tile), used_indices=used)
                h_coords.append({
                    "tile": str(tile),
                    "slot_label": lbl,
                    "coord_16x9": [round(float(c16[0]), 6), round(float(c16[1]), 6)],
                    "pixel_xy": {"x": round(float(c16[0]) * 80.0, 2), "y": round(float(c16[1]) * 80.0, 2)},
                })
            except ValueError:
                pass
        t_tile = call_info.get("table_tile")
        t_seat = call_info.get("target_seat")
        t_coord: Optional[Dict[str, Any]] = None
        if t_tile is not None or t_seat is not None:
            eff_target = int(t_seat) if t_seat is not None else ((seat - 1) % 4)
            rel_seat = (eff_target - int(seat)) % 4
            tc16 = TABLE_DISCARD_COORDS.get(rel_seat, TABLE_DISCARD_COORDS[3])
            t_coord = {
                "tile": t_tile,
                "target_seat": eff_target,
                "rel_seat": rel_seat,
                "slot_label": f"table_discard[{rel_seat}]",
                "coord_16x9": [round(float(tc16[0]), 6), round(float(tc16[1]), 6)],
                "pixel_xy": {"x": round(float(tc16[0]) * 80.0, 2), "y": round(float(tc16[1]) * 80.0, 2)},
            }
        return (h_coords or None), t_coord

    mjai_type = mjai_cmd.get("type", "none")
    if mjai_type == "dahai":
        tile = str(mjai_cmd.get("pai") or "")
        coord, label = _find_tile_coord(tile)
        commands.append(_make_cmd("dahai", coord, label, autohu=True))
        return mjai_cmd, commands

    # 鸣牌 / 立直 / 杠 / 和 / 流局 / 跳过
    resolved_call_tile: Optional[Dict[str, Any]] = None
    if mjai_type in ("chi", "pon", "kan", "daiminkan", "ankan", "kakan"):
        resolved_call_tile = (
            dict(mjai_cmd.get("call_tile"))
            if isinstance(mjai_cmd.get("call_tile"), dict)
            else build_call_tile_info(
                action=norm_action,
                hand_tiles=hand_tiles,
                last_event=last_ev,
                operation_list=ops,
                seat=seat,
                explicit_consumed=explicit_consumed,
            )
        )
        if norm_action in ("kan","daiminkan","ankan","kakan") and ops:
            codes={4:"ankan",5:"daiminkan",6:"kakan"}
            allowed={codes[o["type"]] for o in ops if o.get("type") in codes}
            selected=norm_action if norm_action!="kan" else (resolved_call_tile or {}).get("type")
            if norm_action=="kan" and len(allowed)==1: selected=next(iter(allowed))
            if selected not in allowed: raise ValueError("Unavailable kan subtype")
            resolved_call_tile=dict(resolved_call_tile or {},type=selected)
            if selected!="daiminkan":
                resolved_call_tile.update(table_tile=None,target_seat=seat)
        if resolved_call_tile:
            if resolved_call_tile.get("type") in ("daiminkan", "kakan", "ankan"):
                mjai_type = str(resolved_call_tile["type"])
                mjai_cmd["type"] = mjai_type
            if resolved_call_tile.get("hand_tiles"):
                mjai_cmd["consumed"] = list(resolved_call_tile["hand_tiles"])
            h_coords, t_coord = _resolve_call_coords(resolved_call_tile)
            if h_coords is not None:
                resolved_call_tile["hand_coords"] = h_coords
            if t_coord is not None:
                resolved_call_tile["table_coord"] = t_coord
            mjai_cmd["call_tile"] = resolved_call_tile
        else:
            h_coords, t_coord = None, None
    else:
        h_coords, t_coord = None, None

    slot_idx, used_fallback, merged_kan, ops_sorted = _resolve_action_button_slot(mjai_type, ops)
    btn_coord = LOCATION["actions"][slot_idx]
    commands.append(
        _make_cmd(
            mjai_type=mjai_type,
            coord_16x9=btn_coord,
            slot_label=f"actions[{slot_idx}]",
            autohu=(mjai_type in ("chi", "pon", "zimo", "hora")),
            fallback_slot=used_fallback,
            hand_coords=h_coords,
            table_coord=t_coord,
            call_tile=resolved_call_tile,
        )
    )

    # 吃/碰/杠多候选二次点击坐标（对齐 mhm.action.Action.click_chiponkan，增加浮现动画等待）
    if mjai_type in ("chi", "pon", "kan", "daiminkan", "ankan", "kakan") and ops:
        target_op_type = ACTION2TYPE.get(mjai_type)
        search_ops = ops_sorted if (mjai_type in ("kan", "ankan", "kakan") and merged_kan) else ops
        if mjai_type in ("kan", "ankan", "kakan") and merged_kan:
            lookup_types = (6, 4)
        elif mjai_type in ("kan", "ankan", "kakan"):
            lookup_types = ({"ankan":4,"kakan":6}.get(mjai_type,target_op_type),)
        else:
            lookup_types = (target_op_type,) if target_op_type is not None else ()
        matched_op = None
        for lt in lookup_types:
            matched_op = next((o for o in search_ops if o.get("type") == lt), None)
            if matched_op is not None:
                break
        if matched_op is not None:
            combos = list(matched_op.get("combination") or [])
            if len(combos) > 1:
                cand_pos = _choose_candidate_index(
                    combos,
                    variant=mjai_cmd.get("variant"),
                    consumed=explicit_consumed or mjai_cmd.get("consumed"),
                    called_tile=mjai_cmd.get("pai"),
                    hand_tiles=hand_tiles,
                )
                supplied = explicit_consumed or mjai_cmd.get("consumed")
                certain = False
                if supplied:
                    target = sorted(map(str,supplied))
                    choices = [sorted(MS_TILE_2_MJAI_TILE.get(p,p) for p in str(c).split("|") if p) for c in combos]
                    certain = choices.count(target)==1 and choices[cand_pos]==target
                    if not certain and mjai_type in ("kan","ankan","kakan") and len(set(target))==1:
                        matches=[j for j,c in enumerate(choices) if set(c)==set(target)]
                        certain=matches==[cand_pos]
                    if mjai_type in ("ankan","kakan"):
                        bases={x.rstrip("r") for x in target}
                        matches=[j for j,c in enumerate(choices) if {x.rstrip("r") for x in c}==bases]
                        if merged_kan:
                            split=sum(len(o.get("combination") or []) for o in ops if o.get("type")==6)
                            matches=[j for j in matches if mjai_type==("kakan" if j<split else "ankan")]
                        exact=[j for j in matches if choices[j]==target]
                        if exact: matches=exact
                        certain=len(bases)==1 and len(matches)==1
                        if certain: cand_pos=matches[0]
                elif mjai_type=="chi" and mjai_cmd.get("variant") in ("chi_low","chi_mid","chi_high"):
                    called=mjai_cmd.get("pai")
                    if called and called[0].isdigit():
                        low=int(called[0])-("chi_low","chi_mid","chi_high").index(mjai_cmd["variant"])
                        ranks=[sorted(int(p[0]) or 5 for p in str(c).split("|") if p and p[0].isdigit()) for c in combos]
                        expected=[x for x in range(low,low+3) if x!=int(called[0])]
                        certain=ranks.count(expected)==1 and ranks[cand_pos]==expected
                if mjai_type=="chi":
                    variants=("chi_low","chi_mid","chi_high")
                    variant=norm_action if norm_action in variants else (resolved_call_tile or {}).get("variant")
                    called=(resolved_call_tile or {}).get("table_tile") or mjai_cmd.get("pai") or (last_ev or {}).get("pai")
                    if variant in variants and called and called[0].isdigit():
                        rank=int(called[0]) or 5
                        low=rank-variants.index(variant)
                        wanted=sorted(str(x)+called[1] for x in range(low,low+3) if x!=rank)
                        pairs=[sorted(MS_TILE_2_MJAI_TILE.get(p,p) for p in str(c).split("|") if p) for c in combos]
                        matches=[j for j,pair in enumerate(pairs) if sorted(t.rstrip("r") for t in pair)==wanted]
                        if explicit_consumed:
                            matches=[j for j in matches if pairs[j]==sorted(explicit_consumed)]
                        elif len(matches)>1 and hand_tiles:
                            # A variant alone cannot distinguish red and plain fives.
                            matches=[j for j in matches if all(t in hand_tiles for t in pairs[j])]
                        certain=len(matches)==1
                        if certain: cand_pos=matches[0]
                resolved_call_tile = dict(resolved_call_tile or {},candidate_index=cand_pos,candidate_count=len(combos),
                                          resolved=certain)
                if certain:
                    selected=[MS_TILE_2_MJAI_TILE.get(p,p) for p in str(combos[cand_pos]).split("|") if p]
                    resolved_call_tile["hand_tiles"]=selected
                    mjai_cmd.update(consumed=selected,call_tile=resolved_call_tile)
                if mjai_type in ("kan", "ankan", "kakan") or matched_op.get("type") in (4, 5, 6):
                    c_idx = max(0, min(len(LOCATION["candidates_kan"]) - 1, int((-(len(combos) / 2) + cand_pos + 0.5) * 2 + 3)))
                    commands.append(
                        _make_cmd(
                            mjai_type=mjai_type,
                            coord_16x9=LOCATION["candidates_kan"][c_idx],
                            slot_label=f"candidates_kan[{c_idx}]",
                            delay_sec=0.60,
                            hand_coords=h_coords,
                            table_coord=t_coord,
                            call_tile=resolved_call_tile,
                        )
                    )
                else:
                    c_idx = max(0, min(len(LOCATION["candidates"]) - 1, int((-(len(combos) / 2) + cand_pos + 0.5) * 2 + 5)))
                    commands.append(
                        _make_cmd(
                            mjai_type=mjai_type,
                            coord_16x9=LOCATION["candidates"][c_idx],
                            slot_label=f"candidates[{c_idx}]",
                            delay_sec=0.60,
                            hand_coords=h_coords,
                            table_coord=t_coord,
                            call_tile=resolved_call_tile,
                        )
                    )

    # 立直后若上下文带了宣言牌，追加切牌点击指令（等待立直状态切换动画完成后再点击切牌）
    riichi_tile = ctx.get("riichi_discard_tile") or mjai_cmd.get("pai")
    if mjai_type == "reach" and riichi_tile and (tehai_13 or tsumo != "?"):
        coord, label = _find_tile_coord(str(riichi_tile))
        commands.append(_make_cmd("dahai", coord, f"riichi_{label}", delay_sec=0.70, autohu=True))

    return mjai_cmd, commands


# ---------------------------------------------------------------- 标准执行后端

class MajsoulExecutor(BaseExecutor):
    """挂载 MajsoulBridge + Action + InteractionLayerBridge 的坐标执行后端。"""

    name = "majsoul"

    def __init__(
        self,
        bridge: Optional[MajsoulBridge] = None,
        action_helper: Optional[Action] = None,
        interaction: Optional[InteractionLayerBridge] = None,
        simulate_human_delay: bool = False,
        target_layer: str = "click_queue",
        enable_os_input: bool = False,
    ) -> None:
        self.bridge = bridge or MajsoulBridge(use_internal_bot=False)
        self.action_helper = action_helper or Action()
        self.interaction = interaction or InteractionLayerBridge(
            target_layer=target_layer,
            sync_mhm_click_list=True,
            enable_os_input=enable_os_input,
        )
        self.simulate_human_delay = simulate_human_delay
        self.state = ClientBridgeState(
            bridge_ready=True,
            interaction_target=self.interaction.target_layer,
        )
        self._lock = threading.RLock()

    def attach_playwright_page(
        self, page: Any, width: Optional[int] = None, height: Optional[int] = None
    ) -> None:
        self.interaction.attach_playwright_page(page, width=width, height=height)
        self.state.interaction_target = self.interaction.target_layer

    def set_interaction_target(self, target_layer: str, enable_os_input: Optional[bool] = None) -> str:
        res = self.interaction.set_target_layer(target_layer, enable_os_input=enable_os_input)
        self.state.interaction_target = res
        return res

    def execute_action_key(
        self,
        action_key: str,
        hand_tiles: Sequence[str],
        tsumohai: Optional[str] = None,
        seat: int = 0,
        available_actions: Optional[Sequence[str]] = None,
        state_engine: Optional[MJAIEventStateEngine] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> ExecutionResult:
        """统一执行入口：支持 DecisionResult 与 Consumer action_key 两种来源。"""
        t0 = time.perf_counter()
        aid = str(uuid.uuid4())[:12]
        ctx = dict(context or {})

        if available_actions and action_key not in available_actions:
            return ExecutionResult(
                action_id=aid,
                action=action_key,
                status=ExecutionStatus.REJECTED_ILLEGAL,
                executor_name=self.name,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                confirmed=False,
                state_synced=False,
                error=f"Illegal action '{action_key}'",
            )

        norm_key = _normalize_consumer_action_key(action_key)
        if norm_key.startswith("discard:"):
            tile = norm_key.split(":", 1)[1]
            hand_list = [str(t) for t in hand_tiles]
            if hand_list and "?" not in hand_list and tile not in hand_list and tile != tsumohai:
                return ExecutionResult(
                    action_id=aid,
                    action=action_key,
                    status=ExecutionStatus.REJECTED_ILLEGAL,
                    executor_name=self.name,
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    confirmed=False,
                    state_synced=False,
                    error=f"Discard tile '{tile}' not present in hero hand {hand_list}",
                )

        try:
            op_list = ctx.get("operation_list")
            if op_list is None and isinstance(self.bridge.operation, dict):
                op_list = self.bridge.operation.get("operation_list")

            is_new_round = bool(ctx.get("is_new_round", False))
            mjai_cmd, coord_cmds = decision_to_coordinate_commands(
                action_str=action_key,
                hand_tiles=hand_tiles,
                tsumohai=tsumohai,
                seat=seat,
                operation_list=op_list,
                state_engine=state_engine,
                action_helper=self.action_helper,
                is_new_round=is_new_round,
                context=ctx,
            )

            recommended_delay = float(self.action_helper.action_delay(mjai_cmd, False) or 0.0)
            if self.simulate_human_delay and recommended_delay > 0:
                time.sleep(recommended_delay)

            dispatched = self.interaction.dispatch_commands(coord_cmds)
            all_ok = bool(dispatched) and all(c.confirmed for c in dispatched)
            first_err = next((c.error for c in dispatched if c.error), None)

            with self._lock:
                self.state.bridge_ready = True
                self.state.seat = seat
                self.state.is_3p = self.bridge.is_3p
                self.state.interaction_target = self.interaction.target_layer
                self.state.last_mjai_event = mjai_cmd
                if dispatched:
                    self.state.actions_dispatched += 1
                    self.state.last_coordinate_command = dispatched[-1].to_dict()
                if all_ok:
                    self.state.commands_confirmed += len(dispatched)
                else:
                    self.state.commands_failed += sum(1 for c in dispatched if not c.confirmed)
                    if first_err:
                        self.state.errors.append(first_err)

            return ExecutionResult(
                action_id=aid,
                action=action_key,
                status=ExecutionStatus.CONFIRMED if all_ok else ExecutionStatus.FAILED,
                executor_name=self.name,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                confirmed=all_ok,
                state_synced=True,
                error=first_err,
                metadata={
                    "mjai_command": mjai_cmd,
                    "call_tile": mjai_cmd.get("call_tile"),
                    "coordinate_commands": [c.to_dict() for c in dispatched],
                    "interaction_target": self.interaction.target_layer,
                    "recommended_delay_sec": round(recommended_delay, 3),
                    "bridge_mounted": True,
                    "context": ctx,
                },
            )
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            with self._lock:
                self.state.commands_failed += 1
                self.state.errors.append(err)
            return ExecutionResult(
                action_id=aid,
                action=action_key,
                status=ExecutionStatus.FAILED,
                executor_name=self.name,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                confirmed=False,
                state_synced=False,
                error=err,
            )

    def execute(
        self,
        decision: DecisionResult,
        state_engine: Optional[MJAIEventStateEngine] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> ExecutionResult:
        ctx = dict(context or {})
        snap = ctx.get("decision_state_snapshot")
        if isinstance(snap, dict) and snap.get("hero_hand") is not None:
            seat = int(snap.get("hero_seat", state_engine.hero_seat if state_engine else 0))
            hand_tiles = list(snap.get("hero_hand") or [])
            tsumohai = snap.get("hero_tsumohai")
            eff_state_engine = None
        elif state_engine is not None:
            seat = state_engine.hero_seat
            hand_tiles = list(state_engine.hands[seat])
            tsumohai = state_engine.tsumohai[seat]
            eff_state_engine = state_engine
        else:
            seat = int(decision.model_status.get("seat", self.bridge.seat or 0))
            hand_tiles = list(self.bridge.my_tehais)
            tsumohai = self.bridge.my_tsumohai
            eff_state_engine = None

        ctx.setdefault("strategy", decision.strategy_name)
        if getattr(decision, "call_tile", None):
            ctx.setdefault("call_tile", decision.call_tile)
            if isinstance(decision.call_tile, dict) and decision.call_tile.get("hand_tiles"):
                ctx.setdefault("consumed", list(decision.call_tile["hand_tiles"]))
        return self.execute_action_key(
            action_key=decision.best_action,
            hand_tiles=hand_tiles,
            tsumohai=tsumohai,
            seat=seat,
            available_actions=decision.available_actions,
            state_engine=eff_state_engine,
            context=ctx,
        )

    def get_status(self) -> Dict[str, Any]:
        win = get_game_window_info()
        with self._lock:
            self.state.game_pid = win.get("pid")
            self.state.game_window_title = win.get("title", "")
            self.state.interaction_target = self.interaction.target_layer
            state_dict = self.state.to_dict()
        return {
            "executor": self.name,
            "bridge_mounted": True,
            "bridge_seat": self.bridge.seat,
            "bridge_is_3p": self.bridge.is_3p,
            "state": state_dict,
            "interaction": self.interaction.get_stats(),
            "recent_commands": self.interaction.get_history(limit=12),
        }


MajsoulExecutionBackend = MajsoulExecutor


# ---------------------------------------------------------------- 1280x720 视口坐标映射与实客户端执行器

BASE_VIEWPORT_SIZE: Tuple[int, int] = (1280, 720)
BASE_16X9_SCALE: float = 80.0  # 1280 / 16 == 720 / 9

# 副露 / 碰杠和按钮固定位置（基于 1280x720 视口，对齐 LOCATION["actions"]）
FIXED_BUTTON_COORDS_720P: Dict[str, Tuple[float, float]] = {
    "none": (870.0, 560.0),
    "pass": (870.0, 560.0),
    "hora": (691.0, 560.0),
    "zimo": (691.0, 560.0),
    "ron": (691.0, 560.0),
    "reach": (691.0, 560.0),
    "riichi": (691.0, 560.0),
    "pon": (512.0, 560.0),
    "chi": (512.0, 560.0),
    "chi_low": (512.0, 560.0),
    "chi_mid": (512.0, 560.0),
    "chi_high": (512.0, 560.0),
    "kan": (691.0, 560.0),
    "daiminkan": (691.0, 560.0),
    "ankan": (691.0, 560.0),
    "kakan": (691.0, 560.0),
    "ryukyoku": (691.0, 472.0),
    "nukidora": (691.0, 472.0),
    # 挂机 / 掉线重连 / 系统确认弹窗“是 / 确定”位置 (1280x720)
    "afk_yes": (772.0, 464.0),
    "reconnect_yes": (772.0, 464.0),
    "dialog_confirm": (640.0, 464.0),
}

MELD_SLOT_COORDS_720P: Tuple[Tuple[float, float], ...] = (
    (512.0, 560.0),
    (640.0, 560.0),
    (768.0, 560.0),
    (896.0, 560.0),
)


DEFAULT_COORD_OFFSETS_PATH = Path(__file__).resolve().parent.parent / "coord_offsets.json"
_COORD_OFFSETS_LOCK = threading.RLock()
_COORD_OFFSETS_CACHE: Optional[Tuple[str, Optional[int], Dict[str, Any]]] = None

DEFAULT_COORD_OFFSETS: Dict[str, Any] = {
    "schema": 1,
    "fit_mode": "fit_16x9",
    "borders": {"left": 0.0, "top": 0.0, "right": 0.0, "bottom": 0.0},
    "status_bar": {"offset_y": 0.0, "height": 56.0},
    "global": {"offset_x": 0.0, "offset_y": 0.0, "scale_x": 1.0, "scale_y": 1.0},
    "zones": {
        "hand": {"offset_x": 0.0, "offset_y": 0.0},
        "meld": {"offset_x": 0.0, "offset_y": 0.0},
        "button": {"offset_x": 0.0, "offset_y": 0.0},
        "river": {"offset_x": 0.0, "offset_y": 0.0},
    },
    "resolutions": {
        "2776x1511": {
            "fit_mode": "stretch",
            "offset_x": 0.0,
            "offset_y": 0.0,
            "scale_x": 1.0,
            "scale_y": 1.0,
            "borders": {"left": 0.0, "top": 0.0, "right": 0.0, "bottom": 0.0},
            "zones": {},
        },
        "1920x1080": {
            "fit_mode": "fit_16x9",
            "offset_x": 0.0,
            "offset_y": 0.0,
            "scale_x": 1.0,
            "scale_y": 1.0,
            "borders": {"left": 0.0, "top": 0.0, "right": 0.0, "bottom": 0.0},
            "zones": {},
        },
        "1280x720": {
            "fit_mode": "fit_16x9",
            "offset_x": 0.0,
            "offset_y": 0.0,
            "scale_x": 1.0,
            "scale_y": 1.0,
            "borders": {"left": 0.0, "top": 0.0, "right": 0.0, "bottom": 0.0},
            "zones": {},
        },
    },
}


def _normalize_coord_offsets(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    out = json.loads(json.dumps(DEFAULT_COORD_OFFSETS))
    if not isinstance(raw, dict):
        return out
    fm = str(raw.get("fit_mode") or out["fit_mode"]).strip().lower()
    if fm in ("fit_16x9", "stretch", "proportional"):
        out["fit_mode"] = fm
    if isinstance(raw.get("borders"), dict):
        for bk in ("left", "top", "right", "bottom"):
            if raw["borders"].get(bk) is not None:
                out["borders"][bk] = float(raw["borders"][bk])
    if isinstance(raw.get("status_bar"), dict):
        if raw["status_bar"].get("offset_y") is not None:
            out["status_bar"]["offset_y"] = float(raw["status_bar"]["offset_y"])
        if raw["status_bar"].get("height") is not None:
            out["status_bar"]["height"] = max(16.0, float(raw["status_bar"]["height"]))
    if isinstance(raw.get("global"), dict):
        for k in ("offset_x", "offset_y", "scale_x", "scale_y"):
            if raw["global"].get(k) is not None:
                out["global"][k] = float(raw["global"][k])
    if isinstance(raw.get("zones"), dict):
        for z, zd in raw["zones"].items():
            if isinstance(zd, dict):
                out["zones"][str(z)] = {
                    "offset_x": float(zd.get("offset_x") or 0.0),
                    "offset_y": float(zd.get("offset_y") or 0.0),
                }
    if isinstance(raw.get("resolutions"), dict):
        for rk, rd in raw["resolutions"].items():
            if not isinstance(rd, dict):
                continue
            rfm = str(rd.get("fit_mode") or out["fit_mode"]).strip().lower()
            if rfm not in ("fit_16x9", "stretch", "proportional"):
                rfm = out["fit_mode"]
            rzones: Dict[str, Dict[str, float]] = {}
            if isinstance(rd.get("zones"), dict):
                for zk, zvd in rd["zones"].items():
                    if isinstance(zvd, dict):
                        rzones[str(zk)] = {
                            "offset_x": float(zvd.get("offset_x") or 0.0),
                            "offset_y": float(zvd.get("offset_y") or 0.0),
                        }
            rborders = {"left": 0.0, "top": 0.0, "right": 0.0, "bottom": 0.0}
            if isinstance(rd.get("borders"), dict):
                for bk in ("left", "top", "right", "bottom"):
                    if rd["borders"].get(bk) is not None:
                        rborders[bk] = float(rd["borders"][bk])
            out["resolutions"][str(rk)] = {
                "fit_mode": rfm,
                "offset_x": float(rd.get("offset_x") or 0.0),
                "offset_y": float(rd.get("offset_y") or 0.0),
                "scale_x": float(rd.get("scale_x") if rd.get("scale_x") is not None else 1.0),
                "scale_y": float(rd.get("scale_y") if rd.get("scale_y") is not None else 1.0),
                "borders": rborders,
                "zones": rzones,
            }
    return out


def load_coord_offsets(path: Optional[Path] = None) -> Dict[str, Any]:
    global _COORD_OFFSETS_CACHE
    target = Path(path) if path is not None else DEFAULT_COORD_OFFSETS_PATH
    with _COORD_OFFSETS_LOCK:
        cached = _COORD_OFFSETS_CACHE
        if cached is not None and cached[0] != str(target):
            cached = None
        try:
            try:
                stamp = target.stat().st_mtime_ns
            except FileNotFoundError:
                cfg = _normalize_coord_offsets(None)
                try:
                    atomic_text(target, json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", create_only=True)
                except FileExistsError:
                    if not target.is_file():
                        raise
                stamp = target.stat().st_mtime_ns
            if cached is not None and stamp == cached[1]:
                return json.loads(json.dumps(cached[2]))
            parsed = json.loads(target.read_text(encoding="utf-8-sig"))
            if not isinstance(parsed, dict):
                raise ValueError("Expected coordinate settings")
            cfg = _normalize_coord_offsets(parsed)
            json.dumps(cfg, allow_nan=False)
        except (OSError, ValueError, TypeError, OverflowError, AttributeError) as exc:
            faults.record("window.calibration_read", exc)
            return json.loads(json.dumps(cached[2])) if cached else _normalize_coord_offsets(None)
        faults.recovered("window.calibration_read")
        _COORD_OFFSETS_CACHE = (str(target), stamp, cfg)
        return json.loads(json.dumps(cfg))


def save_coord_offsets(cfg: Dict[str, Any], path: Optional[Path] = None) -> Dict[str, Any]:
    global _COORD_OFFSETS_CACHE
    target = Path(path) if path is not None else DEFAULT_COORD_OFFSETS_PATH
    normalized = _normalize_coord_offsets(cfg)
    with _COORD_OFFSETS_LOCK:
        atomic_text(target, json.dumps(normalized, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
        _COORD_OFFSETS_CACHE = (str(target), target.stat().st_mtime_ns, normalized)
    return normalized


def _resolve_coord_adjustment(
    cw: float,
    ch: float,
    zone: str = "direct",
    offset_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    cfg = _normalize_coord_offsets(offset_config) if offset_config is not None else load_coord_offsets()
    res_key = f"{int(round(cw))}x{int(round(ch))}"
    g = cfg.get("global", {})
    z = cfg.get("zones", {}).get(zone, {})
    r = cfg.get("resolutions", {}).get(res_key, {})
    rz = (r.get("zones") or {}).get(zone, {}) if isinstance(r, dict) else {}
    fit_mode = str(r.get("fit_mode") or cfg.get("fit_mode") or "fit_16x9").strip().lower()
    if fit_mode not in ("fit_16x9", "stretch", "proportional"):
        fit_mode = "fit_16x9"
    ox = float(g.get("offset_x") or 0.0) + float(z.get("offset_x") or 0.0) + float(r.get("offset_x") or 0.0) + float(rz.get("offset_x") or 0.0)
    oy = float(g.get("offset_y") or 0.0) + float(z.get("offset_y") or 0.0) + float(r.get("offset_y") or 0.0) + float(rz.get("offset_y") or 0.0)
    sx = float(g.get("scale_x") if g.get("scale_x") is not None else 1.0) * float(r.get("scale_x") if r.get("scale_x") is not None else 1.0)
    sy = float(g.get("scale_y") if g.get("scale_y") is not None else 1.0) * float(r.get("scale_y") if r.get("scale_y") is not None else 1.0)
    gb = cfg.get("borders", {})
    rb = r.get("borders", {}) if isinstance(r, dict) else {}
    borders = {
        bk: round(float(gb.get(bk) or 0.0) + float(rb.get(bk) or 0.0), 3)
        for bk in ("left", "top", "right", "bottom")
    }
    sb = cfg.get("status_bar", {})
    return {
        "resolution": res_key,
        "fit_mode": fit_mode,
        "offset_x": round(ox, 3),
        "offset_y": round(oy, 3),
        "scale_x": round(sx, 6),
        "scale_y": round(sy, 6),
        "borders": borders,
        "status_bar": {
            "offset_y": round(float(sb.get("offset_y") or 0.0), 3),
            "height": round(float(sb.get("height") or 56.0), 3),
        },
    }


def compute_window_regions(
    window_info: Optional[Dict[str, Any]] = None,
    offset_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compute borders, title/status bar, hand zone, and meld zone rectangles in screen coordinates."""
    win = enrich_window_info(window_info)
    crect = win.get("client_rect")
    wrect = win.get("window_rect")
    if not (isinstance(crect, (list, tuple)) and len(crect) == 4):
        return {"detected": False}
    cx, cy, cw, ch = [float(v) for v in crect]
    adj = _resolve_coord_adjustment(cw, ch, zone="direct", offset_config=offset_config)
    b = adj["borders"]
    eff_x = cx + b["left"]
    eff_y = cy + b["top"]
    eff_w = max(1.0, cw - b["left"] - b["right"])
    eff_h = max(1.0, ch - b["top"] - b["bottom"])

    measured_borders = win.get("borders")
    if measured_borders is None and isinstance(wrect, (list, tuple)) and len(wrect) == 4:
        wx, wy, ww, wh = [float(v) for v in wrect]
        measured_borders = {
            "left": max(0, int(round(cx - wx))),
            "top": max(0, int(round(cy - wy))),
            "right": max(0, int(round((wx + ww) - (cx + cw)))),
            "bottom": max(0, int(round((wy + wh) - (cy + ch)))),
        }

    def _rect(vx1: float, vy1: float, vx2: float, vy2: float, zone: str) -> List[int]:
        p1 = _viewport_xy_to_window(vx1, vy1, window_info=win, zone=zone, offset_config=offset_config)["screen_xy"]
        p2 = _viewport_xy_to_window(vx2, vy2, window_info=win, zone=zone, offset_config=offset_config)["screen_xy"]
        if not (p1 and p2):
            return [0, 0, 0, 0]
        return [int(p1[0]), int(p1[1]), max(1, int(p2[0] - p1[0])), max(1, int(p2[1] - p1[1]))]

    sb_cfg = adj["status_bar"]
    sb_y1 = sb_cfg["offset_y"]
    sb_y2 = sb_y1 + sb_cfg["height"]
    return {
        "detected": True,
        "resolution": f"{int(round(cw))}x{int(round(ch))}",
        "measured_borders": measured_borders,
        "configured_border_insets": b,
        "effective_client_rect": [int(round(eff_x)), int(round(eff_y)), int(round(eff_w)), int(round(eff_h))],
        "status_bar_rect": _rect(0.0, sb_y1, 1280.0, sb_y2, "direct"),
        "hand_zone_rect": _rect(140.0, 620.0, 1080.0, 700.0, "hand"),
        "meld_zone_rect": _rect(180.0, 520.0, 1100.0, 595.0, "meld"),
    }


def _viewport_xy_to_window(
    vx: float,
    vy: float,
    window_info: Optional[Dict[str, Any]] = None,
    *,
    zone: str = "direct",
    offset_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Map 1280x720 viewport coordinates into both client_xy and physical screen_xy."""
    win = enrich_window_info(window_info)
    crect = win.get("client_rect")
    if isinstance(crect, (list, tuple)) and len(crect) == 4:
        cx, cy, cw, ch = [float(v) for v in crect]
        if cw > 0 and ch > 0:
            adj = _resolve_coord_adjustment(cw, ch, zone=zone, offset_config=offset_config)
            b = adj["borders"]
            eff_cw = max(1.0, cw - b["left"] - b["right"])
            eff_ch = max(1.0, ch - b["top"] - b["bottom"])
            fit_mode = adj["fit_mode"]
            if fit_mode in ("stretch", "proportional"):
                base_w = eff_cw
                base_h = eff_ch
                rel_x = b["left"] + (float(vx) / 1280.0) * eff_cw
                rel_y = b["top"] + (float(vy) / 720.0) * eff_ch
            else:
                fit_w = min(eff_cw, eff_ch * 16.0 / 9.0)
                fit_h = fit_w * 9.0 / 16.0
                base_w = fit_w
                base_h = fit_h
                ox_rel = b["left"] + (eff_cw - fit_w) / 2.0
                oy_rel = b["top"] + (eff_ch - fit_h) / 2.0
                rel_x = ox_rel + (float(vx) / 1280.0) * fit_w
                rel_y = oy_rel + (float(vy) / 720.0) * fit_h
            rel_x = rel_x * adj["scale_x"] + adj["offset_x"]
            rel_y = rel_y * adj["scale_y"] + adj["offset_y"]
            client_x = max(0, min(int(round(cw)) - 1, int(round(rel_x))))
            client_y = max(0, min(int(round(ch)) - 1, int(round(rel_y))))
            sx = int(round(cx + rel_x))
            sy = int(round(cy + rel_y))
            return {
                "screen_xy": (sx, sy),
                "client_xy": (client_x, client_y),
                "viewport": (int(round(base_w)), int(round(base_h))),
                "window_size": (int(round(cw)), int(round(ch))),
                "scale": base_w / 16.0,
                "applied_offset": adj,
            }
    return {
        "screen_xy": None,
        "client_xy": None,
        "viewport": BASE_VIEWPORT_SIZE,
        "window_size": None,
        "scale": BASE_16X9_SCALE,
        "applied_offset": _resolve_coord_adjustment(1280, 720, zone=zone, offset_config=offset_config),
    }


def _viewport_xy_to_screen(
    vx: float,
    vy: float,
    window_info: Optional[Dict[str, Any]] = None,
    *,
    zone: str = "direct",
    offset_config: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[Tuple[int, int]], Tuple[int, int], float]:
    """Map 1280x720 viewport coordinates to physical screen coordinates if window client_rect is available."""
    res = _viewport_xy_to_window(vx, vy, window_info=window_info, zone=zone, offset_config=offset_config)
    return res["screen_xy"], res["viewport"], res["scale"]


def coordinate_mapper(
    action: Dict[str, Any],
    bridge: Optional[MajsoulBridge] = None,
    action_helper: Optional[Action] = None,
    window_info: Optional[Dict[str, Any]] = None,
    offset_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Map an MJAI / Mortal decision dict into 1280x720 viewport & Win32 screen pixel coordinates.

    Regions on 1280x720 viewport:
      - Hand tiles (`dahai` / `discard` / `zone=hand`): y=669.0 (within 620-680), x evenly spaced across hand bar
      - Meld / call zone (`zone=meld` / `furo`): y=560.0 (within 540-580)
      - Call / Pon / Kan / Hora buttons: fixed positions in `FIXED_BUTTON_COORDS_720P` (or `operation_list` slot)
      - Discard river (`zone=river`): seat-relative coordinates from `TABLE_DISCARD_COORDS`
    """
    if not isinstance(action, dict):
        raise ValueError("action must be a dict")

    win = enrich_window_info(window_info if window_info is not None else detect_game_window())
    helper = action_helper or Action()

    raw_type = str(
        action.get("type")
        or action.get("mjai_type")
        or action.get("action_key")
        or action.get("action")
        or action.get("best_action")
        or ""
    ).strip()
    zone_hint = str(action.get("zone") or action.get("area") or "").strip().lower()

    vx: Optional[float] = None
    vy: Optional[float] = None
    zone = "direct"
    slot_label = ""
    secondary_commands: List[Dict[str, Any]] = []
    norm_type = _normalize_consumer_action_key(raw_type) if raw_type else ""

    # 1. Explicit coordinates (direct screen/viewport/16x9 testing)
    if isinstance(action.get("coord_16x9"), (list, tuple)) and len(action["coord_16x9"]) == 2:
        x16, y16 = float(action["coord_16x9"][0]), float(action["coord_16x9"][1])
        vx, vy = x16 * BASE_16X9_SCALE, y16 * BASE_16X9_SCALE
        slot_label = "coord_16x9"
    elif isinstance(action.get("pixel_xy"), dict) and "x" in action["pixel_xy"] and "y" in action["pixel_xy"]:
        vx, vy = float(action["pixel_xy"]["x"]), float(action["pixel_xy"]["y"])
        slot_label = "pixel_xy"
    elif "x" in action and "y" in action and action["x"] is not None and action["y"] is not None:
        vx, vy = float(action["x"]), float(action["y"])
        slot_label = "direct_xy"

    # 2. Explicit zone mapping (hand / meld / button / river)
    elif zone_hint == "hand":
        zone = "hand"
        count = max(1, min(14, int(action.get("hand_count") or 13)))
        idx = int(action.get("tile_index") if action.get("tile_index") is not None else (action.get("index") or 0))
        idx = max(0, min(count, idx))
        if idx < len(LOCATION["tiles"]):
            c16 = LOCATION["tiles"][idx]
            vx, vy = float(c16[0]) * BASE_16X9_SCALE, float(c16[1]) * BASE_16X9_SCALE
        else:
            vx = 178.5 + (idx / max(1, count - 1)) * (937.5 - 178.5)
            vy = 669.0
        slot_label = f"hand[{idx}]"

    elif zone_hint in ("meld", "furo"):
        zone = "meld"
        slot = max(0, min(len(MELD_SLOT_COORDS_720P) - 1, int(action.get("slot") if action.get("slot") is not None else (action.get("index") or 0))))
        vx, vy = MELD_SLOT_COORDS_720P[slot]
        slot_label = f"meld[{slot}]"

    elif zone_hint in ("button", "dialog"):
        zone = "button"
        btn = _normalize_consumer_action_key(str(action.get("button") or raw_type or "pass")).lower()
        if not raw_type:
            norm_type = btn
        vx, vy = FIXED_BUTTON_COORDS_720P.get(btn, FIXED_BUTTON_COORDS_720P["pass"])
        slot_label = f"{zone_hint}[{btn}]"

    elif zone_hint == "river":
        zone = "river"
        seat = int(action.get("seat") if action.get("seat") is not None else (bridge.seat if bridge else 0))
        target_seat = int(action.get("target_seat") if action.get("target_seat") is not None else seat)
        rel_seat = (target_seat - seat) % 4
        c16 = TABLE_DISCARD_COORDS.get(rel_seat, TABLE_DISCARD_COORDS[0])
        vx, vy = float(c16[0]) * BASE_16X9_SCALE, float(c16[1]) * BASE_16X9_SCALE
        slot_label = f"river[{rel_seat}]"

    # 3. MJAI / Mortal decision payload
    else:
        seat = int(action.get("actor") if action.get("actor") is not None else (action.get("seat") if action.get("seat") is not None else (bridge.seat if bridge else 0)))
        hand_tiles = list(action.get("hand_tiles") or (bridge.my_tehais if bridge else []))
        tsumohai = action.get("tsumohai") if action.get("tsumohai") is not None else (bridge.my_tsumohai if bridge else None)
        ops = action.get("operation_list")
        if ops is None and bridge is not None and isinstance(bridge.operation, dict):
            ops = bridge.operation.get("operation_list")

        pai = action.get("pai") or action.get("tile")
        if norm_type.startswith("discard:"):
            requested = norm_type.split(":", 1)[1]
            if pai and pai != requested:
                raise ValueError("Conflicting discard tile")
            pai = requested
            norm_type = "dahai"
        elif norm_type in ("dahai", "discard"):
            norm_type = "dahai"

        if action.get("_post_call"): tsumohai="?"
        is_new_round_hint = bool(action.get("is_new_round", False))

        if norm_type == "dahai":
            zone = "hand"
            if action.get("tile_index") is not None or action.get("index") is not None:
                idx = max(0, min(13, int(action.get("tile_index") if action.get("tile_index") is not None else action["index"])))
                c16 = LOCATION["tiles"][idx]
                vx, vy = float(c16[0]) * BASE_16X9_SCALE, float(c16[1]) * BASE_16X9_SCALE
                slot_label = f"hand[{idx}]"
            else:
                pai_str = str(pai or "")
                mapped_via_cmd = False
                if pai_str and hand_tiles and "?" not in hand_tiles:
                    try:
                        _, cmds = decision_to_coordinate_commands(
                            action_str=f"discard:{pai_str}",
                            hand_tiles=hand_tiles,
                            tsumohai=tsumohai,
                            seat=seat,
                            operation_list=ops,
                            action_helper=helper,
                            is_new_round=is_new_round_hint,
                        )
                        if cmds:
                            vx = float(cmds[0].coord_16x9[0]) * BASE_16X9_SCALE
                            vy = float(cmds[0].coord_16x9[1]) * BASE_16X9_SCALE
                            slot_label = cmds[0].slot_label
                            mapped_via_cmd = True
                    except ValueError:
                        mapped_via_cmd = False
                if not mapped_via_cmd and pai_str:
                    raise ValueError(f"Missing exact discard tile {pai_str}")
                if not mapped_via_cmd:
                    rank = _PAI_RANK.get(pai_str, 6)
                    slot_idx = max(0, min(12, int(round((rank / max(1, len(_PAI_RANK) - 2)) * 12))))
                    c16 = LOCATION["tiles"][slot_idx]
                    vx, vy = float(c16[0]) * BASE_16X9_SCALE, float(c16[1]) * BASE_16X9_SCALE
                    slot_label = f"hand_est[{slot_idx}:{pai_str or '?'}]"
        else:
            btn_key = norm_type.lower() if norm_type else "pass"
            if btn_key not in FIXED_BUTTON_COORDS_720P and not ops:
                raise ValueError(f"Unsupported action for coordinate_mapper: '{raw_type or action}'")
            zone = "meld" if btn_key in ("chi", "chi_low", "chi_mid", "chi_high", "pon", "kan", "daiminkan", "ankan", "kakan") else "button"
            mapped_cmds: List[CoordinateCommand] = []
            try:
                _, mapped_cmds = decision_to_coordinate_commands(
                    action_str=btn_key,
                    hand_tiles=hand_tiles,
                    tsumohai=tsumohai,
                    seat=seat,
                    operation_list=ops,
                    action_helper=helper,
                    is_new_round=is_new_round_hint,
                    context={
                        "consumed": action.get("consumed"),
                        "call_tile": action.get("call_tile"),
                        "decision_state_snapshot": (
                            {"last_event": action.get("last_event")}
                            if isinstance(action.get("last_event"), dict)
                            else None
                        ),
                    },
                )
            except Exception:
                if btn_key in ("chi","chi_low","chi_mid","chi_high","pon","kan","ankan","kakan","daiminkan"): raise
                mapped_cmds = []

            if mapped_cmds and ops:
                if any(c.slot_label.startswith("candidates") and not (c.call_tile or {}).get("resolved") for c in mapped_cmds):
                    raise ValueError("Unresolved meld candidate")
                if mapped_cmds[0].mjai_type in ("daiminkan", "kakan", "ankan", "zimo"):
                    norm_type = mapped_cmds[0].mjai_type
                vx = float(mapped_cmds[0].coord_16x9[0]) * BASE_16X9_SCALE
                vy = float(mapped_cmds[0].coord_16x9[1]) * BASE_16X9_SCALE
                slot_label = f"{mapped_cmds[0].slot_label}{'_fb' if mapped_cmds[0].fallback_slot else ''}"
                for extra_cmd in mapped_cmds[1:]:
                    ex_vx = max(0.0, min(1280.0, float(extra_cmd.coord_16x9[0]) * BASE_16X9_SCALE))
                    ex_vy = max(0.0, min(720.0, float(extra_cmd.coord_16x9[1]) * BASE_16X9_SCALE))
                    ex_mapped = _viewport_xy_to_window(ex_vx, ex_vy, window_info=win, zone=zone, offset_config=offset_config)
                    ex_screen = ex_mapped["screen_xy"]
                    ex_client = ex_mapped["client_xy"]
                    secondary_commands.append(
                        {
                            "mjai_type": extra_cmd.mjai_type,
                            "slot_label": extra_cmd.slot_label,
                            "choice": extra_cmd.call_tile,
                            "delay_sec": float(extra_cmd.delay_sec or 0.55),
                            "viewport_xy": {"x": round(ex_vx, 2), "y": round(ex_vy, 2)},
                            "coord_16x9": [round(extra_cmd.coord_16x9[0], 6), round(extra_cmd.coord_16x9[1], 6)],
                            "screen_xy": list(ex_screen) if ex_screen is not None else None,
                            "client_xy": list(ex_client) if ex_client is not None else None,
                        }
                    )
            elif ops:
                slot_idx, used_fb, _, _ = _resolve_action_button_slot(btn_key, ops)
                c16 = LOCATION["actions"][slot_idx]
                vx, vy = float(c16[0]) * BASE_16X9_SCALE, float(c16[1]) * BASE_16X9_SCALE
                slot_label = f"actions[{slot_idx}]{'_fb' if used_fb else ''}"
            else:
                vx, vy = FIXED_BUTTON_COORDS_720P.get(btn_key, FIXED_BUTTON_COORDS_720P["pass"])
                slot_label = f"fixed_button[{btn_key}]"

    vx_clamped = max(0.0, min(1280.0, float(vx if vx is not None else 640.0)))
    vy_clamped = max(0.0, min(720.0, float(vy if vy is not None else 360.0)))
    c16_out = (round(vx_clamped / BASE_16X9_SCALE, 6), round(vy_clamped / BASE_16X9_SCALE, 6))
    mapped_win = _viewport_xy_to_window(vx_clamped, vy_clamped, window_info=win, zone=zone, offset_config=offset_config)
    screen_xy = mapped_win["screen_xy"]
    client_xy = mapped_win["client_xy"]
    fit_vp = mapped_win["viewport"]
    fit_scale = mapped_win["scale"]

    return {
        "action_type": norm_type or zone,
        "zone": zone,
        "slot_label": slot_label,
        "base_viewport": list(BASE_VIEWPORT_SIZE),
        "viewport": list(fit_vp),
        "window_size": list(mapped_win["window_size"]) if mapped_win["window_size"] is not None else None,
        "scale": round(fit_scale, 4),
        "viewport_xy": {"x": round(vx_clamped, 2), "y": round(vy_clamped, 2)},
        "coord_16x9": [c16_out[0], c16_out[1]],
        "screen_xy": list(screen_xy) if screen_xy is not None else None,
        "client_xy": list(client_xy) if client_xy is not None else None,
        "applied_offset": mapped_win["applied_offset"],
        "window_detected": bool(win.get("detected")),
        "window_visible": bool(win.get("visible")),
        "window_minimized": bool(win.get("minimized")),
        "window_hwnd": win.get("hwnd"),
        "window_rect_client": win.get("client_rect"),
        "window_monitor": win.get("monitor"),
        "secondary_commands": secondary_commands,
    }


class _RelocateTile(RuntimeError):
    pass

class RealClientExecutor(MajsoulExecutor):
    """实客户端执行器：优先通过 Win32 API 投递到雀魂窗口，不可用时回退至 click_queue。"""

    name = "real_client"

    def __init__(
        self,
        bridge: Optional[MajsoulBridge] = None,
        action_helper: Optional[Action] = None,
        interaction: Optional[InteractionLayerBridge] = None,
        simulate_human_delay: bool = False,
        target_layer: str = "auto",
        enable_os_input: bool = True,
        offsets_path: Optional[Path] = None,
    ) -> None:
        super().__init__(
            bridge=bridge,
            action_helper=action_helper,
            interaction=interaction,
            simulate_human_delay=simulate_human_delay,
            target_layer=target_layer,
            enable_os_input=enable_os_input,
        )
        self._dispatch_guard = threading.Lock()
        try:
            from backend.vision_cv import _glyph_bank
            _glyph_bank()
        except ImportError:
            _logger.info("Pillow 未安装，跳过可选字体字模，保留内置原生视觉模板")
        except Exception as exc:
            _logger.warning("可选字体字模加载失败，已回退原生视觉模板: %s", exc)
        self.offsets_path = Path(offsets_path) if offsets_path is not None else DEFAULT_COORD_OFFSETS_PATH
        self._last_send_result: Optional[Dict[str, Any]] = None
        self._last_window_size: Optional[Tuple[int, int]] = None
        self._window_resize_count: int = 0
        self._cv_locator: Optional[Any] = None
        self._send_stats: Dict[str, int] = {
            "total_sent": 0,
            "win32_sent": 0,
            "win32_background_sent": 0,
            "click_queue_fallback": 0,
            "send_failed": 0,
            "cv_grounded": 0,
        }

    def _get_cv_locator(self) -> Optional[Any]:
        if self._cv_locator is not None:
            return self._cv_locator
        try:
            from backend.screen_vision import _get_shared_ocr_worker
            from backend.vision_cv import InGameBoardVisionLocator

            ocr_worker = _get_shared_ocr_worker()
            self._cv_locator = InGameBoardVisionLocator(ocr_fn=ocr_worker.recognize)
            return self._cv_locator
        except Exception:
            return None

    def _capture_live_client_rgb(self, win: Dict[str, Any], action: Optional[Dict[str, Any]] = None) -> Optional[Any]:
        if isinstance(action, dict) and action.get("_debug_client_rgb") is not None:
            return action["_debug_client_rgb"]
        if bool(win.get("minimized")) or not win.get("hwnd"):
            return None
        try:
            from backend.screen_vision import capture_window_client_rgb_detail
            try:
                return self._capture_native_rgb(win)
            except Exception:
                _logger.debug("Fast capture unavailable",exc_info=True)
            det = capture_window_client_rgb_detail(win)
            return det[2].get("raw_client_rgb") if det else None
        except Exception:
            _logger.exception("Client capture failed")
            return None

    def _capture_native_rgb(self,win):
        if os.name=="nt":
            from backend.screen_vision import _capture_client_rgb_ctypes_gdi
            hwnd=int(win["hwnd"])
            _,_,w,h=win["client_rect"]
            raw = _capture_client_rgb_ctypes_gdi(hwnd, int(w), int(h))
            if raw is not None:
                return raw
        raise RuntimeError("Blank native capture")

    VISUAL_THRESHOLD = 0.85
    BUTTON_PROFILE = os.getenv("RIICHI_BUTTON_PROFILE","auto").lower()
    FRAME_TTL = 0.200

    def _cv_ground_target(
        self,
        *,
        action_type: str,
        slot_label: str,
        action: Dict[str, Any],
        win: Dict[str, Any],
        client_rgb: Optional[Any],
    ) -> Optional[Dict[str, Any]]:
        from backend.vision_cv import verify_action_roi
        rejected = dict(verification_status="rejected", reason="invalid_frame")
        rect = win.get("client_rect")
        if client_rgb is None or not rect or len(rect)!=4 or client_rgb.shape[:2]!=(rect[3],rect[2]):
            return rejected
        if not 0.5 <= self.VISUAL_THRESHOLD <= 1:
            raise ValueError("Invalid VISUAL_THRESHOLD")
        try:
            from backend.vision_cv import return_dialog
            modal = return_dialog(client_rgb)
            if action_type.lower()=="afk_yes":
                if not modal:
                    return dict(verification_status="rejected",reason="return_dialog_absent")
                x,y=modal["client_xy"]
                modal.update(screen_xy=(rect[0]+x,rect[1]+y))
                return modal
            if modal:
                return dict(verification_status="rejected",reason="return_dialog_active")
            if action_type.lower() in ("reconnect_yes","dialog_confirm"):
                return dict(verification_status="rejected",reason="unverified_dialog")
            if action_type.lower() == "dahai" or slot_label.startswith(("tile[","hand[","hand_est[","new_round_tile[","riichi_tile[")) or slot_label=="tsumohai":
                if action.get("_after_riichi"):
                    prompt=verify_action_roi(client_rgb,"pass",self.VISUAL_THRESHOLD,self.BUTTON_PROFILE)
                    if prompt.get("verification_status")=="verified":
                        return dict(verification_status="rejected",reason="riichi_prompt_still_open")
                hit = self._hand_hit(action_type,slot_label,action,win,client_rgb)
                if not hit:
                    return dict(verification_status="rejected", reason="hand_unverified")
                hit.update(verification_status="verified",intent="dahai",visual_state="dahai")
            else:
                from backend.vision_cv import verify_choice, _intent
                if slot_label.startswith("candidates"):
                    hit=verify_choice(client_rgb,action_type,action.get("_choice"),slot_label)
                    if getattr(_input_guard,"timing",None):
                        _input_guard.timing["selector"]=dict(index=(action.get("_choice") or {}).get("candidate_index"),
                            count=(action.get("_choice") or {}).get("candidate_count"),
                            tiles=(action.get("_choice") or {}).get("hand_tiles"),
                            result=hit.get("reason","matched"),xy=hit.get("client_xy"))
                    if hit.get("cv_score",0)<self.VISUAL_THRESHOLD:
                        return dict(hit,verification_status="rejected",reason="choice_not_ready",detail=hit.get("reason"))
                else:
                    ops=action.get("operation_list") or []
                    types={str(o.get("type")) for o in ops if isinstance(o,dict)}
                    need={"chi":{"2"},"pon":{"3"},"kan":{"4","5","6"},"riichi":{"7"},"hora":{"8","9"},"north":{"11"},"ryukyoku":{"10"}}.get(_intent(action_type))
                    need={"ankan":{"4"},"daiminkan":{"5"},"kakan":{"6"}}.get(action_type,need)
                    if _intent(action_type)=="ryukyoku":
                        live=getattr(getattr(self,"bridge",None),"operation",None)
                        if isinstance(live,dict) and not any(isinstance(op,dict) and str(op.get("type"))=="10"
                                                            for op in live.get("operation_list") or []):
                            return dict(verification_status="rejected",reason="operation_changed")
                    if (types or _intent(action_type)=="ryukyoku") and need and not types.intersection(need):
                        return dict(verification_status="rejected",reason="operation_changed")
                    request=action_type
                    if _intent(action_type)=="hora" and types:
                        modes=types & {"8","9"}
                        if len(modes)!=1:
                            return dict(verification_status="rejected",reason="ambiguous_win_operation")
                        request="ron" if "9" in modes else "tsumo"
                        explicit=str(action_type).lower().split(":")[0]
                        if (explicit=="ron" and request!="ron") or (explicit in ("tsumo","zimo") and request!="tsumo"):
                            return dict(verification_status="rejected",reason="win_type_conflict")
                    hit = verify_action_roi(client_rgb,request,self.VISUAL_THRESHOLD,self.BUTTON_PROFILE)
                if hit["verification_status"]=="verified":
                    x,y = hit["client_xy"]
                    hit["screen_xy"] = (int(rect[0])+x,int(rect[1])+y)
            return hit
        except Exception:
            _logger.exception("Visual verification failed for %s",action_type)
            return dict(verification_status="rejected",reason="verification_error")

    def _hand_hit(self,action_type,slot_label,action,win,client_rgb):
        if client_rgb is None:
            return None
        crect = win.get("client_rect")
        if not (isinstance(crect, (list, tuple)) and len(crect) == 4 and float(crect[2]) > 0 and float(crect[3]) > 0):
            return None
        locator = self._get_cv_locator()
        if locator is None:
            return None
        try:
            from backend.vision_cv import detect_active_viewport_bounds

            bounds = detect_active_viewport_bounds(client_rgb)
            if bounds is not None:
                ox, oy = int(bounds[0]), int(bounds[1])
                active_rgb = client_rgb[bounds[1] : bounds[3], bounds[0] : bounds[2]]
            else:
                ox, oy = 0, 0
                active_rgb = client_rgb

            act_l = str(action_type or "").strip().lower()
            sl = str(slot_label or "").strip()
            cx_win, cy_win = float(crect[0]), float(crect[1])
            cw_win, ch_win = int(round(float(crect[2]))), int(round(float(crect[3])))

            if act_l == "dahai" or sl.startswith(("tile[", "new_round_tile[", "hand[", "hand_est[", "riichi_")) or sl == "tsumohai":
                is_tsumo_slot = ("tsumohai" in sl) or bool(action.get("is_tsumo"))
                is_new_round = ("new_round_tile" in sl) or bool(action.get("is_new_round"))
                hand_tiles = list(action.get("hand_tiles") or (self.bridge.my_tehais if self.bridge else []))
                tsumohai = action.get("tsumohai") if action.get("tsumohai") is not None else (self.bridge.my_tsumohai if self.bridge else None)
                if action.get("_post_call"):
                    tsumohai="?"
                    if len(hand_tiles) not in (2,5,8,11): return None
                if hand_tiles:
                    tehai_b, tsumo_b = canonicalize_hand_and_tsumo(hand_tiles, tsumohai)
                    base_cnt = max(1, len(tehai_b))
                    expect_tsumo = (tsumo_b != "?") or is_tsumo_slot
                else:
                    base_cnt = max(1, min(14, int(action.get("hand_count") or 13)))
                    expect_tsumo = is_tsumo_slot
                mode={"riichi":True} if action.get("_after_riichi") else {}
                blocked=_call_restrictions(action)
                if blocked and any(t.removesuffix("r") in blocked for t in tehai_b):
                    mode={"meld":True}
                from backend.skin_profiles import resolve_skin_profile
                skin_prof = resolve_skin_profile(active_rgb)
                if is_new_round:
                    eff_cnt = len(tehai_b)+int(tsumo_b!="?")
                    if eff_cnt!=14: return None
                    geom = locator.locate_hand_tiles(active_rgb, base_count=eff_cnt, has_tsumo=False, profile=skin_prof, **mode)
                else:
                    geom = locator.locate_hand_tiles(active_rgb, base_count=base_cnt, has_tsumo=expect_tsumo, profile=skin_prof, **mode)
                if geom is None or not geom.base_centers: return None
                # Do not silently trim the two tiles still visible during a chi/pon.
                confidence=geom.meld_confidence(base_cnt,active_rgb.shape[1]) if action.get("_post_call") else geom.confidence
                if getattr(_input_guard,"timing",None):
                    _input_guard.timing["hand_row"]=dict(expected=base_cnt,
                        span=round(geom.observed_span,2), pitch=round(geom.tile_pitch,2),
                        confidence=round(confidence,3), blocked=sorted(blocked),
                        skin_profile=skin_prof.profile_id)
                if confidence < self.VISUAL_THRESHOLD: return None
                if (is_new_round or action.get("_opening") or action.get("_post_call")) and not action.get("_after_riichi"):
                    from backend.vision_cv import drawn_face_ready
                    from backend.vision_cv import blocked_face_present
                    for pos,(x,y) in enumerate(geom.base_centers):
                        coords=(client_rgb,round(ox+x),round(oy+y),geom.tile_pitch,geom.band_y1-geom.band_y0)
                        if drawn_face_ready(*coords, min_ivory=skin_prof.drawn_face_ivory_min, min_half=skin_prof.drawn_face_half_min):
                            continue
                        if not (mode.get("meld") and pos<len(tehai_b) and
                                tehai_b[pos].removesuffix("r") in blocked and blocked_face_present(*coords)):
                            return None
                idx_m = re.search(r"\[(\d+)", sl)
                tile_idx = int(idx_m.group(1)) if idx_m else int(action.get("tile_index") or 0)
                if len(geom.base_centers) != (eff_cnt if is_new_round else base_cnt):
                    return None
                if is_tsumo_slot and not is_new_round:
                    if geom.tsumo_center is None:
                        return None
                    pt = geom.tsumo_center
                else:
                    if not idx_m and action.get("tile_index") is None:
                        return None
                    if not 0 <= tile_idx < len(geom.base_centers):
                        return None
                    pt = geom.base_centers[tile_idx]
                rcx, rcy = round(ox + float(pt[0])), round(oy + float(pt[1]))
                half = float(geom.tile_width) / 2
                if is_tsumo_slot and not is_new_round:
                    from backend.vision_cv import drawn_face_ready
                    if not drawn_face_ready(client_rgb,rcx,rcy,geom.tile_pitch,geom.band_y1-geom.band_y0,min_ivory=skin_prof.drawn_face_ivory_min,min_half=skin_prof.drawn_face_half_min):
                        return None
                raw=str(next((action[k] for k in ("action","action_key","type","mjai_type","best_action") if str(action.get(k,"")).startswith("discard:")),""))
                target=raw.split(":")[1] if raw.startswith("discard:") else action.get("pai") or action.get("tile")
                if action.get("_post_call") and (not target or target.removesuffix("r") in blocked):
                    return None
                if sl.startswith("hand_est["):
                    return None
                if target and hand_tiles:
                    tiles=sorted(tehai_b+([tsumo_b] if tsumo_b!="?" else []),key=cmp_to_key(_safe_compare_pai)) if is_new_round else tehai_b
                    if target in ("5p","5pr","5m","5mr","5s","5sr"):
                        all_hand_tiles = tiles + ([tsumo_b] if not is_new_round and tsumo_b != "?" else [])
                        if target not in all_hand_tiles:
                            return None
                        fv_policy = str(getattr(skin_prof, "five_variant_policy", "strict"))
                        plain5, red5 = target[:2], target[:2] + "r"
                        has_both_variants = (plain5 in all_hand_tiles) and (red5 in all_hand_tiles)
                        if has_both_variants and fv_policy in ("strict", "both_variants_with_fallback"):
                            from backend.vision_cv import five_variant
                            pool=[p for k,p in zip(tiles,geom.base_centers) if k in (plain5, red5)]
                            if not is_new_round and tsumo_b in (plain5, red5) and geom.tsumo_center is not None:
                                pool.append(geom.tsumo_center)
                            valid=[p for p in pool if five_variant(client_rgb,ox+p[0],oy+p[1],2*half,target[1])==target.endswith("r")]
                            if valid:
                                pt=min(valid,key=lambda p:abs(ox+p[0]-rcx))
                                rcx,rcy=round(ox+pt[0]),round(oy+pt[1])
                            elif fv_policy == "strict":
                                return None
                            elif (tsumo_b if is_tsumo_slot and not is_new_round else tiles[tile_idx])!=target:
                                return None
                        elif (tsumo_b if is_tsumo_slot and not is_new_round else tiles[tile_idx])!=target:
                            return None
                    elif (tsumo_b if is_tsumo_slot and not is_new_round else tiles[tile_idx])!=target:
                        return None
                if action.get("_followup") or is_new_round or action.get("_opening") or action.get("_post_call") or action.get("_after_riichi") or (expect_tsumo and geom.tsumo_center is not None and pt==geom.tsumo_center and not is_tsumo_slot):
                    from backend.vision_cv import drawn_face_ready
                    if not drawn_face_ready(client_rgb,rcx,rcy,geom.tile_pitch,geom.band_y1-geom.band_y0,min_ivory=skin_prof.drawn_face_ivory_min,min_half=skin_prof.drawn_face_half_min):
                        return None
                return {
                    "client_xy": (rcx, rcy),
                    "screen_xy": (int(round(cx_win + rcx)), int(round(cy_win + rcy))),
                    "target_bbox": (ox+pt[0]-half, oy+geom.band_y0+pt[1]-geom.hand_cy, ox+pt[0]+half, oy+geom.band_y1+pt[1]-geom.hand_cy),
                    "cv_method": geom.method,
                    "cv_score": float(confidence),
                    "hand_geom": geom.to_dict(), "tile":target,
                    "row_xy":[(round(ox+x),round(oy+y)) for x,y in geom.base_centers] if action.get("_post_call") else None,
                }

        except Exception:
            _logger.exception("Hand verification failed")
        return None

    @staticmethod
    def _check_pass_anchor(kind, anchor, hit):
        from backend.vision_cv import _intent
        if _intent(kind) != "pass":
            return
        if (not hit or hit.get("cv_method") not in ("roi_hsv_edge_hash","row_ncc","row_slot_color_i18n")
                or hit.get("visual_state") != "pass" or not anchor):
            raise RuntimeError("PASS requires an independently verified label and anchor")
        l,t,r,b = hit["target_bbox"]
        x,y = hit["client_xy"]
        # PASS is rightmost. A full button-width jump to the left can select a claim.
        if r<=l or b<=t or anchor[0]-x >= r-l or abs(anchor[1]-y) >= b-t:
            raise RuntimeError(f"PASS anchor conflict: mapped={anchor}, visual={(x,y)}, bounds={(l,t,r,b)}")

    @staticmethod
    def _same_face_after_motion(before,after,old,new):
        # Compare the face in local tile coordinates, not at the original screen point.
        import numpy as np
        def patch(im,hit):
            l,t,r,b=hit["target_bbox"]
            x,y=hit["client_xy"]
            xs=np.rint(x+np.linspace(-.36,.36,36)*(r-l)).astype(int)
            ys=np.rint(y+np.linspace(-.39,.39,52)*(b-t)).astype(int)
            if xs[0]<0 or ys[0]<0 or xs[-1]>=im.shape[1] or ys[-1]>=im.shape[0]: return None
            return im[ys[:,None],xs,:3].astype(np.float32).mean(2)
        if before is None or after is None: return False
        left,right=patch(before,old),patch(after,new)
        if left is None or right is None or min(left.mean(),right.mean())<100: return False
        if min(left.std(),right.std())<9:
            return old.get("tile")=="P" and max(left.std(),right.std())<9 and min(left.mean(),right.mean())>155
        x=left[3:-3,3:-3]
        x=x-x.mean()
        for dy in range(7):
            for dx in range(7):
                y=right[dy:dy+x.shape[0],dx:dx+x.shape[1]]
                y=y-y.mean()
                if (x*y).sum()>.85*max(1.,float(np.linalg.norm(x)*np.linalg.norm(y))): return True
        return False

    def _meld_row_survived(self,before,after,action,hit):
        """A claim removes two faces. Prove the remaining ordered row, including the target."""
        from backend.vision_cv import detect_active_viewport_bounds
        n=len(action.get("hand_tiles") or ())
        points=hit.get("row_xy") or ()
        if not action.get("_post_call") or before is None or n not in (2,5,8,11) or len(points)!=n:
            return False
        if abs(hit["hand_geom"]["observed_span"]-n)>.55: return False
        bounds=detect_active_viewport_bounds(before)
        x,y,r,b=bounds or (0,0,before.shape[1],before.shape[0])
        prev=self._get_cv_locator().locate_hand_tiles(before[y:b,x:r],base_count=n+2)
        if not prev or prev.meld_confidence(n+2,r-x)<self.VISUAL_THRESHOLD:
            return False
        def face(cx,cy,pitch,height):
            # Normalize the crop by pitch. Melds on the right may shorten the detected band.
            cy=cy-height/2+.73*pitch
            return dict(client_xy=(cx,cy),target_bbox=(cx-pitch/2,cy-.73*pitch,cx+pitch/2,cy+.73*pitch))
        old=[face(x+cx,y+cy,prev.tile_pitch,prev.band_y1-prev.band_y0) for cx,cy in prev.base_centers]
        g=hit["hand_geom"]
        tiles=sorted(action["hand_tiles"],key=cmp_to_key(_safe_compare_pai))
        j=0
        for i,(cx,cy) in enumerate(points):
            fresh=face(cx,cy,g["tile_pitch"],g["band_y1"]-g["band_y0"])
            while j<=i+2:
                if self._same_face_after_motion(before,after,dict(old[j],tile=tiles[i]),fresh):
                    j+=1
                    break
                j+=1
            else:
                return False
        return True

    def unchanged_prompt(self,action):
        """Re-ground the pending stage on two current frames, without sending input."""
        from backend.vision_cv import _intent,hand_alignment,drawn_face_ready
        target=getattr(_input_guard,"last_target",None)
        receipts=getattr(_input_guard,"receipts",())
        if not target or not receipts: return False
        snap,kind,slot,old=target
        intent=_intent(kind)
        candidate=slot.startswith("candidates")
        if intent not in ("dahai","chi","pon","kan","pass","hora","riichi","ryukyoku"): return False
        if not candidate and len(receipts)!=1: return False
        if candidate:
            choice=getattr(_input_guard,"last_choice",None)
            if not choice or not choice.get("resolved"): return False
            action=dict(action,_choice=choice)
        if intent=="dahai":
            release=receipts[-1].get("released_at")
            if not release and receipts[-1].get("mode")=="post_message" and receipts[-1].get("up"):
                release=[snap[i]+old["client_xy"][i] for i in (0,1)]
            if not release or not old.get("tile"): return False
            x,y=release[0]-snap[0],release[1]-snap[1]
            l,t,r,b=old["target_bbox"]
            inside=l<=x<=r and t<=y<=b
        win=enrich_window_info(detect_game_window())
        _input_guard.probe_reason="window_unavailable"
        if not win.get("hwnd") or win["hwnd"]!=_input_guard.last_hwnd or win.get("minimized"): return False
        ref=None
        recovered_row=None
        geometry=None
        for _ in range(2):
            latest,rgb=self._live_frame(win)
            _input_guard.probe_frame=rgb
            _input_guard.probe_reason="window_moving"
            if geometry is not None and geometry!=latest: return False
            geometry=latest
            _input_guard.probe_reason="target_unverified"
            new=self._cv_ground_target(action_type=kind,slot_label=slot,action=action,win=win,client_rgb=rgb)
            if (not new or new.get("verification_status")!="verified" or new.get("intent")!=old["intent"]
                or any(new.get(k)!=old.get(k) for k in ("glyph","tile","candidate_index","candidate_count"))):
                return False
            point=new["client_xy"]
            _input_guard.probe_reason="slot_moving"
            if ref and max(abs(i-j) for i,j in zip(ref,point))>5: return False
            ref=point
            if intent=="dahai":
                ox,oy=old["client_xy"]
                before=getattr(_input_guard,"last_hand_frame",None)
                _input_guard.probe_reason="face_changed"
                if action.get("_post_call") and action.get("hand_tiles") and new.get("row_xy") and before is not None:
                    if recovered_row is not None:
                        from backend.vision_cv import stable_hand
                        if not stable_hand(recovered_row,rgb,new): return False
                        _input_guard.probe_reason="meld_row_reacquired"
                        continue
                    if not RealClientExecutor._same_face_after_motion(before,rgb,old,new):
                        if not self._meld_row_survived(before,rgb,action,new): return False
                        recovered_row=rgb
                        continue
                if latest[2:]!=snap[2:] or abs(ox-point[0])>.18*(r-l) or abs(oy-point[1])>.12*(b-t):
                    if action.get("hand_tiles"):
                        if not RealClientExecutor._same_face_after_motion(before,rgb,old,new): return False
                        continue
                    if latest[2:]!=snap[2:]: return False
                if abs(ox-point[0])>.55*(r-l):
                    if not (action.get("_followup") or action.get("_after_riichi") or action.get("_post_call") or action.get("is_new_round") or action.get("_opening")): return False
                    if drawn_face_ready(rgb,ox,oy,r-l,b-t): return False
                elif inside:
                    before=getattr(_input_guard,"last_hand_frame",None)
                    if before is None or rgb is None or not action.get("hand_tiles"): return False
                    if not hand_alignment(before,rgb,old)[0] and not RealClientExecutor._same_face_after_motion(before,rgb,old,new):
                        return False
        return True

    def _return_dialog_closed(self):
        from backend.vision_cv import return_dialog
        win=enrich_window_info(detect_game_window())
        seen=0
        for _ in range(5):
            time.sleep(.12)
            _,rgb=self._live_frame(win)
            if rgb[::12,::12].std()<8:
                return False
            seen=0 if return_dialog(rgb) else seen+1
            if seen>=2:
                return True
        return False

    def _commit_target(self,win,action,kind,slot,previous=None):
        from backend.vision_cv import _intent, _glyph_bank
        def state():
            if kind=="afk_yes":
                return ("modal",win.get("hwnd"))
            return (repr(getattr(self.bridge,"operation",None)),
                    repr(getattr(self.bridge,"my_tehais",None)),
                    repr(getattr(self.bridge,"my_tsumohai",None)))
        before = state()
        reason = "expired"
        claim=_intent(kind) in ("chi","pon","kan","pass","riichi","hora","north","ryukyoku")
        match_opening=bool(kind=="dahai" and action.get("_match_opening"))
        settling=kind=="dahai" and (match_opening or action.get("_followup") or action.get("_opening") or action.get("_post_call") or action.get("is_new_round") or action.get("_after_riichi"))
        budget=1.65 if claim else (12.0 if match_opening else (2.1 if settling else .65))
        stable_since=None
        last_point=None
        expires=action.get("_prompt_deadline",float("inf"))
        deadline=min(time.monotonic()+budget,expires)
        attempts=25 if claim else (180 if match_opening else (25 if settling else 6))
        previous_hand=None
        for attempt in range(attempts):
            if time.monotonic()>=expires:
                if claim and previous_hand is None:
                    try:
                        _,_diag_rgb=self._live_frame(win)
                        from PIL import Image
                        folder=Path(__file__).resolve().parent.parent/"logs"/"claim_roi"
                        folder.mkdir(parents=True,exist_ok=True)
                        dh,dw=_diag_rgb.shape[:2]
                        path=folder/f"slot_{getattr(self,'_roi_counter',0)%12:02d}.png"
                        self._roi_counter=getattr(self,'_roi_counter',0)+1
                        Image.fromarray(_diag_rgb[int(.62*dh):int(.87*dh),int(.16*dw):int(.88*dw)]).save(path,compress_level=1)
                        path.with_suffix(".json").write_text(json.dumps(dict(action=kind,result=dict(verification_status="rejected",intent=_intent(kind),reason=f"deadline:{reason}"),client=[dw,dh],ts=time.time())),encoding="utf8")
                    except Exception as exc:
                        faults.record("window.diagnostic_image", exc)
                raise RuntimeError(f"Prompt deadline exceeded ({reason})")
            if state()!=before:
                raise RuntimeError("Context changed while awaiting button row")
            active=getattr(_input_guard,"active",None)
            if callable(active) and not active():
                raise RuntimeError("Decision superseded while awaiting row")
            start = time.monotonic()
            snap,rgb = self._live_frame(win)
            captured_at=time.monotonic()
            hit = self._cv_ground_target(action_type=kind,slot_label=slot,
                                        action=action,win=win,client_rgb=rgb)
            if before!=state():
                raise RuntimeError("Decision context changed")
            if kind=="dahai" and hit.get("verification_status")=="verified":
                from backend.vision_cv import stable_hand
                ready=previous_hand is not None and stable_hand(previous_hand,rgb,hit)
                if settling:
                    point=hit["client_xy"]
                    if not ready or last_point is None or max(abs(x-y) for x,y in zip(point,last_point))>3:
                        stable_since=captured_at
                    last_point=point
                    ready=ready and captured_at-stable_since>=(.38 if action.get("is_new_round") or action.get("_opening") else .20)
                previous_hand=rgb
                if not ready:
                    if attempt+1>=attempts or time.monotonic()>=deadline:
                        raise RuntimeError("Tile unconfirmed: hand still moving")
                    time.sleep(max(.012,.055-(time.monotonic()-start)))
                    continue
            reason = hit.get("reason","stale_frame")
            if claim and time.monotonic()>deadline and hit["verification_status"]=="verified":
                raise RuntimeError("Claim frame arrived after readiness deadline")
            if (kind=="dahai" and hit["verification_status"]!="verified"
                    and action.get("background_mode")=="send_input" and os.name=="nt"
                    and win.get("hwnd") and getattr(_input_guard,"timing",None)
                    and int(ctypes.windll.user32.GetForegroundWindow() or 0)!=win["hwnd"]):
                raise RuntimeError("Target lost foreground before mouse down: "+reason)
            if kind=="dahai" and hit["verification_status"]!="verified" and attempt+1<attempts and time.monotonic()<deadline:
                previous_hand=None
                time.sleep(.045)
                continue
            if kind=="dahai" and hit["verification_status"]!="verified":
                try:
                    from PIL import Image
                    folder=Path(__file__).resolve().parent.parent/"logs"
                    folder.mkdir(parents=True,exist_ok=True)
                    tag="reach" if action.get("_after_riichi") else ("call" if action.get("_post_call") else ("kan" if action.get("_followup") else "opening"))
                    if not settling:
                        tag="discard"
                    Image.fromarray(rgb[int(.72*len(rgb)):]).save(folder/f"input_last_{tag}.png",compress_level=1)
                except Exception:
                    _logger.warning("Could not save unsettled hand")
                break
            if hit["verification_status"]!="verified" and kind not in ("dahai","afk_yes"):
                if claim and reason in ("return_dialog_active","verification_error","unsupported_intent","operation_changed"):
                    raise RuntimeError("Visual verification rejected: "+reason)
                if attempt+1<attempts and time.monotonic()<deadline:
                    time.sleep(.045 if claim else .025)
                    continue
                try:
                    from PIL import Image
                    folder=Path(__file__).resolve().parent.parent/"logs"/"claim_roi"
                    folder.mkdir(parents=True,exist_ok=True)
                    h,w=rgb.shape[:2]
                    path=folder/f"slot_{getattr(self,'_roi_counter',0)%12:02d}.png"
                    self._roi_counter=getattr(self,'_roi_counter',0)+1
                    Image.fromarray(rgb[int(.62*h):int(.87*h),int(.16*w):int(.88*w)]).save(path,compress_level=1)
                    path.with_suffix(".json").write_text(json.dumps(dict(action=kind,result=hit,client=[w,h],ts=time.time())),encoding="utf8")
                except Exception:
                    _logger.warning("Claim diagnostics unavailable")
                break
            if hit["verification_status"]=="verified" and time.monotonic()-start<(.65 if kind in ("dahai","afk_yes") else self.FRAME_TTL):
                if previous and previous.get("target_bbox")==hit["target_bbox"] and previous["intent"]==hit["intent"]:
                    raise RuntimeError("Unchanged secondary target")
                if claim:
                    hit["ready_attempt"]=attempt+1
                    hit["capture_ms"]=round(1000*(captured_at-start),2)
                    hit["recognition_ms"]=round(1000*(time.monotonic()-captured_at),2)
                    hit["ready_ms"]=round(1000*(time.monotonic()-deadline+budget),2)
                    hit["capture_and_verify_ms"]=round((time.monotonic()-start)*1000,2)
                if _intent(kind)!=hit["intent"]:
                    raise RuntimeError("Strategy intent mismatch")
                self._validate_visual_hit(win,snap,hit)
                def check():
                    if state()!=before:
                        raise RuntimeError("Decision state changed before press")
                    if hit["intent"]!="dahai":
                        tick = time.monotonic()
                        latest,frame = self._live_frame(win)
                        shot_ms=round((time.monotonic()-tick)*1000)
                        fresh = self._cv_ground_target(action_type=kind,slot_label=slot,
                                    action=action,win=win,client_rgb=frame)
                        if claim:
                            hit["prepress_ms"]=round(1000*(time.monotonic()-tick),2)
                        # Hover may lift the button. Keep the original point only inside the
                        # central portion of the freshly identified same button.
                        tolerance=8 if kind=="afk_yes" else (max(6,round(.006*snap[3])) if slot.startswith("candidates") else 2)
                        if claim and fresh.get("target_bbox"):
                            l,t,r,b=fresh["target_bbox"]
                            px,py=hit["client_xy"]
                            if l+.22*(r-l)<px<r-.22*(r-l) and t+.20*(b-t)<py<b-.20*(b-t):
                                tolerance=max(2,round(.021*snap[3]))
                        same_verified_button = (
                            latest == snap
                            and fresh.get("verification_status") == "verified"
                            and fresh.get("visual_state") == hit["intent"]
                            and fresh.get("glyph") == hit.get("glyph")
                            and not (
                                hit.get("cv_method") in ("row_ncc", "row_slot_color_i18n")
                                and fresh.get("cv_method") not in ("row_ncc", "row_slot_color_i18n")
                            )
                            and time.monotonic() - tick < (.45 if kind == "afk_yes" else self.FRAME_TTL)
                        )
                        if same_verified_button and max(abs(x - y) for x, y in zip(hit["client_xy"], fresh["client_xy"])) > tolerance:
                            # Claim/hora button slid smoothly during intro animation; relocate cleanly instead of aborting!
                            raise _RelocateTile(
                                f"button shifted old={hit.get('client_xy')} new={fresh.get('client_xy')}"
                            )
                        if not same_verified_button:
                            raise RuntimeError("Pre-press frame rejected: "+fresh.get("reason","target moved or expired")+
                                f" old={hit.get('client_xy')} new={fresh.get('client_xy')} capture_ms={shot_ms} total_ms={round((time.monotonic()-tick)*1000)}")
                    else:
                        from backend.vision_cv import hand_alignment,return_dialog
                        hover_until=time.monotonic()+.32
                        for retry in range(5):
                            if retry:
                                if time.monotonic()>=hover_until: raise RuntimeError(f"Tile unconfirmed: {detail}, hover timeout")
                                time.sleep(.035)
                            tick=time.monotonic()
                            latest,frame=self._live_frame(win)
                            if latest!=snap:
                                raise RuntimeError("Window changed during hover")
                            if return_dialog(frame):
                                raise RuntimeError("Return dialog blocked hand")
                            if state()!=before:
                                raise RuntimeError("Turn changed during hover")
                            if settling:
                                fresh=self._hand_hit(kind,slot,action,win,frame)
                                if not fresh or fresh["tile"]!=hit["tile"] or abs(fresh["client_xy"][0]-hit["client_xy"][0])>max(5,(hit["target_bbox"][2]-hit["target_bbox"][0])*.18):
                                    raise RuntimeError("Tile unconfirmed: slot shifted during hover")
                            offset=[]
                            matched,detail=hand_alignment(rgb,frame,hit,offset)
                            age=time.monotonic()-tick
                            if matched and age<.25:
                                if offset and abs(offset[0])>30:
                                    x,y=hit["client_xy"]
                                    l,t,r,b=hit["target_bbox"]
                                    if not t+offset[0]+3<y<b+offset[0]-3:
                                        raise _RelocateTile(detail)
                                break
                        else:
                            try:
                                from PIL import Image
                                folder=Path(__file__).resolve().parent.parent/"logs"
                                folder.mkdir(exist_ok=True)
                                for label,arr in (("before",rgb),("hover",frame)):
                                    Image.fromarray(arr[int(.78*len(arr)):]).save(folder/("input_last_"+label+".png"))
                            except Exception:
                                _logger.warning("Could not store diagnostic hand crops")
                            raise RuntimeError(f"Tile unconfirmed: {detail}, fresh_capture_ms={age*1000:.0f}")
                    if state()!=before:
                        raise RuntimeError("Decision state changed during verification")
                    self._validate_visual_hit(win,snap,hit)
                    if time.monotonic()>=expires: raise RuntimeError("Prompt deadline exceeded before press")
                if action.get("_post_call") and getattr(_input_guard,"timing",None):
                    _input_guard.timing["verified_slot"]=dict(label=slot,xy=hit["client_xy"],tile=hit.get("tile"))
                _input_guard.last_hwnd=win.get("hwnd")
                _input_guard.last_target=(snap,kind,slot,dict(hit))
                _input_guard.last_hand_frame=rgb if hit["intent"]=="dahai" else None
                _input_guard.last_choice=action.get("_choice")
                _input_guard.hand_hover = hit["intent"]=="dahai"
                _input_guard.check = check
                return hit
            _logger.debug("Rejected %s frame %d: %s",kind,attempt,reason)
        raise RuntimeError("Visual verification rejected: "+reason)

    def get_coord_offsets(self) -> Dict[str, Any]:
        return load_coord_offsets(self.offsets_path)

    def update_coord_offsets(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        cur = self.get_coord_offsets()
        if isinstance(patch, dict):
            if "fit_mode" in patch and patch["fit_mode"] is not None:
                cur["fit_mode"] = str(patch["fit_mode"])
            if isinstance(patch.get("borders"), dict):
                cur.setdefault("borders", {}).update(patch["borders"])
            if isinstance(patch.get("status_bar"), dict):
                cur.setdefault("status_bar", {}).update(patch["status_bar"])
            if isinstance(patch.get("global"), dict):
                cur.setdefault("global", {}).update(patch["global"])
            if isinstance(patch.get("zones"), dict):
                cur.setdefault("zones", {}).update(patch["zones"])
            if isinstance(patch.get("resolutions"), dict):
                cur.setdefault("resolutions", {}).update(patch["resolutions"])
        return save_coord_offsets(cur, self.offsets_path)

    def _record_window_size_if_changed(self, win: Dict[str, Any]) -> bool:
        w = int(win.get("width") or 0)
        h = int(win.get("height") or 0)
        if w <= 0 or h <= 0:
            return False
        cur = (w, h)
        changed = False
        with self._lock:
            if self._last_window_size is not None and self._last_window_size != cur:
                changed = True
                self._window_resize_count += 1
                _logger.info(
                    "检测到游戏窗口分辨率变化: %sx%s -> %sx%s (resize_count=%s)",
                    self._last_window_size[0],
                    self._last_window_size[1],
                    cur[0],
                    cur[1],
                    self._window_resize_count,
                )
            self._last_window_size = cur
        return changed

    def coordinate_mapper(
        self,
        action: Dict[str, Any],
        window_info: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        return coordinate_mapper(
            action,
            bridge=self.bridge,
            action_helper=self.action_helper,
            window_info=window_info,
            offset_config=self.get_coord_offsets(),
        )

    @staticmethod
    def _client_snapshot(hwnd):
        import ctypes as ct
        from ctypes import wintypes as wt
        u = ct.WinDLL("user32", use_last_error=True)
        h = wt.HWND(hwnd)
        dpi = u.SetThreadDpiAwarenessContext
        dpi.restype = ct.c_void_p
        old = dpi(ct.c_void_p(-4))
        if not old:
            raise ct.WinError(ct.get_last_error())
        try:
            r, p = wt.RECT(), wt.POINT()
            if (not u.IsWindowVisible(h) or u.IsIconic(h)
                    or not u.GetClientRect(h, ct.byref(r))
                    or not u.ClientToScreen(h, ct.byref(p))
                    or min(r.right, r.bottom) <= 0):
                raise RuntimeError("client unavailable")
            return p.x, p.y, r.right, r.bottom, u.GetDpiForWindow(h)
        finally:
            dpi(ct.c_void_p(old))

    @staticmethod
    def _project(snapshot, bounds, vx, vy):
        import numpy as np
        x, y, w, h, _ = snapshot
        l, t, r, b = bounds
        if not (0 <= l < r <= w and 0 <= t < b <= h
                and 0 <= vx < 1280 and 0 <= vy < 720):
            raise ValueError("invalid viewport")
        M = np.array([[(r-l)/1280, 0, l],
                      [0, (b-t)/720, t],
                      [0, 0, 1]], dtype=float)
        a, c, _ = M @ [vx, vy, 1]
        i, j = round(float(a)), round(float(c))
        if not (l <= i < r and t <= j < b):
            raise ValueError("outside active content")
        return (i, j), (x+i, y+j)

    def _validate_visual_hit(self, win, snap, hit):
        if (not hit or hit.get("verification_status")!="verified"
                or hit.get("intent")!=hit.get("visual_state")
                or not self.VISUAL_THRESHOLD <= float(hit["cv_score"]) <= 1):
            raise RuntimeError("Missing or uncertain visual target")
        x, y = hit["client_xy"]
        l, t, r, b = hit["target_bbox"]
        sx, sy, w, h, dpi = snap
        if not (0 <= l < x < r <= w and 0 <= t < y < b <= h
                and dpi > 0 and hit["screen_xy"] == (sx+x, sy+y)):
            raise RuntimeError("Invalid hit geometry")
        if self._client_snapshot(win["hwnd"]) != snap:
            raise RuntimeError("Stale client geometry")

    def _live_frame(self, win):
        snap = self._client_snapshot(win["hwnd"])
        if tuple(win["client_rect"]) != snap[:4]:
            raise RuntimeError("Window moved before capture")
        started=time.perf_counter()
        rgb = self._capture_live_client_rgb(win)
        _input_guard.capture_ms=getattr(_input_guard,"capture_ms",0.)+1000*(time.perf_counter()-started)
        _input_guard.capture_count=getattr(_input_guard,"capture_count",0)+1
        if rgb is None or rgb.shape[:2] != (snap[3], snap[2]):
            raise RuntimeError(f"Capture mismatch: expected={snap[2:4]} actual={getattr(rgb,'shape',None)}")
        if self._client_snapshot(win["hwnd"]) != snap:
            raise RuntimeError("Window moved during capture")
        self._last_client_frame = rgb
        return snap, rgb

    def send_action(self, action: Dict[str, Any]) -> bool:
        self.interaction.require_input()
        _input_guard.receipts=[]
        _input_guard.press_time=None
        _input_guard.last_target=None
        _input_guard.last_hand_frame=None
        _input_guard.probe_frame=None
        _input_guard.last_hwnd=None
        if not self._dispatch_guard.acquire(blocking=False):
            raise RuntimeError("Another action is in flight")
        old = None
        try:
            if os.name=="nt":
                dpi = ctypes.WinDLL("user32",use_last_error=True).SetThreadDpiAwarenessContext
                dpi.restype = ctypes.c_void_p
                old = dpi(ctypes.c_void_p(-4))
                if not old:
                    raise ctypes.WinError(ctypes.get_last_error())
            if action.get("action")=="afk_yes" and not action.get("force_queue"):
                from backend.vision_cv import return_dialog
                probe=enrich_window_info(detect_game_window())
                for probe_index in range(4):
                    _,img=self._live_frame(probe)
                    if return_dialog(img):
                        break
                    if probe_index<3: time.sleep(.06)
                else:
                    with self._lock:
                        self._last_send_result=dict(ok=False,status="UNKNOWN",reason="return_dialog_absent",delivery_mode="skipped")
                    return False
            return self._send_checked(action)
        except Exception as exc:
            if isinstance(action,dict) and action.get("action")=="afk_yes" and "return_dialog_absent" in str(exc):
                with self._lock:
                    self._last_send_result=dict(ok=False,status="UNKNOWN",reason="return_dialog_absent",delivery_mode="skipped")
                return False
            error = f"{type(exc).__name__}: {exc}"
            with self._lock:
                self._send_stats["total_sent"] += 1
                self._send_stats["send_failed"] += 1
                self.state.commands_failed += 1
                self._last_send_result = dict(ok=False,error=error,delivery_mode="error",
                    fallback_used=False,timestamp_ms=int(time.time()*1000))
            _logger.exception("Input dispatch rejected: %s",error)
            try:
                path = Path(__file__).resolve().parent.parent/"logs"/"input_errors.jsonl"
                path.parent.mkdir(exist_ok=True)
                with path.open("a",encoding="utf8") as log:
                    log.write(json.dumps(dict(timestamp_ms=int(time.time()*1000),
                        action=str(action.get("action") or action.get("type") or action.get("button")) if isinstance(action,dict) else None,
                        profile=self.BUTTON_PROFILE,error=error),ensure_ascii=False)+"\n")
            except OSError:
                _logger.exception("Cannot append input log")
            raise
        finally:
            _input_guard.hand_hover = False
            _input_guard.check = None
            if old:
                dpi(ctypes.c_void_p(old))
            self._dispatch_guard.release()

    def _send_checked(self, action: Dict[str, Any]) -> bool:
        """Convert Mortal/MJAI action dict into 1280x720 -> screen coordinates and send to game window."""
        t0 = time.perf_counter()
        if not isinstance(action, dict) or not action:
            err = "action must be a non-empty dict"
            with self._lock:
                self._send_stats["total_sent"] += 1
                self._send_stats["send_failed"] += 1
                self.state.commands_failed += 1
                self.state.errors.append(err)
                self._last_send_result = {
                    "ok": False,
                    "delivery_mode": "error",
                    "fallback_used": False,
                    "error": err,
                    "timestamp_ms": int(time.time() * 1000),
                }
            return False

        from backend.vision_cv import _intent, _LABELS
        raw = next((action[k] for k in ("type","mjai_type","action_key","action","best_action") if action.get(k)), "")
        if raw and _intent(raw)=="ryukyoku" and not any(
                isinstance(op,dict) and str(op.get("type"))=="10" for op in action.get("operation_list") or []):
            with self._lock:
                self._last_send_result=dict(ok=False,delivery_mode="skipped",reason="operation_changed",intent=str(raw))
            return False
        if raw and not action.get("zone") and not action.get("area") and _intent(raw) not in _LABELS | {"dahai","afk_yes"}:
            # The monitor records a rate-limited skip and stops the sequence.
            with self._lock:
                self._last_send_result=dict(ok=False,delivery_mode="skipped",reason="unsupported_intent",intent=str(raw))
            return False
        win = enrich_window_info(detect_game_window())
        size_changed = self._record_window_size_if_changed(win)
        try:
            mapped = self.coordinate_mapper(action, window_info=win)
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            with self._lock:
                self._send_stats["total_sent"] += 1
                self._send_stats["send_failed"] += 1
                self.state.commands_failed += 1
                self.state.errors.append(err)
                self._last_send_result = {
                    "ok": False,
                    "delivery_mode": "error",
                    "fallback_used": False,
                    "action": dict(action),
                    "window": win,
                    "error": err,
                    "timestamp_ms": int(time.time() * 1000),
                }
            return False

        vx = float(mapped["viewport_xy"]["x"])
        vy = float(mapped["viewport_xy"]["y"])
        c16 = (float(mapped["coord_16x9"][0]), float(mapped["coord_16x9"][1]))
        screen_xy_list = mapped.get("screen_xy")
        screen_xy = (int(screen_xy_list[0]), int(screen_xy_list[1])) if screen_xy_list else None
        client_xy_list = mapped.get("client_xy")
        client_xy = (int(client_xy_list[0]), int(client_xy_list[1])) if client_xy_list else None
        bg_mode = str(action.get("background_mode") or getattr(self.interaction, "background_mode", "auto") or "auto")
        force_queue = bool(action.get("force_queue") or action.get("dry_run"))
        can_win32 = (
            not force_queue
            and self.interaction.enable_os_input
            and self.interaction.target_layer in ("win32", "auto")
            and bool(win.get("detected"))
            and bool(win.get("visible") or win.get("minimized"))
            and (screen_xy is not None or client_xy is not None)
        )

        if not force_queue and self.interaction.enable_os_input and self.interaction.target_layer in ("win32", "auto"):
            if not can_win32 or not action.get("enable_cv", True) or action.get("_debug_client_rgb") is not None:
                raise RuntimeError(f"Live verification unavailable: detected={win.get('detected')} visible={win.get('visible')} hwnd={win.get('hwnd')} cv={action.get('enable_cv',True)} debug={action.get('_debug_client_rgb') is not None}")
        cv_ground_info: Optional[Dict[str, Any]] = None
        live_client_rgb = None
        if not can_win32 and action.get("_debug_client_rgb") is not None and action.get("enable_cv",True):
            live_client_rgb = self._capture_live_client_rgb(win,action)
            cv_ground_info = self._cv_ground_target(
                action_type=str(mapped["action_type"]),
                slot_label=str(mapped["slot_label"]),
                action=action,
                win=win,
                client_rgb=live_client_rgb,
            )
            if cv_ground_info and cv_ground_info["verification_status"]=="verified":
                client_xy = cv_ground_info["client_xy"]
                screen_xy = cv_ground_info["screen_xy"]
                mapped["client_xy"] = list(client_xy)
                mapped["screen_xy"] = list(screen_xy)
                mapped["cv_grounded"] = True
                mapped["cv_info"] = cv_ground_info
                with self._lock:
                    self._send_stats["cv_grounded"] += 1
            else:
                mapped["cv_grounded"] = False

        cmd = CoordinateCommand(
            command_id=str(uuid.uuid4())[:12],
            action=str(mapped["action_type"]),
            mjai_type=str(mapped["action_type"]),
            coord_16x9=c16,
            pixel_xy={"x": vx, "y": vy},
            scale=float(mapped["scale"]),
            viewport=(int(mapped["viewport"][0]), int(mapped["viewport"][1])),
            slot_label=str(mapped["slot_label"]),
            screen_xy=screen_xy,
            target_layer="win32" if can_win32 else "click_queue",
        )

        delivery_mode = "click_queue"
        delivery_method = "click_queue"
        background_used = False
        fallback_used = not can_win32
        win32_error: Optional[str] = None

        if not can_win32 and self.interaction.sync_mhm_click_list:
            self.interaction._queue_input(cmd)

        if can_win32 and any(str(c.get("slot_label","")).startswith("candidates") and
                             not (c.get("choice") or {}).get("resolved")
                             for c in mapped.get("secondary_commands") or []):
            self._last_send_result=dict(ok=False,delivery_mode="skipped",reason="ambiguous_combination")
            return False
        if action.get("_resume_choice"):
            choices=mapped.get("secondary_commands") or []
            if not can_win32 or len(choices)!=1 or choices[0].get("choice")!=action["_resume_choice"]:
                raise RuntimeError("Candidate changed during retry")
            delivery_mode=delivery_method="win32"
            cv_ground_info=None
        elif can_win32 and (screen_xy is not None or client_xy is not None):
            from backend.vision_cv import _intent
            kind = str(mapped["action_type"])
            if _intent(kind)=="dahai": kind="dahai"
            original = next((action.get(k) for k in ("type","mjai_type","action_key","action","best_action") if action.get(k)),kind)
            if _intent(original) in ("pass","chi","pon","riichi","hora","kan","dahai","ryukyoku") and _intent(original)!=_intent(kind):
                raise RuntimeError("Mapped action differs from strategy")
            cv_ground_info = self._commit_target(win,action,kind,str(mapped["slot_label"]))
            self._check_pass_anchor(kind,client_xy,cv_ground_info)
            client_xy = cv_ground_info["client_xy"]
            cmd.screen_xy = screen_xy = cv_ground_info["screen_xy"]
            mapped.update(cv_grounded=True,cv_info=cv_ground_info,client_xy=list(client_xy),screen_xy=list(screen_xy))
            self._send_stats["cv_grounded"] += 1
            try:
                for relocation in range(2):
                    try:
                        sx_val, sy_val = screen_xy if screen_xy is not None else client_xy  # type: ignore[misc]
                        click_info = self.interaction._send_win32_click(
                            int(sx_val),
                            int(sy_val),
                            hwnd=win.get("hwnd"),
                            cursor_tolerance_px=1,
                            use_send_input=self.interaction.use_send_input,
                            restore_cursor=self.interaction.restore_cursor,
                            client_xy=client_xy,
                            background_mode=bg_mode,
                            minimized=win.get("minimized"),
                        )
                        break
                    except _RelocateTile:
                        if relocation:
                            raise
                        old = cv_ground_info
                        cv_ground_info = self._commit_target(win, action, kind, str(mapped["slot_label"]))
                        if kind == "dahai":
                            if (not old.get("tile") or old["tile"] != cv_ground_info.get("tile")
                                    or abs(old["client_xy"][0] - cv_ground_info["client_xy"][0]) > 5):
                                raise RuntimeError("Tile identity changed during relocation")
                        else:
                            if (cv_ground_info.get("intent") != old.get("intent")
                                    or cv_ground_info.get("glyph") != old.get("glyph")):
                                raise RuntimeError("Action button identity changed during relocation")
                        client_xy = cv_ground_info["client_xy"]
                        cmd.screen_xy = screen_xy = cv_ground_info["screen_xy"]
                        mapped.update(cv_info=cv_ground_info, client_xy=list(client_xy), screen_xy=list(screen_xy))
                cmd.cursor_moved = bool(click_info.get("moved"))
                cmd.cursor_restored = bool(click_info.get("cursor_restored"))
                cmd.dispatched = True
                cmd.confirmed = False
                delivery_mode = "win32"
                delivery_method = str(click_info.get("delivery_method") or "win32")
                background_used = bool(click_info.get("background"))
                fallback_used = False
                with self.interaction._lock:
                    self.interaction._stats["dispatched"] += 1
                    pass  # dispatch alone is not game acknowledgement
                    self.interaction._stats["win32_clicks"] += 1
                    if background_used:
                        self.interaction._stats["win32_background_clicks"] += 1
                    if not cmd.cursor_moved:
                        self.interaction._stats["win32_moves_skipped"] += 1
                    if cmd.cursor_restored:
                        self.interaction._stats["win32_cursor_restored"] += 1
                    if click_info.get("restore_failed"):
                        self.interaction._stats["win32_restore_failures"] += 1
                    self.interaction._history.append(cmd)
            except Exception as exc:
                raise RuntimeError(f"Win32 dispatch failed: {exc}") from exc

        if delivery_mode == "click_queue":
            cmd.dispatched = True
            cmd.confirmed = False
            cmd.error = win32_error
            with self.interaction._lock:
                self.interaction._stats["dispatched"] += 1
                pass  # dispatch alone is not game acknowledgement
                self.interaction._stats["queue_clicks"] += 1
                self.interaction._history.append(cmd)

        # Multi-step candidate/follow-up clicks (e.g., multi-combination chi/kan candidate selection)
        for sec in mapped.get("secondary_commands") or []:
            sec_wait = float(sec.get("delay_sec") or 0.55)
            if can_win32 and str(sec.get("slot_label","")).startswith(("candidates","riichi_")):
                sec_wait=0
            if not force_queue and sec_wait > 0:
                time.sleep(min(sec_wait, 2.0))
            sec_px = sec["viewport_xy"]
            sec_c16 = (float(sec["coord_16x9"][0]), float(sec["coord_16x9"][1]))
            sec_screen = tuple(sec["screen_xy"]) if sec.get("screen_xy") else None
            sec_client = tuple(sec["client_xy"]) if sec.get("client_xy") else None
            if not can_win32 and action.get("_debug_client_rgb") is not None and action.get("enable_cv",True):
                sec_rgb = self._capture_live_client_rgb(win,action)
                sec_cv = self._cv_ground_target(
                    action_type=str(sec.get("mjai_type") or cmd.mjai_type),
                    slot_label=str(sec.get("slot_label") or ""),
                    action=action,
                    win=win,
                    client_rgb=sec_rgb,
                )
                if sec_cv and sec_cv["verification_status"]=="verified":
                    sec_client = sec_cv["client_xy"]
                    sec_screen = sec_cv["screen_xy"]
                    sec["cv_grounded"] = True
                    sec["cv_info"] = sec_cv
            sec_cmd = CoordinateCommand(
                command_id=str(uuid.uuid4())[:12],
                action=str(sec.get("mjai_type") or cmd.action),
                mjai_type=str(sec.get("mjai_type") or cmd.mjai_type),
                coord_16x9=sec_c16,
                pixel_xy={"x": float(sec_px["x"]), "y": float(sec_px["y"])},
                scale=float(mapped["scale"]),
                viewport=(int(mapped["viewport"][0]), int(mapped["viewport"][1])),
                slot_label=str(sec.get("slot_label") or "candidate"),
                screen_xy=sec_screen,
                target_layer=delivery_mode,
            )
            if not can_win32 and self.interaction.sync_mhm_click_list:
                self.interaction._queue_input(sec_cmd)
            if delivery_mode == "win32" and (sec_screen is not None or sec_client is not None):
                primary_hit=cv_ground_info
                if not action.get("_resume_choice") and _input_guard.press_time is not None:
                    _input_guard.primary_target=getattr(_input_guard,"last_target",None)
                if not action.get("_secondary_started") and not action.get("_resume_choice") and _input_guard.press_time is not None:
                    action["_secondary_started"]=True
                    action["_prompt_deadline"]=_input_guard.press_time+4.0
                # If the panel animates past the first capture budget, preserve its
                # pending stage so that a later probe cannot repeat the main button.
                if sec.get("choice") and str(sec.get("slot_label","")).startswith("candidates"):
                    choice=sec["choice"]
                    from backend.vision_cv import _intent
                    sk=str(sec.get("mjai_type") or cmd.mjai_type)
                    _input_guard.last_choice=choice
                    _input_guard.last_target=(self._client_snapshot(win["hwnd"]),sk,sec["slot_label"],
                        dict(intent=_intent(sk),candidate_index=choice["candidate_index"],candidate_count=choice["candidate_count"]))
                primary_time=_input_guard.press_time
                for retry in range(2):
                    sec_cv = self._commit_target(win,dict(action,_choice=sec.get("choice"),_after_riichi=str(sec.get("slot_label","")).startswith("riichi_")),str(sec.get("mjai_type") or cmd.mjai_type),
                                                 str(sec.get("slot_label") or ""),primary_hit)
                    self._check_pass_anchor(sec.get("mjai_type") or cmd.mjai_type,sec_client,sec_cv)
                    sec_client = sec_cv["client_xy"]
                    sec_cmd.screen_xy = sec_screen = sec_cv["screen_xy"]
                    sec.update(cv_grounded=True,cv_info=sec_cv,client_xy=list(sec_client),screen_xy=list(sec_screen))
                    cv_ground_info = sec_cv
                    try:
                        sx_s, sy_s = sec_screen if sec_screen is not None else sec_client  # type: ignore[misc]
                        sec_info = self.interaction._send_win32_click(
                            int(sx_s),
                            int(sy_s),
                            hwnd=win.get("hwnd"),
                            cursor_tolerance_px=1,
                            use_send_input=self.interaction.use_send_input,
                            restore_cursor=self.interaction.restore_cursor,
                            client_xy=sec_client,
                            background_mode=bg_mode,
                            minimized=win.get("minimized"),
                        )
                        sec_cmd.cursor_moved = bool(sec_info.get("moved"))
                        sec_cmd.cursor_restored = bool(sec_info.get("cursor_restored"))
                        sec_cmd.dispatched = True
                        sec_cmd.confirmed = False
                        with self.interaction._lock:
                            self.interaction._stats["dispatched"] += 1
                            pass  # dispatch alone is not game acknowledgement
                            self.interaction._stats["win32_clicks"] += 1
                            if sec_info.get("background"):
                                self.interaction._stats["win32_background_clicks"] += 1
                            self.interaction._history.append(sec_cmd)
                    except Exception as exc:
                        if (retry==1 or "Cursor moved:" not in str(exc)
                                or len(_input_guard.receipts)!=1 or _input_guard.press_time!=primary_time):
                            raise RuntimeError(f"Secondary dispatch failed: {exc}") from exc
                        time.sleep(.04)
                        continue
                    break
            else:
                sec_cmd.dispatched = True
                sec_cmd.confirmed = False
                sec_cmd.target_layer = "click_queue"
                with self.interaction._lock:
                    self.interaction._stats["dispatched"] += 1
                    pass  # dispatch alone is not game acknowledgement
                    self.interaction._stats["queue_clicks"] += 1
                    self.interaction._history.append(sec_cmd)

        cmd.latency_ms = (time.perf_counter() - t0) * 1000.0
        if self.interaction.on_command is not None:
            try:
                self.interaction.on_command(cmd)
            except Exception as exc:
                faults.record("window.delivery_report", exc)

        with self._lock:
            self._send_stats["total_sent"] += 1
            if delivery_mode == "win32":
                self._send_stats["win32_sent"] += 1
                if background_used:
                    self._send_stats["win32_background_sent"] += 1
            else:
                self._send_stats["click_queue_fallback"] += 1
            self.state.bridge_ready = True
            self.state.game_pid = win.get("pid")
            self.state.game_window_title = win.get("title", "")
            self.state.interaction_target = self.interaction.target_layer
            self.state.actions_dispatched += 1
            # Confirmed outcomes are tracked by MonitorController.
            self.state.last_coordinate_command = cmd.to_dict()
            self._last_send_result = {
                "ok": True,
                "delivery_mode": delivery_mode,
                "delivery_method": delivery_method,
                "background_used": background_used,
                "fallback_used": fallback_used,
                "window_size_changed": size_changed,
                "win32_error": win32_error,
                "mapped_coords": mapped,
                "command": cmd.to_dict(),
                "window": win,
                "timestamp_ms": int(time.time() * 1000),
            }
        _logger.info(
            "RealClientExecutor sent [%s:%s] zone=%s viewport=(%s,%s) screen=%s bg=%s fallback=%s",
            delivery_mode,
            delivery_method,
            mapped["zone"],
            vx,
            vy,
            screen_xy,
            background_used,
            fallback_used,
        )
        return True

    def get_status(self) -> Dict[str, Any]:
        win = enrich_window_info(detect_game_window())
        self._record_window_size_if_changed(win)
        with self._lock:
            self.state.game_pid = win.get("pid")
            self.state.game_window_title = win.get("title", "")
            self.state.interaction_target = self.interaction.target_layer
            state_dict = self.state.to_dict()
            last_send = dict(self._last_send_result) if self._last_send_result else None
            send_stats = dict(self._send_stats)
            last_size = list(self._last_window_size) if self._last_window_size is not None else None
            resize_cnt = self._window_resize_count
        return {
            "executor": self.name,
            "executor_class": type(self).__name__,
            "priority_mode": "win32",
            "background_mode": getattr(self.interaction, "background_mode", "auto"),
            "fallback_mode": "click_queue",
            "bridge_mounted": True,
            "bridge_seat": self.bridge.seat,
            "bridge_is_3p": self.bridge.is_3p,
            "win32_window_detected": bool(win.get("detected")),
            "game_window": win,
            "window_regions": compute_window_regions(win, offset_config=self.get_coord_offsets()),
            "last_window_size": last_size,
            "window_resize_count": resize_cnt,
            "coord_offsets_path": str(self.offsets_path),
            "coord_offsets": self.get_coord_offsets(),
            "state": state_dict,
            "interaction": self.interaction.get_stats(),
            "send_stats": send_stats,
            "last_send": last_send,
            "recent_commands": self.interaction.get_history(limit=12),
        }


# ---------------------------------------------------------------- 代理轮询闭环桥接器

class AIDispatchExecutor:
    """AI 决策执行器：观测（messages_dict→MJAI）与动作（坐标指令回写）的无头回路。"""

    REDO_INTERVAL = 2.5

    def __init__(
        self,
        enable_playwright: bool = True,
        interaction_target: str = "click_queue",
        enable_os_input: bool = False,
    ) -> None:
        self._addons = None
        self._bridge = MajsoulBridge(use_internal_bot=False)
        self._flow_bridges: Dict[str, MajsoulBridge] = {}
        self._action = Action()
        self._interaction = InteractionLayerBridge(
            target_layer="playwright" if False else interaction_target,
            sync_mhm_click_list=True,
            enable_os_input=enable_os_input,
        )
        self.executor = MajsoulExecutor(
            bridge=self._bridge,
            action_helper=self._action,
            interaction=self._interaction,
        )
        self.state = self.executor.state
        self.state.bridge_ready = True
        self._flow_id: Optional[str] = None
        self._mjai_msg_dict: Dict[str, List[dict]] = {}
        self._pending_clicks: List[tuple] = []
        self._last_dispatched_at: float = 0.0
        self._dispatched_event: Optional[dict] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def attach_to_service(
        self,
        addons_module,
        bridge: Optional[MajsoulBridge] = None,
        action: Optional[Action] = None,
        page: Any = None,
    ) -> None:
        """注入运行时对象（未传 bridge/action 时复用已挂载实例）。"""
        self._addons = addons_module
        if bridge is not None:
            self._bridge = bridge
            self.executor.bridge = bridge
        if action is not None:
            self._action = action
            self.executor.action_helper = action
        if page is not None:
            self._interaction.attach_playwright_page(page)
        self.state.bridge_ready = True

    def attach_playwright_page(
        self, page: Any, width: Optional[int] = None, height: Optional[int] = None
    ) -> None:
        self._interaction.attach_playwright_page(page, width=width, height=height)
        self.state.interaction_target = self._interaction.target_layer

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="majsoul-adapter", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._poll_once()
            except Exception as exc:
                self.state.errors.append(f"{type(exc).__name__}: {exc}")
            time.sleep(0.05)

    def _poll_once(self) -> None:
        if self._addons is None:
            return
        addons = self._addons

        flows = list(addons.get_activated_flows())
        self.state.relay_connected = len(flows) > 0

        # 清理已断开 flow
        for stale_fid in [fid for fid in self._flow_bridges if fid not in flows]:
            self._flow_bridges.pop(stale_fid, None)
            if self._flow_id == stale_fid:
                self._flow_id = None

        if not flows:
            return

        for fid in flows:
            bridge = self._flow_bridges.get(fid)
            if bridge is None:
                bridge = self._bridge if self._flow_id is None else MajsoulBridge(use_internal_bot=False)
                self._flow_bridges[fid] = bridge
                self._mjai_msg_dict.setdefault(fid, [])

            while True:
                gm_msg = addons.get_messages(fid)
                if gm_msg is None:
                    break
                parse_msg = {
                    "id": gm_msg.id,
                    "type": gm_msg.type,
                    "method": gm_msg.method,
                    "data": gm_msg.data,
                }
                if gm_msg.method.startswith((".lq.FastTest.", ".lq.ActionPrototype")) and self._flow_id != fid:
                    self._flow_id = fid
                    self._bridge = bridge
                    self.executor.bridge = bridge

                events = bridge.feed_events(parse_msg)
                if not events:
                    continue

                for ev in events:
                    self._mjai_msg_dict[fid].append(ev)
                    self.state.mjai_events_seen += 1
                    self.state.seat = bridge.seat
                    self.state.is_3p = bridge.is_3p
                    self.state.last_mjai_event = {
                        "type": ev.get("type"),
                        "pai": ev.get("pai"),
                    }

    def dispatch_decision(
        self,
        decision: DecisionResult,
        state_engine: Optional[MJAIEventStateEngine] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> ExecutionResult:
        res = self.executor.execute(decision, state_engine=state_engine, context=context)
        if res.confirmed:
            self._last_dispatched_at = time.time()
            self._dispatched_event = res.metadata.get("mjai_command")
            self._pending_clicks = [
                tuple(c["coord_16x9"]) for c in res.metadata.get("coordinate_commands", [])
            ]
        return res

    def redo_action(self) -> None:
        if (
            self._dispatched_event is not None
            and time.time() - self._last_dispatched_at >= self.REDO_INTERVAL
        ):
            action_key = self._dispatched_event.get("type", "none")
            if action_key == "dahai" and self._dispatched_event.get("pai"):
                action_key = f"discard:{self._dispatched_event['pai']}"
            self.executor.execute_action_key(
                action_key=action_key,
                hand_tiles=self._bridge.my_tehais,
                tsumohai=self._bridge.my_tsumohai,
                seat=self._bridge.seat,
            )
            self._last_dispatched_at = time.time()

    def get_state(self) -> Dict[str, Any]:
        self.state.relay_connected = bool(
            self._addons and self._addons.get_activated_flows()
        )
        return self.executor.get_status()["state"]


# ---------------------------------------------------------------- 入口

if __name__ == "__main__":
    print(f"Proxy alive: {check_proxy_alive()}")
    print(f"Game window: {get_game_window_info()}")

    executor = AIDispatchExecutor()
    print(f"State: {json.dumps(executor.get_state(), indent=2, ensure_ascii=False)}")
