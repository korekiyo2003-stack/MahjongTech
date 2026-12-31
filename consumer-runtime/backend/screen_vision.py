"""Win32 Screen Capture, Background-Invariant WinRT OCR & Visual Landmark Recognition for Majsoul Auto-Next.

Captures the live Majsoul window client area into a normalized 16:9 RGB frame aligned 1:1
with `majsoul_adapter._viewport_xy_to_window`, recognizes game screens and buttons using
Windows built-in WinRT OCR + structural card geometry + ZNCC templates for varied backgrounds, and evaluates Yes/No ranked tier eligibility
with automatic highest-eligible-tier fallback.
"""

from __future__ import annotations

from backend.service_health import faults

import atexit
import colorsys
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
try:
    from PIL import Image
except ImportError:
    Image = None  # type: ignore[assignment]

_LAST_CAPTURE_ERROR_LOCK = threading.Lock()
_LAST_CAPTURE_ERROR: Optional[str] = None


def _set_last_capture_error(err: Optional[str]) -> None:
    global _LAST_CAPTURE_ERROR
    with _LAST_CAPTURE_ERROR_LOCK:
        _LAST_CAPTURE_ERROR = err


def get_last_capture_error() -> Optional[str]:
    with _LAST_CAPTURE_ERROR_LOCK:
        return _LAST_CAPTURE_ERROR


def _resize_rgb_bilinear(img: np.ndarray, dst_w: int, dst_h: int) -> np.ndarray:
    """Resize HxWx3 or HxW uint8 image via PIL when present, or vectorized NumPy bilinear."""
    dw = max(1, int(dst_w))
    dh = max(1, int(dst_h))
    if img.shape[1] == dw and img.shape[0] == dh:
        return img
    if Image is not None:
        mode = "RGB" if img.ndim == 3 else "L"
        pil_img = Image.fromarray(img, mode=mode).resize((dw, dh), Image.Resampling.BILINEAR)
        return np.asarray(pil_img, dtype=np.uint8)
    sh, sw = img.shape[:2]
    ys = (np.arange(dh, dtype=np.float32) + 0.5) * (sh / float(dh)) - 0.5
    xs = (np.arange(dw, dtype=np.float32) + 0.5) * (sw / float(dw)) - 0.5
    ys = np.clip(ys, 0.0, float(max(0, sh - 1)))
    xs = np.clip(xs, 0.0, float(max(0, sw - 1)))
    y0 = np.floor(ys).astype(np.int32)
    x0 = np.floor(xs).astype(np.int32)
    y1 = np.minimum(y0 + 1, sh - 1)
    x1 = np.minimum(x0 + 1, sw - 1)
    wy = (ys - y0).astype(np.float32)[:, None]
    wx = (xs - x0).astype(np.float32)[None, :]
    if img.ndim == 3:
        wy = wy[:, :, None]
        wx = wx[:, :, None]
    src = img.astype(np.float32)
    top = src[y0][:, x0] * (1.0 - wx) + src[y0][:, x1] * wx
    bot = src[y1][:, x0] * (1.0 - wx) + src[y1][:, x1] * wx
    out = top * (1.0 - wy) + bot * wy
    return np.clip(np.rint(out), 0, 255).astype(np.uint8)


def _to_luma_u8(rgb: np.ndarray) -> np.ndarray:
    """Convert HxWx3 RGB uint8 array to HxW uint8 grayscale matching PIL Convert('L')."""
    if Image is not None:
        return np.asarray(Image.fromarray(rgb, mode="RGB").convert("L"), dtype=np.uint8)
    arr = rgb.astype(np.float32)
    luma = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    return np.clip(np.rint(luma), 0, 255).astype(np.uint8)


def _write_bmp_rgb(path: Path, rgb: np.ndarray) -> None:
    """Write 24-bit uncompressed BMP directly so WinRT OCR has zero PIL dependency."""
    import struct

    if Image is not None:
        Image.fromarray(rgb, mode="RGB").save(path, format="BMP")
        return
    h, w = int(rgb.shape[0]), int(rgb.shape[1])
    bgr = np.ascontiguousarray(rgb[:, :, ::-1])
    row_bytes = w * 3
    pad = (4 - (row_bytes % 4)) % 4
    stride = row_bytes + pad
    img_bytes = stride * h
    file_header = struct.pack("<2sIHHI", b"BM", 54 + img_bytes, 0, 0, 54)
    info_header = struct.pack("<IIIHHIIIIII", 40, w, h, 1, 24, 0, img_bytes, 0, 0, 0, 0)
    rows = np.flipud(bgr)
    if pad:
        padded = np.zeros((h, stride), dtype=np.uint8)
        padded[:, :row_bytes] = rows.reshape(h, row_bytes)
        pixel_blob = padded.tobytes()
    else:
        pixel_blob = rows.tobytes()
    path.write_bytes(file_header + info_header + pixel_blob)


def _write_png_rgb(path: Path, rgb: np.ndarray) -> None:
    """Write RGB PNG via PIL or pure stdlib zlib+struct fallback."""
    import struct
    import zlib

    if Image is not None:
        Image.fromarray(rgb, mode="RGB").save(path)
        return
    h, w = int(rgb.shape[0]), int(rgb.shape[1])
    raw = b"".join(b"\x00" + np.ascontiguousarray(rgb[y]).tobytes() for y in range(h))

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw, level=6))
        + _chunk(b"IEND", b"")
    )


def save_rgb_image(path: Path, rgb: np.ndarray) -> None:
    """Save an HxWx3 RGB ndarray as PNG/BMP cleanly even without Pillow."""
    if str(path).lower().endswith(".bmp"):
        _write_bmp_rgb(path, rgb)
    else:
        _write_png_rgb(path, rgb)


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


_GDI_PROTOS_BOUND = False


def _ensure_gdi_protos(u32: Any, g32: Any) -> None:
    """Bind 64-bit-safe Win32 argtypes/restype once so HDC/HWND/HBITMAP handles are never truncated to c_int."""
    global _GDI_PROTOS_BOUND
    if _GDI_PROTOS_BOUND or os.name != "nt":
        return
    try:
        u32.IsWindow.argtypes = [wintypes.HWND]
        u32.IsWindow.restype = wintypes.BOOL
        u32.GetDC.argtypes = [wintypes.HWND]
        u32.GetDC.restype = wintypes.HDC
        u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u32.ReleaseDC.restype = ctypes.c_int
        u32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        u32.PrintWindow.restype = wintypes.BOOL
        g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g32.CreateCompatibleDC.restype = wintypes.HDC
        g32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        g32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g32.SelectObject.restype = wintypes.HGDIOBJ
        g32.DeleteDC.argtypes = [wintypes.HDC]
        g32.DeleteDC.restype = wintypes.BOOL
        g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g32.DeleteObject.restype = wintypes.BOOL
        g32.BitBlt.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
        ]
        g32.BitBlt.restype = wintypes.BOOL
        g32.GetDIBits.argtypes = [
            wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
        ]
        g32.GetDIBits.restype = ctypes.c_int
        _GDI_PROTOS_BOUND = True
    except Exception as exc:
        faults.record("vision.bind_gdi_protos", exc)


def _capture_client_rgb_ctypes_gdi(hwnd: int, cw: int, ch: int) -> Optional[np.ndarray]:
    """Capture Win32 HWND client area purely via ctypes user32/gdi32 (zero pywin32/PIL dependency)."""
    if os.name != "nt" or not hwnd or cw < 64 or ch < 64:
        return None
    u32 = ctypes.windll.user32
    g32 = ctypes.windll.gdi32
    _ensure_gdi_protos(u32, g32)
    hwnd_h = wintypes.HWND(int(hwnd))
    if not u32.IsWindow(hwnd_h):
        _set_last_capture_error("Window handle no longer valid")
        return None
    hwnd_dc = u32.GetDC(hwnd_h)
    if not hwnd_dc:
        _set_last_capture_error("GetDC returned NULL")
        return None
    mem_dc = bmp = old_obj = None
    try:
        mem_dc = g32.CreateCompatibleDC(hwnd_dc)
        if not mem_dc:
            _set_last_capture_error("CreateCompatibleDC failed")
            return None
        bmp = g32.CreateCompatibleBitmap(hwnd_dc, cw, ch)
        if not bmp:
            _set_last_capture_error(f"CreateCompatibleBitmap({cw}x{ch}) failed")
            return None
        old_obj = g32.SelectObject(mem_dc, bmp)
        if not old_obj:
            _set_last_capture_error("SelectObject failed")
            return None
        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = cw
        bmi.biHeight = -ch
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB
        buf = (ctypes.c_ubyte * (cw * ch * 4))()

        def _read_bits() -> Optional[np.ndarray]:
            lines = int(g32.GetDIBits(mem_dc, bmp, 0, ch, buf, ctypes.byref(bmi), 0))
            if lines <= 0:
                return None
            arr = np.frombuffer(buf, dtype=np.uint8).reshape((ch, cw, 4))
            return arr[:, :, [2, 1, 0]].copy()

        # Prefer PW_CLIENTONLY (1) | PW_RENDERFULLCONTENT (2) = 3, then PrintWindow(1), then BitBlt
        for flags in (3, 1):
            ok = bool(u32.PrintWindow(hwnd_h, mem_dc, flags))
            if ok:
                rgb = _read_bits()
                if rgb is not None and float(rgb[::16, ::16].std()) >= 1.5:
                    _set_last_capture_error(None)
                    return rgb
        # Fallback to BitBlt from client DC (visible/unoccluded regions)
        if g32.BitBlt(mem_dc, 0, 0, cw, ch, hwnd_dc, 0, 0, 0x00CC0020):
            rgb = _read_bits()
            if rgb is not None and float(rgb[::16, ::16].std()) >= 1.0:
                _set_last_capture_error(None)
                return rgb
        _set_last_capture_error(f"PrintWindow/BitBlt returned blank frame ({cw}x{ch})")
        return None
    finally:
        if old_obj:
            _cleanup_capture("restore", lambda: g32.SelectObject(mem_dc, old_obj))
        if mem_dc:
            _cleanup_capture("memory_dc", lambda: g32.DeleteDC(mem_dc))
        if bmp:
            _cleanup_capture("bitmap", lambda: g32.DeleteObject(bmp))
        _cleanup_capture(
            "window_dc",
            lambda: 1 if not u32.IsWindow(hwnd_h) else u32.ReleaseDC(hwnd_h, hwnd_dc),
        )


def _cleanup_capture(stage, release):
    try:
        if release() == 0:
            raise OSError("Capture cleanup failed")
    except Exception as exc:
        faults.record("vision.release_" + stage, exc)


def _release_capture(gui, hwnd, hwnd_dc, mfc_dc, save_dc, bitmap, prior):
    # A partially initialized capture still owns each resource it already acquired.
    if prior is not None and save_dc is not None:
        _cleanup_capture("restore", lambda: save_dc.SelectObject(prior))
    if save_dc is not None:
        _cleanup_capture("memory_dc", lambda: save_dc.DeleteDC())
    if bitmap is not None:
        _cleanup_capture("bitmap", lambda: gui.DeleteObject(bitmap.GetHandle()))
    if mfc_dc is not None:
        _cleanup_capture("detach", lambda: mfc_dc.Detach())
    if hwnd_dc:
        def _rel_win_dc():
            res = gui.ReleaseDC(hwnd, hwnd_dc)
            if res == 0 and os.name == "nt":
                u32 = ctypes.windll.user32
                _ensure_gdi_protos(u32, ctypes.windll.gdi32)
                if not u32.IsWindow(wintypes.HWND(int(hwnd))):
                    return 1
            return res
        _cleanup_capture("window_dc", _rel_win_dc)


from backend.majsoul_adapter import detect_game_window, enrich_window_info, load_coord_offsets
from backend.vision_cv import (
    DEFAULT_WIDE_SCALES,
    VisualAffineCalibration,
    detect_active_viewport_bounds,
    detect_warm_pills_anywhere,
    fit_visual_affine_calibration,
    get_compute_device,
    gpu_multiscale_feature_match,
    segment_foreground_modal_and_buttons,
)

DEFAULT_VISION_TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "assets" / "vision_templates"

RANKED_TIER_ORDER: Tuple[str, ...] = ("king", "jade", "gold", "silver", "copper")
RANKED_TIER_LABELS: Dict[str, str] = {
    "auto_highest": "自动最高可打段位",
    "king": "王座之间",
    "jade": "玉之间",
    "gold": "金之间",
    "silver": "银之间",
    "copper": "铜之间",
}
RANKED_MODE_LABELS: Dict[str, str] = {
    "south": "半庄战(东南两风)",
    "east": "东风战(一风)",
}

# Majsoul primary_level rules (1=初心, 2=雀士, 3=雀杰, 4=雀豪, 5=雀圣, 6/7=魂天)
_TIER_PRIMARY_BOUNDS: Dict[str, Tuple[int, Optional[int]]] = {
    "copper": (1, 2),
    "silver": (2, 3),
    "gold": (3, 7),
    "jade": (4, 7),
    "king": (5, 7),
}

# Canonical 1280x720 reference centers (aligned with Majsoul 16:9 UI & mhm/playwright.py)
CANONICAL_UI_POINTS_720P: Dict[str, Tuple[float, float]] = {
    "confirm": (1148.0, 650.0),          # Settlement / reward / task confirm button (14.35, 8.12)
    "settlement_again": (890.0, 650.0),  # Post-match settlement '再來一場 / 繼續匹配' direct requeue button
    "gift_box": (546.0, 544.0),          # Post-game bond treasure chest (6.825, 6.8)
    "dialog_confirm": (640.0, 470.0),    # Modal popup confirm / OK button
    "ranked_entry": (908.0, 200.0),      # Lobby Ranked (段位场) banner center in 1280x720
    "ranked_drawer_back": (820.0, 175.0),  # Right-panel Ranked/Mode drawer '< 返回' button
    "tier_copper": (935.0, 260.0),       # 铜之间 (top list)
    "tier_silver": (935.0, 386.0),       # 银之间 (top list)
    "tier_gold": (935.0, 511.0),         # 金之间 (top list)
    "tier_jade": (935.0, 434.0),         # 玉之间 (after scroll down)
    "tier_king": (935.0, 546.0),         # 王座之间 (after scroll down)
    "tier_scroll_anchor": (935.0, 430.0),
    "round_east_4p": (935.0, 265.0),     # 四人东
    "round_south_4p": (935.0, 386.0),    # 四人南 半庄
    "round_east_3p": (920.0, 432.0),     # 三人东 (after scroll) (11.5, 5.4)
    "round_south_3p": (920.0, 525.0),    # 三人南 (after scroll) (11.5, 6.5625)
    "cancel_match": (640.0, 560.0),      # Matchmaking queue cancel button
    "back_btn": (54.0, 58.0),            # Top-left circular back arrow centered on client 1280x720
}

# Traditional / common OCR homoglyph normalization table -> Simplified uppercase-agnostic matching
_T2S_MAP = str.maketrans({
    "場": "场", "埸": "场", "煬": "场", "間": "间", "問": "间", "門": "门",
    "苒": "再",
    "銅": "铜", "銀": "银", "東": "东", "戰": "战",
    "確": "确", "認": "认", "定": "定", "對": "对",
    "尋": "寻", "覓": "觅", "寶": "宝", "館": "馆",
    "飾": "饰", "換": "换", "雜": "杂", "貨": "货",
    "倉": "仓", "庫": "库", "譜": "谱", "圖": "图",
    "鑑": "鉴", "賽": "赛", "選": "选", "擇": "择",
    "開": "开", "結": "结", "獎": "奖", "勵": "励",
    "鎖": "锁", "為": "为", "個": "个", "裝": "装",
    "設": "设", "置": "置", "幫": "帮", "試": "试",
    "網": "网", "絡": "络", "連": "连", "接": "接",
    "失": "失", "敗": "败", "無": "无", "法": "法",
    "進": "进", "入": "入", "遊": "游", "戲": "戏",
    "終": "终", "局": "局", "積": "积", "分": "分",
    "動": "动", "畫": "画", "願": "愿", "觀": "观",
    "郵": "邮", "賬": "账", "號": "号", "登": "登",
    "錄": "录", "託": "托", "管": "管", "離": "离",
    "線": "线", "數": "数", "剩": "剩", "餘": "余",
    "刷": "刷", "新": "新", "複": "复", "數": "数",
    "將": "将", "雀": "雀", "魂": "魂", "麻": "麻",
    "牌": "牌", "羈": "羁", "絆": "绊", "禮": "礼",
    "物": "物", "領": "领", "取": "取", "繼": "继",
    "續": "续", "獲": "获", "得": "得", "該": "该",
    "服": "服", "經": "经", "驗": "验", "段": "段",
    "位": "位", "稱": "称", "號": "号", "書": "书",
    "詞": "词", "條": "条", "規": "规", "則": "则",
    "聖": "圣", "傑": "杰", "師": "师", "莊": "庄",
    "風": "风", "雙": "双", "報": "报", "滿": "满",
    "達": "达", "級": "级", "來": "来", "把": "把",
    "隊": "队", "排": "排", "候": "候", "計": "计",
    "過":"过","榮":"荣","槓":"杠","種":"种","斷":"断","開":"开","準":"准",
    "務":"务","勳":"勋","購":"购","棄":"弃","還":"还","獎":"奖","總":"总",
    "幣": "币", "攔": "拦", "專": "专", "嗎": "吗",
    "點": "点", "勝": "胜", "貫": "贯", "檢": "检", "滿": "满",
    "鐠": "谱", "暫": "暂",
    "啟": "启", "請": "请", "嘗": "尝", "錯": "错", "誤": "误", "碼": "码", "維": "维", "護": "护", "録": "录",
    "異": "异", "晉": "晋", "昇": "升", "時": "时", "發": "发", "訊": "讯",
    # 日文常用漢字 -> 统一简体以便四语一致匹配
    "対": "对", "戦": "战", "続": "续", "戻": "返", "観": "观", "覧": "览", "見": "见", "闘": "斗", "負": "负",
    "荘": "庄", "銅": "铜", "銀": "银", "間": "间", "終": "终", "確": "确", "認": "认", "決": "决",
})


_NAV_LABELS={
    "ranked":"段位场","rankedmatch":"段位场","rankedmatches":"段位场","段位战":"段位场","段位場":"段位场",
    "friendlymatch":"友人场","友人战":"友人场","tournament":"比赛场","tournamentmatch":"比赛场","大会战":"比赛场",
    "back":"返回","return":"返回","戻る":"返回","lobby":"大厅","returntolobby":"返回大厅","ロビーへ戻る":"返回大厅","ロビーへ返る":"返回大厅",
    "bronzeroom":"铜之间","copperroom":"铜之间","bronze":"铜之间","铜の间":"铜之间","铜之间":"铜之间",
    "silverroom":"银之间","silver":"银之间","银の间":"银之间","银之间":"银之间",
    "goldroom":"金之间","gold":"金之间","金の间":"金之间","金之间":"金之间",
    "jaderoom":"玉之间","jade":"玉之间","玉の间":"玉之间","玉之间":"玉之间",
    "throneroom":"王座之间","throne":"王座","王座の间":"王座之间","王座之间":"王座之间",
    "四麻东":"四人东","四麻南":"四人南","三麻东":"三人东","三麻南":"三人南","东风战":"四人东","半庄战":"四人南",
    "matchmaking":"正在匹配","matching":"正在匹配","searchingforopponents":"寻找对手","マッチング中":"正在匹配",
    "cancelmatchmaking":"取消匹配","cancel":"取消","キャンセル":"取消","playagain":"再来一局",
    "again":"再来一局","anotherround":"再来一局","anothergame":"再来一局","再来一场":"再来一局",
    "nextgame":"下一局","nextmatch":"再来一局","anothermatch":"再来一局","matchagain":"再来一局","queueagain":"再来一局",
    "rematch":"再来一局","continuematching":"继续匹配",
    "continue":"继续","confirm":"确认","ok":"确定","yes":"是","claim":"领取","next":"继续","决定":"确定",
    "もう一局":"再来一局","もう一回":"再来一局","もう一度":"再来一局","再战":"再来一局","再对局":"再来一局",
    "续けて对局":"再来一局","续けてプレイ":"再来一局","次の对局":"再来一局","はい":"是","次へ":"继续",
    "results":"对战结果","matchresults":"对战结果","finalresults":"终局","gameover":"对局结束","对局终了":"终局",
    "rankpoints":"段位分","bond":"羁绊","dailymissions":"每日任务",
    "rankup":"段位晋升","promotion":"段位晋升","升段":"段位晋升","段位升格":"段位晋升",
    "reconnect":"重连","reconnecting":"重连","disconnected":"掉线","connectionfailed":"连接失败",
    "networkerror":"网络异常","connectionerror":"连接错误","通信エラー":"网络异常","再接续":"重连","retry":"重试",
    "shop":"商店","summon":"寻觅","dorm":"宿舍","inventory":"仓库","items":"物品",
    "log":"牌谱","replay":"牌谱","friends":"好友","ranking":"排行","mail":"邮件",
    "events":"活动","notice":"公告","settings":"设置","spectate":"观战",
    "rankinsufficient":"段位不足","locked":"未解锁","returntogame":"返回对局",
    "自摸":"自摸","跳过":"跳过","确认":"确认","继续对局":"继续游戏","再战":"再战一局"
}

def _normalize_ocr_text(text: str) -> str:
    import unicodedata
    cleaned = re.sub(r"\s+", "", unicodedata.normalize("NFKC",str(text or ""))).translate(_T2S_MAP).casefold()
    # Exact whole controls only: never interpret "Cancel Matchmaking" as a match request.
    if cleaned in _NAV_LABELS:
        return _NAV_LABELS[cleaned]
    for players,cn in (("4","四人"),("3","三人")):
        for wind,direction in (("east","东"),("south","南")):
            if re.fullmatch(players+r"[-‐‑]?(?:p|player|players)[·:./-]?"+wind+"(?:only|round|game)?",cleaned):
                return cn+direction
    return cleaned


def extract_primary_level(level_id: Optional[int], players: str = "4p") -> Optional[int]:
    """Decode Majsoul Account.level.id (10101..107xx) or level3.id (20101..207xx) into primary rank 1..7."""
    if level_id is None:
        return None
    try:
        lid = int(level_id)
    except Exception:
        return None
    if lid <= 0:
        return None
    mod = lid % 10000
    primary = mod // 100
    if 1 <= primary <= 7:
        return primary
    return None


def evaluate_ranked_tier_eligibility(
    tier: str,
    *,
    players: str = "4p",
    hero_level_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Evaluate explicit Yes/No ranked tier eligibility for current player level."""
    t_key = str(tier or "").strip().lower()
    if t_key not in _TIER_PRIMARY_BOUNDS:
        return {
            "tier": t_key,
            "eligible": False,
            "verdict": "No",
            "primary_level": extract_primary_level(hero_level_id, players=players),
            "hero_level_id": hero_level_id,
            "reason": f"未知段位场: {tier}",
        }
    primary = extract_primary_level(hero_level_id, players=players)
    if primary is None:
        return {
            "tier": t_key,
            "eligible": True,
            "verdict": "Yes",
            "primary_level": None,
            "hero_level_id": hero_level_id,
            "reason": "未捕获账号段位信息，交由界面视觉/服务端回执校验",
        }
    lo, hi = _TIER_PRIMARY_BOUNDS[t_key]
    ok = (primary >= lo) and (hi is None or primary <= hi)
    if ok:
        reason = f"段位 {hero_level_id} (等级 {primary}) 符合 {RANKED_TIER_LABELS[t_key]} 进场要求"
    elif primary < lo:
        reason = f"段位过低 (等级 {primary} < 要求 {lo})，禁止进入 {RANKED_TIER_LABELS[t_key]}"
    else:
        reason = f"段位过高 (等级 {primary} > 上限 {hi})，无法进入 {RANKED_TIER_LABELS[t_key]}"
    return {
        "tier": t_key,
        "eligible": ok,
        "verdict": "Yes" if ok else "No",
        "primary_level": primary,
        "hero_level_id": hero_level_id,
        "reason": reason,
    }


def resolve_highest_eligible_tier(
    requested_tier: str = "auto_highest",
    *,
    players: str = "4p",
    hero_level_id: Optional[int] = None,
    blocked_tiers: Sequence[str] = (),
) -> Dict[str, Any]:
    """Return requested tier if Yes, otherwise auto-select highest eligible tier."""
    req = str(requested_tier or "auto_highest").strip().lower()
    blocked = {str(b).strip().lower() for b in blocked_tiers}
    checks: List[Dict[str, Any]] = []

    if req in _TIER_PRIMARY_BOUNDS:
        req_check = evaluate_ranked_tier_eligibility(req, players=players, hero_level_id=hero_level_id)
        if req in blocked:
            req_check = {
                **req_check,
                "eligible": False,
                "verdict": "No",
                "reason": f"{RANKED_TIER_LABELS[req]} 在界面被锁定或提示不可入场",
            }
        checks.append(req_check)
        if req_check["eligible"]:
            return {
                "requested_tier": req,
                "resolved_tier": req,
                "eligible": True,
                "verdict": "Yes",
                "downgraded": False,
                "hero_level_id": hero_level_id,
                "reason": req_check["reason"],
                "checks": checks,
            }

    candidates = (
        RANKED_TIER_ORDER[RANKED_TIER_ORDER.index(req) + 1 :]
        if (req in RANKED_TIER_ORDER and (hero_level_id is None or req in blocked))
        else RANKED_TIER_ORDER
    )
    for candidate in candidates:
        chk = evaluate_ranked_tier_eligibility(candidate, players=players, hero_level_id=hero_level_id)
        if candidate in blocked:
            chk = {
                **chk,
                "eligible": False,
                "verdict": "No",
                "reason": f"{RANKED_TIER_LABELS[candidate]} 已被界面/服务器判定不可进",
            }
        if not any(c["tier"] == candidate for c in checks):
            checks.append(chk)
        if chk["eligible"]:
            return {
                "requested_tier": req,
                "resolved_tier": candidate,
                "eligible": True,
                "verdict": "Yes",
                "downgraded": req in _TIER_PRIMARY_BOUNDS and req != candidate,
                "hero_level_id": hero_level_id,
                "reason": (
                    f"{RANKED_TIER_LABELS.get(req, req)} 不满足条件，已自动降至可打最高场次 {RANKED_TIER_LABELS[candidate]}"
                    if req in _TIER_PRIMARY_BOUNDS and req != candidate
                    else chk["reason"]
                ),
                "checks": checks,
            }

    fallback = "copper"
    return {
        "requested_tier": req,
        "resolved_tier": fallback,
        "eligible": False,
        "verdict": "No",
        "downgraded": req != fallback,
        "hero_level_id": hero_level_id,
        "reason": "未匹配到可用段位场，回退默认铜之间探测",
        "checks": checks,
    }


@dataclass
class VisionTarget:
    name: str
    x_1280: float
    y_720: float
    score: float
    used_template: bool = False
    locked: bool = False
    bbox_1280: Optional[Tuple[int, int, int, int]] = None
    raw_x: Optional[float] = None
    raw_y: Optional[float] = None
    cv_scale: float = 1.0
    cv_method: str = ""
    grounded: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "x_1280": round(self.x_1280, 1),
            "y_720": round(self.y_720, 1),
            "raw_x": round(self.raw_x, 1) if self.raw_x is not None else None,
            "raw_y": round(self.raw_y, 1) if self.raw_y is not None else None,
            "score": round(float(self.score), 3),
            "used_template": self.used_template,
            "locked": self.locked,
            "bbox_1280": list(self.bbox_1280) if self.bbox_1280 else None,
            "cv_scale": round(float(self.cv_scale), 3),
            "cv_method": self.cv_method,
            "grounded": bool(self.grounded),
        }


@dataclass
class VisionAnalysis:
    screen: str  # "settlement" | "dialog" | "wrong_submenu" | "lobby" | "tier_list" | "mode_select" | "matching" | "in_game" | "unknown"
    confidence: float
    targets: Dict[str, VisionTarget] = field(default_factory=dict)
    locked_tiers: List[str] = field(default_factory=list)
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "screen": self.screen,
            "confidence": round(float(self.confidence), 3),
            "targets": {k: v.to_dict() for k, v in self.targets.items()},
            "locked_tiers": list(self.locked_tiers),
            "details": dict(self.details),
        }


def _map_client_targets(targets, transform, fw, fh):
    """Map frame pixels once. Reject inconsistent crop metadata instead of clamping to a button."""
    if not transform:
        return
    rect = transform.get("crop_rect")
    if not rect and "crop_rect" not in transform:
        return
    try:
        left, top, width, height = map(float, rect)
        cw, ch = map(float, transform.get("client_size", (left + width, top + height)))
        valid = (all(math.isfinite(n) for n in (left, top, width, height, cw, ch))
                 and 0 <= left < left + width <= cw and 0 <= top < top + height <= ch)
    except (TypeError, ValueError, OverflowError):
        valid = False
    if not valid:
        targets.clear()
        return
    for key, target in list(targets.items()):
        x = target.raw_x if target.raw_x is not None else target.x_1280 * fw / 1280
        y = target.raw_y if target.raw_y is not None else target.y_720 * fh / 720
        if not (0 <= x < fw and 0 <= y < fh):
            del targets[key]
            continue
        target.raw_x = left + x * width / fw
        target.raw_y = top + y * height / fh


def crop_16x9_client_rgb_with_bounds(
    client_rgb: np.ndarray,
    window_info: Optional[Dict[str, Any]] = None,
) -> Tuple[np.ndarray, Tuple[int, int, int, int]]:
    """Crop Win32 client RGB frame to active game canvas and return `(cropped_rgb, (ox, oy, w, h))`.

    Uses CV active-canvas gradient/energy segmentation to strip arbitrary matte borders or zoomed
    margins automatically before aspect fitting, never subtracting DWM non-client borders.
    """
    if client_rgb.ndim != 3 or client_rgb.shape[0] < 32 or client_rgb.shape[1] < 32:
        raise ValueError("Invalid client RGB image shape")
    ch, cw = int(client_rgb.shape[0]), int(client_rgb.shape[1])

    explicit_borders = (window_info or {}).get("content_borders")
    if not isinstance(explicit_borders, dict):
        try:
            explicit_borders = load_coord_offsets().get("borders") or {}
        except Exception:
            explicit_borders = {}

    bl = max(0, int(round(float(explicit_borders.get("left", 0) or 0))))
    bt = max(0, int(round(float(explicit_borders.get("top", 0) or 0))))
    br = max(0, int(round(float(explicit_borders.get("right", 0) or 0))))
    bb = max(0, int(round(float(explicit_borders.get("bottom", 0) or 0))))

    x0 = min(cw - 16, bl)
    y0 = min(ch - 16, bt)
    x1 = max(x0 + 16, cw - br)
    y1 = max(y0 + 16, ch - bb)
    sub = client_rgb[y0:y1, x0:x1]
    sh, sw = sub.shape[0], sub.shape[1]

    # When no explicit border inset is forced, let CV segment real dark matte / zoom borders
    if bl == 0 and bt == 0 and br == 0 and bb == 0:
        cv_bounds = detect_active_viewport_bounds(sub)
        if cv_bounds is not None:
            bx0, by0, bx1, by1 = cv_bounds
            sub = sub[by0:by1, bx0:bx1]
            x0 += bx0
            y0 += by0
            sh, sw = sub.shape[0], sub.shape[1]

    # Respect 16:9 letterboxing only when aspect differs clearly (>8% beyond 16:9), otherwise
    # preserve mild user resize/stretch rather than cropping rendered UI buttons off edges!
    aspect = float(sw) / float(max(1, sh))
    if abs(aspect - (16.0 / 9.0)) <= 0.14 and abs(sw - int(round(sh * 16.0 / 9.0))) <= max(16, int(sw * 0.08)):
        return sub, (x0, y0, sw, sh)

    fit_w = min(float(sw), float(sh) * 16.0 / 9.0)
    fit_h = fit_w * 9.0 / 16.0
    ox = int(round((sw - fit_w) / 2.0))
    oy = int(round((sh - fit_h) / 2.0))
    fw = max(16, int(round(fit_w)))
    fh = max(9, int(round(fit_h)))
    cropped = sub[oy : min(sh, oy + fh), ox : min(sw, ox + fw)]
    return cropped, (x0 + ox, y0 + oy, int(cropped.shape[1]), int(cropped.shape[0]))


def crop_16x9_client_rgb(
    client_rgb: np.ndarray,
    window_info: Optional[Dict[str, Any]] = None,
) -> np.ndarray:
    """Crop pure Win32 client RGB frame to its active game viewport."""
    cropped, _ = crop_16x9_client_rgb_with_bounds(client_rgb, window_info)
    return cropped


def extract_16x9_viewport_rgb(client_rgb: np.ndarray, window_info: Optional[Dict[str, Any]] = None) -> np.ndarray:
    """Crop any client RGB frame to its embedded viewport and normalize to 1280x720."""
    cropped = crop_16x9_client_rgb(client_rgb, window_info)
    if cropped.shape[1] == 1280 and cropped.shape[0] == 720:
        return cropped
    return _resize_rgb_bilinear(cropped, 1280, 720)


def capture_window_client_rgb_detail(
    window_info: Optional[Dict[str, Any]] = None,
) -> Optional[Tuple[np.ndarray, np.ndarray, Dict[str, Any]]]:
    """Capture live Win32 window client pixels -> `(frame_1280x720, raw_viewport_rgb, transform_meta)`."""
    if os.name != "nt":
        _set_last_capture_error("non_windows_os")
        return None
    win = enrich_window_info(window_info or detect_game_window())
    hwnd = int(win.get("hwnd") or 0)
    if not hwnd:
        _set_last_capture_error("no_hwnd")
        return None
    if bool(win.get("minimized")):
        _set_last_capture_error("window_minimized")
        return None
    try:
        u32 = ctypes.windll.user32
        cr = wintypes.RECT()
        if not u32.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(cr)):
            _set_last_capture_error(f"GetClientRect failed for hwnd={hwnd}")
            return None
        cw = int(cr.right - cr.left)
        ch = int(cr.bottom - cr.top)
        if cw < 64 or ch < 64:
            _set_last_capture_error(f"client_rect too small ({cw}x{ch})")
            return None

        rgb = _capture_client_rgb_ctypes_gdi(hwnd, cw, ch)
        if rgb is None:
            # Optional legacy pywin32 path only when ctypes GDI yielded blank and pywin32 exists
            try:
                import win32gui  # type: ignore[import-untyped]
                import win32ui  # type: ignore[import-untyped]

                hwnd_dc = mfc_dc = save_dc = bmp = prior = None
                try:
                    hwnd_dc = win32gui.GetDC(hwnd)
                    mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
                    save_dc = mfc_dc.CreateCompatibleDC()
                    bmp = win32ui.CreateBitmap()
                    bmp.CreateCompatibleBitmap(mfc_dc, cw, ch)
                    prior = save_dc.SelectObject(bmp)
                    ok = bool(u32.PrintWindow(wintypes.HWND(hwnd), save_dc.GetSafeHdc(), 3))
                    raw_bits = bmp.GetBitmapBits(True)
                    arr = np.frombuffer(raw_bits, dtype=np.uint8).reshape((ch, cw, 4))
                    cand = arr[:, :, [2, 1, 0]].copy()
                    if not ok or float(cand.std()) < 1.5:
                        save_dc.BitBlt((0, 0), (cw, ch), mfc_dc, (0, 0), 0x00CC0020)
                        raw_bits = bmp.GetBitmapBits(True)
                        arr = np.frombuffer(raw_bits, dtype=np.uint8).reshape((ch, cw, 4))
                        cand = arr[:, :, [2, 1, 0]].copy()
                    if float(cand.std()) >= 1.0:
                        rgb = cand
                        _set_last_capture_error(None)
                finally:
                    _release_capture(win32gui, hwnd, hwnd_dc, mfc_dc, save_dc, bmp, prior)
            except Exception as pyw_exc:
                if get_last_capture_error() is None:
                    _set_last_capture_error(f"{type(pyw_exc).__name__}: {pyw_exc}")
        if rgb is None:
            return None
        raw_16x9, crop_rect = crop_16x9_client_rgb_with_bounds(rgb, win)
        f720 = _resize_rgb_bilinear(raw_16x9, 1280, 720)
        meta = {
            "client_size": (cw, ch),
            "crop_rect": crop_rect,
            "raw_client_rgb": rgb,
        }
        return (f720, raw_16x9, meta)
    except Exception as exc:
        _set_last_capture_error(f"{type(exc).__name__}: {exc}")
        return None


def capture_window_client_rgb_pair(
    window_info: Optional[Dict[str, Any]] = None,
) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """Capture live Win32 window client pixels, returning `(frame_1280x720, raw_16x9_rgb)`."""
    det = capture_window_client_rgb_detail(window_info)
    return (det[0], det[1]) if det is not None else None


def capture_window_client_rgb(window_info: Optional[Dict[str, Any]] = None) -> Optional[np.ndarray]:
    """Capture live Win32 window client pixels normalized to 1280x720 RGB."""
    pair = capture_window_client_rgb_pair(window_info)
    return pair[0] if pair is not None else None


# ---------------------------------------------------------------- Windows WinRT Persistent OCR Worker

_PS_OCR_SCRIPT = r"""
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
}) | Select-Object -First 1
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType=WindowsRuntime] | Out-Null
$engines = @()
$prefixes = @('^zh-Hans','^zh-Hant','^ja($|-)','^en($|-)')
foreach ($prefix in $prefixes) {
    $lang = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | Where-Object { $_.LanguageTag -match $prefix } | Select-Object -First 1
    if ($null -ne $lang) {
        $candidate = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
        if ($null -ne $candidate) { $engines += $candidate }
    }
}
if ($engines.Count -eq 0) {
    $fallback = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    if ($null -ne $fallback) { $engines += $fallback }
}
if ($engines.Count -eq 0) {
    [Console]::Out.WriteLine('{"ok":false,"error":"no_ocr_engine"}')
    [Console]::Out.Flush()
    exit 1
}
[Console]::Out.WriteLine('READY')
[Console]::Out.Flush()
$reqCount = 0
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line -or $line -eq 'QUIT') { break }
    $path = $line.Trim()
    if (-not $path) { continue }
    $ms = $null; $stream = $null; $bmp = $null
    try {
        $bytes = [System.IO.File]::ReadAllBytes($path)
        $ms = New-Object System.IO.MemoryStream(,$bytes)
        $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($ms)
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bmp = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $best = -1
        $res = $null
        foreach ($engine in $engines) {
            $candidate = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
            $clean = $candidate.Text -replace '\s',''
            $kwHits = [int]([regex]::Matches($clean,'(?i)ranked|room|match|confirm|playagain|cancel|continue|results|east|south|back|lobby|reconnect|events|friends|rankup|network|loading|段位|之[間间]|の[間间]|再[來来]|[確确][認认定]|決定|取消|匹配|マッチング|[繼继][續续]|返回|戻る|[三四][人麻]|[結结]果|[連连]接|接[続续]|[郵邮]件|好友|[終终]局|終了|いいえ|アクセス|ロビー|ロード|読み込み|[晉晋]升|升段|昇段|もう一[局回度]').Count)
            $lineCnt = [int](@($candidate.Lines).Count)
            $score = ($kwHits * 1000) + $lineCnt
            if ($score -gt $best) { $res=$candidate; $best=$score }
        }
        $pw = [double]$bmp.PixelWidth
        $ph = [double]$bmp.PixelHeight
        $outLines = New-Object System.Collections.Generic.List[object]
        foreach ($ln in $res.Lines) {
            $minX = 99999.0; $minY = 99999.0; $maxX = 0.0; $maxY = 0.0
            foreach ($w in $ln.Words) {
                $b = $w.BoundingRect
                if ($b.X -lt $minX) { $minX = $b.X }
                if ($b.Y -lt $minY) { $minY = $b.Y }
                if (($b.X + $b.Width) -gt $maxX) { $maxX = $b.X + $b.Width }
                if (($b.Y + $b.Height) -gt $maxY) { $maxY = $b.Y + $b.Height }
            }
            $outLines.Add(@{
                text = [string]$ln.Text
                x0 = [math]::Round(($minX / $pw) * 1280.0, 1)
                y0 = [math]::Round(($minY / $ph) * 720.0, 1)
                x1 = [math]::Round(($maxX / $pw) * 1280.0, 1)
                y1 = [math]::Round(($maxY / $ph) * 720.0, 1)
            })
        }
        $json = @{ ok = $true; w = [int]$pw; h = [int]$ph; lines = $outLines } | ConvertTo-Json -Depth 4 -Compress
        [Console]::Out.WriteLine($json)
    } catch {
        $errJson = @{ ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress
        [Console]::Out.WriteLine($errJson)
    } finally {
        if ($null -ne $bmp) { try { $bmp.Dispose() } catch {} }
        if ($null -ne $stream) { try { $stream.Dispose() } catch {} }
        if ($null -ne $ms) { try { $ms.Dispose() } catch {} }
        $reqCount++
        if (($reqCount % 80) -eq 0) { [System.GC]::Collect() }
    }
    [Console]::Out.Flush()
}
"""


def _supplement_confirm(frame, lines):
    """Recover an isolated two-character confirm label omitted by WinRT.
    Candidate boxes still pass the same modal / settlement checks as OCR lines.
    """
    if any(ln["norm"] in ("确认","确定","yes","confirm") for ln in lines):
        return
    try:
        from scipy import ndimage
        from backend.vision_cv import _match_hash
    except ImportError:
        return
    height,width=frame.shape[:2]
    top=int(.47*height)
    a=frame[top:,:,:3]
    bright=a.min(2)>120
    dark=a.max(2)<100
    for mask in (bright,dark):
        ink=ndimage.binary_closing(mask,structure=np.ones((3,max(5,round(.035*height))),bool))
        ids,count=ndimage.label(ink)
        if count>5000: continue
        checked=0
        for ys,xs in ndimage.find_objects(ids):
            w,h=xs.stop-xs.start,ys.stop-ys.start
            if not (.019*height<h<.15*height and 1.7*h<w<2.55*h):
                continue
            checked+=1
            if checked>12: break
            try:
                label,score,margin,word=_match_hash(mask[ys,xs].astype(np.uint8)*255)
            except (ValueError,RuntimeError,OSError):
                continue
            if label!="dialog_text" or score<.90 or margin<.06:
                continue
            u0,u1=xs.start/width,xs.stop/width
            v0,v1=(top+ys.start)/height,(top+ys.stop)/height
            if any(u0<ln["u1"] and u1>ln["u0"] and v0<ln["v1"] and v1>ln["v0"] for ln in lines):
                continue
            u,v=(u0+u1)/2,(v0+v1)/2
            lines.append(dict(text=word,norm=_normalize_ocr_text(word),u=u,v=v,u0=u0,v0=v0,u1=u1,v1=v1,
                              x0=u0*1280,y0=v0*720,x1=u1*1280,y1=v1*720,cx=u*1280,cy=v*720,
                              method="confirm_glyph"))
            return


class _PersistentWinRtOcrWorker:
    """Hidden persistent Windows.Media.Ocr worker (~45ms/frame, zero extra packages, no console popup)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._restart_after = 0.0
        self._disabled = os.name != "nt"
        self._seq = 0
        self._tmp_ps1_path = Path(tempfile.gettempdir()) / f"riichi_ocr_worker_{os.getpid()}.ps1"
        atexit.register(self.close)

    def _ensure_started(self) -> bool:
        if self._disabled or time.monotonic() < self._restart_after:
            return False
        if self._proc is not None:
            if not getattr(self, "_stop_pending", False) and self._proc.poll() is None:
                return True
            self.close()
            if self._proc is not None:
                self._restart_after = time.monotonic() + 5.0
                return False
        try:
            self._tmp_ps1_path.write_text(_PS_OCR_SCRIPT.strip() + "\n", encoding="utf-8-sig")
            creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
            proc = subprocess.Popen(
                [
                    "powershell",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(self._tmp_ps1_path),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
            self._proc = proc
            assert proc.stdin is not None and proc.stdout is not None

            ready_line: List[str] = []

            def _read_ready() -> None:
                try:
                    ready_line.append(proc.stdout.readline().strip())  # type: ignore[union-attr]
                except Exception as exc:
                    faults.record("vision.ocr_ready_pipe", exc)

            th = threading.Thread(target=_read_ready, daemon=True)
            th.start()
            th.join(timeout=12.0)
            if not ready_line or ready_line[0] != "READY":
                raise TimeoutError() if th.is_alive() else RuntimeError("OCR startup failed")
            faults.recovered("vision.ocr_start")
            return True
        except Exception as exc:
            faults.record("vision.ocr_start", exc)
            self._startup_failed()
            return False

    def _startup_failed(self):
        self.close()
        self._restart_after = time.monotonic() + 5.0

    def recognize(self, image_rgb: np.ndarray, *, native: bool = False) -> List[Dict[str, Any]]:
        if self._disabled or image_rgb.ndim != 3:
            return []
        with self._lock:
            if not self._ensure_started() or self._proc is None:
                return []
            proc = self._proc
            self._seq = (self._seq + 1) % 100000
            tmp_path = Path(tempfile.gettempdir()) / f"riichi_ocr_probe_{os.getpid()}_{self._seq}.bmp"
            try:
                ih, iw = image_rgb.shape[:2]
                # Avoid resizing 1280x720 or 2560x1440 into the ~1800x1012 WinRT OCR dead zone on dark settlement screens.
                if not native and (iw < 960 or iw > 2600):
                    sc = 1800.0 / float(max(1, iw))
                    nw = max(64, min(2200, int(round(iw * sc))))
                    nh = max(64, min(2200, int(round(ih * sc))))
                    scaled_rgb = _resize_rgb_bilinear(image_rgb, nw, nh)
                else:
                    scaled_rgb = image_rgb
                _write_bmp_rgb(tmp_path, scaled_rgb)

                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(str(tmp_path) + "\n")
                proc.stdin.flush()

                out_holder: List[str] = []

                def _read_line() -> None:
                    try:
                        out_holder.append(proc.stdout.readline())  # type: ignore[union-attr]
                    except Exception as exc:
                        faults.record("vision.ocr_response_pipe", exc)

                th = threading.Thread(target=_read_line, daemon=True)
                th.start()
                th.join(timeout=5.0)
                if not out_holder or not out_holder[0]:
                    raise TimeoutError() if th.is_alive() else EOFError()
                payload = json.loads(out_holder[0])
                if not isinstance(payload, dict) or not payload.get("ok"):
                    raise ValueError("Invalid OCR response")
                if self._seq > 0 and (self._seq % 400) == 0:
                    # Periodically recycle PowerShell WinRT host to prevent multi-hour .NET memory growth
                    self.close()
                raw_lines = payload.get("lines") or []
                out: List[Dict[str, Any]] = []
                for item in raw_lines:
                    if not isinstance(item, dict):
                        continue
                    txt = str(item.get("text") or "").strip()
                    if not txt:
                        continue
                    x0 = float(item.get("x0", 0.0))
                    y0 = float(item.get("y0", 0.0))
                    x1 = float(item.get("x1", 0.0))
                    y1 = float(item.get("y1", 0.0))
                    out.append(
                        {
                            "text": txt,
                            "norm": _normalize_ocr_text(txt),
                            "x0": x0,
                            "y0": y0,
                            "x1": x1,
                            "y1": y1,
                            "cx": (x0 + x1) * 0.5,
                            "cy": (y0 + y1) * 0.5,
                            "u0": x0 / 1280.0,
                            "v0": y0 / 720.0,
                            "u1": x1 / 1280.0,
                            "v1": y1 / 720.0,
                            "u": ((x0 + x1) * 0.5) / 1280.0,
                            "v": ((y0 + y1) * 0.5) / 720.0,
                        }
                    )
                _supplement_confirm(image_rgb,out)
                faults.recovered("vision.ocr_response")
                return out
            except Exception as exc:
                faults.record("vision.ocr_response", exc)
                self._startup_failed()
                return []
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError as exc:
                    faults.record("vision.ocr_cleanup", exc)

    def close(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
            if proc is not None:
                try:
                    if proc.poll() is None and proc.stdin:
                        proc.stdin.write("QUIT\n")
                        proc.stdin.flush()
                    proc.wait(timeout=.5)
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    try:
                        proc.kill()
                        proc.wait(timeout=1)
                    except (OSError, subprocess.TimeoutExpired) as exc:
                        faults.record("vision.ocr_stop", exc)
                        if proc.poll() is None:
                            self._proc = proc
                            self._stop_pending = True
                            return
                finally:
                    if self._proc is None:
                        self._stop_pending = False
                        self._close_pipes(proc)
            try:
                self._tmp_ps1_path.unlink(missing_ok=True)
            except OSError as exc:
                faults.record("vision.ocr_script_cleanup", exc)

    @staticmethod
    def _close_pipes(proc):
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError as exc:
                    faults.record("vision.ocr_pipe_close", exc)


_SHARED_OCR_WORKER: Optional[_PersistentWinRtOcrWorker] = None
_SHARED_OCR_LOCK = threading.Lock()


def _get_shared_ocr_worker() -> _PersistentWinRtOcrWorker:
    global _SHARED_OCR_WORKER
    with _SHARED_OCR_LOCK:
        if _SHARED_OCR_WORKER is None:
            _SHARED_OCR_WORKER = _PersistentWinRtOcrWorker()
        return _SHARED_OCR_WORKER


def match_template_zncc(
    frame_rgb: np.ndarray,
    template_rgb: np.ndarray,
    *,
    roi_1280: Optional[Tuple[int, int, int, int]] = None,
    scales: Sequence[float] = DEFAULT_WIDE_SCALES,
    stride: int = 4,
    threshold: float = 0.78,
    allow_global_fallback: bool = True,
) -> Optional[VisionTarget]:
    """Bounded CPU coarse-to-fine normalized cross-correlation."""
    if frame_rgb.ndim != 3 or template_rgb.ndim != 3:
        return None
    fh, fw = int(frame_rgb.shape[0]), int(frame_rgb.shape[1])

    eff_scales = tuple(DEFAULT_WIDE_SCALES) if tuple(scales) == (0.94, 1.0, 1.06) else tuple(scales)
    # Navigation runs alongside the game. Keep it off the rendering GPU.
    try:
        from scipy.signal import fftconvolve
    except ImportError:
        def fftconvolve(in1: np.ndarray, in2: np.ndarray, mode: str = "valid") -> np.ndarray:
            h1, w1 = in1.shape[:2]
            h2, w2 = in2.shape[:2]
            fh_p = 1 << int(math.ceil(math.log2(max(1, h1))))
            fw_p = 1 << int(math.ceil(math.log2(max(1, w1))))
            res = np.fft.irfft2(np.fft.rfft2(in1, (fh_p, fw_p)) * np.fft.rfft2(in2, (fh_p, fw_p)), (fh_p, fw_p))
            return res[h2 - 1 : h1, w2 - 1 : w1].astype(np.float32) if mode == "valid" else res[:h1, :w1].astype(np.float32)
    # Coarse correlation using integral-image variance, then verify actual pixels.
    x0,y0,x1,y1=roi_1280 or (0,0,fw,fh)
    x0,y0,x1,y1=max(0,x0),max(0,y0),min(fw,x1),min(fh,y1)
    if x1<=x0 or y1<=y0: return None
    gray=_to_luma_u8(frame_rgb[y0:y1,x0:x1]).astype(np.float32)
    tpl_gray=_to_luma_u8(template_rgb)
    frame_w, frame_h = gray.shape[1], gray.shape[0]
    tpl_w, tpl_h = tpl_gray.shape[1], tpl_gray.shape[0]
    step=max(1,min(int(stride),min(tpl_w, tpl_h)//12))
    small=_resize_rgb_bilinear(gray.astype(np.uint8), max(1, frame_w//step), max(1, frame_h//step)).astype(np.float32)
    sx,sy=frame_w/small.shape[1],frame_h/small.shape[0]
    def integral(a):
        return np.pad(a.cumsum(0,dtype=np.float64).cumsum(1),((1,0),(1,0)))
    sums,squares=integral(small),integral(small*small)
    best_score,best_center=-1.,None
    sizes=sorted(eff_scales,key=lambda x:abs(1-x))
    for sc in sizes:
        tw,th=[max(8,round(d*sc)) for d in (tpl_w, tpl_h)]
        w,h=max(3,round(tw/sx)),max(3,round(th/sy))
        if w>small.shape[1] or h>small.shape[0] or tw>frame_w or th>frame_h: continue
        tpl=_resize_rgb_bilinear(tpl_gray, w, h).astype(np.float32)
        tpl=tpl-tpl.mean()
        norm=float(np.sqrt((tpl*tpl).sum()))
        if norm<1e-4: continue
        def box(a):
            return a[h:,w:]-a[:-h,w:]-a[h:,:-w]+a[:-h,:-w]
        var=box(squares)-box(sums)**2/(w*h)
        score=fftconvolve(small,tpl[::-1,::-1],mode="valid")/(norm*np.sqrt(np.maximum(var,w*h)))
        iy,ix=np.unravel_index(score.argmax(),score.shape)
        if score[iy,ix]<threshold-.2: continue
        px,py=round((ix+w/2)*sx-tw/2),round((iy+h/2)*sy-th/2)
        t=_resize_rgb_bilinear(tpl_gray, tw, th).astype(np.float32)
        t=t-t.mean()
        energy=float((t*t).sum())
        for yy in range(max(0,py-step),min(frame_h-th,py+step)+1):
            for xx in range(max(0,px-step),min(frame_w-tw,px+step)+1):
                p=gray[yy:yy+th,xx:xx+tw]
                p=p-p.mean()
                val=float((p*t).sum())/max(1e-6,float(np.sqrt(energy*(p*p).sum())))
                if val>best_score:
                    best_score=min(val,1.)
                    best_center=(x0+xx+tw/2,y0+yy+th/2)
                    best_bbox=(round((x0+xx)*1280/fw),round((y0+yy)*720/fh),round(tw*1280/fw),round(th*720/fh))
                    best_scale=float(sc)
        if best_score>.97: break
        if sc in eff_scales and best_score>=threshold-.17 and best_score<.89 and best_scale==sc:
            sizes.extend(round(sc+d,4) for d in (-.03,-.015,.015,.03) if round(sc+d,4) not in sizes)
    if best_score<threshold and roi_1280 and allow_global_fallback and (x0,y0,x1,y1)!=(0,0,fw,fh):
        return match_template_zncc(frame_rgb,template_rgb,scales=eff_scales,stride=stride,threshold=threshold,allow_global_fallback=False)
    if best_center is not None and best_score >= threshold:
        return VisionTarget(
            name="template_match",
            x_1280=best_center[0] * (1280.0 / float(max(1, fw))),
            y_720=best_center[1] * (720.0 / float(max(1, fh))),
            raw_x=best_center[0],
            raw_y=best_center[1],
            score=best_score,
            used_template=True,
            bbox_1280=best_bbox,
            cv_scale=best_scale,
            cv_method="numpy_zncc_ms",
            grounded=True,
        )
    return None


def _detect_rank_certificate_scroll(
    frame_rgb: np.ndarray,
    full_text: str = "",
) -> Optional[Tuple[VisionTarget, Dict[str, Any]]]:
    """Detect Majsoul's Rank-Up Certificate Scroll ('雀力认定 / 认定书') modal across all 4 languages.

    Visual invariants (resolution-independent):
      1. Dark dimmed outer backdrop on both left (x=0.00..0.14) and right (x=0.84..1.00) edges (mean luma < 55).
      2. Vertical navy scroll border on the left side of the scroll (x=0.22..0.27, y=0.18..0.82, navy >= 0.45).
      3. Warm cream/parchment scroll body in the center (x=0.30..0.72, y=0.20..0.80, parchment >= 0.55).
      4. Top-right crimson '×' close button in x=0.75..0.81, y=0.10..0.22 (or OCR keyword boost).
    """
    fh, fw = int(frame_rgb.shape[0]), int(frame_rgb.shape[1])
    if fw < 320 or fh < 180:
        return None

    def _crop_frac(u0: float, v0: float, u1: float, v1: float) -> Tuple[np.ndarray, int, int]:
        x0 = max(0, min(fw - 1, int(round(fw * u0))))
        y0 = max(0, min(fh - 1, int(round(fh * v0))))
        x1 = max(x0 + 1, min(fw, int(round(fw * u1))))
        y1 = max(y0 + 1, min(fh, int(round(fh * v1))))
        return frame_rgb[y0:y1, x0:x1], x0, y0

    left_bg, _, _ = _crop_frac(0.00, 0.10, 0.14, 0.90)
    right_bg, _, _ = _crop_frac(0.84, 0.10, 1.00, 0.90)
    left_luma = float(np.mean(0.299 * left_bg[:, :, 0] + 0.587 * left_bg[:, :, 1] + 0.114 * left_bg[:, :, 2]))
    right_luma = float(np.mean(0.299 * right_bg[:, :, 0] + 0.587 * right_bg[:, :, 1] + 0.114 * right_bg[:, :, 2]))
    if left_luma >= 55.0 or right_luma >= 55.0:
        return None

    navy_patch, _, _ = _crop_frac(0.22, 0.18, 0.27, 0.82)
    nr = navy_patch[:, :, 0].astype(np.int16)
    nb = navy_patch[:, :, 2].astype(np.int16)
    navy_ratio = float(np.mean(((nb - nr) >= 25) & (nb >= 65)))
    if navy_ratio < 0.45:
        return None

    parch_patch, _, _ = _crop_frac(0.30, 0.20, 0.72, 0.80)
    pr = parch_patch[:, :, 0].astype(np.int16)
    pg = parch_patch[:, :, 1].astype(np.int16)
    pb = parch_patch[:, :, 2].astype(np.int16)
    pluma = 0.299 * pr + 0.587 * pg + 0.114 * pb
    pchroma = np.maximum(np.maximum(pr, pg), pb) - np.minimum(np.minimum(pr, pg), pb)
    parch_ratio = float(
        np.mean((pluma >= 135.0) & (pr >= pg - 4) & (pg >= pb - 4) & ((pr - pb) >= 8) & (pchroma <= 65))
    )
    if parch_ratio < 0.55:
        return None

    red_patch, rx0, ry0 = _crop_frac(0.75, 0.10, 0.81, 0.22)
    rr = red_patch[:, :, 0].astype(np.int16)
    rg = red_patch[:, :, 1].astype(np.int16)
    rb = red_patch[:, :, 2].astype(np.int16)
    red_mask = ((rr - rg) >= 50) & ((rr - rb) >= 50) & (rr >= 135)
    ys, xs = np.nonzero(red_mask)
    red_px = int(len(xs))
    min_red_px = max(25, int(round(40.0 * (fw * fh) / (1280.0 * 720.0))))

    norm_ft = full_text.lower()
    ocr_cert_hit = any(kw in norm_ft for kw in ("认定", "認定", "雀力", "鉴于", "鑑於", "certificate"))

    if red_px >= min_red_px:
        raw_x = float(rx0) + float(xs.mean())
        raw_y = float(ry0) + float(ys.mean())
        cx_1280 = raw_x * (1280.0 / float(max(1, fw)))
        cy_720 = raw_y * (720.0 / float(max(1, fh)))
        score = 0.97
        cv_method = "rank_certificate_close"
    elif ocr_cert_hit:
        cx_1280, cy_720 = 996.0, 108.0
        raw_x = cx_1280 * fw / 1280.0
        raw_y = cy_720 * fh / 720.0
        score = 0.92
        cv_method = "rank_certificate_close_ocr"
    else:
        return None

    target = VisionTarget(
        name="dialog_confirm",
        x_1280=cx_1280,
        y_720=cy_720,
        raw_x=raw_x,
        raw_y=raw_y,
        score=score,
        used_template=False,
        cv_method=cv_method,
        grounded=True,
    )
    meta = {
        "rank_certificate": True,
        "left_bg_luma": round(left_luma, 1),
        "right_bg_luma": round(right_luma, 1),
        "navy_ratio": round(navy_ratio, 3),
        "parchment_ratio": round(parch_ratio, 3),
        "red_close_px": red_px,
        "ocr_cert_hit": ocr_cert_hit,
    }
    return target, meta


def _detect_warm_button(frame_rgb: np.ndarray, roi_1280: Optional[Tuple[int, int, int, int]], *, min_pixels: int = 240) -> Optional[VisionTarget]:
    """Detect Majsoul gold/amber action pill via connected-component segmentation (scale-agnostic)."""
    fh, fw = int(frame_rgb.shape[0]), int(frame_rgb.shape[1])
    pills = detect_warm_pills_anywhere(frame_rgb, roi=roi_1280, min_area=max(100, min_pixels))
    if not pills:
        return None
    p = pills[0]
    return VisionTarget(
        name="gold_button",
        x_1280=p.cx * (1280.0 / float(max(1, fw))),
        y_720=p.cy * (720.0 / float(max(1, fh))),
        raw_x=p.cx,
        raw_y=p.cy,
        score=p.score,
        used_template=False,
        bbox_1280=p.bbox,
        cv_scale=max(0.45, p.bbox[3] / float(max(1, int(round(fh * 0.065))))),
        cv_method="cc_warm_pill",
        grounded=True,
    )


def _region_saturation_and_brightness(frame_rgb: np.ndarray, roi_1280: Tuple[int, int, int, int]) -> Tuple[float, float]:
    x0, y0, x1, y1 = roi_1280
    patch = frame_rgb[y0:y1, x0:x1].astype(np.float32)
    if patch.size == 0:
        return (0.0, 0.0)
    mx = patch.max(axis=2)
    mn = patch.min(axis=2)
    sat = float((mx - mn).mean())
    val = float(mx.mean())
    return (sat, val)


def _norm_contains_any(norm: str, keywords: Sequence[str]) -> Optional[str]:
    for kw in keywords:
        if kw in norm:
            return kw
    return None


_RANK_BADGE_TEMPLATES: Tuple[Tuple[str, int, Optional[str]], ...] = (
    ("rank_badge_novice", 1, "green"),
    ("rank_badge_adept", 2, "blue"),
    ("rank_badge_expert", 3, "crimson"),
    ("rank_badge_master", 4, None),
    ("rank_badge_saint", 5, None),
    ("rank_badge_celestial", 6, None),
)


def _classify_badge_core_hue(patch_rgb: np.ndarray) -> Tuple[Optional[int], Optional[str]]:
    """Conservatively classify Majsoul Novice(1=green), Adept(2=blue), Expert(3=crimson) badge hues."""
    if patch_rgb.ndim != 3 or patch_rgb.shape[0] < 12 or patch_rgb.shape[1] < 12:
        return (None, None)
    core = patch_rgb.astype(np.int16)
    r, g, b = core[:, :, 0], core[:, :, 1], core[:, :, 2]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    sat = mx - mn
    total = max(1, core.shape[0] * core.shape[1])

    green_cnt = int(((sat >= 42) & (mx >= 80) & ((g - r) >= 10) & ((g - b) >= 12)).sum())
    blue_cnt = int(((sat >= 45) & (mx >= 90) & ((b - r) >= 20) & ((b - g) >= 6)).sum())
    # Exclude gold stars (R-G small compared to R-B) so 2-3 star crests stay distinct from crimson Expert badges.
    crimson_cnt = int(((sat >= 55) & (mx >= 95) & ((r - b) >= 40) & ((r - g) >= 0.68 * (r - b))).sum())

    ranked = sorted(
        (
            ("green", 1, green_cnt / total),
            ("blue", 2, blue_cnt / total),
            ("crimson", 3, crimson_cnt / total),
        ),
        key=lambda item: item[2],
        reverse=True,
    )
    top_hue, top_pri, top_ratio = ranked[0]
    second_ratio = ranked[1][2]
    if top_ratio >= 0.12 and top_ratio >= max(0.05, second_ratio * 2.2):
        # In Majsoul, both Novice (初心, level 1) and Adept (雀士, level 2, green bamboo) crests are green-dominant.
        # Never guess level=1 (copper-only) from green hue alone or Adept players get falsely locked out of Silver!
        if top_hue == "green":
            return (None, None)
        return (top_pri, f"crest_hue:{top_hue}")
    return (None, None)


_QUEUE_TIMER_RE = re.compile(r"(?<!\d)(\d{1,2})\s*[:：]\s*(\d{2})(?!\d)")


def _parse_queue_timer_seconds(text: str) -> Optional[Tuple[int, str]]:
    """Parse MM:SS (halfwidth or fullwidth colon) queue timer in bottom-left widget."""
    m = _QUEUE_TIMER_RE.search(str(text or ""))
    if not m:
        return None
    mm = int(m.group(1))
    ss = int(m.group(2))
    if not (0 <= mm <= 45 and 0 <= ss <= 59):
        return None
    return (mm * 60 + ss, f"{mm:02d}:{ss:02d}")


def compute_queue_timer_signature(
    frame_rgb: np.ndarray,
    bbox_1280: Tuple[float, float, float, float],
) -> Optional[str]:
    """Compute a 24x10 bright-digit mask hex digest inside a 1280x720 queue timer bbox."""
    if frame_rgb.ndim != 3 or frame_rgb.shape[0] < 40 or frame_rgb.shape[1] < 40:
        return None
    h, w = frame_rgb.shape[:2]
    x0 = max(0, int(round(bbox_1280[0])) - 3)
    y0 = max(0, int(round(bbox_1280[1])) - 2)
    x1 = min(w, int(round(bbox_1280[2])) + 3)
    y1 = min(h, int(round(bbox_1280[3])) + 2)
    if (x1 - x0) < 16 or (y1 - y0) < 8:
        return None
    patch = frame_rgb[y0:y1, x0:x1]
    arr = _resize_rgb_bilinear(patch, 24, 10).astype(np.float32)
    luma = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    bg_luma = float(np.percentile(luma, 35))
    mask = ((luma - bg_luma) >= 48.0) & (luma >= 135.0)
    bits = "".join("1" if b else "0" for b in mask.reshape(-1))
    return hex(int(bits, 2))[2:].zfill(60)


def queue_timer_signatures_differ(sig_a: Optional[str], sig_b: Optional[str], *, min_diff_bits: int = 5) -> bool:
    """Return True if two timer digit signatures changed by at least `min_diff_bits` pixels."""
    if not sig_a or not sig_b or len(sig_a) != len(sig_b):
        return False
    try:
        return (int(sig_a, 16) ^ int(sig_b, 16)).bit_count() >= min_diff_bits
    except ValueError:
        return False


def estimate_rank_from_top_left_badge(
    frame_rgb: np.ndarray,
    templates: Optional[Dict[str, np.ndarray]] = None,
) -> Tuple[Optional[int], Optional[str]]:
    """Infer player primary_level from the top-left rank medallion at any scale/resolution."""
    if frame_rgb.ndim != 3 or frame_rgb.shape[0] < 90 or frame_rgb.shape[1] < 120:
        return (None, None)
    fh, fw = int(frame_rgb.shape[0]), int(frame_rgb.shape[1])
    # Proportional top-left quadrant covers zoomed-in/zoomed-out rank badges safely
    roi = (0, 0, max(125, int(round(fw * 0.22))), max(115, int(round(fh * 0.22))))
    tpl_map = templates or {}
    for tpl_name, primary, expected_hue in _RANK_BADGE_TEMPLATES:
        tpl = tpl_map.get(tpl_name)
        if tpl is None:
            continue
        hit = match_template_zncc(
            frame_rgb,
            tpl,
            roi_1280=roi,
            scales=DEFAULT_WIDE_SCALES,
            threshold=0.76,
            allow_global_fallback=False,
        )
        if hit is not None:
            if expected_hue is not None and hit.bbox_1280 is not None:
                # Extract inner crest in native frame coordinates using hit raw bbox
                bx = int(round(hit.bbox_1280[0] * fw / 1280.0))
                by = int(round(hit.bbox_1280[1] * fh / 720.0))
                bw = int(round(hit.bbox_1280[2] * fw / 1280.0))
                bh = int(round(hit.bbox_1280[3] * fh / 720.0))
                pad_x = max(4, int(round(bw * 0.14)))
                pad_y = max(4, int(round(bh * 0.14)))
                inner = frame_rgb[
                    max(0, by + pad_y) : min(fh, by + max(pad_y + 12, bh - pad_y)),
                    max(0, bx + pad_x) : min(fw, bx + max(pad_x + 12, bw - pad_x)),
                ]
                hue_pri, _ = _classify_badge_core_hue(inner)
                if hue_pri is not None and hue_pri != primary:
                    continue
            return (primary, f"template:{tpl_name}")

    crest_core = frame_rgb[
        max(4, int(round(fh * 0.022))) : min(fh, max(24, int(round(fh * 0.12)))),
        max(4, int(round(fw * 0.015))) : min(fw, max(24, int(round(fw * 0.070)))),
    ]
    return _classify_badge_core_hue(crest_core)


_MODE_COUNT_RE = re.compile(r"(?:在线|在線|在绒|接続|接續|接续|接繞|接绕|接綫|接线|接統|接统|online|players|[:：]\s*\d{1,6})", re.IGNORECASE)


def _is_mode_count_line(ln):
    norm = str(ln.get("norm") or "")
    # Require digits after a colon (allowing one OCR '1'-lookalike such as ']' before 2+ digits, e.g. '：]293')
    # or explicit online/players keyword with digits so tier_list rank subtitles (初心者、雀士) can never match.
    if re.search(r"[:：]\s*(?:\d{1,6}|[\]\[|Il!]\d{2,5})", norm):
        return True
    if re.search(r"(?:在线|在線|在绒|接続|接續|接续|online|players)\D{0,4}\d{1,6}", norm, re.IGNORECASE):
        return True
    return False


def _mode_rows(lines):
    """Keep only one aligned stack of online counts. Repeated OCR lines are not rows."""
    counts = sorted((ln for ln in lines if .58 <= ln["u"] <= .85 and .31 <= ln["v"] <= .94
                     and _is_mode_count_line(ln)),
                    key=lambda ln: ln["v"])
    rows = []
    for ln in counts:
        if rows:
            dy = ln["v"] - rows[-1]["v"]
            if abs(ln["u"] - rows[0]["u"]) > .08:
                return []
            if dy < .025:
                continue
            if not .11 <= dy <= .19:
                return []
        rows.append(ln)
    if not 2 <= len(rows) <= 4:
        return []
    pitch = (rows[-1]["v"] - rows[0]["v"]) / (len(rows) - 1)
    if any(abs(b["v"] - a["v"] - pitch) > .025 for a, b in zip(rows, rows[1:])):
        return []
    return [(row, pitch, "".join(t["norm"] for t in lines
            if abs(t["u"] - row["u"]) <= .09 and .2 * pitch <= row["v"] - t["v"] <= .75 * pitch))
            for row in rows]


def _locked_label(text):
    return any(word in text for word in ("段位不符", "段徵不符", "段位不足", "未解锁", "无法进入"))



def _reservation_panel(frame):
    """Return panel presence and a separately validated X, in 1280x720 space."""
    if Image is None:
        return False, None
    h,w=frame.shape[:2]
    # Limit background work to the lower left of the game viewport.
    crop=frame[round(580*h/720):, :round(380*w/1280)]
    if not crop.size:
        return False, None
    panel=np.asarray(Image.fromarray(crop).resize((380,140)),dtype=np.int16)
    r,g,b=panel.transpose(2,0,1)
    green=(g>132)&(g-r>33)&(g-b>18)
    light=(panel.min(2)>149)&(np.ptp(panel,axis=2)<76)
    dark=panel.max(2)<165
    if (green[91:129,20:115].sum()<36 or light[92:129,124:215].sum()<35
            or dark[26:82,33:345].mean()<.54 or light[28:81,30:295].sum()<110):
        return False, None
    # Inactive or occluded close icons must never result in a coordinate.
    gray=panel.mean(2)
    yy,xx=np.indices((19,19))-9
    cross=np.abs(abs(xx)-abs(yy))<=1
    outer=np.abs(abs(xx)-abs(yy))>=5
    best=(0,None)
    for y in range(45,62):
        for x in range(307,328):
            patch=gray[y-9:y+10,x-9:x+10]
            contrast=float(patch[cross].mean()-patch[outer].mean())
            if contrast>best[0] and all(patch[cross & (xx*s>2) & (yy*t>2)].mean()>patch[outer].mean()+14
                                        for s in (-1,1) for t in (-1,1)):
                best=(contrast,(x,y+580))
    return True, best[1] if best[0]>=22 else None


def _jp_four_player_pair(frame):
    """Require both white titles, including distinct wind glyphs, on blue cards.
    Only the unscrolled drawer is supported by this OCR fallback.
    """
    import zlib, base64
    if Image is None:
        return {}
    packed = "eJzdlbFuFDEQhr04iiMR4dCdUJQ9ngDKIIVzOl4jHW0kmitO50UUdNwj5FUWUaQ8ngA2ikTKGNFshNlh/pndZA+lpECsdLfnz/bM+PfMnDF/9XHVPdDXG8OFfJfNBuwUpjGzpNvbuY6fiwcSFz5lhcsx/KGwkKEj8etJoaNmDFt1KG8vU6eBNKa4yjKFERH1Jt91tzD2Cy01mNV9w25HKVbDGreuT8VPSLGGNY3zkm0V1WGZIi/qQwmYtM1p2TAsSJV41fA2m7qyZmg19uJ9HXhwQz0Uk9u+jokHtKp5ldOg25BgnOhrBhQdinR+A9jFMzj04txe+p9jKM7tNw6J41tECU0vzOZ4DY+LpUKNKEeCOvOlv4Mmq/Lz7L5zOL7S61LlD1v3keEzvcOg2r1I2wXDLwr7e3vZ7Fq2rQeC4rKhnriORdKsMVEchmrqAYdblNlgjoNAlYlkdsYgI70gP0SDq5nBy7Z8RPGe2JhZOuJ4XasJGlhFtjOLAhNcwk+FAEq6YAjlON0trSvDi302IQl0jfGdrwrCdRrfKEwmZC4ZtlA02DfApq+jKQqKt+KanmwUlz3pf2yN4H/yPLoPho1RqS+91NslOqK+4PXR3OCOoLky0SUNvrl0aGRbS87SW7pbUwzQdfpuBUrROPJiRhPVDlCNhU8kMCtU57FBwG6ArUaWQj00pJqGyFpA6U52TfRB/Kxa1KC0IE7LDEcn+46LnN11EojCdOQSYNREPs9RSrSH8GM7m5F0mc4bwKGf/cJxia4AC+02KI+MLL/qpC+pqo4u2GM4u0bAti/D16JnKNcC+0tIhNqdlStCC9JWx8EIDBuQfzM8Ck6g9r8tIjZg9me2le4ocDfQZ4YHiwJ6PtQwd0ILmwdza+5a0MTdwOYBGktlgsI9IzZ9s4vTBD3m3mNKfAx/PEHvjHo305Dx/+K5sQgUmaYkjjwL1SG9pK1OKcFYqV0HnOFTSjBWsoIKywol3ZaAJWQtsnQGhhH/M/znFBUWCXG+AWR1fd+UJKgTGON5biNYafizw01ORRw9D/4E//TzG6BhGWI="
    masks = np.unpackbits(np.frombuffer(zlib.decompress(base64.b64decode(packed)), dtype=np.uint8)).reshape(2,52,168).astype(bool)
    h,w=frame.shape[:2]
    strip=frame[round(238*h/720):round(402*h/720),round(850*w/1280):round(1018*w/1280)]
    if not strip.size:
        return {}
    img=np.asarray(Image.fromarray(strip).resize((168,164)))
    result={}
    for i,(wind,y) in enumerate((("east",264),("south",376))):
        roi=img[y-264:y-212,:,:3].astype(np.int16)
        if (roi[:,:,2]-roi[:,:,0]>25).mean()<.40:
            return {}
        ink=roi.min(2)>156
        for area in (slice(0,108),slice(108,None)):
            a,b=ink[:,area],masks[i,:,area]
            if (a & b).sum() < .68 * (a | b).sum():
                return {}
        name=f"round_{wind}_4p"
        result[name]=VisionTarget(name,934,y,.94,raw_x=934*w/1280,raw_y=y*h/720,cv_method="jp_pair_mask")
    return result


def _mode_cards(frame, rows):
    """Measure card edges around the count row, independently of desktop resolution."""
    if not rows:
        return {}
    h, w = frame.shape[:2]
    results = {}
    # Canonical Majsoul drawer order when OCR cannot read calligraphic JP titles
    # (e.g. WinRT zh-CN OCR reads 接続数 cleanly while missing 四人東/四人南/三人東):
    # row 0 = 4p east, row 1 = 4p south, row 2 = 3p east, row 3 = 3p south.
    jp_count_stack = (
        len(rows) >= 3
        and all(_is_mode_count_line(r[0]) for r in rows)
        and not any(re.search("[四三34]人", r[2]) for r in rows)
    )
    if jp_count_stack:
        canonical = (("4p", "east"), ("4p", "south"), ("3p", "east"), ("3p", "south"))
        for idx, (count, pitch, title) in enumerate(rows[:4]):
            if _locked_label(title):
                continue
            players, wind = canonical[idx]
            u, v = count["u"], count["v"]
            half = pitch * 1.8 * 720 / 1280
            x0, x1 = max(0, round((u - half) * w)), min(w, round((u + half) * w))
            y0, y1 = max(0, round((v - .9 * pitch) * h)), min(h, round((v - .15 * pitch) * h))
            crop = frame[y0:y1, x0:x1].astype(np.int16)
            cx, cy = u * w, max(0.0, (v - 0.36 * pitch) * h)
            score, method = 0.88, "mode_count_stack"
            if crop.size:
                r, g, b = crop.transpose(2, 0, 1)
                blue = (b > r + 23) & (b > g + 10) & (b >= 48)
                cols = np.flatnonzero(blue.mean(axis=0) >= .48)
                if len(cols) >= .47 * crop.shape[1]:
                    left, right = int(cols[0]), int(cols[-1]) + 1
                    width = right - left
                    if len(cols) >= .75 * width and width <= .93 * crop.shape[1]:
                        bands = np.flatnonzero(blue[:, left:right].mean(axis=1) >= .44)
                        if len(bands):
                            bands = max(np.split(bands, np.flatnonzero(np.diff(bands) > 3) + 1), key=len)
                        if len(bands) >= .54 * crop.shape[0]:
                            top, bottom = int(bands[0]), int(bands[-1]) + 1
                            center = crop[top:bottom, left + width//3:right - width//3]
                            if ((center[:, :, 0] > 130) & (center[:, :, 0] > center[:, :, 1] + 45)).mean() > .025:
                                continue
                            cx, cy = x0 + (left + right) / 2, y0 + (top + bottom) / 2
                            score, method = 0.92, "mode_card_edges_jp"
            key = f"round_{wind}_{players}"
            results[key] = VisionTarget(name=key, x_1280=cx * 1280 / w, y_720=cy * 720 / h,
                raw_x=cx, raw_y=cy, score=score, cv_method=method, grounded=True)
        return results
    # Four-player cards precede three-player cards. Do not assign a cropped pair
    # to a player count if the text does not establish which pair is visible.
    for offset in range(len(rows) - 1):
        pair = rows[offset:offset + 2]
        first, second = (entry[2] for entry in pair)
        four = bool(re.search("[四4]人", first + second))
        three = bool(re.search("[三3]人", first + second))
        if (four and three) or "南" in first or "东" in second:
            continue
        if not four and not three:
            if offset or len(rows) < 3 or not _locked_label(rows[2][2]):
                continue
            four = True
        if four and len(rows) == 2 and not re.search("[四4]人", second):
            # A cropped view can start on four-player south and end on three-player east.
            continue
        if (four and offset != 0) or (three and offset != len(rows) - 2):
            continue
        if three and not all(re.search("[三3]人", title) for title in (first, second)):
            continue
        for wind, (count, pitch, title) in zip(("east", "south"), pair):
            if _locked_label(title):
                continue
            u, v = count["u"], count["v"]
            half = pitch * 1.8 * 720 / 1280
            x0, x1 = max(0, round((u - half) * w)), min(w, round((u + half) * w))
            y0, y1 = max(0, round((v - .9 * pitch) * h)), min(h, round((v - .15 * pitch) * h))
            crop = frame[y0:y1, x0:x1].astype(np.int16)
            if not crop.size:
                continue
            r, g, b = crop.transpose(2, 0, 1)
            blue = (b > r + 23) & (b > g + 10) & (b >= 48)
            cols = np.flatnonzero(blue.mean(axis=0) >= .48)
            if len(cols) < .47 * crop.shape[1]:
                continue
            left, right = int(cols[0]), int(cols[-1]) + 1
            width = right - left
            if len(cols) < .75 * width or width > .93 * crop.shape[1]:
                continue
            bands = np.flatnonzero(blue[:, left:right].mean(axis=1) >= .44)
            # A sliver of the neighbouring card can appear beyond the dark separator.
            if len(bands):
                bands = max(np.split(bands, np.flatnonzero(np.diff(bands) > 3) + 1), key=len)
            if len(bands) < .54 * crop.shape[0]:
                continue
            top, bottom = int(bands[0]), int(bands[-1]) + 1
            center = crop[top:bottom, left + width//3:right - width//3]
            # Red restriction text can remain visible when OCR misses the lock.
            if ((center[:, :, 0] > 130) & (center[:, :, 0] > center[:, :, 1] + 45)).mean() > .025:
                continue
            if not re.search("[四三34]人", title) and (center.min(axis=2) > 125).mean() < .025:
                continue
            x, y = x0 + (left + right) / 2, y0 + (top + bottom) / 2
            key = f"round_{wind}_{'4p' if four else '3p'}"
            results[key] = VisionTarget(name=key, x_1280=x * 1280 / w, y_720=y * 720 / h,
                raw_x=x, raw_y=y, score=.88, cv_method="mode_card_edges", grounded=True)
    return results


def _drawer_rows(raw, frame):
    """Retry on the drawer alone when full-frame OCR cannot resolve the card column."""
    width = raw.shape[1]
    left, right = round(.54 * width), round(.91 * width)
    if right <= left:
        return []
    crop = _resize_rgb_bilinear(raw[:, left:right], 640, round(640 * 720 / (1280 * .37)))
    lines = _get_shared_ocr_worker().recognize(crop, native=True)
    mapped = []
    for line in lines:
        text = line["norm"]
        # Accept degraded count labels only in a verified column with player titles and card edges.
        if re.fullmatch(r"在[饩焱]?[:：][0-9]+", text):
            text = "在线:" + text.split(":")[-1]
        elif re.search(r"[:：]\s*[0-9]{1,6}", text):
            digits = re.search(r"[0-9]{1,6}", text).group(0)
            text = "接続数:" + digits
        mapped.append(dict(line, norm=text, u=(left + line["u"] * (right - left)) / width))
    rows = _mode_rows(mapped)
    if not _mode_card_layout(rows) or not _mode_cards(frame, rows):
        return []
    return rows


def _mode_card_layout(rows):
    if any(re.search("[四三34]人", title) or (len(rows) >= 3 and _locked_label(title))
           for _, _, title in rows):
        return True
    # Any aligned stack of 3-4 player-count rows (<label> : <digits>) uniquely identifies mode_select,
    # independent of language or OCR kanji accuracy (e.g. 接綫数:1293, 接数:564, 接続数:1277, Online:500).
    return len(rows) >= 3 and all(_is_mode_count_line(r[0]) for r in rows)


# Board patches flank the tile river. One vote per patch prevents a bright
# portrait, a hand, or large central artwork from deciding the whole theme.
_CLOTH_POINTS = np.array([
    (.22, .209), (.25, .16), (.325, .157), (.676, .157), (.71, .22), (.755, .26),
    (.188, .35), (.228, .385), (.78, .38), (.818, .43), (.162, .62), (.235, .632),
    (.792, .64), (.842, .668), (.28, .726), (.742, .725),
])


def _unknown_theme():
    return dict(color="unknown", confidence=0.0, brightness=0, samples=0, adapted=False)


def _table_theme(rgb):
    """Estimate the visible cloth, never a game state or an input target."""
    h, w = rgb.shape[:2]
    if h < 180 or w < 320 or not 1.60 <= w / h <= 1.95:
        return _unknown_theme()

    # Fixed sample cost at all resolutions. Use hue consensus on a circle so
    # reds on either side of 0 degrees agree, even under uneven illumination.
    x = np.rint(w * (_CLOTH_POINTS[:, 0, None] + np.linspace(-.014, .014, 9))).astype(int)
    y = np.rint(h * (_CLOTH_POINTS[:, 1, None] + np.linspace(-.022, .022, 9))).astype(int)
    patches = rgb[y[:, :, None], x[:, None, :], :3]
    med = np.median(patches, axis=(1, 2))
    value = med.max(axis=1)
    # Reject clipped whites, not saturated dyes with a single bright channel.
    valid = (value >= 16) & (med.min(axis=1) < 238)
    neutral = (np.ptp(med, axis=1) <= np.maximum(4, .15 * value)) & valid
    colors = valid & ~neutral
    hues = np.array([colorsys.rgb_to_hsv(*v)[0] * 360 for v in med])
    diff = (hues[None, :] - hues[:, None] + 180) % 360 - 180
    neighbors = (np.abs(diff) <= 30) & colors[:, None] & colors[None, :]
    index = int(neighbors.sum(axis=1).argmax())
    votes = neighbors[index]
    color = "neutral"
    if neutral.sum() >= votes.sum():
        votes = neutral
    else:
        hue = (hues[index] + np.median(diff[index, votes])) % 360
        # IEEE 754: (-1e-15) % 360 == 360.0, which previously raised StopIteration in next(... if hue < limit).
        if not math.isfinite(float(hue)) or hue >= 360.0:
            hue = 0.0
        color = next((name for limit, name in (
            (15, "red"), (45, "orange"), (70, "yellow"), (160, "green"),
            (202, "cyan"), (250, "blue"), (299, "purple"), (335, "pink"),
            (360, "red")) if hue < limit), "red")
    count = int(votes.sum())
    if not count:
        return _unknown_theme()
    # Require a majority of all sites (not just surviving pixels) and
    # support on both sides. An occluded table is allowed to be unknown.
    left = int((_CLOTH_POINTS[votes, 0] < .5).sum())
    if count <= len(med) // 2 or min(left, count - left) < 3:
        color = "unknown"
    return dict(color=color, confidence=round(count / len(med), 3),
                brightness=int(round(np.median(value[votes]))), samples=count, adapted=False)


def _score_animation(rgb, *, theme=None):
    """Passive result cues. Never normalize the frame used for controls."""
    h, w = rgb.shape[:2]
    if h < 180 or w < 320:
        return None
    if theme is None:
        theme = _table_theme(rgb)
    blue_cloth = theme["color"] in ("blue", "cyan")
    hit = _score_geometry(rgb, blue_cloth, 1.0)
    if hit:
        return hit
    # Estimate neutral highlights from the current frame, not from a previous
    # skin. Do not stretch nearly-black transitions or already bright frames.
    step = max(1, h // 144)
    white = float(np.percentile(rgb[::step, ::step, :3].min(2), 99.9))
    if not 112 <= white < 225:
        return None
    hit = _score_geometry(rgb, blue_cloth, max(.5, white / 249))
    theme["adapted"] = bool(hit)
    return hit


def _score_geometry(rgb, blue_cloth, exposure):
    h, w = rgb.shape[:2]

    def region(x, y, width, height):
        return rgb[round(h*y):round(h*(y+height)), round(w*x):round(w*(x+width)), :3]

    # Four blue score panels around the board, each with a white score.
    def blue_area(patch):
        r, g, b = patch.astype(np.int16).transpose(2, 0, 1)
        return ((b > 92 * exposure) & (b - r > 42 * exposure) & (g > r)).mean()

    def score_panel(x, y):
        patch = region(x, y, .195, .092)
        if blue_area(patch) <= .35 or (patch.min(2) > 190 * exposure).mean() <= .025:
            return False
        # A blue cloth with white tiles can look like four score panels. Check
        # the boundary of the panel, especially after exposure compensation.
        limit = .25 if blue_cloth else .35
        edges = (region(x+.015, y-.035, .17, .02), region(x+.015, y+.099, .17, .02))
        if min(map(blue_area, edges)) < limit:
            return True
        # The panel and its surroundings may both be blue. In that case
        # demand a visible step in color above *and* below the panel.
        center = np.median(patch[::3, ::3], axis=(0, 1))
        return all(np.abs(np.median(edge, axis=(0, 1)) - center).max() > 24 * exposure
                   for edge in edges)

    if all(score_panel(x, y) for x, y in ((.42, .268), (.42, .763), (.195, .50), (.64, .50))):
        return "score_panels"

    # The score breakdown is slanted. Sample the *overlay*, never the table,
    # avatar or title art. A blue patch alone (common on other skins) is not a result.
    def band(x0, x1, intercept, slope, radius):
        xs = np.arange(round(x0*w), round(x1*w))
        ys = np.rint(h * (intercept - slope * xs / w)).astype(int)
        dy = max(1, round(radius*h))
        return rgb[ys[None, :] + np.arange(-dy, dy+1)[:, None], xs, :3].astype(np.int16)

    # The thin lower rule, the row of white tiles above and the panel between
    # must agree across many columns. No action is inferred from these bands.
    r, g, b = band(.65, .96, .898, .218, .017).transpose(2, 0, 1)
    if ((r - b > 50 * exposure) & (r > g) & (g > b)).any(0).mean() > .57:
        tiles = band(.42, .84, .264, .20, .035)
        r, g, b = band(.76, .96, .63, .20, .088).transpose(2, 0, 1)
        light = tiles.min(2)
        white = (light > max(164 * exposure, np.percentile(light, 85) - 24 * exposure)).mean(0) > .32
        if white.mean() > .61 and np.count_nonzero(np.diff(white)) >= 8 and (
                (b - r > 44 * exposure) & (b > g) & (g > r)).mean() > .62:
            return "hand_breakdown"

    # Short white two-character end title. Check the score bars before
    # considering the older dark-screen/portrait cue: some skins cover both.
    title = region(.45, .04, .10, .075).min(2) > 180 * exposure
    cols = np.flatnonzero(title.any(0))
    if not len(cols) or title.mean(0).max() <= .20 or not .042*w < np.ptp(cols) < .065*w:
        return None
    groups = np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1)
    if len(groups) != 2 or not all(.015*w < len(group) < .031*w for group in groups):
        return None
    first = region(.44, .17, .35, .10).astype(np.int16)
    second = region(.49, .36, .34, .11).astype(np.int16)
    if ((first[:, :, 0] - first[:, :, 2] > 55 * exposure).mean() > .18
            and (second[:, :, 2] - second[:, :, 0] > 37 * exposure).mean() > .13
            and all((bar.min(2) > 170 * exposure).mean() > .025 for bar in (first, second))):
        return "rank_bars"
    if (region(.5, .16, .43, .73).mean() < 72 * exposure
            and (region(.04, .16, .4, .68).min(2) > 190 * exposure).mean() > .045):
        return "end_title"
    return None


def active_table(frame):
    """Detect central turn counter together with the hero tile strip.
    Ignore animated mat pixels and reject dimmed end-of-game overlays.
    """
    h,w = frame.shape[:2]
    if w < 400 or h < 225:
        return False
    r,g,b = frame[round(.346*h):round(.444*h),round(.455*w):round(.545*w),:3].astype(np.int16).transpose(2,0,1)
    cyan=(g-r>46)&(b-r>46)&(g>114)&(abs(g-b)<63)
    if cyan.mean()<.018 or (g<108).mean()<.28:
        return False
    hand=frame[round(.89*h):round(.98*h),round(.135*w):round(.73*w),:3]
    light=(hand.min(2)>145)&(np.ptp(hand,axis=2)<75)
    return bool((light.mean(0)>.42).mean()>.20 and (hand.max(2)<130).mean()>.02)


class WindowVisionRecognizer:
    """Combines background-invariant WinRT OCR, structural card checks, and ZNCC templates."""

    _WRONG_SUBMENU_HEADERS = (
        "商店", "杂货屋", "背景屋", "祈愿屋", "插画屋", "福袋", "宿舍", "更换服饰", "服饰",
        "装扮", "仓库", "物品", "牌谱", "图鉴", "寻觅", "活动", "比赛场", "大会", "友人场",
        "设置", "公告", "邮件", "邮箱", "成就", "社交", "排行", "观战",
    )
    _TIER_HEADER_PATTERNS = {
        "copper": re.compile(r"[铜銅][之の][间问门間]|[铜銅][间问门間]|copper|bronze"),
        "silver": re.compile(r"[银銀][之の][间问门間]|[银銀][间问门間]|silver"),
        "gold": re.compile(r"金[之の][间问门間]|金[间问门間]|gold"),
        "jade": re.compile(r"玉[之の][间问门間]|玉[间问门間]|jade"),
        "king": re.compile(r"王座|throne"),
    }
    _TIER_SUBTITLE_PATTERNS = {
        "copper": re.compile(r"初心者.{0,3}雀士|初心.{0,3}雀士|novice.{0,4}adept"),
        "silver": re.compile(r"雀士.{0,3}雀[傑杰]|雀士[、,，/·\s]{1,3}雀|adept.{0,4}expert"),
        "gold": re.compile(r"雀[傑杰]?[、,，/·\s]{1,3}雀豪|雀[傑杰]?[、,，/·\s]{1,3}雀(?![士聖圣])|expert.{0,4}master"),
        "jade": re.compile(r"雀豪.{0,3}雀[聖圣]|master.{0,4}saint"),
        "king": re.compile(r"雀[聖圣].{0,3}魂天|saint.{0,4}celestial"),
    }
    _MODE_PATTERNS = {
        "round_east_4p": re.compile(r"(四人|4人|4p).{0,4}[东東]|four.{0,4}east"),
        "round_south_4p": re.compile(r"(四人|4人|4p).{0,4}南|four.{0,4}south"),
        "round_east_3p": re.compile(r"(三人|3人|3p).{0,4}[东東]|three.{0,4}east"),
        "round_south_3p": re.compile(r"(三人|3人|3p).{0,4}南|three.{0,4}south"),
    }

    def __init__(
        self,
        templates_dir: Optional[Path] = None,
        *,
        use_ocr: bool = True,
        ocr_fn: Optional[Callable[[np.ndarray], List[Dict[str, Any]]]] = None,
    ) -> None:
        self.templates_dir = Path(templates_dir) if templates_dir else DEFAULT_VISION_TEMPLATES_DIR
        self._templates: Dict[str, np.ndarray] = {}
        self.use_ocr = bool(use_ocr)
        self._ocr_fn = ocr_fn
        self.reload_templates()

    def reload_templates(self) -> List[str]:
        self._templates.clear()
        if not self.templates_dir.exists() or Image is None:
            return []
        for p in sorted(self.templates_dir.glob("*.png")):
            try:
                img = Image.open(p).convert("RGB")
                self._templates[p.stem] = np.asarray(img, dtype=np.uint8)
            except Exception:
                continue
        return sorted(self._templates.keys())

    def save_roi_template(self, name: str, frame_rgb: np.ndarray, bbox_1280: Tuple[int, int, int, int]) -> Path:
        self.templates_dir.mkdir(parents=True, exist_ok=True)
        x, y, w, h = [int(v) for v in bbox_1280]
        crop = frame_rgb[max(0, y) : min(720, y + h), max(0, x) : min(1280, x + w)]
        out = self.templates_dir / f"{name}.png"
        save_rgb_image(out, crop)
        self._templates[name] = crop.copy()
        return out

    def _try_template(
        self,
        tpl_name: str,
        frame_rgb: np.ndarray,
        roi_1280: Optional[Tuple[int, int, int, int]],
        threshold: float = 0.78,
        *,
        allow_global_fallback: bool = True,
    ) -> Optional[VisionTarget]:
        tpl = self._templates.get(tpl_name)
        if tpl is None:
            return None
        fh, fw = int(frame_rgb.shape[0]), int(frame_rgb.shape[1])
        scaled_roi: Optional[Tuple[int, int, int, int]] = None
        if roi_1280 is not None:
            sx = fw / 1280.0
            sy = fh / 720.0
            # Expand nominal ROI slightly before falling back globally across zoom ranges
            pad_x = max(16, int(round((roi_1280[2] - roi_1280[0]) * 0.18)))
            pad_y = max(12, int(round((roi_1280[3] - roi_1280[1]) * 0.18)))
            scaled_roi = (
                max(0, int(round(roi_1280[0] * sx)) - pad_x),
                max(0, int(round(roi_1280[1] * sy)) - pad_y),
                min(fw, int(round(roi_1280[2] * sx)) + pad_x),
                min(fh, int(round(roi_1280[3] * sy)) + pad_y),
            )
        hit = match_template_zncc(
            frame_rgb,
            tpl,
            roi_1280=scaled_roi,
            scales=DEFAULT_WIDE_SCALES,
            threshold=threshold,
            allow_global_fallback=allow_global_fallback,
        )
        if hit is not None:
            hit.name = tpl_name
        return hit

    def _run_ocr(
        self,
        ocr_rgb: np.ndarray,
        precomputed_lines: Optional[List[Dict[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        if precomputed_lines is not None:
            out: List[Dict[str, Any]] = []
            for item in precomputed_lines:
                txt = str(item.get("text") or "").strip()
                if not txt:
                    continue
                x0 = float(item.get("x0", item.get("cx", 0.0)))
                y0 = float(item.get("y0", item.get("cy", 0.0)))
                x1 = float(item.get("x1", x0 + 20.0))
                y1 = float(item.get("y1", y0 + 20.0))
                cx = float(item.get("cx", (x0 + x1) * 0.5))
                cy = float(item.get("cy", (y0 + y1) * 0.5))
                out.append(
                    {
                        "text": txt,
                        "norm": _normalize_ocr_text(txt),
                        "x0": x0,
                        "y0": y0,
                        "x1": x1,
                        "y1": y1,
                        "cx": cx,
                        "cy": cy,
                        "u0": float(item.get("u0", x0 / 1280.0)),
                        "v0": float(item.get("v0", y0 / 720.0)),
                        "u1": float(item.get("u1", x1 / 1280.0)),
                        "v1": float(item.get("v1", y1 / 720.0)),
                        "u": float(item.get("u", cx / 1280.0)),
                        "v": float(item.get("v", cy / 720.0)),
                    }
                )
            return out
        if not self.use_ocr:
            return []
        if float(ocr_rgb.std()) < 4.5:
            return []
        if self._ocr_fn is not None:
            return self._ocr_fn(ocr_rgb)
        return _get_shared_ocr_worker().recognize(ocr_rgb)

    def analyze_screen_state(
        self,
        frame_rgb: np.ndarray,
        *,
        expected_phase: Optional[str] = None,
        ocr_rgb: Optional[np.ndarray] = None,
        ocr_lines: Optional[List[Dict[str, Any]]] = None,
        viewport_transform: Optional[Dict[str, Any]] = None,
    ) -> VisionAnalysis:
        """Classify Majsoul screen & localize interactive controls without trusting rigid pixel coords."""
        targets: Dict[str, VisionTarget] = {}
        locked_tiers: List[str] = []
        fh, fw = int(frame_rgb.shape[0]), int(frame_rgb.shape[1])

        def _scale_roi_1280(r: Tuple[int, int, int, int]) -> Tuple[int, int, int, int]:
            sx, sy = fw / 1280.0, fh / 720.0
            return (
                max(0, int(round(r[0] * sx))),
                max(0, int(round(r[1] * sy))),
                min(fw, max(1, int(round(r[2] * sx)))),
                min(fh, max(1, int(round(r[3] * sy)))),
            )

        def _to_frame_xy(u: float, v: float) -> Tuple[float, float]:
            return (float(u) * fw, float(v) * fh)

        def _to_1280_xy(rx: float, ry: float) -> Tuple[float, float]:
            return (rx * 1280.0 / float(max(1, fw)), ry * 720.0 / float(max(1, fh)))

        if active_table(frame_rgb):
            return VisionAnalysis(screen="in_game",confidence=.97,
                                  details={"table_theme":_table_theme(frame_rgb),"active_table":True})

        lines = self._run_ocr(ocr_rgb if ocr_rgb is not None else frame_rgb, precomputed_lines=ocr_lines)
        if (not lines and ocr_lines is None and ocr_rgb is not None and ocr_rgb is not frame_rgb
                and (ocr_rgb.shape != frame_rgb.shape or not np.array_equal(ocr_rgb, frame_rgb))):
            # High-res raw16 downscale can blur/thin dark-background settlement text ('確認', '511/800'); fallback to 720p native OCR!
            if self.use_ocr and self._ocr_fn is None:
                lines = _get_shared_ocr_worker().recognize(frame_rgb, native=True)
            else:
                lines = self._run_ocr(frame_rgb, precomputed_lines=None)
        # Upsampling or mid-scale resizing can erase thin dark-screen labels. Retry built-in OCR at native resolution.
        if (ocr_lines is None and self.use_ocr and self._ocr_fn is None
                and not any(len(ln["norm"]) > 1 for ln in lines)
                and 960 <= fw <= 2600 and float(frame_rgb.std()) >= 4.5):
            lines = _get_shared_ocr_worker().recognize(frame_rgb, native=True) or lines
        has_ocr = len(lines) > 0

        # Ensure every line carries dimensionless (u, v) fractional geometry across arbitrary resolutions
        for ln in lines:
            if "u" not in ln:
                ln["u"] = float(ln["cx"]) / 1280.0
            if "v" not in ln:
                ln["v"] = float(ln["cy"]) / 720.0
            if "u0" not in ln:
                ln["u0"] = float(ln["x0"]) / 1280.0
                ln["v0"] = float(ln["y0"]) / 720.0
                ln["u1"] = float(ln["x1"]) / 1280.0
                ln["v1"] = float(ln["y1"]) / 720.0

        # ---- Relative Topological OCR Partitioning (immune to scale & aspect changes) ----
        header_lines = [ln for ln in lines if ln["u"] <= 0.44 and ln["v"] <= 0.25]
        drawer_header_lines = [ln for ln in lines if ln["u"] >= 0.44 and 0.10 <= ln["v"] <= 0.34]
        top_right_lines = [ln for ln in lines if ln["u"] >= 0.35 and ln["v"] <= 0.24]
        right_lines = [ln for ln in lines if ln["u"] >= 0.42 and 0.08 <= ln["v"] <= 0.94]
        bottom_dock_lines = [ln for ln in lines if ln["v"] >= 0.72]
        bottom_left_lines = [ln for ln in lines if ln["u"] <= 0.52 and ln["v"] >= 0.56]
        bottom_right_lines = [ln for ln in lines if ln["u"] >= 0.54 and ln["v"] >= 0.65]
        bottom_lines = [ln for ln in lines if ln["u"] >= 0.36 and ln["v"] >= 0.62]
        center_lines = [ln for ln in lines if 0.12 <= ln["u"] <= 0.88 and 0.12 <= ln["v"] <= 0.92]
        left_tabs = [ln for ln in lines if ln["u"] <= 0.32 and 0.12 <= ln["v"] <= 0.88]

        header_text = "".join(ln["norm"] for ln in header_lines)
        drawer_header_text = "".join(ln["norm"] for ln in drawer_header_lines)
        top_right_text = "".join(ln["norm"] for ln in top_right_lines)
        full_text = "".join(ln["norm"] for ln in lines)

        # Special promotion modal: Majsoul '雀力认定 / 认定书' scroll (has top-right red '×' close button instead of gold '确认')
        cert_hit = _detect_rank_certificate_scroll(frame_rgb, full_text=full_text)
        if cert_hit is not None:
            cert_target, cert_meta = cert_hit
            targets["dialog_confirm"] = cert_target
            _map_client_targets(targets, viewport_transform, fw, fh)
            return VisionAnalysis(
                screen="dialog",
                confidence=cert_target.score,
                targets=targets,
                locked_tiers=[],
                details={
                    "table_theme": _unknown_theme(),
                    "ocr_lines": len(lines),
                    "ocr_sample": [ln["text"] for ln in lines[:12]],
                    "dialog_text": "雀力认定书（段位晋升）",
                    **cert_meta,
                },
            )

        # Collect landmark correspondences [(canonical_1280_xy, actual_1280_xy)] for live affine fit
        calib_pairs: List[Tuple[Tuple[float, float], Tuple[float, float]]] = []

        # Lobby top-bar landmarks
        lobby_top_keywords = ("活动", "邮件", "排行", "排名", "公告")
        lobby_top_hits = sum(1 for kw in lobby_top_keywords if kw in top_right_text)
        if _norm_contains_any(header_text, ("称号", "暂无")):
            lobby_top_hits += 1
        for ln in header_lines:
            if _norm_contains_any(ln["norm"], ("称号", "暂无")):
                calib_pairs.append(((190.0, 27.0), (ln["u"] * 1280.0, ln["v"] * 720.0)))
                break
        # Note: intentionally do NOT add merged top-right OCR ('活动/邮件/排名/公告') to calib_pairs,
        # because partial icon OCR shifts its horizontal centroid by 30-60px and corrupts 2-point affine fits.

        # Right-panel Ranked/Mode drawer (scale-invariant template + relative header search; NEVER search left character half!)
        drawer_back_tpl = self._try_template(
            "ranked_drawer_back",
            frame_rgb,
            (640, 100, 960, 260),
            threshold=0.72,
            allow_global_fallback=False,
        )
        if drawer_back_tpl is not None and drawer_back_tpl.used_template:
            calib_pairs.append(((815.0, 175.0), (drawer_back_tpl.x_1280, drawer_back_tpl.y_720)))
        mode_rows = _mode_rows(right_lines)
        if (ocr_lines is None and self.use_ocr and self._ocr_fn is None
                and ocr_rgb is not None and expected_phase not in ("matching", "settling")
                and not _mode_card_layout(mode_rows)):
            mode_rows = _drawer_rows(ocr_rgb, frame_rgb) or mode_rows
        mode_card_layout = _mode_card_layout(mode_rows)
        in_ranked_drawer = bool(
            mode_card_layout
            or drawer_back_tpl is not None
            or _norm_contains_any(drawer_header_text, ("返回", "戻る", "之间", "之问", "の間", "段位戦"))
        )

        # Non-ranked submenu headers or left navigation tabs
        # A room badge with a player count is not a menu title.
        menu_header = "".join(ln["norm"] for ln in header_lines
                              if not re.search(r"(?:友人场|比赛场|大会)[·•.・-]?[三四34]人", ln["norm"]))
        wrong_sub_name = _norm_contains_any(menu_header, self._WRONG_SUBMENU_HEADERS)
        if not wrong_sub_name and not in_ranked_drawer:
            # '雀士' only indicates the character submenu when it sits in the title area right of the rank medallion.
            if any("雀士" in ln["norm"] and ln["u"] >= 0.085 for ln in header_lines):
                wrong_sub_name = "雀士"
        if not wrong_sub_name and lobby_top_hits < 2 and not in_ranked_drawer:
            for lt in left_tabs:
                hit_tab = _norm_contains_any(
                    lt["norm"],
                    ("杂货屋", "祈愿屋", "背景屋", "插画屋", "福袋", "景屋", "服饰", "装扮"),
                )
                if hit_tab:
                    wrong_sub_name = hit_tab
                    break
        from .lobby_nav import lobby_landmarks, submenu_back
        from .nav_labels import overlay
        nav_back = None if in_ranked_drawer else submenu_back(frame_rgb, lines, wrong_sub_name)
        if nav_back:
            wrong_sub_name = wrong_sub_name or nav_back["menu"]
        header_has_room_word = _norm_contains_any(drawer_header_text, ("之间", "之问", "之门", "の間", "room", "throne"))
        header_tier_name: Optional[str] = None
        if not wrong_sub_name:
            # Match '< 返回 X之間' ONLY in right-side drawer_header_text (u>=0.50), NEVER top-left in-game room badge ('銀之間·四人東')!
            for tk, pat in self._TIER_HEADER_PATTERNS.items():
                if pat.search(drawer_header_text):
                    header_tier_name = tk
                    break
            if header_tier_name is None and header_has_room_word and "段位" not in drawer_header_text:
                # OCR garbled the tier prefix (e.g. '銅之間' -> '飼之間'), but '< 返回 X之間' is unambiguously mode_select!
                header_tier_name = "room"
        header_is_ranked_hall = ("段位" in drawer_header_text) or (
            in_ranked_drawer
            and "返回" in drawer_header_text
            and not header_has_room_word
            and header_tier_name is None
        )

        # Lobby landmarks via OCR anywhere in right-half column
        _has_settle_or_modal_cue = _norm_contains_any(
            full_text,
            ("终局", "終局", "牌谱确认", "牌譜確認", "参加", "再来一场", "再来一局",
             "もう一局", "もう一度", "获得奖励", "獲得獎勵", "報酬獲得", "対局結果", "对战结果"),
        )
        lobby_ranked_ln: Optional[Dict[str, Any]] = None
        lobby_nav_hits = 0
        for ln in right_lines:
            nm = ln["norm"]
            if (
                "段位" in nm
                and 0.10 <= ln["v"] <= 0.50
                and ln["u"] >= 0.62
                and not _norm_contains_any(nm, ("之", "间", "間", "问", "返回", "戻る", "·", "参加", "?", "？", "再来", "一局"))
            ):
                lobby_ranked_ln = ln
                lobby_nav_hits += 1
            elif _norm_contains_any(nm, ("比赛场", "比赛", "友人场", "友人", "修罗", "交流赛")):
                lobby_nav_hits += 1
        lobby_dock_hits = sum(
            1 for ln in bottom_dock_lines if _norm_contains_any(ln["norm"], ("商店", "寻觅", "宿舍", "仓库", "牌谱", "图鉴", "好友"))
        )
        nav = lobby_landmarks(lines)
        # Retry the menu text separately. Convert from crop-local fractions
        # before combining the result with full-screen landmarks.
        if (ocr_lines is None and self.use_ocr and self._ocr_fn is None
                and expected_phase in ("navigating","selecting_tier",None)
                and not (nav["ranked"] or wrong_sub_name or in_ranked_drawer or header_tier_name)
                and not _has_settle_or_modal_cue
                and not _norm_contains_any(full_text, ("终局","終局","匹配中","再来","对局结果"))):
            source = ocr_rgb if ocr_rgb is not None else frame_rgb
            sh,sw = source.shape[:2]
            x0,x1,y0,y1 = round(sw*.50),round(sw*.94),round(sh*.12),round(sh*.81)
            region = source[y0:y1,x0:x1]
            local = self._run_ocr(region, precomputed_lines=None) if region.size else []
            relocated = [dict(ln, u=(x0+ln["u"]*(x1-x0))/sw,
                              v=(y0+ln["v"]*(y1-y0))/sh) for ln in local]
            if relocated:
                nav = lobby_landmarks(lines + relocated)

        lobby_ranked_ln = nav["ranked"] or lobby_ranked_ln
        ocr_is_lobby = (
            not wrong_sub_name
            and not in_ranked_drawer
            and not header_is_ranked_hall
            and header_tier_name is None
            and not _has_settle_or_modal_cue
            and (
                lobby_ranked_ln is not None
                or lobby_nav_hits >= 1
                or nav["lobby"]
                or lobby_dock_hits >= 2
                or lobby_top_hits >= 2
                or (lobby_top_hits >= 1 and lobby_dock_hits >= 1)
            )
        )

        # Dynamic Foreground Modal Contour + Pill Segmentation MUST run before tier/mode card extraction
        # so modal sentences like "段位場·銅之間·四人南" don't impersonate tier/mode buttons!
        modal_bbox, modal_pills = segment_foreground_modal_and_buttons(frame_rgb)
        if modal_bbox is not None:
            ocr_is_lobby = False

        ocr_dialog_btn: Optional[Dict[str, Any]] = None
        ocr_dismiss_btn: Optional[Dict[str, Any]] = None
        ocr_dialog_msg = False
        dialog_text_parts: List[str] = []
        if modal_bbox is not None:
            mx, my, mw, mh = modal_bbox
            mu0, mv0 = (mx / float(fw)) - 0.04, (my / float(fh)) - 0.04
            mu1, mv1 = ((mx + mw) / float(fw)) + 0.04, ((my + mh) / float(fh)) + 0.05
        else:
            mu0, mv0, mu1, mv1 = 0.22, 0.16, 0.78, 0.86

        confirm_candidates: List[Dict[str, Any]] = []
        dismiss_candidates: List[Dict[str, Any]] = []
        for ln in center_lines:
            nm = ln["norm"]
            in_modal_region = (mu0 <= ln["u"] <= mu1 and mv0 <= ln["v"] <= mv1)
            # In Majsoul's right-side ranked drawer (< 返回 银之间), locked 3P cards display red '段位不符' at u >= 0.56.
            # Never treat drawer card lock stamps as a foreground blocking modal when no modal_bbox exists!
            is_drawer_card_region = bool(in_ranked_drawer and modal_bbox is None and ln["u"] >= 0.54)
            if in_modal_region and not is_drawer_card_region:
                dialog_text_parts.append(str(ln.get("text") or "").strip())
            # Explanatory sentences containing a verb are not controls.
            if (in_modal_region and not is_drawer_card_region
                    and ln["v"] >= mv0 + .35 * (mv1 - mv0)
                    and nm in ("确定", "确认", "確定", "確認", "確認する", "知道了", "好的", "はい", "次へ",
                               "了解", "受取", "受け取る", "立即重试", "立即重连", "重新连接", "重新登录",
                               "重连", "重试", "再接続", "reconnect", "retry", "ok", "yes", "confirm", "是")):
                confirm_candidates.append(ln)
            if (in_modal_region and not is_drawer_card_region
                    and ln["u"] >= 0.48
                    and ln["v"] >= mv0 + .35 * (mv1 - mv0)
                    and nm in ("いいえ", "取消", "否", "不退出", "cancel", "no")):
                dismiss_candidates.append(ln)
            if in_modal_region and not is_drawer_card_region and (
                _norm_contains_any(
                    nm,
                    (
                        "段位不符", "段位不足", "铜币不足", "尚未获得", "未解锁", "无法进入", "服务器", "伺服器",
                        "无法正常连", "连接失败", "连接已断", "断开连接", "连接错误", "连接异常", "连接超时",
                        "请求超时", "网络异常", "网络错误", "通信异常", "通信错误", "发生错误",
                        "重新连接", "重连", "请重新登", "掉线", "挂机", "托管", "确认退出",
                        "ゲームを终了", "ゲームを終了", "终了しますか", "終了しますか", "退出游戏", "退出遊戲", "quitgame", "exitgame",
                        "维护", "网络中断", "连接中断", "请求失败", "错误码", "切换线", "切换绵路",
                        "晋升", "升段", "昇段", "昇格", "ランクアップ", "段位提升", "段位晋升", "恭喜晋升", "恭喜升段",
                        "メンテナンス", "保守", "点検", "切断", "無操作", "通信エラー", "タイムアウト", "ログインし直",
                        "段位が", "足りません", "入場できません", "参加できません", "未解放", "条件を満た",
                        "获得奖励", "獲得獎勵", "领取成功", "領取成功", "報酬獲得", "獲得しました", "ギフト獲得",
                        "maintenance", "disconnected", "relogin", "connectionlost", "reconnect", "timeout",
                        "networkerror", "promotion", "rankup", "rewardobtained", "rewardsclaimed",
                        "要再进行", "匹配对局", "マッチング",
                    ),
                )
                or (
                    _norm_contains_any(
                        nm,
                        (
                            "再来一场", "再来一局", "继续匹配", "再战",
                            "もう一局", "もう一回", "もう一度", "续けて", "次の对局",
                            "playagain", "rematch", "anothergame", "anotherround", "anothermatch",
                            "nextmatch", "nextgame", "continuematching", "matchagain", "queueagain",
                        ),
                    )
                    and in_modal_region
                    and ln["v"] <= (mv0 + 0.65 * (mv1 - mv0))
                )
                or (
                    in_modal_region
                    and ln["v"] <= (mv0 + 0.65 * (mv1 - mv0))
                    and _norm_contains_any(nm, ("一局", "参加"))
                    and _norm_contains_any(full_text, ("段位", "对局", "対局", "银", "銀", "铜", "銅", "金", "玉", "王座"))
                )
            ):
                ocr_dialog_msg = True
        dialog_text_joined = " | ".join(p for p in dialog_text_parts if p)[:160]

        if len(confirm_candidates) == 1:
            ocr_dialog_btn = confirm_candidates[0]
        if len(dismiss_candidates) == 1:
            ocr_dismiss_btn = dismiss_candidates[0]

        _dialog_norm = _normalize_ocr_text(dialog_text_joined)
        is_exit_game_dialog = bool(
            ocr_dialog_msg
            and _norm_contains_any(
                _dialog_norm,
                ("ゲームを终了", "终了しますか", "退出游戏", "quitgame", "exitgame", "areyousureyouwanttoquit"),
            )
            and not _norm_contains_any(_dialog_norm, ("匹配", "对局", "登出", "注销", "logout", "purchase", "购买"))
        )
        if is_exit_game_dialog:
            ocr_dialog_btn = None

        # Tier list items via OCR anywhere in right column (suppressed when blocking dialog modal is visible)
        ocr_tiers: Dict[str, Dict[str, Any]] = {}
        if not ocr_dialog_msg:
            for ln in right_lines:
                if ln["v"] < 0.22 or (ln["v"] <= .34 and header_tier_name and not header_is_ranked_hall):
                    continue
                nm = ln["norm"]
                raw_txt = str(ln.get("text") or "")
                # Ignore drawer header ('< 返回 銀之間'), settlement chests ('銀之寶匣'), and modal summary sentences ("段位場·銅之間·四人南")
                if "返回" in nm or "戻る" in nm or "·" in raw_txt or "?" in raw_txt or "？" in raw_txt or _norm_contains_any(nm, ("进行", "匹配对局", "再来", "宝匣", "宝箱", "查看牌", "牌谱", "终局", "称号")):
                    continue
                matched_tk: Optional[str] = None
                is_subtitle = False
                for tk, pat in self._TIER_HEADER_PATTERNS.items():
                    if pat.search(nm):
                        matched_tk = tk
                        break
                if matched_tk is None:
                    for tk, pat in self._TIER_SUBTITLE_PATTERNS.items():
                        if pat.search(nm) or pat.search(raw_txt.replace(" ", "")):
                            matched_tk = tk
                            is_subtitle = True
                            break
                if matched_tk is not None and matched_tk not in ocr_tiers:
                    # Subtitle sits directly below the banner title; shift slightly up onto the card center.
                    v_adj = max(0.20, ln["v"] - 0.045) if is_subtitle else ln["v"]
                    ocr_tiers[matched_tk] = {
                        **ln,
                        "u": ln["u"],
                        "v": v_adj,
                        "cx": ln["u"] * 1280.0,
                        "cy": v_adj * 720.0,
                    }
            # If two non-adjacent tiers are visible (e.g. JP OCR read copper & gold subtitles while skipping silver),
            # interpolate the missing intermediate tier card directly at the vertical midpoint.
            _order = ("copper", "silver", "gold", "jade", "king")
            for idx_a in range(len(_order) - 2):
                ta, tm, tb = _order[idx_a], _order[idx_a + 1], _order[idx_a + 2]
                if ta in ocr_tiers and tb in ocr_tiers and tm not in ocr_tiers:
                    dy = ocr_tiers[tb]["v"] - ocr_tiers[ta]["v"]
                    dx = abs(ocr_tiers[tb]["u"] - ocr_tiers[ta]["u"])
                    if 0.16 <= dy <= 0.42 and dx <= 0.15:
                        mu = 0.5 * (ocr_tiers[ta]["u"] + ocr_tiers[tb]["u"])
                        mv = 0.5 * (ocr_tiers[ta]["v"] + ocr_tiers[tb]["v"])
                        ocr_tiers[tm] = {
                            "text": f"interp:{tm}",
                            "norm": tm,
                            "u": mu,
                            "v": mv,
                            "u0": mu - 0.08,
                            "u1": mu + 0.08,
                            "v0": mv - 0.04,
                            "v1": mv + 0.04,
                            "cx": mu * 1280.0,
                            "cy": mv * 720.0,
                        }

        # Round mode pills (四人东/南, 三人东/南) anywhere in right-half drawer (never inside a modal or settlement screen)
        ocr_modes: Dict[str, Dict[str, Any]] = {}
        if not ocr_dialog_msg and modal_bbox is None and not _has_settle_or_modal_cue:
            for ln in right_lines:
                raw_txt = str(ln.get("text") or "")
                if "·" in raw_txt or "?" in raw_txt or "？" in raw_txt or _norm_contains_any(ln["norm"], ("进行", "匹配对局", "再来", "参加", "一局")):
                    continue
                for mk, pat in self._MODE_PATTERNS.items():
                    if pat.search(ln["norm"]) and mk not in ocr_modes:
                        ocr_modes[mk] = {
                            **ln,
                            "cx": ln["u"] * 1280.0,
                            "cy": ln["v"] * 720.0,
                        }

        # Queue matching indicators (relative lower-left & center-modal without fixed X/Y clamps)
        ocr_matching_ln: Optional[Dict[str, Any]] = None
        ocr_bottom_left_queue_ln: Optional[Dict[str, Any]] = None
        ocr_cancel_btn: Optional[Dict[str, Any]] = None
        bl_timer_sec: Optional[int] = None
        bl_timer_str: Optional[str] = None
        bl_timer_bbox_raw: Optional[Tuple[float, float, float, float]] = None
        for ln in center_lines:
            nm = ln["norm"]
            if _norm_contains_any(nm, ("正在匹配", "配对中", "匹配中", "队列中", "排队中", "寻找对手", "正在寻找", "等待匹配", "取消匹配", "matching")):
                ocr_matching_ln = ln
            if "取消" in nm and 0.28 <= ln["u"] <= 0.72 and 0.50 <= ln["v"] <= 0.92:
                ocr_cancel_btn = ln
        bl_box_has_context = False
        for ln in bottom_left_lines:
            nm = ln["norm"]
            if _norm_contains_any(nm, ("配对中", "等待配对", "队列中", "队列", "排队中", "匹配中", "寻找对手", "正在寻找", "等待匹配", "匹配队列", "matching", "searching", "マッチング", "対局検索", "検索中", "予約中", "预约中", "预約中", "予约中")):
                ocr_bottom_left_queue_ln = ln
                if ocr_matching_ln is None:
                    ocr_matching_ln = ln
            if _norm_contains_any(nm, ("配对", "队列", "排队", "匹配", "之间", "之问", "四人", "三人", "4p", "3p", "copper", "silver", "gold", "jade", "king", "matching", "searching", "対局", "検索")):
                bl_box_has_context = True
            if ln["u"] <= 0.45 and ln["v"] >= 0.65 and bl_timer_sec is None:
                parsed = _parse_queue_timer_seconds(nm)
                if parsed is not None:
                    bl_timer_sec, bl_timer_str = parsed
                    bl_timer_bbox_raw = (ln["u0"] * fw, ln["v0"] * fh, ln["u1"] * fw, ln["v1"] * fh)
            if "取消" in nm and ocr_cancel_btn is None:
                ocr_cancel_btn = ln

        # Targeted bottom-left crop OCR when full-frame OCR missed the tiny queue bar during matching
        if (
            expected_phase == "matching"
            and ocr_bottom_left_queue_ln is None
            and bl_timer_sec is None
            and ocr_lines is None
            and self.use_ocr
        ):
            src_ocr = ocr_rgb if ocr_rgb is not None else frame_rgb
            sh, sw = int(src_ocr.shape[0]), int(src_ocr.shape[1])
            cy0 = int(round(sh * 0.78))
            cx1 = int(round(sw * 0.38))
            if (sh - cy0) >= 32 and cx1 >= 80:
                bl_crop = src_ocr[cy0:sh, 0:cx1]
                crop_lines = self._run_ocr(bl_crop, precomputed_lines=None)
                for cln in crop_lines:
                    # Remap crop normalized coordinates (0..1) into full-frame (u, v)
                    u0_m = float(cln["u0"]) * (cx1 / float(max(1, sw)))
                    u1_m = float(cln["u1"]) * (cx1 / float(max(1, sw)))
                    v0_m = (cy0 + float(cln["v0"]) * (sh - cy0)) / float(max(1, sh))
                    v1_m = (cy0 + float(cln["v1"]) * (sh - cy0)) / float(max(1, sh))
                    mapped = {
                        **cln,
                        "u0": u0_m, "u1": u1_m, "v0": v0_m, "v1": v1_m,
                        "u": 0.5 * (u0_m + u1_m), "v": 0.5 * (v0_m + v1_m),
                        "x0": u0_m * 1280.0, "x1": u1_m * 1280.0,
                        "y0": v0_m * 720.0, "y1": v1_m * 720.0,
                        "cx": 0.5 * (u0_m + u1_m) * 1280.0, "cy": 0.5 * (v0_m + v1_m) * 720.0,
                    }
                    nm = mapped["norm"]
                    if ocr_bottom_left_queue_ln is None and _norm_contains_any(
                        nm, ("配对中", "等待配对", "队列中", "队列", "排队中", "匹配中", "寻找对手", "正在寻找", "等待匹配", "匹配队列", "matching", "searching", "マッチング", "対局検索", "検索中", "予約中", "预约中", "预約中", "予约中")
                    ):
                        ocr_bottom_left_queue_ln = mapped
                        if ocr_matching_ln is None:
                            ocr_matching_ln = mapped
                    if _norm_contains_any(nm, ("配对", "队列", "排队", "匹配", "之间", "之问", "四人", "三人", "4p", "3p", "対局", "検索")):
                        bl_box_has_context = True
                    if bl_timer_sec is None:
                        parsed = _parse_queue_timer_seconds(nm)
                        if parsed is not None:
                            bl_timer_sec, bl_timer_str = parsed
                            bl_timer_bbox_raw = (u0_m * fw, v0_m * fh, u1_m * fw, v1_m * fh)

        reservation_panel, close_xy = _reservation_panel(frame_rgb)
        bl_queue_detected = bool(
            reservation_panel or ocr_bottom_left_queue_ln is not None
            or (bl_timer_sec is not None and (bl_box_has_context or expected_phase == "matching" or ocr_cancel_btn is not None))
        )
        if bl_timer_bbox_raw is None and ocr_bottom_left_queue_ln is not None:
            lw_raw = max(24.0, (ocr_bottom_left_queue_ln["u1"] - ocr_bottom_left_queue_ln["u0"]) * fw)
            lh_raw = max(12.0, (ocr_bottom_left_queue_ln["v1"] - ocr_bottom_left_queue_ln["v0"]) * fh)
            qx1 = ocr_bottom_left_queue_ln["u1"] * fw
            qy0 = ocr_bottom_left_queue_ln["v0"] * fh
            qy1 = ocr_bottom_left_queue_ln["v1"] * fh
            bl_timer_bbox_raw = (
                qx1 + max(4.0, 0.1 * lw_raw),
                qy0 - max(2.0, 0.2 * lh_raw),
                min(fw * 0.45, qx1 + max(90.0, 1.8 * lw_raw)),
                qy1 + max(2.0, 0.2 * lh_raw),
            )
        elif bl_timer_bbox_raw is None and expected_phase == "matching":
            bl_timer_bbox_raw = (0.08 * fw, 0.88 * fh, 0.24 * fw, 0.98 * fh)
        bl_timer_sig = compute_queue_timer_signature(frame_rgb, bl_timer_bbox_raw) if bl_timer_bbox_raw is not None else None

        # Settlement & rematch OCR anywhere in bottom half (简体 / 繁体 / 日文 / 英文)
        _SETTLE_AGAIN_KWS = (
            "再来一局", "再来一把", "再来一场", "继续匹配", "再次匹配", "继续游戏", "继续对局",
            "下一把", "下一场", "再战一局", "再战一场", "再战", "自动匹配",
            "もう一局", "もう一回", "もう一度", "续けて", "次の对局", "再对局",
            "playagain", "rematch", "anothergame", "anotherround", "anothermatch",
            "nextgame", "nextmatch", "continuematching", "matchagain", "queueagain",
        )
        _SETTLE_CONFIRM_KWS = (
            "确定", "确认", "確定", "確認", "继续", "下一局", "领取", "領取",
            "次へ", "はい", "终了", "終局", "了解", "confirm", "continue", "ok", "next", "claim",
        )
        ocr_settle_again_btn: Optional[Dict[str, Any]] = None
        for ln in bottom_lines:
            if _norm_contains_any(ln["norm"], _SETTLE_AGAIN_KWS):
                ocr_settle_again_btn = ln
                break
        ocr_settle_btn: Optional[Dict[str, Any]] = None
        for ln in bottom_right_lines:
            if ln is ocr_settle_again_btn or _norm_contains_any(ln["norm"], _SETTLE_AGAIN_KWS) or _norm_contains_any(
                ln["norm"], ("再来", "继续匹配", "再次匹配", "下一把", "下一场", "再战")
            ):
                continue
            if _norm_contains_any(ln["norm"], _SETTLE_CONFIRM_KWS):
                ocr_settle_btn = ln
                break
        # A cosmetic title such as 连胜之道 is visible during a live hand.
        # Require the count on the same OCR line for the streak cue.
        streak = any(re.search(r"(?:\d+连胜|连胜[:：x×]?\d+)", ln["norm"])
                     for ln in center_lines if .22 < ln["v"] < .83 and "连胜之道" not in ln["norm"])
        has_rank_pt_ratio = bool(
            any(re.search(r"\b\d{1,5}\s*/\s*\d{3,5}\b", ln["norm"]) and ln["u"] >= 0.72 and 0.30 <= ln["v"] <= 0.65 for ln in right_lines)
        )
        ocr_settle_context = bool(
            streak
            or has_rank_pt_ratio
            or _norm_contains_any(
                full_text,
                (
                    "终局", "終局", "对战结果", "对局结果", "对局结束", "段位分", "羁绊", "絆", "每日任务",
                    "累计", "铜币", "自摸", "经验", "点数", "得点", "胜率",
                    "一位", "二位", "三位", "四位", "任务完成", "奖励", "獎勵", "報酬", "獲得", "ギフト", "拦胡",
                    "满贯", "跳满", "倍满", "役满",
                    "宝匣", "宝箱", "查看牌", "查看牌谱", "牌谱确认", "牌譜確認", "牌谱を见る",
                    "再来一场", "再来一局", "再战", "自家", "暂无称号", "暂号", "最终得点",
                    "もう一局", "もう一回", "もう一度", "续けて", "次の对局",
                    "playagain", "rematch", "anothergame", "anotherround", "nextmatch",
                    "finalresults", "matchresults", "rankpoints", "viewlog", "gamelog",
                ),
            )
        )

        # Pre-detect bottom-right gold '確定' pill ONLY in far-right bottom corner (x>=1010, y>=590)
        # so it NEVER steals '再來一場' (x~840..1000) and NEVER latches onto lobby dock icons (y~568).
        warm_conf = _detect_warm_button(frame_rgb, _scale_roi_1280((1010, 590, 1275, 718)), min_pixels=200)
        _wc_bb = warm_conf.bbox_1280 if warm_conf is not None else None
        is_confirm_pill_shape = bool(
            _wc_bb is not None
            and _wc_bb[0] >= 1030
            and _wc_bb[1] >= 610
            and (_wc_bb[0] + _wc_bb[2]) <= 1272
            and (_wc_bb[1] + _wc_bb[3]) <= 712
            and 100 <= _wc_bb[2] <= 230
            and 32 <= _wc_bb[3] <= 72
            and (_wc_bb[2] / float(max(1, _wc_bb[3]))) >= 2.2
            and warm_conf is not None
            and warm_conf.score >= 0.85
        )
        has_strong_bottom_right_confirm = bool(
            warm_conf is not None
            and warm_conf.score >= 0.85
            and warm_conf.x_1280 >= 1020.0
            and warm_conf.y_720 >= 600.0
            and not ocr_is_lobby
            and not wrong_sub_name
            and not in_ranked_drawer
            and not ocr_dialog_msg
            and not ocr_tiers
            and not ocr_modes
        )

        # Targeted bottom-right strip OCR during settlement (or whenever a strong bottom-right confirm pill exists)
        # so stylized '再來一場 / 繼續匹配' button beside '確定' is never missed!
        if (
            ocr_settle_again_btn is None
            and (
                expected_phase == "settling"
                or ocr_settle_context
                or ocr_settle_btn is not None
                or has_strong_bottom_right_confirm
            )
            and not ocr_is_lobby
            and not wrong_sub_name
            and not in_ranked_drawer
            and not ocr_dialog_msg
            and ocr_lines is None
            and self.use_ocr
        ):
            src_ocr = ocr_rgb if ocr_rgb is not None else frame_rgb
            sh, sw = int(src_ocr.shape[0]), int(src_ocr.shape[1])
            sx0 = int(round(sw * 0.56))
            sy0 = int(round(sh * 0.80))
            if (sw - sx0) >= 120 and (sh - sy0) >= 36:
                br_crop = src_ocr[sy0:sh, sx0:sw]
                if self._ocr_fn is None:
                    br_lines = _get_shared_ocr_worker().recognize(br_crop, native=True)
                else:
                    br_lines = self._run_ocr(br_crop, precomputed_lines=None)
                for cln in br_lines:
                    u0_m = (sx0 + float(cln["u0"]) * (sw - sx0)) / float(max(1, sw))
                    u1_m = (sx0 + float(cln["u1"]) * (sw - sx0)) / float(max(1, sw))
                    v0_m = (sy0 + float(cln["v0"]) * (sh - sy0)) / float(max(1, sh))
                    v1_m = (sy0 + float(cln["v1"]) * (sh - sy0)) / float(max(1, sh))
                    mapped = {
                        **cln,
                        "u0": u0_m, "u1": u1_m, "v0": v0_m, "v1": v1_m,
                        "u": 0.5 * (u0_m + u1_m), "v": 0.5 * (v0_m + v1_m),
                        "x0": u0_m * 1280.0, "x1": u1_m * 1280.0,
                        "y0": v0_m * 720.0, "y1": v1_m * 720.0,
                        "cx": 0.5 * (u0_m + u1_m) * 1280.0, "cy": 0.5 * (v0_m + v1_m) * 720.0,
                    }
                    nm = mapped["norm"]
                    if ocr_settle_again_btn is None and _norm_contains_any(nm, _SETTLE_AGAIN_KWS):
                        ocr_settle_again_btn = mapped
                    elif ocr_settle_btn is None and mapped["u"] >= 0.78 and not _norm_contains_any(nm, _SETTLE_AGAIN_KWS) and _norm_contains_any(nm, _SETTLE_CONFIRM_KWS):
                        ocr_settle_btn = mapped
            # Tight pill-crop OCR at native resolution catches stylized gold '確認/確定/Continue'
            # even when wide strip OCR blurs or picks up adjacent hand tiles (e.g. '北 北').
            if (
                ocr_settle_btn is None
                and is_confirm_pill_shape
                and _wc_bb is not None
                and self._ocr_fn is None
                and not ocr_tiers
                and not ocr_modes
            ):
                _bx, _by, _bw, _bh = _wc_bb
                _pad = 6
                for _cand_img in ((src_ocr, frame_rgb) if src_ocr is not frame_rgb else (frame_rgb,)):
                    _ch, _cw = int(_cand_img.shape[0]), int(_cand_img.shape[1])
                    _px0 = max(0, int(round((_bx - _pad) * _cw / 1280.0)))
                    _py0 = max(0, int(round((_by - _pad) * _ch / 720.0)))
                    _px1 = min(_cw, int(round((_bx + _bw + _pad) * _cw / 1280.0)))
                    _py1 = min(_ch, int(round((_by + _bh + _pad) * _ch / 720.0)))
                    if (_px1 - _px0) >= 60 and (_py1 - _py0) >= 24:
                        _plines = _get_shared_ocr_worker().recognize(_cand_img[_py0:_py1, _px0:_px1], native=True)
                        _ptext = "".join(str(x.get("norm") or "") for x in _plines)
                        if (
                            _ptext
                            and not _norm_contains_any(_ptext, ("取消", "放弃", "放棄", "退出", "購入", "购买", "課金", "cancel", "quit", "logout", "no"))
                            and not _norm_contains_any(_ptext, _SETTLE_AGAIN_KWS)
                            and _norm_contains_any(_ptext, _SETTLE_CONFIRM_KWS)
                        ):
                            _u0 = _px0 / float(max(1, _cw))
                            _u1 = _px1 / float(max(1, _cw))
                            _v0 = _py0 / float(max(1, _ch))
                            _v1 = _py1 / float(max(1, _ch))
                            ocr_settle_btn = {
                                "text": _ptext,
                                "norm": _ptext,
                                "u0": _u0, "u1": _u1, "v0": _v0, "v1": _v1,
                                "u": 0.5 * (_u0 + _u1), "v": 0.5 * (_v0 + _v1),
                                "x0": _u0 * 1280.0, "x1": _u1 * 1280.0,
                                "y0": _v0 * 720.0, "y1": _v1 * 720.0,
                                "cx": 0.5 * (_u0 + _u1) * 1280.0, "cy": 0.5 * (_v0 + _v1) * 720.0,
                                "method": "ocr_pill_crop_confirm",
                            }
                            break

        # ---- Build actionable Visual Targets (all scaled across full resolution) ----
        # 1. Modal dialog confirm (GPU multi-scale template -> OCR/Pill fusion -> modal gold pill)
        tpl_dlg = self._try_template("dialog_confirm", frame_rgb, (400, 340, 860, 620), allow_global_fallback=True)
        warm_dlg: Optional[VisionTarget] = None
        if modal_pills:
            top_pill = modal_pills[0]
            # For 2-button '再來一場' modals, modal_pills[0] has largest gold area (left highlighted '確認' vs dark '取消')
            warm_dlg = VisionTarget(
                name="dialog_confirm",
                x_1280=top_pill.cx * (1280.0 / float(max(1, fw))),
                y_720=top_pill.cy * (720.0 / float(max(1, fh))),
                raw_x=top_pill.cx,
                raw_y=top_pill.cy,
                score=top_pill.score,
                used_template=False,
                bbox_1280=top_pill.bbox,
                cv_scale=max(0.45, top_pill.bbox[3] / float(max(1, int(round(fh * 0.065))))),
                cv_method="modal_cc_pill",
                grounded=True,
            )
        else:
            # Strictly centered modal button band (x=440..840): never hits anime character on the left!
            warm_dlg = _detect_warm_button(frame_rgb, _scale_roi_1280((440, 415, 840, 595)), min_pixels=180)

        dlg_hit = tpl_dlg
        if dlg_hit is None and ocr_dialog_btn is not None:
            # Prefer visually segmented gold pill centroid if it sits cleanly on OCR text
            ox_px, oy_px = ocr_dialog_btn["u"] * fw, ocr_dialog_btn["v"] * fh
            snapped = warm_dlg
            if snapped is not None and math.hypot((snapped.raw_x or 0) - ox_px, (snapped.raw_y or 0) - oy_px) <= max(48.0, fw * 0.08):
                dlg_hit = VisionTarget(
                    name="dialog_confirm",
                    x_1280=snapped.x_1280,
                    y_720=snapped.y_720,
                    raw_x=snapped.raw_x,
                    raw_y=snapped.raw_y,
                    score=0.96,
                    cv_scale=snapped.cv_scale,
                    cv_method="ocr_pill_fusion",
                    grounded=True,
                )
            else:
                dlg_hit = VisionTarget(
                    name="dialog_confirm",
                    x_1280=ocr_dialog_btn["u"] * 1280.0,
                    y_720=ocr_dialog_btn["v"] * 720.0,
                    raw_x=ox_px,
                    raw_y=oy_px,
                    score=0.95,
                    cv_method="ocr_modal",
                    grounded=True,
                )
        if dlg_hit is None and ocr_dialog_msg and warm_dlg is not None and not _norm_contains_any(
            dialog_text_joined, ("退出", "登出", "注销", "註銷", "购买", "購買", "支付", "放弃", "放棄", "取消匹配", "ログアウト", "購入", "課金")
        ):
            # When OCR confirmed a safe dialog (e.g. JP reward/promotion/rematch) but couldn't read
            # the stylized glyph inside the gold button, snap cleanly to the centered gold pill.
            dlg_hit = VisionTarget(
                name="dialog_confirm",
                x_1280=warm_dlg.x_1280,
                y_720=warm_dlg.y_720,
                raw_x=warm_dlg.raw_x,
                raw_y=warm_dlg.raw_y,
                score=0.92,
                bbox_1280=warm_dlg.bbox_1280,
                cv_scale=warm_dlg.cv_scale,
                cv_method="modal_gold_fallback",
                grounded=True,
            )
        if dlg_hit and not is_exit_game_dialog:
            dlg_hit.name = "dialog_confirm"
            targets["dialog_confirm"] = dlg_hit
        if is_exit_game_dialog and ocr_dismiss_btn is not None:
            dx_px, dy_px = _to_frame_xy(ocr_dismiss_btn["u"], ocr_dismiss_btn["v"])
            targets["dialog_dismiss"] = VisionTarget(
                name="dialog_dismiss",
                x_1280=ocr_dismiss_btn["u"] * 1280.0,
                y_720=ocr_dismiss_btn["v"] * 720.0,
                raw_x=dx_px,
                raw_y=dy_px,
                score=0.95,
                cv_method="ocr_modal_dismiss",
                grounded=True,
            )

        # 2. Settlement confirm & rematch buttons (scale-invariant GPU template -> OCR -> bottom-right pills)
        tpl_conf = self._try_template("confirm_btn", frame_rgb, (880, 520, 1275, 718), allow_global_fallback=True)
        conf_hit = tpl_conf
        if conf_hit is None and ocr_settle_btn is not None and not ocr_is_lobby and not wrong_sub_name:
            ox_1280, oy_720 = ocr_settle_btn["u"] * 1280.0, ocr_settle_btn["v"] * 720.0
            if warm_conf is not None and math.hypot(warm_conf.x_1280 - ox_1280, warm_conf.y_720 - oy_720) <= 75.0:
                conf_hit = VisionTarget(
                    name="confirm",
                    x_1280=warm_conf.x_1280,
                    y_720=warm_conf.y_720,
                    raw_x=warm_conf.raw_x,
                    raw_y=warm_conf.raw_y,
                    score=0.97,
                    bbox_1280=warm_conf.bbox_1280,
                    cv_scale=warm_conf.cv_scale,
                    cv_method="ocr_settlement_pill_fusion",
                    grounded=True,
                )
            else:
                cx_r, cy_r = _to_frame_xy(ocr_settle_btn["u"], ocr_settle_btn["v"])
                conf_hit = VisionTarget(
                    name="confirm",
                    x_1280=ox_1280,
                    y_720=oy_720,
                    raw_x=cx_r,
                    raw_y=cy_r,
                    score=0.96,
                    cv_method="ocr_settlement",
                    grounded=True,
                )
        elif conf_hit is None and warm_conf is not None and not ocr_is_lobby and not wrong_sub_name and not in_ranked_drawer and not ocr_tiers and not ocr_modes:
            if (
                (not has_ocr and expected_phase in ("settling", None))
                or ocr_settle_context
                or expected_phase == "settling"
                or ocr_settle_again_btn is not None
                or has_strong_bottom_right_confirm
            ):
                conf_hit = warm_conf
        if conf_hit:
            conf_hit.name = "confirm"
            targets["confirm"] = conf_hit
            calib_pairs.append((CANONICAL_UI_POINTS_720P["confirm"], (conf_hit.x_1280, conf_hit.y_720)))

        settlement_again_hit = self._try_template("settlement_again", frame_rgb, (740, 560, 1080, 715), allow_global_fallback=False)
        if settlement_again_hit is None and ocr_settle_again_btn is not None and not ocr_is_lobby and not wrong_sub_name:
            ax_r, ay_r = _to_frame_xy(ocr_settle_again_btn["u"], ocr_settle_again_btn["v"])
            settlement_again_hit = VisionTarget(
                name="settlement_again",
                x_1280=ocr_settle_again_btn["u"] * 1280.0,
                y_720=ocr_settle_again_btn["v"] * 720.0,
                raw_x=ax_r,
                raw_y=ay_r,
                score=0.96,
                cv_method="ocr_settlement_again",
                grounded=True,
            )
        # Dual-button visual fallback: on Majsoul's final settlement screen, a second pill ('再來一場') sits left of '確定' at the same Y.
        if (
            settlement_again_hit is None
            and conf_hit is not None
            and not ocr_is_lobby
            and not wrong_sub_name
            and not in_ranked_drawer
            and not ocr_dialog_msg
            and (expected_phase == "settling" or ocr_settle_context or ocr_settle_btn is not None or has_strong_bottom_right_confirm)
            and conf_hit.x_1280 >= 1015.0
            and conf_hit.y_720 >= 585.0
        ):
            adj_roi_1280 = (
                740,
                max(624, int(round(conf_hit.y_720 - 22))),
                min(1045, int(round(conf_hit.x_1280 - 85))),
                min(716, int(round(conf_hit.y_720 + 26))),
            )
            adj_roi_px = _scale_roi_1280(adj_roi_1280)
            warm_again = _detect_warm_button(frame_rgb, adj_roi_px, min_pixels=240)
            if warm_again is not None and warm_again.y_720 >= 628.0 and abs(warm_again.y_720 - conf_hit.y_720) <= 14.0:
                settlement_again_hit = VisionTarget(
                    name="settlement_again",
                    x_1280=warm_again.x_1280,
                    y_720=warm_again.y_720,
                    raw_x=warm_again.raw_x,
                    raw_y=warm_again.raw_y,
                    score=0.88,
                    bbox_1280=warm_again.bbox_1280,
                    cv_method="dual_settlement_warm_pill",
                    grounded=True,
                )
            else:
                # Also detect blue/teal styled '再來一場 / 繼續匹配' pill beside gold '確定'
                ax0, ay0, ax1, ay1 = adj_roi_px
                patch = frame_rgb[ay0:ay1, ax0:ax1].astype(np.int16)
                if patch.size > 0:
                    pr, pg, pb = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
                    pmx = np.maximum(np.maximum(pr, pg), pb)
                    pmn = np.minimum(np.minimum(pr, pg), pb)
                    blue_mask = ((pb - pr) >= 22) & ((pmx - pmn) >= 32) & (pmx >= 75) & (pmx <= 245)
                    ys, xs = np.nonzero(blue_mask)
                    min_blue_px = max(320, int(round(0.12 * patch.shape[0] * patch.shape[1])))
                    if len(xs) >= min_blue_px:
                        bw = int(xs.max() - xs.min()) + 1
                        bh = int(ys.max() - ys.min()) + 1
                        if bw >= max(40, int(round(fw * 0.055))) and bh >= max(16, int(round(fh * 0.025))) and bw > bh * 1.4:
                            bcx_px = float(ax0) + float(xs.mean())
                            bcy_px = float(ay0) + float(ys.mean())
                            bcy_720 = bcy_px * (720.0 / float(max(1, fh)))
                            if bcy_720 >= 628.0 and abs(bcy_720 - conf_hit.y_720) <= 14.0:
                                settlement_again_hit = VisionTarget(
                                    name="settlement_again",
                                    x_1280=bcx_px * (1280.0 / float(max(1, fw))),
                                    y_720=bcy_720,
                                    raw_x=bcx_px,
                                    raw_y=bcy_px,
                                    score=0.87,
                                    cv_method="dual_settlement_blue_pill",
                                    grounded=True,
                                )
        if settlement_again_hit is not None and not ocr_is_lobby and not wrong_sub_name:
            settlement_again_hit.name = "settlement_again"
            targets["settlement_again"] = settlement_again_hit
            calib_pairs.append((CANONICAL_UI_POINTS_720P["settlement_again"], (settlement_again_hit.x_1280, settlement_again_hit.y_720)))

        # 3. Bond gift box (ONLY when visually grounded by template; never synthesize fake clicks on the character!)
        gift_hit = None
        if not ocr_is_lobby and not wrong_sub_name and not ocr_dialog_msg and dlg_hit is None and settlement_again_hit is None:
            gift_hit = self._try_template("gift_box", frame_rgb, (380, 420, 700, 650), allow_global_fallback=False)
        if gift_hit:
            targets["gift_box"] = gift_hit

        # 4. Lobby Ranked entry banner (right half ONLY — never search left character area!)
        ranked_hit = None
        if not in_ranked_drawer:
            ranked_hit = self._try_template("ranked_btn", frame_rgb, (620, 90, 1220, 360), threshold=0.66, allow_global_fallback=False)
        r_sat, r_val = _region_saturation_and_brightness(frame_rgb, _scale_roi_1280((760, 150, 1080, 280)))
        if ranked_hit is not None and ranked_hit.used_template:
            calib_pairs.append((CANONICAL_UI_POINTS_720P["ranked_entry"], (ranked_hit.x_1280, ranked_hit.y_720)))

        # 5. Ranked Tier cards (GPU wide-scale pyramid -> OCR -> calibrated region estimate)
        tier_rois_1280 = {
            "copper": (660, 150, 1200, 660),
            "silver": (660, 150, 1200, 660),
            "gold": (660, 150, 1200, 660),
            "jade": (660, 320, 1200, 550),
            "king": (660, 420, 1200, 660),
        }
        active_tier_cards = 0
        tier_tpl_hits = 0
        for tname, troi in tier_rois_1280.items():
            tpl_hit = self._try_template(f"tier_{tname}", frame_rgb, troi, threshold=0.72, allow_global_fallback=False)
            if tpl_hit is not None:
                c_roi = (
                    max(0, int(round((tpl_hit.raw_x or tpl_hit.x_1280 * fw / 1280.0) - fw * 0.12))),
                    max(0, int(round((tpl_hit.raw_y or tpl_hit.y_720 * fh / 720.0) - fh * 0.055))),
                    min(fw, int(round((tpl_hit.raw_x or tpl_hit.x_1280 * fw / 1280.0) + fw * 0.12))),
                    min(fh, int(round((tpl_hit.raw_y or tpl_hit.y_720 * fh / 720.0) + fh * 0.055))),
                )
                sat, val = _region_saturation_and_brightness(frame_rgb, c_roi)
                is_locked = sat < 14.0 and val > 40.0
                tpl_hit.locked = is_locked
                if is_locked:
                    locked_tiers.append(tname)
                targets[f"tier_{tname}"] = tpl_hit
                calib_pairs.append((CANONICAL_UI_POINTS_720P[f"tier_{tname}"], (tpl_hit.x_1280, tpl_hit.y_720)))
                active_tier_cards += 1
                tier_tpl_hits += 1
                continue

            ocr_ln = ocr_tiers.get(tname)
            if ocr_ln is not None:
                rx_px, ry_px = _to_frame_xy(ocr_ln["u"], ocr_ln["v"])
                card_roi = (
                    max(0, int(round(rx_px - fw * 0.11))),
                    max(0, int(round(ry_px - fh * 0.05))),
                    min(fw, int(round(rx_px + fw * 0.11))),
                    min(fh, int(round(ry_px + fh * 0.05))),
                )
                sat, val = _region_saturation_and_brightness(frame_rgb, card_roi)
                is_locked = sat < 14.0 and val > 40.0
                if is_locked:
                    locked_tiers.append(tname)
                t_obj = VisionTarget(
                    name=f"tier_{tname}",
                    x_1280=ocr_ln["u"] * 1280.0,
                    y_720=ocr_ln["v"] * 720.0,
                    raw_x=rx_px,
                    raw_y=ry_px,
                    score=0.95,
                    locked=is_locked,
                    cv_method="ocr_tier",
                    grounded=True,
                )
                targets[f"tier_{tname}"] = t_obj
                calib_pairs.append((CANONICAL_UI_POINTS_720P[f"tier_{tname}"], (t_obj.x_1280, t_obj.y_720)))
                active_tier_cards += 1
                continue


        # 6. Round Mode pills (四人东/南, 三人东/南) via OCR + template + calibration
        mode_canon_rois_1280 = (
            ("round_east_4p", (740, 225, 1120, 325)),
            ("round_south_4p", (740, 330, 1120, 435)),
            ("round_east_3p", (740, 380, 1120, 480)),
            ("round_south_3p", (740, 475, 1120, 575)),
        )
        for mkey, roi_m in mode_canon_rois_1280:
            ocr_ln = ocr_modes.get(mkey)
            if ocr_ln is not None:
                mx_r, my_r = _to_frame_xy(ocr_ln["u"], ocr_ln["v"])
                m_obj = VisionTarget(
                    name=mkey,
                    x_1280=ocr_ln["u"] * 1280.0,
                    y_720=ocr_ln["v"] * 720.0,
                    raw_x=mx_r,
                    raw_y=my_r,
                    score=0.95,
                    cv_method="ocr_mode",
                    grounded=True,
                )
                targets[mkey] = m_obj
                calib_pairs.append((CANONICAL_UI_POINTS_720P[mkey], (m_obj.x_1280, m_obj.y_720)))
                continue
            m_hit = self._try_template(mkey, frame_rgb, roi_m, allow_global_fallback=False)
            if m_hit is not None:
                targets[mkey] = m_hit
                calib_pairs.append((CANONICAL_UI_POINTS_720P[mkey], (m_hit.x_1280, m_hit.y_720)))

        # Fit live RANSAC Visual Affine Calibration across grounded landmarks (sanity-clamped so offsets never explode)
        calib: VisualAffineCalibration = fit_visual_affine_calibration(calib_pairs)
        use_calib = bool(
            calib.valid
            and calib.inliers >= 2
            and 0.90 <= calib.scale_x <= 1.12
            and 0.90 <= calib.scale_y <= 1.12
            and abs(calib.offset_x) <= 85.0
            and abs(calib.offset_y) <= 65.0
            and calib.residual_px <= 22.0
        )

        def _cal_pt(vx: float, vy: float) -> Tuple[float, float]:
            if not use_calib:
                return (float(vx), float(vy))
            mx, my = calib.map_point(vx, vy)
            return (max(8.0, min(1272.0, mx)), max(8.0, min(712.0, my)))

        # Use visible return text or an actual arrow template. A submenu title alone
        # does not locate the button, and drawer coordinates are not valid in a shop.
        if in_ranked_drawer and not wrong_sub_name:
            back = drawer_back_tpl
            candidates = drawer_header_lines
        else:
            back = self._try_template("back_btn", frame_rgb, (0, 0, 395, 165),
                                      allow_global_fallback=False) if wrong_sub_name else None
            candidates = header_lines
        if not ocr_dialog_msg and modal_bbox is None:
            if back is not None:
                back.name = "back_btn"
                targets["back_btn"] = back
            elif wrong_sub_name or in_ranked_drawer:
                for ln in candidates:
                    if ln["norm"].strip("<《‹〈←") in ("返回", "回到大厅", "back", "戻る"):
                        x, y = _to_frame_xy(ln["u"], ln["v"])
                        targets["back_btn"] = VisionTarget(
                            name="back_btn", x_1280=ln["u"]*1280, y_720=ln["v"]*720,
                            raw_x=x, raw_y=y, score=.94, cv_method="ocr_back", grounded=True)
                        break

            if nav_back and "back_btn" not in targets:
                u,v = nav_back["u"],nav_back["v"]
                targets["back_btn"] = VisionTarget("back_btn",u*1280,v*720,.94,
                    raw_x=u*fw,raw_y=v*fh,cv_method=nav_back["method"])

        # Resolve ranked_entry OCR / calibrated layout fallback if template missed
        sparse_top_bar_ocr = bool(
            has_ocr
            and len(lines) <= 3
            and all(ln["v"] <= 0.20 for ln in lines)
            and not wrong_sub_name
            and not ocr_dialog_msg
            and not ocr_settle_context
            and not ocr_tiers
            and not ocr_modes
        )
        if ranked_hit is None and not in_ranked_drawer:
            if lobby_ranked_ln is not None:
                rx_r, ry_r = _to_frame_xy(lobby_ranked_ln["u"], lobby_ranked_ln["v"])
                ranked_hit = VisionTarget(
                    name="ranked_entry",
                    x_1280=lobby_ranked_ln["u"] * 1280.0,
                    y_720=lobby_ranked_ln["v"] * 720.0,
                    raw_x=rx_r,
                    raw_y=ry_r,
                    score=0.96,
                    cv_method="ocr_lobby_ranked",
                    grounded=True,
                )
            elif ocr_is_lobby:
                rx, ry = _cal_pt(*CANONICAL_UI_POINTS_720P["ranked_entry"])
                ranked_hit = VisionTarget(
                    name="ranked_entry",
                    x_1280=rx,
                    y_720=ry,
                    raw_x=rx * fw / 1280.0,
                    raw_y=ry * fh / 720.0,
                    score=0.90,
                    cv_scale=0.5 * (calib.scale_x + calib.scale_y) if use_calib else 1.0,
                    cv_method="affine_lobby_est" if use_calib else "lobby_top_est",
                    grounded=False,
                )
            elif (expected_phase != "settling" and not has_ocr and r_sat >= 16.0 and r_val >= 55.0) or (
                expected_phase != "settling" and sparse_top_bar_ocr and r_sat >= 30.0 and r_val >= 85.0
            ):
                rx, ry = _cal_pt(*CANONICAL_UI_POINTS_720P["ranked_entry"])
                ranked_hit = VisionTarget(
                    name="ranked_entry",
                    x_1280=rx,
                    y_720=ry,
                    raw_x=rx * fw / 1280.0,
                    raw_y=ry * fh / 720.0,
                    score=min(0.90, 0.55 + r_sat / 120.0),
                    cv_method="chroma_region" if not has_ocr else "sparse_ocr_lobby_chroma",
                    grounded=False,
                )
        if ranked_hit:
            ranked_hit.name = "ranked_entry"
            targets["ranked_entry"] = ranked_hit
        is_lobby = bool(
            not in_ranked_drawer
            and (
                ocr_is_lobby
                or (
                    ranked_hit is not None
                    and (ranked_hit.used_template or ranked_hit.cv_method == "sparse_ocr_lobby_chroma")
                    and not wrong_sub_name
                    and not header_is_ranked_hall
                    and header_tier_name is None
                )
            )
        )

        # Associate a lock with its nearest observed title, never a nominal scroll half.
        for ln in right_lines:
            if not _locked_label(ln["norm"]):
                continue
            distances = sorted((abs(t.y_720 / 720 - ln["v"]), key)
                               for key, t in targets.items() if key.startswith("tier_")
                               and abs(t.x_1280 / 1280 - ln["u"]) < .14)
            if distances and distances[0][0] < .075:
                _, key = distances[0]
                targets[key].locked = True
                if key[5:] not in locked_tiers:
                    locked_tiers.append(key[5:])

        # Never manufacture an actionable target from a calibrated default.
        if mode_card_layout and modal_bbox is None and not ocr_dialog_msg and not ocr_tiers and not tier_tpl_hits:
            for key, target in _mode_cards(frame_rgb, mode_rows).items():
                targets.setdefault(key, target)

        if modal_bbox is None and not ocr_dialog_msg and not ocr_tiers and not tier_tpl_hits:
            pair = _jp_four_player_pair(frame_rgb)
            if pair:
                mode_card_layout = True
                targets.pop("ranked_entry", None)
                for key, target in pair.items():
                    if key not in targets or not targets[key].locked:
                        targets[key] = target

        # A lock can cover a still-readable label. Apply it to OCR and template hits too.
        for key, target in targets.items():
            if not key.startswith("round_"):
                continue
            if any(_locked_label(ln["norm"]) and abs(ln["u"] - target.x_1280 / 1280) < .09
                   and abs(ln["v"] - target.y_720 / 720) < .06 for ln in right_lines):
                target.locked = True

        # 7. Matchmaking Queue Cancel button (GPU global pyramid -> OCR -> connected warm pill)
        cancel_hit = self._try_template("cancel_match", frame_rgb, (380, 380, 900, 680), allow_global_fallback=False)
        if cancel_hit is None and ocr_cancel_btn is not None:
            cx_r, cy_r = _to_frame_xy(ocr_cancel_btn["u"], ocr_cancel_btn["v"])
            cancel_hit = VisionTarget(
                name="cancel_match",
                x_1280=ocr_cancel_btn["u"] * 1280.0,
                y_720=ocr_cancel_btn["v"] * 720.0,
                raw_x=cx_r,
                raw_y=cy_r,
                score=0.94,
                cv_method="ocr_cancel",
                grounded=True,
            )
        if reservation_panel:
            cancel_hit = None
            if close_xy and (ocr_bottom_left_queue_ln is not None or bl_timer_sec is not None):
                x,y=close_xy
                cancel_hit=VisionTarget("cancel_match",x,y,.92,raw_x=x*fw/1280,
                                        raw_y=y*fh/720,cv_method="reservation_close")
        if cancel_hit:
            cancel_hit.name = "cancel_match"
            targets["cancel_match"] = cancel_hit

        # A final standings panel has several aligned rows of signed point changes.
        # Unlike the table's four seat scores, these occupy one vertical column.
        deltas = [ln for ln in right_lines if .55 < ln["u"] < .92
                  and re.search(r"[+\-]\d.*[+\-]\d", ln["norm"])]
        standings = any(.12 < abs(a["v"] - b["v"]) < .24 and abs(a["u"] - b["u"]) < .09
                        for a in deltas for b in deltas)
        # Context can identify a result animation, but cannot supply a button.
        # A saturated cloth can produce an ungrounded lobby estimate when OCR
        # is unavailable. It must not suppress stronger score geometry.
        color_only = (set(targets) == {"ranked_entry"} and not ranked_hit.grounded
                      and ranked_hit.cv_method in ("chroma_region", "sparse_ocr_lobby_chroma"))
        if expected_phase == "settling" and not is_lobby:
            try:
                theme = _table_theme(frame_rgb)
            except Exception as exc:
                faults.record("vision.table_theme", exc)
                theme = _unknown_theme()
        else:
            theme = _unknown_theme()
        animation = (_score_animation(frame_rgb, theme=theme) if expected_phase == "settling"
                     and (not targets or color_only) and not modal_bbox and not ocr_dialog_msg else None)
        if color_only and (animation or (expected_phase == "settling" and not has_ocr)):
            # A coherent surface cannot stand in for the lobby entry. Keep
            # looking for text or a real template instead of reporting lobby.
            targets.pop("ranked_entry")
            ranked_hit = None
            is_lobby = False
        result_pending = (not is_lobby and not in_ranked_drawer and not wrong_sub_name
                          and not ocr_dialog_msg and not modal_bbox and not ocr_tiers and not ocr_modes
                          and (animation or standings or ocr_settle_context or ("宝牌" in full_text and "红宝牌" in full_text))
                          and (expected_phase == "settling" or has_rank_pt_ratio or _norm_contains_any(
                              full_text, ("终局", "終局", "对战结果", "对局结果", "对局结束", "获得奖励", "獲得獎勵", "牌谱确认", "牌譜確認"))))

        label = overlay(frame_rgb, full_text)
        _unsafe_dialog_words = (
            "购买", "購買", "支付", "退出", "放弃", "放棄", "注销", "註銷",
            "取消匹配", "取消配對", "取消排队", "課金", "購入", "決済", "ログアウト",
            "终了", "終了", "ゲームを终了", "ゲームを終了", "logout", "quit", "purchase",
        )
        if label == "rematch" and not is_exit_game_dialog and not any(t in full_text for t in _unsafe_dialog_words):
            if "もう一局" not in dialog_text_joined and "再来" not in dialog_text_joined and "rematch" not in dialog_text_joined.lower():
                dialog_text_joined = (dialog_text_joined + " | 再来一场").strip(" |")
            ocr_dialog_msg = True
            ocr_modes = {}
            ocr_tiers = {}
            is_lobby = False
            ranked_hit = None
            wrong_sub_name = None
            dlg_hit = VisionTarget("dialog_confirm", 528, 528, .97, raw_x=fw * .4125,
                                   raw_y=fh * 528 / 720, cv_method="rematch_pair", grounded=True)
            targets = {"dialog_confirm": dlg_hit}
        elif label == "reward" and not any(t in full_text for t in _unsafe_dialog_words) and not (modal_bbox and ocr_dialog_msg and dlg_hit is not None):
            if "获得奖励" not in dialog_text_joined and "獲得" not in dialog_text_joined:
                dialog_text_joined = (dialog_text_joined + " | 获得奖励").strip(" |")
            ocr_dialog_msg = True
            ocr_modes = {}
            ocr_tiers = {}
            is_lobby = False
            ranked_hit = None
            wrong_sub_name = None
            rx_1280 = warm_dlg.x_1280 if warm_dlg is not None else 640.0
            ry_720 = warm_dlg.y_720 if warm_dlg is not None else 562.0
            dlg_hit = VisionTarget("dialog_confirm", rx_1280, ry_720, .97, raw_x=fw * rx_1280 / 1280.0,
                                   raw_y=fh * ry_720 / 720.0, cv_method="reward_overlay", grounded=True)
            targets = {"dialog_confirm": dlg_hit}
        elif label == "again" and not (ocr_dialog_msg or modal_bbox or in_ranked_drawer or
                wrong_sub_name or bl_queue_detected or ocr_matching_ln or nav["lobby"]):
            is_lobby = False
            dlg_hit = conf_hit = None
            settlement_again_hit = VisionTarget("settlement_again",955,660,.97,
                raw_x=fw*955/1280,raw_y=fh*660/720,cv_method="dual_settlement_labels")
            targets = {"settlement_again":settlement_again_hit}
        elif (label == "lobby" or nav["lobby"]) and not (ocr_dialog_msg or modal_bbox or
                in_ranked_drawer or wrong_sub_name or bl_queue_detected or ocr_matching_ln
                or ocr_tiers or ocr_modes or tier_tpl_hits >= 1 or header_is_ranked_hall
                or header_tier_name is not None or mode_card_layout):
            is_lobby = True
            conf_hit = settlement_again_hit = dlg_hit = None
            targets = {}
            if label == "lobby":
                ranked_hit = VisionTarget("ranked_entry",896,210,.97,raw_x=fw*.7,
                                          raw_y=fh*210/720,cv_method="ranked_label_pair",grounded=True)
            elif ranked_hit is None:
                rx, ry = _cal_pt(*CANONICAL_UI_POINTS_720P["ranked_entry"])
                ranked_hit = VisionTarget(
                    name="ranked_entry",
                    x_1280=rx,
                    y_720=ry,
                    raw_x=rx * fw / 1280.0,
                    raw_y=ry * fh / 720.0,
                    score=0.90,
                    cv_scale=0.5 * (calib.scale_x + calib.scale_y) if use_calib else 1.0,
                    cv_method="lobby_landmark_canonical",
                    grounded=True,
                )
            elif not ranked_hit.grounded:
                # 已经通过大厅地标确认在主界面（含日服/多皮肤/英文），段位入口始终位于右侧固定木牌位置
                ranked_hit.grounded = True
                ranked_hit.score = max(ranked_hit.score, 0.88)
            targets["ranked_entry"] = ranked_hit

        # Coloured dock icons alone never establish a settlement.
        # Only preserve a geometry-only bottom-right gold pill during active settling
        # when it matches the exact horizontal Majsoul confirm-pill silhouette.
        if not (standings or ocr_settle_context or ocr_settle_again_btn or ocr_settle_btn
                or label == "again" or (conf_hit and conf_hit.used_template)
                or (settlement_again_hit and settlement_again_hit.used_template)
                or (is_confirm_pill_shape and expected_phase == "settling" and not is_lobby
                    and not wrong_sub_name and not in_ranked_drawer and not ocr_dialog_msg
                    and not ocr_tiers and not ocr_modes and not bl_queue_detected and not ocr_matching_ln)):
            if conf_hit and conf_hit.cv_method == "cc_warm_pill":
                targets.pop("confirm", None)
                conf_hit = None
            if settlement_again_hit and settlement_again_hit.cv_method.startswith("dual_settlement_"):
                targets.pop("settlement_again", None)
                settlement_again_hit = None
        _map_client_targets(targets, viewport_transform, fw, fh)

        _LOADING_KWS = (
            "アクセス中", "ロビーにアクセス", "ロード中", "读み込み中", "読み込み中", "接续中", "接続中",
            "正在进入大厅", "正在進入大廳", "正在连接", "正在連接",
            "加载中", "载入中", "載入中", "enteringlobby", "loading",
        )
        _has_loading_kw = any(_norm_contains_any(ln["norm"], _LOADING_KWS) for ln in (bottom_lines + center_lines))
        _has_bottom_pct_bar = bool(
            any(
                re.fullmatch(r"\d{1,3}%", ln["norm"]) and 0.36 <= ln["u"] <= 0.64 and ln["v"] >= 0.86
                for ln in bottom_lines
            )
            and any(
                0.28 <= ln["u"] <= 0.72 and 0.78 <= ln["v"] <= 0.94 and not re.fullmatch(r"\d{1,3}%", ln["norm"])
                for ln in bottom_lines
            )
            and float(frame_rgb[int(fh * 0.86) : int(fh * 0.97), int(fw * 0.15) : int(fw * 0.85)].mean()) < 95.0
        )
        ocr_is_loading = bool(
            has_ocr
            and (_has_loading_kw or _has_bottom_pct_bar)
            and not wrong_sub_name
            and not ocr_dialog_msg
            and not bl_queue_detected
            and ocr_matching_ln is None
            and not ocr_tiers
            and not ocr_modes
            and not is_lobby
            and not ocr_settle_context
            and conf_hit is None
            and settlement_again_hit is None
        )

        # ---- Background-Invariant Decision Tree ----
        if wrong_sub_name:
            screen = "wrong_submenu"
            conf = 0.96
        elif ocr_dialog_msg or (dlg_hit is not None and (modal_bbox is not None or ocr_dialog_btn is not None)):
            screen = "dialog"
            conf = dlg_hit.score if dlg_hit else (targets["dialog_dismiss"].score if "dialog_dismiss" in targets else 0.92)
        elif ocr_is_loading:
            screen = "loading"
            conf = 0.90
            targets = {}
        elif (
            bl_queue_detected
            or ocr_matching_ln is not None
            or (ocr_cancel_btn is not None and ("匹配" in full_text or "队列" in full_text or "配对" in full_text))
        ):
            screen = "matching"
            conf = 0.96
        elif dlg_hit and not is_lobby and (
            dlg_hit.used_template
            or (not has_ocr and not in_ranked_drawer and expected_phase in ("settling", "selecting_tier", "selecting_mode", None))
        ):
            screen = "dialog"
            conf = dlg_hit.score if dlg_hit else 0.90
        elif (
            conf_hit
            and (
                conf_hit.used_template
                or ocr_settle_btn is not None
                or (ocr_settle_context and not is_lobby)
                or (expected_phase == "settling" and not is_lobby)
                or (has_strong_bottom_right_confirm and not is_lobby)
            )
        ) or (settlement_again_hit is not None and not is_lobby and not wrong_sub_name):
            screen = "settlement"
            conf = max(
                conf_hit.score if conf_hit else 0.0,
                settlement_again_hit.score if settlement_again_hit else 0.0,
            )
        elif result_pending:
            screen = "settlement"
            conf = .76
        elif ocr_modes or (
            not ocr_tiers and not tier_tpl_hits
            and (header_tier_name is not None or (mode_card_layout and modal_bbox is None))
        ):
            screen = "mode_select"
            conf = max((t.score for k, t in targets.items() if k.startswith("round_")), default=0.88)
        elif tier_tpl_hits >= 1 or header_is_ranked_hall or len(ocr_tiers) >= 2:
            screen = "tier_list"
            conf = max((t.score for k, t in targets.items() if k.startswith("tier_")), default=0.92)
        elif is_lobby:
            screen = "lobby"
            conf = ranked_hit.score if ranked_hit else 0.92
        elif expected_phase == "matching" and cancel_hit and not is_lobby:
            screen = "matching"
            conf = cancel_hit.score
        elif in_ranked_drawer and expected_phase == "selecting_mode" and tier_tpl_hits == 0 and any(k.startswith("round_") for k in targets):
            screen = "mode_select"
            conf = max(t.score for k, t in targets.items() if k.startswith("round_"))
        elif in_ranked_drawer and not is_lobby:
            screen = "tier_list"
            conf = 0.85
        elif expected_phase == "selecting_mode" and not is_lobby and any(k.startswith("round_") for k in targets):
            screen = "mode_select"
            conf = max(t.score for k, t in targets.items() if k.startswith("round_"))
        elif expected_phase == "selecting_tier" and not is_lobby and active_tier_cards >= 1:
            screen = "tier_list"
            conf = max((t.score for k, t in targets.items() if k.startswith("tier_")), default=0.72)
        elif ranked_hit and (ranked_hit.used_template or not has_ocr):
            screen = "lobby"
            conf = ranked_hit.score
        else:
            screen = "unknown"
            conf = 0.35

        if screen == "matching":
            # A reserved row is still drawn behind the live timer.
            targets = {k:v for k,v in targets.items() if k == "cancel_match"}
        # Do not classify the surface of a modal, top-level menu or opaque
        # result overlay as a cloth. Keep a successful second-pass diagnostic.
        if ((screen not in ("unknown", "settlement") and not (screen == "lobby" and color_only))
                or animation in ("hand_breakdown", "rank_bars", "end_title")):
            theme = {**_unknown_theme(), "adapted": theme["adapted"]}
        elif expected_phase != "settling":
            theme = _table_theme(frame_rgb)

        badge_primary: Optional[int] = None
        badge_source: Optional[str] = None
        if screen in ("lobby", "tier_list", "mode_select") and not wrong_sub_name and not ocr_dialog_msg:
            badge_primary, badge_source = estimate_rank_from_top_left_badge(frame_rgb, self._templates)

        return VisionAnalysis(
            screen=screen,
            confidence=conf,
            targets=targets,
            locked_tiers=locked_tiers,
            details={
                "templates_loaded": len(self._templates),
                "ocr_enabled": self.use_ocr,
                "ocr_lines_count": len(lines),
                "ocr_sample": [ln["text"] for ln in lines[:12]],
                "wrong_submenu": wrong_sub_name,
                "modal_detected": bool(modal_bbox is not None),
                "dialog_text": dialog_text_joined if (ocr_dialog_msg or modal_bbox is not None or screen == "dialog") else None,
                "in_ranked_drawer": in_ranked_drawer,
                "score_animation": animation,
                "table_theme": theme,
                "mode_card_layout": mode_card_layout,
                "tier_tpl_hits": tier_tpl_hits,
                "ocr_tiers": sorted(ocr_tiers.keys()),
                "header_text": (header_text + " | " + drawer_header_text)[:50],
                "ranked_banner_sat": round(r_sat, 1),
                "ranked_banner_val": round(r_val, 1),
                "detected_badge_primary": badge_primary,
                "detected_badge_source": badge_source,
                "has_settlement_again": bool("settlement_again" in targets),
                "queue_label_visible": ocr_matching_ln is not None or ocr_bottom_left_queue_ln is not None,
                "bottom_left_queue": bl_queue_detected,
                "reservation_panel": reservation_panel,
                "bottom_left_timer_text": bl_timer_str,
                "bottom_left_timer_sec": bl_timer_sec,
                "bottom_left_timer_sig": bl_timer_sig,
                "cv_calibration": calib.to_dict(),
                "queue_status_text": (
                    f"{ocr_bottom_left_queue_ln['text']} {bl_timer_str}".strip()
                    if ocr_bottom_left_queue_ln is not None and bl_timer_str
                    else (
                        ocr_bottom_left_queue_ln["text"]
                        if ocr_bottom_left_queue_ln is not None
                        else (
                            f"队列计时 {bl_timer_str}"
                            if bl_queue_detected and bl_timer_str
                            else (ocr_matching_ln["text"] if ocr_matching_ln is not None else None)
                        )
                    )
                ),
            },
        )
