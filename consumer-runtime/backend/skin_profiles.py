"""Isolated visual recognition profiles per Majsoul tablecloth & tile-face skin.

Keeping skin-specific CV parameters and post-processing strategies isolated ensures that
adapting to bright illustrated tablecloths or custom-colored tile skins (e.g. cat-paw / fish)
never regresses the classic default green-mat / ivory-tile pipeline.
"""
from __future__ import annotations

from backend.service_health import faults

from dataclasses import dataclass, asdict
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Dict, Optional, Tuple

import numpy as np


@dataclass(frozen=True)
class SkinVisualProfile:
    """Self-contained visual strategy for a tablecloth + tile-face skin family."""

    profile_id: str
    display_name: str
    tablecloth_ids: Tuple[int, ...] = ()
    tile_face_ids: Tuple[int, ...] = ()
    ivory_luma_min: float = 148.0
    ivory_chroma_max: float = 72.0
    use_adaptive_valley_split: bool = False
    use_seam_comb_filter: bool = False
    tsumo_right_bleed_anchor: bool = False
    five_variant_policy: str = "strict"  # "strict" | "both_variants_with_fallback" | "protocol_only"
    drawn_face_ivory_min: float = 0.32
    drawn_face_half_min: float = 0.15

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ---- Registered Skin Profiles (isolated, zero cross-contamination) ----

CLASSIC_DEFAULT = SkinVisualProfile(
    profile_id="classic_default",
    display_name="原版经典（蓝绿桌布·白底牌）",
    # 305048 is a real tablecloth ID from relay/test/test_relay.py; visual auto-classifier still checks frame_rgb.
    tablecloth_ids=(0, 305800, 305048),
    # 30710001 is the classic ivory tile face observed in both local accounts (108067301, 17111680) and test_relay.py.
    tile_face_ids=(0, 305700, 30710001),
    ivory_luma_min=148.0,
    ivory_chroma_max=72.0,
    use_adaptive_valley_split=False,
    use_seam_comb_filter=False,
    tsumo_right_bleed_anchor=False,
    five_variant_policy="strict",
    drawn_face_ivory_min=0.32,
    drawn_face_half_min=0.15,
)

CATPAW_FISH_ANIME = SkinVisualProfile(
    profile_id="catpaw_fish_anime",
    display_name="猫爪鱼鱼牌面·二次元插画桌布",
    tablecloth_ids=(305810,),
    tile_face_ids=(305718,),
    ivory_luma_min=148.0,
    ivory_chroma_max=72.0,
    use_adaptive_valley_split=True,
    use_seam_comb_filter=True,
    tsumo_right_bleed_anchor=True,
    five_variant_policy="both_variants_with_fallback",
    drawn_face_ivory_min=0.28,
    drawn_face_half_min=0.12,
)

NIGHT_CITY_CLASSIC = SkinVisualProfile(
    profile_id="night_city_classic",
    display_name="星夜城市桌布·经典白底牌",
    tablecloth_ids=(30580020,),
    tile_face_ids=(),
    ivory_luma_min=148.0,
    ivory_chroma_max=72.0,
    use_adaptive_valley_split=False,
    use_seam_comb_filter=False,
    tsumo_right_bleed_anchor=True,
    five_variant_policy="both_variants_with_fallback",
    drawn_face_ivory_min=0.28,
    drawn_face_half_min=0.12,
)

RED_WARM_MAT = SkinVisualProfile(
    profile_id="red_warm_mat",
    display_name="红/暖色插画桌布（新春红等）",
    tablecloth_ids=(30580016,),
    tile_face_ids=(),
    ivory_luma_min=148.0,
    ivory_chroma_max=72.0,
    use_adaptive_valley_split=True,
    use_seam_comb_filter=True,
    tsumo_right_bleed_anchor=True,
    five_variant_policy="both_variants_with_fallback",
    drawn_face_ivory_min=0.28,
    drawn_face_half_min=0.12,
)

ILLUSTRATED_MAT = SkinVisualProfile(
    profile_id="illustrated_mat",
    display_name="亮色插画桌布（自动检测）",
    # 305805 (account 108067301, JP warm illustrated mat) and 30580001 (account 17111680, dark Kuromi illustrated mat).
    tablecloth_ids=(305805, 30580001),
    tile_face_ids=(),
    ivory_luma_min=148.0,
    ivory_chroma_max=72.0,
    use_adaptive_valley_split=True,
    use_seam_comb_filter=True,
    tsumo_right_bleed_anchor=True,
    five_variant_policy="both_variants_with_fallback",
    drawn_face_ivory_min=0.28,
    drawn_face_half_min=0.12,
)

CUSTOM_TILE_FACE = SkinVisualProfile(
    profile_id="custom_tile_face",
    display_name="定制配色牌面",
    tablecloth_ids=(),
    tile_face_ids=(),
    ivory_luma_min=142.0,
    ivory_chroma_max=78.0,
    use_adaptive_valley_split=True,
    use_seam_comb_filter=True,
    tsumo_right_bleed_anchor=True,
    five_variant_policy="both_variants_with_fallback",
    drawn_face_ivory_min=0.26,
    drawn_face_half_min=0.11,
)

DARK_TILE_FACE = SkinVisualProfile(
    profile_id="dark_tile_face",
    display_name="暗色/黑金牌面（自动检测）",
    tablecloth_ids=(),
    tile_face_ids=(),
    ivory_luma_min=72.0,
    ivory_chroma_max=64.0,
    use_adaptive_valley_split=True,
    use_seam_comb_filter=True,
    tsumo_right_bleed_anchor=True,
    five_variant_policy="protocol_only",
    drawn_face_ivory_min=0.20,
    drawn_face_half_min=0.08,
)

SKIN_PROFILES: Dict[str, SkinVisualProfile] = {
    p.profile_id: p
    for p in (
        CLASSIC_DEFAULT,
        CATPAW_FISH_ANIME,
        NIGHT_CITY_CLASSIC,
        RED_WARM_MAT,
        ILLUSTRATED_MAT,
        CUSTOM_TILE_FACE,
        DARK_TILE_FACE,
    )
}


def _is_dark_tile_hand_band(frame_rgb: np.ndarray) -> bool:
    """Strictly detect dark/black-gold hand tiles without false-flipping on classic, illustrated, or dimmed-riichi frames."""
    fh, fw = int(frame_rgb.shape[0]), int(frame_rgb.shape[1])
    hand = frame_rgb[int(fh * 0.82) : int(fh * 0.97), int(fw * 0.10) : int(fw * 0.85), :3].astype(np.float32)
    if hand.shape[0] < 16 or hand.shape[1] < 120:
        return False
    r, g, b = hand[:, :, 0], hand[:, :, 1], hand[:, :, 2]
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    chroma = hand.max(axis=2) - hand.min(axis=2)
    bright_ivory = float(((luma >= 145.0) & (chroma <= 72.0)).mean())
    if bright_ivory >= 0.10:
        return False
    # Dimmed-riichi grey tiles sit in luma 78..125 with almost no bright gold/white strokes;
    # real black-gold tiles have dark neutral bodies plus crisp bright strokes and periodic seam edges.
    dark_body = float(((luma >= 10.0) & (luma <= 80.0) & (chroma <= 58.0)).mean())
    if dark_body < 0.55:
        return False
    strokes = float(((luma >= 150.0) & (r >= b - 8.0)).mean())
    if strokes < 0.030:
        return False
    vx_edge = np.abs(np.diff(luma, axis=1, prepend=luma[:, :1])) >= 18.0
    edge_mean = float(vx_edge.mean())
    if edge_mean < 0.06:
        return False
    col_edge = vx_edge.mean(axis=0)
    # Count well-separated vertical tile-seam peaks (at least ~3.2% frame width apart)
    min_dist = max(8, int(round(fw * 0.032)))
    thr = max(0.18, float(np.median(col_edge)) + 2.0 * float(np.std(col_edge)))
    peaks = []
    for x in range(1, len(col_edge) - 1):
        v = float(col_edge[x])
        if v >= thr and v >= float(col_edge[x - 1]) and v >= float(col_edge[x + 1]):
            if not peaks or (x - peaks[-1]) >= min_dist:
                peaks.append(x)
            elif v > float(col_edge[peaks[-1]]):
                peaks[-1] = x
    if len(peaks) < 10:
        return False
    diffs = np.diff(peaks).astype(np.float32)
    med_diff = float(np.median(diffs))
    if med_diff <= 0.0:
        return False
    # Reject dimmed settlement / board screens whose scattered cards have irregular gaps (e.g. cv=0.70);
    # real black-gold mahjong hand tiles share a regular pitch even with one wider tsumo gap (cv ~0.08).
    return float(np.std(diffs) / med_diff) <= 0.28


def classify_frame_skin_profile(frame_rgb: Optional[np.ndarray]) -> SkinVisualProfile:
    """Visually detect whether a frame uses a dark/black-gold tile skin, bright illustrated mat, or classic clean mat."""
    if frame_rgb is None or frame_rgb.ndim != 3 or frame_rgb.shape[0] < 120 or frame_rgb.shape[1] < 200:
        return CLASSIC_DEFAULT
    if _is_dark_tile_hand_band(frame_rgb):
        return DARK_TILE_FACE
    fh, fw = int(frame_rgb.shape[0]), int(frame_rgb.shape[1])
    # Sample the tablecloth region directly above the hand row (y=68%..82%) and immediately left of tile 0 (x=4%..15%, y=84%..97%)
    upper = frame_rgb[int(fh * 0.68) : int(fh * 0.82), int(fw * 0.08) : int(fw * 0.90), :3].astype(np.float32)
    left_m = frame_rgb[int(fh * 0.84) : int(fh * 0.97), int(fw * 0.04) : int(fw * 0.14), :3].astype(np.float32)
    if upper.size == 0 or left_m.size == 0:
        return CLASSIC_DEFAULT
    u_luma = 0.299 * upper[:, :, 0] + 0.587 * upper[:, :, 1] + 0.114 * upper[:, :, 2]
    u_chroma = upper.max(axis=2) - upper.min(axis=2)
    upper_bright_ratio = float(((u_luma >= 145.0) & (u_chroma <= 78.0)).mean())

    l_luma = 0.299 * left_m[:, :, 0] + 0.587 * left_m[:, :, 1] + 0.114 * left_m[:, :, 2]
    l_chroma = left_m.max(axis=2) - left_m.min(axis=2)
    left_bright_ratio = float(((l_luma >= 145.0) & (l_chroma <= 78.0)).mean())

    # Dark artwork can have few neutral highlights. Detect both cool and
    # warm patches across the mat, ignoring the hand and bright overlays.
    sample = upper[::5, ::5]
    tint = sample[..., 0] - sample[..., 2]
    multicolor = ((tint > 32).mean() > .11 and
                  (tint < -16).mean() > .035 and
                  u_luma[::5, ::5].std() > 36)
    if multicolor or upper_bright_ratio >= 0.18 or left_bright_ratio >= 0.22:
        return ILLUSTRATED_MAT
    return CLASSIC_DEFAULT


class SkinProfileManager:
    """Tracks equipped Majsoul skin IDs (slot 6 tablecloth, slot 13 tile face) and resolves active SkinVisualProfile."""

    _RELAY_ACCOUNT_DIR = Path(os.environ.get("RELAY_DATA") or (Path(os.environ.get("MAHJONGTECH_HOME") or (Path(os.environ.get("LOCALAPPDATA", ".")) / "MahjongTech" / "Consumer")) / "relay")) / "account"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tablecloth_id: Optional[int] = None
        self._tile_face_id: Optional[int] = None
        self._tile_back_id: Optional[int] = None
        self._override_profile_id: Optional[str] = None
        self._last_resolved_id: str = CLASSIC_DEFAULT.profile_id
        self._last_source: str = "default"
        self._acct_path: Optional[Path] = None
        self._acct_mtime: float = 0.0
        self._last_acct_check_ts: float = 0.0
        self._acct_sync_enabled: bool = True
        self.refresh_from_relay_account()

    def _maybe_refresh_relay_account(self) -> None:
        """Auto-reload relay account JSON when its mtime changes (e.g. user switched skin preset in lobby)."""
        if not self._acct_sync_enabled:
            return
        now = time.monotonic()
        if (now - self._last_acct_check_ts) < 2.0:
            return
        self._last_acct_check_ts = now
        try:
            p = self._acct_path
            if p is None or not p.exists():
                acct_dir = self._RELAY_ACCOUNT_DIR
                if not acct_dir.exists():
                    return
                cands = sorted(acct_dir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)
                if not cands:
                    return
                p = cands[0]
            mt = float(p.stat().st_mtime)
            if p != self._acct_path or mt != self._acct_mtime:
                self.refresh_from_relay_account()
        except Exception as exc:
            faults.record("skins.refresh_check", exc)

    def refresh_from_relay_account(self, member_id: Optional[int] = None) -> None:
        """Load active preset slot 6 (tablecloth), slot 7 (tile back), slot 13 (tile face) from relay account JSON."""
        try:
            acct_dir = self._RELAY_ACCOUNT_DIR
            if not acct_dir.exists():
                return
            candidates = []
            if member_id:
                p = acct_dir / f"{int(member_id)}.json"
                if p.exists():
                    candidates = [p]
            if not candidates:
                candidates = sorted(acct_dir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)
            if not candidates:
                return
            chosen = candidates[0]
            stamp = float(chosen.stat().st_mtime)
            data = json.loads(chosen.read_text(encoding="utf-8-sig"))
            cv = data.get("commonviews") if isinstance(data, dict) else None
            if not isinstance(cv, dict):
                return
            use_idx = int(cv.get("use", 0) or 0)
            views = cv.get("views") or []
            if isinstance(views, list) and 0 <= use_idx < len(views):
                preset = views[use_idx]
                if isinstance(preset, dict):
                    self._apply_view_slots(preset.get("values") or [])
                    self._acct_path, self._acct_mtime = chosen, stamp
                    faults.recovered("skins.refresh")
        except Exception as exc:
            faults.record("skins.refresh", exc)

    def _apply_view_slots(self, slots: Any) -> None:
        """Internal ViewSlot ingestion without disabling relay-account mtime auto-sync."""
        if not isinstance(slots, list):
            return
        tc: Optional[int] = None
        tb: Optional[int] = None
        tf: Optional[int] = None
        for entry in slots:
            if not isinstance(entry, dict):
                continue
            try:
                sl = int(entry.get("slot", -1))
                iid = int(entry.get("item_id", 0) or 0)
            except Exception:
                continue
            if sl == 6:
                tc = iid
            elif sl == 7:
                tb = iid
            elif sl == 13:
                tf = iid
        with self._lock:
            if tc is not None:
                self._tablecloth_id = tc
            if tb is not None:
                self._tile_back_id = tb
            if tf is not None:
                self._tile_face_id = tf
        self._resolve_internal(None)

    def update_from_view_slots(self, slots: Any) -> None:
        """Ingest Majsoul ViewSlot list ([{slot, item_id}, ...]) from protocol or unit tests."""
        self._acct_sync_enabled = False
        self._apply_view_slots(slots)

    def set_override(self, profile_id: Optional[str]) -> Optional[SkinVisualProfile]:
        with self._lock:
            if not profile_id or profile_id == "auto":
                self._override_profile_id = None
                return None
            if profile_id in SKIN_PROFILES:
                self._override_profile_id = profile_id
                self._last_resolved_id = profile_id
                self._last_source = "manual_override"
                return SKIN_PROFILES[profile_id]
            return None

    def resolve(self, frame_rgb: Optional[np.ndarray] = None) -> SkinVisualProfile:
        self._maybe_refresh_relay_account()
        return self._resolve_internal(frame_rgb)

    def _resolve_internal(self, frame_rgb: Optional[np.ndarray] = None) -> SkinVisualProfile:
        with self._lock:
            ov = self._override_profile_id
            tc = self._tablecloth_id
            tf = self._tile_face_id
        if ov and ov in SKIN_PROFILES:
            prof = SKIN_PROFILES[ov]
            src = "manual_override"
        else:
            matched: Optional[SkinVisualProfile] = None
            src = "default"
            # 1. Protocol exact skin-ID match (explicit non-default profiles checked first)
            for pid, p in SKIN_PROFILES.items():
                if pid == CLASSIC_DEFAULT.profile_id:
                    continue
                if (tc is not None and tc in p.tablecloth_ids) or (tf is not None and tf in p.tile_face_ids):
                    matched = p
                    src = f"protocol_id(tc={tc},tf={tf})"
                    break
            if matched is not None:
                prof = matched
            elif frame_rgb is not None:
                # 2. Visual auto-classifier fallback for unregistered skins
                prof = classify_frame_skin_profile(frame_rgb)
                src = "visual_auto"
            else:
                prof = CLASSIC_DEFAULT
                src = "default"
        with self._lock:
            self._last_resolved_id = prof.profile_id
            self._last_source = src
        return prof

    def get_status(self) -> Dict[str, Any]:
        self._maybe_refresh_relay_account()
        with self._lock:
            pid = self._last_resolved_id
            prof = SKIN_PROFILES.get(pid, CLASSIC_DEFAULT)
            return {
                "profile_id": prof.profile_id,
                "display_name": prof.display_name,
                "source": self._last_source,
                "override": self._override_profile_id,
                "tablecloth_id": self._tablecloth_id,
                "tile_face_id": self._tile_face_id,
                "tile_back_id": self._tile_back_id,
                "available_profiles": list(SKIN_PROFILES.keys()),
            }


_SHARED_SKIN_MANAGER = SkinProfileManager()


def get_skin_profile_manager() -> SkinProfileManager:
    return _SHARED_SKIN_MANAGER


def resolve_skin_profile(frame_rgb: Optional[np.ndarray] = None) -> SkinVisualProfile:
    return _SHARED_SKIN_MANAGER.resolve(frame_rgb)
