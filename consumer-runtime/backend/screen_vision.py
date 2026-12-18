"""Win32 Screen Capture, Background-Invariant WinRT OCR & Visual Landmark Recognition for Majsoul Auto-Next.

Captures the live Majsoul window client area into a normalized 16:9 RGB frame aligned 1:1
with `majsoul_adapter._viewport_xy_to_window`, recognizes game screens and buttons using
Windows built-in WinRT OCR + structural card geometry + ZNCC templates (immune to custom
lobby backgrounds and animated character skins), and evaluates Yes/No ranked tier eligibility
with automatic highest-eligible-tier fallback.
"""

from __future__ import annotations

import atexit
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
    pil_img = Image.fromarray(cropped, mode="RGB").resize((1280, 720), Image.Resampling.BILINEAR)
    return np.asarray(pil_img, dtype=np.uint8)


def capture_window_client_rgb_detail(
    window_info: Optional[Dict[str, Any]] = None,
) -> Optional[Tuple[np.ndarray, np.ndarray, Dict[str, Any]]]:
    """Capture live Win32 window client pixels -> `(frame_1280x720, raw_viewport_rgb, transform_meta)`."""
    if os.name != "nt":
        return None
    win = enrich_window_info(window_info or detect_game_window())
    hwnd = int(win.get("hwnd") or 0)
    if not hwnd or bool(win.get("minimized")):
        return None
    try:
        import win32gui  # type: ignore[import-untyped]
        import win32ui  # type: ignore[import-untyped]

        cr = win32gui.GetClientRect(hwnd)
        cw = int(cr[2] - cr[0])
        ch = int(cr[3] - cr[1])
        if cw < 64 or ch < 64:
            return None

        hwnd_dc = win32gui.GetDC(hwnd)
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bmp = win32ui.CreateBitmap()
        bmp.CreateCompatibleBitmap(mfc_dc, cw, ch)
        save_dc.SelectObject(bmp)
        try:
            u32 = ctypes.windll.user32
            # PW_CLIENTONLY (1) | PW_RENDERFULLCONTENT (2) = 3
            ok = bool(u32.PrintWindow(wintypes.HWND(hwnd), save_dc.GetSafeHdc(), 3))
            raw_bits = bmp.GetBitmapBits(True)
            arr = np.frombuffer(raw_bits, dtype=np.uint8).reshape((ch, cw, 4))
            rgb = arr[:, :, [2, 1, 0]].copy()
            if not ok or float(rgb.std()) < 1.5:
                save_dc.BitBlt((0, 0), (cw, ch), mfc_dc, (0, 0), 0x00CC0020)  # SRCCOPY
                raw_bits = bmp.GetBitmapBits(True)
                arr = np.frombuffer(raw_bits, dtype=np.uint8).reshape((ch, cw, 4))
                rgb = arr[:, :, [2, 1, 0]].copy()
            if float(rgb.std()) < 1.0:
                return None
            raw_16x9, crop_rect = crop_16x9_client_rgb_with_bounds(rgb, win)
            if raw_16x9.shape[1] == 1280 and raw_16x9.shape[0] == 720:
                f720 = raw_16x9
            else:
                f720 = np.asarray(
                    Image.fromarray(raw_16x9, mode="RGB").resize((1280, 720), Image.Resampling.BILINEAR),
                    dtype=np.uint8,
                )
            meta = {
                "client_size": (cw, ch),
                "crop_rect": crop_rect,
                "raw_client_rgb": rgb,
            }
            return (f720, raw_16x9, meta)
        finally:
            try:
                win32gui.DeleteObject(bmp.GetHandle())
            except Exception:
                pass
            try:
                save_dc.DeleteDC()
                mfc_dc.DeleteDC()
                win32gui.ReleaseDC(hwnd, hwnd_dc)
            except Exception:
                pass
    except Exception:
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
$prefixes = @('^zh-Hans','^zh-Hant','^en($|-)')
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
            $kwHits = [int]([regex]::Matches($clean,'(?i)ranked|room|match|confirm|playagain|cancel|continue|results|east|south|back|lobby|reconnect|events|friends|rankup|network|段位|之[間间]|の[間间]|再[來来]|[確确][認认定]|決定|取消|匹配|マッチング|[繼继][續续]|返回|戻る|[三四][人麻]|[結结]果|[連连]接|接[続续]|[郵邮]件|好友|[終终]局|終了|[晉晋]升|升段|昇段|もう一[局回度]').Count)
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
    from scipy import ndimage
    from backend.vision_cv import _match_hash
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
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._disabled = os.name != "nt"
        self._seq = 0
        self._tmp_img_path = Path(tempfile.gettempdir()) / f"riichi_ocr_probe_{os.getpid()}.bmp"
        self._tmp_ps1_path = Path(tempfile.gettempdir()) / f"riichi_ocr_worker_{os.getpid()}.ps1"
        atexit.register(self.close)

    def _ensure_started(self) -> bool:
        if self._disabled:
            return False
        if self._proc is not None and self._proc.poll() is None:
            return True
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
            assert proc.stdin is not None and proc.stdout is not None

            ready_line: List[str] = []

            def _read_ready() -> None:
                try:
                    ready_line.append(proc.stdout.readline().strip())  # type: ignore[union-attr]
                except Exception:
                    pass

            th = threading.Thread(target=_read_ready, daemon=True)
            th.start()
            th.join(timeout=12.0)
            if not ready_line or ready_line[0] != "READY":
                try:
                    proc.kill()
                except Exception:
                    pass
                return False
            self._proc = proc
            return True
        except Exception:
            self._disabled = True
            return False

    def recognize(self, image_rgb: np.ndarray) -> List[Dict[str, Any]]:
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
                pil = Image.fromarray(image_rgb, mode="RGB")
                # Preserve exact aspect ratio when upscaling/downscaling so non-16:9 / zoomed OCR text isn't distorted
                if iw < 1400 or iw > 2200:
                    sc = 1800.0 / float(max(1, iw))
                    nw = max(64, min(2200, int(round(iw * sc))))
                    nh = max(64, min(2200, int(round(ih * sc))))
                    pil = pil.resize((nw, nh), Image.Resampling.BILINEAR)
                pil.save(tmp_path, format="BMP")

                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(str(tmp_path) + "\n")
                proc.stdin.flush()

                out_holder: List[str] = []

                def _read_line() -> None:
                    try:
                        out_holder.append(proc.stdout.readline())  # type: ignore[union-attr]
                    except Exception:
                        pass

                th = threading.Thread(target=_read_line, daemon=True)
                th.start()
                th.join(timeout=5.0)
                if not out_holder:
                    self.close()
                    return []
                payload = json.loads(out_holder[0])
                if not isinstance(payload, dict) or not payload.get("ok"):
                    self.close()
                    return []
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
                return out
            except Exception:
                self.close()
                return []
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.write("QUIT\n")
                    proc.stdin.flush()
            except Exception:
                pass
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            if self._tmp_img_path.exists():
                self._tmp_img_path.unlink(missing_ok=True)
            if self._tmp_ps1_path.exists():
                self._tmp_ps1_path.unlink(missing_ok=True)
        except Exception:
            pass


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
    from scipy.signal import fftconvolve
    # Coarse correlation using integral-image variance, then verify actual pixels.
    x0,y0,x1,y1=roi_1280 or (0,0,fw,fh)
    x0,y0,x1,y1=max(0,x0),max(0,y0),min(fw,x1),min(fh,y1)
    if x1<=x0 or y1<=y0: return None
    frame=Image.fromarray(frame_rgb[y0:y1,x0:x1]).convert("L")
    template=Image.fromarray(template_rgb).convert("L")
    gray=np.asarray(frame,dtype=np.float32)
    step=max(1,min(int(stride),min(template.size)//12))
    small=np.asarray(frame.resize((max(1,frame.width//step),max(1,frame.height//step)),Image.Resampling.BOX),dtype=np.float32)
    sx,sy=frame.width/small.shape[1],frame.height/small.shape[0]
    def integral(a):
        return np.pad(a.cumsum(0,dtype=np.float64).cumsum(1),((1,0),(1,0)))
    sums,squares=integral(small),integral(small*small)
    best_score,best_center=-1.,None
    sizes=sorted(eff_scales,key=lambda x:abs(1-x))
    for sc in sizes:
        tw,th=[max(8,round(d*sc)) for d in template.size]
        w,h=max(3,round(tw/sx)),max(3,round(th/sy))
        if w>small.shape[1] or h>small.shape[0] or tw>frame.width or th>frame.height: continue
        tpl=np.asarray(template.resize((w,h),Image.Resampling.BILINEAR),dtype=np.float32)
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
        t=np.asarray(template.resize((tw,th),Image.Resampling.BILINEAR),dtype=np.float32)
        t=t-t.mean()
        energy=float((t*t).sum())
        for yy in range(max(0,py-step),min(frame.height-th,py+step)+1):
            for xx in range(max(0,px-step),min(frame.width-tw,px+step)+1):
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
    pil = Image.fromarray(patch, mode="RGB").resize((24, 10), Image.Resampling.BILINEAR)
    arr = np.asarray(pil, dtype=np.float32)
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


class WindowVisionRecognizer:
    """Combines background-invariant WinRT OCR, structural card checks, and ZNCC templates."""

    _WRONG_SUBMENU_HEADERS = (
        "商店", "杂货屋", "背景屋", "祈愿屋", "插画屋", "福袋", "宿舍", "更换服饰", "服饰",
        "装扮", "仓库", "物品", "牌谱", "图鉴", "寻觅", "活动", "比赛场", "大会", "友人场",
        "设置", "公告", "邮件", "邮箱", "成就", "社交", "排行", "观战",
    )
    _TIER_HEADER_PATTERNS = {
        "copper": re.compile(r"铜之[间问门]|铜[间问门]|copper|bronze"),
        "silver": re.compile(r"银之[间问门]|银[间问门]|silver"),
        "gold": re.compile(r"金之[间问门]|金[间问门]|gold"),
        "jade": re.compile(r"玉之[间问门]|玉[间问门]|jade"),
        "king": re.compile(r"王座|throne"),
    }
    _MODE_PATTERNS = {
        "round_east_4p": re.compile(r"(四人|4人).{0,3}[东東]"),
        "round_south_4p": re.compile(r"(四人|4人).{0,3}南"),
        "round_east_3p": re.compile(r"(三人|3人).{0,3}[东東]"),
        "round_south_3p": re.compile(r"(三人|3人).{0,3}南"),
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
        if not self.templates_dir.exists():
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
        Image.fromarray(crop, mode="RGB").save(out)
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

        lines = self._run_ocr(ocr_rgb if ocr_rgb is not None else frame_rgb, precomputed_lines=ocr_lines)
        if not lines and ocr_lines is None and ocr_rgb is not None and ocr_rgb is not frame_rgb:
            # High-res raw16 downscale can blur/thin dark-background settlement text ('確認', '511/800'); fallback to 720p frame_rgb!
            lines = self._run_ocr(frame_rgb, precomputed_lines=None)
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
            if isinstance(viewport_transform, dict) and isinstance(viewport_transform.get("crop_rect"), (list, tuple)):
                ox_c, oy_c, cw_c, ch_c = [float(v) for v in viewport_transform["crop_rect"]]
                fx_pt = cert_target.raw_x if cert_target.raw_x is not None else (cert_target.x_1280 * fw / 1280.0)
                fy_pt = cert_target.raw_y if cert_target.raw_y is not None else (cert_target.y_720 * fh / 720.0)
                cert_target.raw_x = ox_c + (fx_pt / float(max(1, fw))) * cw_c
                cert_target.raw_y = oy_c + (fy_pt / float(max(1, fh))) * ch_c
            return VisionAnalysis(
                screen="dialog",
                confidence=cert_target.score,
                targets=targets,
                locked_tiers=[],
                details={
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
        in_ranked_drawer = bool(
            drawer_back_tpl is not None
            or _norm_contains_any(drawer_header_text, ("返回", "之间", "之问"))
        )

        # Non-ranked submenu headers or left navigation tabs
        wrong_sub_name = _norm_contains_any(header_text, self._WRONG_SUBMENU_HEADERS)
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
        lobby_ranked_ln: Optional[Dict[str, Any]] = None
        lobby_nav_hits = 0
        for ln in right_lines:
            nm = ln["norm"]
            if "段位" in nm and 0.10 <= ln["v"] <= 0.50 and "之" not in nm and "返回" not in nm:
                lobby_ranked_ln = ln
                lobby_nav_hits += 1
            elif _norm_contains_any(nm, ("比赛场", "比赛", "友人场", "友人", "修罗", "交流赛")):
                lobby_nav_hits += 1
        lobby_dock_hits = sum(
            1 for ln in bottom_dock_lines if _norm_contains_any(ln["norm"], ("商店", "寻觅", "宿舍", "仓库", "牌谱", "图鉴", "好友"))
        )
        ocr_is_lobby = (
            not wrong_sub_name
            and not in_ranked_drawer
            and not header_is_ranked_hall
            and header_tier_name is None
            and (
                lobby_ranked_ln is not None
                or lobby_nav_hits >= 1
                or lobby_dock_hits >= 2
                or lobby_top_hits >= 2
                or (lobby_top_hits >= 1 and lobby_dock_hits >= 1)
            )
        )

        # Dynamic Foreground Modal Contour + Pill Segmentation MUST run before tier/mode card extraction
        # so modal sentences like "段位場·銅之間·四人南" don't impersonate tier/mode buttons!
        modal_bbox, modal_pills = segment_foreground_modal_and_buttons(frame_rgb)

        ocr_dialog_btn: Optional[Dict[str, Any]] = None
        ocr_dialog_msg = False
        dialog_text_parts: List[str] = []
        if modal_bbox is not None:
            mx, my, mw, mh = modal_bbox
            mu0, mv0 = (mx / float(fw)) - 0.04, (my / float(fh)) - 0.04
            mu1, mv1 = ((mx + mw) / float(fw)) + 0.04, ((my + mh) / float(fh)) + 0.05
        else:
            mu0, mv0, mu1, mv1 = 0.22, 0.16, 0.78, 0.86

        confirm_candidates: List[Dict[str, Any]] = []
        for ln in center_lines:
            nm = ln["norm"]
            in_modal_region = (mu0 <= ln["u"] <= mu1 and mv0 <= ln["v"] <= mv1)
            # In Majsoul's right-side ranked drawer (< 返回 银之间), locked 3P cards display red '段位不符' at u >= 0.56.
            # Never treat drawer card lock stamps as a foreground blocking modal when no modal_bbox exists!
            is_drawer_card_region = bool(in_ranked_drawer and modal_bbox is None and ln["u"] >= 0.54)
            if in_modal_region and not is_drawer_card_region:
                dialog_text_parts.append(str(ln.get("text") or "").strip())
            if (
                in_modal_region
                and not is_drawer_card_region
                and (
                    _norm_contains_any(
                        nm,
                        (
                            "确定", "确认", "知道了", "好的", "はい", "了解",
                            "立即重", "重新连接", "重新登", "重连", "重试",
                            "再接続", "再起動", "reconnect", "restart", "retry",
                        ),
                    )
                    or nm in ("ok", "yes", "confirm", "是")
                )
                and ln["v"] >= (mv0 + 0.35 * (mv1 - mv0))
            ):
                confirm_candidates.append(ln)
            if not is_drawer_card_region and (
                _norm_contains_any(
                    nm,
                    (
                        "段位不符", "段位不足", "铜币不足", "尚未获得", "未解锁", "无法进入", "服务器", "伺服器",
                        "无法正常连", "连接失败", "连接已断", "断开连接", "连接错误", "连接异常", "连接超时",
                        "请求超时", "网络异常", "网络错误", "通信异常", "通信错误", "发生错误",
                        "重新连接", "重连", "请重新登", "掉线", "挂机", "托管", "确认退出",
                        "正在维护", "维护中", "错误码", "切换线", "切换绵路",
                        "晋升", "升段", "段位提升", "段位晋升", "恭喜晋升", "恭喜升段",
                        "maintenance", "disconnected", "relogin", "connectionlost", "reconnect", "timeout",
                        "networkerror", "promotion", "rankup",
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
            ):
                ocr_dialog_msg = True
        dialog_text_joined = " | ".join(p for p in dialog_text_parts if p)[:160]

        if confirm_candidates:
            if modal_pills:
                best_pair = min(
                    confirm_candidates,
                    key=lambda c: min(
                        math.hypot((p.cx / float(fw)) - c["u"], (p.cy / float(fh)) - c["v"])
                        for p in modal_pills
                    ),
                )
                ocr_dialog_btn = best_pair
            else:
                ocr_dialog_btn = confirm_candidates[0]

        # Tier list items via OCR anywhere in right column (suppressed when blocking dialog modal is visible)
        ocr_tiers: Dict[str, Dict[str, Any]] = {}
        if not ocr_dialog_msg:
            for ln in right_lines:
                if ln["v"] < 0.22:
                    continue
                nm = ln["norm"]
                raw_txt = str(ln.get("text") or "")
                # Ignore drawer header ('< 返回 銀之間'), settlement chests ('銀之寶匣'), and modal summary sentences ("段位場·銅之間·四人南")
                if "返回" in nm or "·" in raw_txt or "?" in raw_txt or "？" in raw_txt or _norm_contains_any(nm, ("进行", "匹配对局", "再来", "宝匣", "宝箱", "查看牌", "牌谱", "终局", "称号")):
                    continue
                matched_tk: Optional[str] = None
                for tk, pat in self._TIER_HEADER_PATTERNS.items():
                    if pat.search(nm):
                        matched_tk = tk
                        break
                if matched_tk is None:
                    if "初心" in nm:
                        matched_tk = "copper"
                    elif "雀豪" in nm and "雀圣" in nm:
                        matched_tk = "jade"
                    elif "魂天" in nm or ("雀圣" in nm and "雀豪" not in nm and ln["v"] > 0.52):
                        matched_tk = "king"
                    elif "雀士" in nm and ("雀杰" in nm or ln["v"] > 0.42):
                        matched_tk = "silver"
                    elif "雀杰" in nm or ("雀豪" in nm and "雀圣" not in nm and ln["v"] > 0.50):
                        matched_tk = "gold"
                    if matched_tk is not None and matched_tk not in ocr_tiers:
                        lh_rel = max(0.024, float(ln["v1"] - ln["v0"]))
                        new_v = max(0.22, ln["v"] - 1.85 * lh_rel)
                        new_u = max(0.55, min(0.88, ln["u"] if ln["u"] >= 0.65 else 0.73))
                        ocr_tiers[matched_tk] = {
                            **ln,
                            "u": new_u,
                            "v": new_v,
                            "cx": new_u * 1280.0,
                            "cy": new_v * 720.0,
                        }
                        continue
                if matched_tk is not None and matched_tk not in ocr_tiers:
                    ocr_tiers[matched_tk] = {
                        **ln,
                        "cx": ln["u"] * 1280.0,
                        "cy": ln["v"] * 720.0,
                    }

        # Round mode pills (四人东/南, 三人东/南) anywhere in right-half drawer
        ocr_modes: Dict[str, Dict[str, Any]] = {}
        if not ocr_dialog_msg:
            for ln in right_lines:
                raw_txt = str(ln.get("text") or "")
                if "·" in raw_txt or "?" in raw_txt or "？" in raw_txt or _norm_contains_any(ln["norm"], ("进行", "匹配对局", "再来")):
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
            if _norm_contains_any(nm, ("配对中", "等待配对", "队列中", "队列", "排队中", "匹配中", "寻找对手", "正在寻找", "等待匹配", "匹配队列", "matching", "searching", "マッチング", "対局検索", "検索中")):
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
                        nm, ("配对中", "等待配对", "队列中", "队列", "排队中", "匹配中", "寻找对手", "正在寻找", "等待匹配", "匹配队列", "matching", "searching", "マッチング", "対局検索", "検索中")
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

        bl_queue_detected = bool(
            ocr_bottom_left_queue_ln is not None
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
            "确定", "确认", "继续", "下一局", "领取",
            "次へ", "はい", "终了", "confirm", "continue", "ok", "next", "claim",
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
        ocr_settle_context = bool(
            _norm_contains_any(
                full_text,
                (
                    "终局", "对战结果", "对局结果", "对局结束", "段位分", "羁绊", "每日任务",
                    "累计", "铜币", "自摸", "经验", "连胜", "点数", "得点", "胜率",
                    "一位", "二位", "三位", "四位", "任务完成", "奖励", "拦胡",
                    "满贯", "跳满", "倍满", "役满",
                    "宝匣", "宝箱", "查看牌", "查看牌谱", "牌谱确认", "牌谱を见る",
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

        # Shop 4-column price pill guard (relative proportions)
        shop_grid_like = (
            _detect_warm_button(frame_rgb, _scale_roi_1280((320, 405, 500, 468)), min_pixels=110) is not None
            and _detect_warm_button(frame_rgb, _scale_roi_1280((750, 405, 920, 468)), min_pixels=110) is not None
        )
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
        elif dlg_hit is None and warm_dlg is not None and not wrong_sub_name and not ocr_is_lobby and not shop_grid_like and not ocr_tiers and not ocr_modes:
            # Never treat background character sparkles/gold accents as a modal dialog when no modal_bbox exists
            # and a strong bottom-right settlement '確認' pill is clearly visible!
            if (modal_bbox is not None) or ocr_dialog_msg or (
                not has_ocr
                and not in_ranked_drawer
                and not has_strong_bottom_right_confirm
                and expected_phase in ("settling", "selecting_tier", "selecting_mode", "matching")
            ):
                dlg_hit = warm_dlg
        if dlg_hit:
            dlg_hit.name = "dialog_confirm"
            targets["dialog_confirm"] = dlg_hit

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
                    blue_mask = ((pb - pr) >= 24) & ((pmx - pmn) >= 38) & (pmx >= 85) & (pmx <= 245)
                    ys, xs = np.nonzero(blue_mask)
                    min_blue_px = max(380, int(round(0.14 * patch.shape[0] * patch.shape[1])))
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
        deferred_tiers: List[str] = []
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

            deferred_tiers.append(tname)

        # 6. Round Mode pills (四人东/南, 三人东/南) via OCR + template + calibration
        mode_canon_rois_1280 = (
            ("round_east_4p", (740, 225, 1120, 325)),
            ("round_south_4p", (740, 330, 1120, 435)),
            ("round_east_3p", (740, 380, 1120, 480)),
            ("round_south_3p", (740, 475, 1120, 575)),
        )
        deferred_modes: List[Tuple[str, Tuple[int, int, int, int]]] = []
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
            else:
                deferred_modes.append((mkey, roi_m))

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

        # Resolve back_btn: inside ranked/mode drawer, back is the '< 返回' drawer arrow (NOT top-left player avatar!)
        if in_ranked_drawer and not wrong_sub_name:
            if drawer_back_tpl is not None:
                targets["back_btn"] = VisionTarget(
                    name="back_btn",
                    x_1280=drawer_back_tpl.x_1280,
                    y_720=drawer_back_tpl.y_720,
                    raw_x=drawer_back_tpl.raw_x,
                    raw_y=drawer_back_tpl.raw_y,
                    score=drawer_back_tpl.score,
                    used_template=drawer_back_tpl.used_template,
                    cv_scale=drawer_back_tpl.cv_scale,
                    cv_method=drawer_back_tpl.cv_method,
                    grounded=True,
                )
            else:
                bx_ref, by_ref = CANONICAL_UI_POINTS_720P["ranked_drawer_back"]
                bx_cal, by_cal = _cal_pt(bx_ref, by_ref)
                targets["back_btn"] = VisionTarget(
                    name="back_btn",
                    x_1280=bx_cal,
                    y_720=by_cal,
                    raw_x=bx_cal * fw / 1280.0,
                    raw_y=by_cal * fh / 720.0,
                    score=0.88,
                    cv_scale=0.5 * (calib.scale_x + calib.scale_y) if use_calib else 1.0,
                    cv_method="drawer_back_prior",
                    grounded=False,
                )
        else:
            bx_ref, by_ref = CANONICAL_UI_POINTS_720P["back_btn"]
            bx_cal, by_cal = _cal_pt(bx_ref, by_ref)
            targets["back_btn"] = VisionTarget(
                name="back_btn",
                x_1280=bx_cal,
                y_720=by_cal,
                raw_x=bx_cal * fw / 1280.0,
                raw_y=by_cal * fh / 720.0,
                score=0.90 if wrong_sub_name else 0.60,
                cv_scale=0.5 * (calib.scale_x + calib.scale_y) if use_calib else 1.0,
                cv_method="affine_calib" if use_calib else "layout_prior",
                grounded=False,
            )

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
            elif (not has_ocr and r_sat >= 16.0 and r_val >= 55.0) or (
                sparse_top_bar_ocr and r_sat >= 30.0 and r_val >= 85.0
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

        # Resolve deferred tier cards using live calibrated geometry + visual saturation check
        for tname in deferred_tiers:
            ref_x, ref_y = CANONICAL_UI_POINTS_720P[f"tier_{tname}"]
            est_x, est_y = _cal_pt(ref_x, ref_y)
            c_roi_1280 = (
                int(round(est_x - 190)),
                int(round(est_y - 50)),
                int(round(est_x + 190)),
                int(round(est_y + 50)),
            )
            sat, val = _region_saturation_and_brightness(frame_rgb, _scale_roi_1280(c_roi_1280))
            is_locked = sat < 14.0 and val > 40.0
            if is_locked and (not has_ocr or header_is_ranked_hall or in_ranked_drawer or expected_phase == "selecting_tier"):
                locked_tiers.append(tname)
            if (not has_ocr or header_is_ranked_hall or in_ranked_drawer or expected_phase == "selecting_tier") and val >= 55.0:
                targets[f"tier_{tname}"] = VisionTarget(
                    name=f"tier_{tname}",
                    x_1280=est_x,
                    y_720=est_y,
                    raw_x=est_x * fw / 1280.0,
                    raw_y=est_y * fh / 720.0,
                    score=min(0.84, 0.50 + sat / 110.0),
                    locked=is_locked,
                    cv_scale=0.5 * (calib.scale_x + calib.scale_y) if use_calib else 1.0,
                    cv_method="affine_tier_est" if use_calib else "chroma_tier_est",
                    grounded=False,
                )
                if sat >= 16.0:
                    active_tier_cards += 1

        # Resolve deferred round mode pills via calibrated saturation or affine map
        for mkey, roi_m in deferred_modes:
            if not has_ocr or header_tier_name is not None or expected_phase == "selecting_mode" or in_ranked_drawer:
                ref_x, ref_y = CANONICAL_UI_POINTS_720P[mkey]
                mx, my = _cal_pt(ref_x, ref_y)
                m_roi_1280 = (int(round(mx - 190)), int(round(my - 48)), int(round(mx + 190)), int(round(my + 48)))
                sat, val = _region_saturation_and_brightness(frame_rgb, _scale_roi_1280(m_roi_1280))
                if (sat >= 18.0 and val >= 75.0) or (in_ranked_drawer and tier_tpl_hits == 0 and expected_phase == "selecting_mode"):
                    targets[mkey] = VisionTarget(
                        name=mkey,
                        x_1280=mx,
                        y_720=my,
                        raw_x=mx * fw / 1280.0,
                        raw_y=my * fh / 720.0,
                        score=min(0.85, max(0.72, 0.50 + sat / 120.0)),
                        cv_scale=0.5 * (calib.scale_x + calib.scale_y) if calib.valid else 1.0,
                        cv_method="affine_mode_est" if calib.valid else "chroma_mode_est",
                        grounded=False,
                    )

        # 7. Matchmaking Queue Cancel button (GPU global pyramid -> OCR -> connected warm pill)
        cancel_hit = self._try_template("cancel_match", frame_rgb, (380, 380, 900, 680), allow_global_fallback=True)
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
        elif cancel_hit is None and expected_phase == "matching" and not wrong_sub_name and not ocr_is_lobby:
            cancel_hit = _detect_warm_button(frame_rgb, _scale_roi_1280((380, 390, 900, 680)), min_pixels=180)
        if cancel_hit:
            cancel_hit.name = "cancel_match"
            targets["cancel_match"] = cancel_hit

        # Synthesize calibrated settlement confirm button when OCR clearly confirms a settlement/quest/reward page
        if conf_hit is None and ocr_settle_context and not is_lobby and not wrong_sub_name and not in_ranked_drawer and not ocr_dialog_msg:
            sx_c, sy_c = _cal_pt(*CANONICAL_UI_POINTS_720P["confirm"])
            conf_hit = VisionTarget(
                name="confirm",
                x_1280=sx_c,
                y_720=sy_c,
                raw_x=sx_c * fw / 1280.0,
                raw_y=sy_c * fh / 720.0,
                score=0.86,
                cv_scale=0.5 * (calib.scale_x + calib.scale_y) if use_calib else 1.0,
                cv_method="ocr_settle_context_est",
                grounded=False,
            )
            targets["confirm"] = conf_hit

        # Map all raw pixel coordinates to actual Win32 client pixels if viewport_transform provided
        if isinstance(viewport_transform, dict) and isinstance(viewport_transform.get("crop_rect"), (list, tuple)):
            ox_c, oy_c, cw_c, ch_c = [float(v) for v in viewport_transform["crop_rect"]]
            for t in targets.values():
                fx_pt = t.raw_x if t.raw_x is not None else (t.x_1280 * fw / 1280.0)
                fy_pt = t.raw_y if t.raw_y is not None else (t.y_720 * fh / 720.0)
                t.raw_x = ox_c + (fx_pt / float(max(1, fw))) * cw_c
                t.raw_y = oy_c + (fy_pt / float(max(1, fh))) * ch_c

        # ---- Background-Invariant Decision Tree ----
        if wrong_sub_name:
            screen = "wrong_submenu"
            conf = 0.96
        elif ocr_dialog_msg:
            screen = "dialog"
            conf = dlg_hit.score if dlg_hit else 0.92
        elif (
            bl_queue_detected
            or ocr_matching_ln is not None
            or (ocr_cancel_btn is not None and ("匹配" in full_text or "队列" in full_text or "配对" in full_text))
        ):
            screen = "matching"
            conf = 0.96
        elif dlg_hit and not is_lobby and (
            ocr_dialog_btn is not None
            or dlg_hit.used_template
            or (modal_bbox is not None and not in_ranked_drawer)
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
        elif ocr_modes or (header_tier_name is not None and not ocr_tiers and tier_tpl_hits == 0):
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
                "tier_tpl_hits": tier_tpl_hits,
                "ocr_tiers": sorted(ocr_tiers.keys()),
                "header_text": (header_text + " | " + drawer_header_text)[:50],
                "ranked_banner_sat": round(r_sat, 1),
                "ranked_banner_val": round(r_val, 1),
                "detected_badge_primary": badge_primary,
                "detected_badge_source": badge_source,
                "has_settlement_again": bool("settlement_again" in targets),
                "bottom_left_queue": bl_queue_detected,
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
