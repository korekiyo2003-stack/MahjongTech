"""Persistent HUD & Design Library Preferences Sync for Consumer (:8780).

Supports:
  - hud_style: "classic" | "cyber" | "ink" | "minimal" | "glass_pro"
  - window_layout: 1 | 2 | 3  (1 unified, 2 split risk/decision, 3 modular table+risk+decision)
  - skin_mode: "follow_console" | "custom"
  - design: Console's `riichi.design.v1` palette/panel/radius/tile/fonts/wallpaper
  - hud_skin: Independent HUD skin when `skin_mode === "custom"`
  - launch: startup interaction mode, close behavior, dock preset, auto_open_with_services
  - watch: fine-grained toggles for monitored telemetry blocks shown in HUD
"""
from __future__ import annotations

from backend.service_health import faults

import copy
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict

VALID_HUD_STYLES = ("classic", "cyber", "ink", "minimal", "glass_pro")
VALID_WINDOW_LAYOUTS = (1, 2, 3)
VALID_SKIN_MODES = ("follow_console", "custom")
VALID_STARTUP_MODES = ("clickable", "smart_hover", "passthrough")
VALID_CLOSE_BEHAVIORS = ("hide", "minimize", "quit")
VALID_DOCK_PRESETS = ("auto", "right", "split")

DEFAULT_DESIGN: Dict[str, Any] = {
    "theme": "riichi",
    "effect": "grid",
    "intensity": 0.6,
    "panel": "terminal",
    "radius": "round",
    "bgImage": None,
    "bgDim": 0.72,
    "bgBlur": 6,
    "accent": None,
    "scale": 1.0,
    "motion": "full",
    "mono": "cascadia-mono",
    "sans": "segoe",
    "tile": "ivory",
}

DEFAULT_HUD_SKIN: Dict[str, Any] = {
    "theme": "tokyo-night",
    "effect": "none",
    "intensity": 0.6,
    "panel": "glass",
    "radius": "round",
    "bgImage": None,
    "bgDim": 0.72,
    "bgBlur": 8,
    "accent": None,
    "mono": "cascadia-mono",
    "sans": "segoe",
    "tile": "ivory",
}

DEFAULT_HUD_LAUNCH: Dict[str, Any] = {
    "startup_mode": "clickable",      # clickable | smart_hover | passthrough
    "close_behavior": "hide",         # hide | minimize | quit
    "dock_preset": "auto",            # auto | right | split
    "auto_open_with_services": True,
}

DEFAULT_HUD_WATCH: Dict[str, bool] = {
    "show_scores_bar": True,
    "show_dora": True,
    "show_hand": True,
    "show_rivers": True,
    "show_shanten": True,
    "show_tenpai_risk": True,
    "show_defense": True,
    "show_action_scores": True,
    "show_efficiency": True,
    "show_ev_ranking": True,
    "show_controls": True,
    "show_auto_next": True,
    "show_anomalies": True,
}

DEFAULT_HUD_PREFS: Dict[str, Any] = {
    "schema": 2,
    "hud_style": "classic",
    "window_layout": 1,
    "skin_mode": "follow_console",
    "sync_design_library": True,
    "opacity": 0.92,
    "always_on_top": True,
    "default_click_through": False,
    "compact_mode": False,
    "show_table_panel": True,
    "design": dict(DEFAULT_DESIGN),
    "hud_skin": dict(DEFAULT_HUD_SKIN),
    "launch": dict(DEFAULT_HUD_LAUNCH),
    "watch": dict(DEFAULT_HUD_WATCH),
    "updated_ms": 0,
}


def _deep_merge(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class HudPreferencesStore:
    """Thread-safe profile-scoped HUD style/skin/launch/watch store."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._mtime_ns: int = 0
        self._data: Dict[str, Any] = copy.deepcopy(DEFAULT_HUD_PREFS)
        self._load()

    def _load(self) -> None:
        self._reload_if_disk_changed()

    def _reload_if_disk_changed(self) -> None:
        try:
            if not self.path.is_file():
                return
            m = self.path.stat().st_mtime_ns
            if m != self._mtime_ns:
                raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
                if not isinstance(raw, dict):
                    raise ValueError("Expected preferences object")
                self._data = self._sanitize(_deep_merge(DEFAULT_HUD_PREFS, raw))
                self._mtime_ns = m
                faults.recovered("hud.preferences_reload")
        except (OSError, ValueError, TypeError, OverflowError, AttributeError) as exc:
            faults.record("hud.preferences_reload", exc)

    @staticmethod
    def _sanitize(d: Dict[str, Any], patch: Dict[str, Any] | None = None) -> Dict[str, Any]:
        out = _deep_merge(DEFAULT_HUD_PREFS, d)
        st = str(out.get("hud_style") or "classic").strip()
        if st not in VALID_HUD_STYLES:
            st = "classic"
        out["hud_style"] = st

        try:
            wl = int(out.get("window_layout") or 1)
        except Exception:
            wl = 1
        if wl not in VALID_WINDOW_LAYOUTS:
            wl = 1
        out["window_layout"] = wl

        # Reconcile skin_mode <-> sync_design_library cleanly
        if patch and "skin_mode" in patch and "sync_design_library" not in patch:
            sm = str(patch["skin_mode"]).strip()
            out["skin_mode"] = sm if sm in VALID_SKIN_MODES else "follow_console"
            out["sync_design_library"] = out["skin_mode"] == "follow_console"
        elif patch and "sync_design_library" in patch and "skin_mode" not in patch:
            sync_val = bool(patch["sync_design_library"])
            out["sync_design_library"] = sync_val
            out["skin_mode"] = "follow_console" if sync_val else "custom"
        else:
            sm = str(out.get("skin_mode") or "").strip()
            if sm not in VALID_SKIN_MODES:
                sm = "follow_console" if bool(out.get("sync_design_library", True)) else "custom"
            out["skin_mode"] = sm
            out["sync_design_library"] = sm == "follow_console"

        try:
            op = float(out.get("opacity", 0.92))
        except Exception:
            op = 0.92
        out["opacity"] = round(max(0.25, min(1.0, op)), 2)
        out["always_on_top"] = bool(out.get("always_on_top", True))
        out["compact_mode"] = bool(out.get("compact_mode", False))
        out["show_table_panel"] = bool(out.get("show_table_panel", True))

        # Reconcile launch.startup_mode <-> default_click_through
        launch = dict(out.get("launch") or {})
        if patch and isinstance(patch.get("launch"), dict) and "startup_mode" in patch["launch"] and "default_click_through" not in patch:
            smode = str(patch["launch"]["startup_mode"]).strip()
            launch["startup_mode"] = smode if smode in VALID_STARTUP_MODES else "clickable"
            out["default_click_through"] = launch["startup_mode"] != "clickable"
        elif patch and "default_click_through" in patch and not (isinstance(patch.get("launch"), dict) and "startup_mode" in patch["launch"]):
            dct = bool(patch["default_click_through"])
            out["default_click_through"] = dct
            if dct and launch.get("startup_mode", "clickable") == "clickable":
                launch["startup_mode"] = "smart_hover"
            elif not dct:
                launch["startup_mode"] = "clickable"
        else:
            smode = str(launch.get("startup_mode") or "clickable").strip()
            if smode not in VALID_STARTUP_MODES:
                smode = "smart_hover" if bool(out.get("default_click_through", False)) else "clickable"
            launch["startup_mode"] = smode
            out["default_click_through"] = smode != "clickable"

        cb = str(launch.get("close_behavior") or "hide").strip()
        launch["close_behavior"] = cb if cb in VALID_CLOSE_BEHAVIORS else "hide"
        dp = str(launch.get("dock_preset") or "auto").strip()
        launch["dock_preset"] = dp if dp in VALID_DOCK_PRESETS else "auto"
        launch["auto_open_with_services"] = bool(launch.get("auto_open_with_services", True))
        out["launch"] = launch

        watch_clean: Dict[str, bool] = {}
        raw_watch = out.get("watch") or {}
        for wk, wdef in DEFAULT_HUD_WATCH.items():
            watch_clean[wk] = bool(raw_watch.get(wk, wdef))
        out["watch"] = watch_clean
        return out

    def get(self, *, include_bg_image: bool = True) -> Dict[str, Any]:
        with self._lock:
            self._reload_if_disk_changed()
            out = copy.deepcopy(self._data)
            if not include_bg_image:
                for key in ("design", "hud_skin"):
                    if isinstance(out.get(key), dict) and out[key].get("bgImage"):
                        out[key]["hasBgImage"] = True
                        out[key]["bgImage"] = None
            return out

    def update(self, patch: Dict[str, Any], *, persist: bool = True) -> Dict[str, Any]:
        if not isinstance(patch, dict):
            return self.get()
        with self._lock:
            if persist and self.path.exists():
                disk = json.loads(self.path.read_text(encoding="utf-8-sig"))
                if not isinstance(disk, dict):
                    raise ValueError("HUD 配置必须是 JSON 对象")
                previous = self._sanitize(_deep_merge(DEFAULT_HUD_PREFS, disk))
            else:
                self._reload_if_disk_changed()
                previous = self._data
            merged = _deep_merge(previous, patch)
            merged = self._sanitize(merged, patch=patch)
            merged["updated_ms"] = int(time.time() * 1000)
            if persist:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = None
                try:
                    with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, encoding="utf-8",
                                                     prefix=self.path.name, delete=False) as file:
                        tmp = Path(file.name)
                        file.write(json.dumps(merged, ensure_ascii=False, indent=2) + "\n")
                    os.replace(tmp, self.path)
                    tmp = None
                    self._mtime_ns = 0
                finally:
                    if tmp is not None:
                        tmp.unlink(missing_ok=True)
            self._data = merged
            return copy.deepcopy(self._data)
