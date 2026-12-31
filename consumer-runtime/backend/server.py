"""RIICHI CONSUMER APP — Lightweight Service-Level Consumer Backend (Port 8780).

Strictly focused on:
  - Hot-loading verified AI releases from the configured directory
  - Konten-grade Mortal v3 ONNX + tenpai.onnx integration (via isolated sidecar 127.0.0.1:8790)
  - 7 Practical Competitive Styles + Beginner Teaching Coach (新手入门日麻教学流)
  - Manual ON/OFF Full-Auto Play Script Engine (adaptive thinking intervals, confirmation gates, human takeover)
  - Replay & River Rating Analyzer supporting both MJAI .jsonl and Mahjong Soul MjSoulReplay JSON
  - ZERO training, dataset collection, or research experiment dependencies.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import Body, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

APP_ROOT = Path(__file__).resolve().parents[1]
VENDOR_ROOT = APP_ROOT / "vendor"
DATA_HOME = Path(
    os.environ.get("MAHJONGTECH_HOME")
    or (Path(os.environ.get("LOCALAPPDATA", str(APP_ROOT))) / "MahjongTech" / "Consumer")
)
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))
from backend import hud_config
from backend.hud_config import CFG, SERVICE, PROXY, MONITOR
from backend.service_health import atomic_text, migrate_json, faults, ResourceMonitor, StatusCache, hud_assets_ready, probe, relay_url


def _resolve_portable_dir(raw: str, fallback: Path) -> Path:
    p = Path(raw)
    if p.is_absolute():
        return p if p.exists() else fallback
    cand = (APP_ROOT / p).resolve()
    return cand if cand.exists() else fallback


CORE_ROOT = _resolve_portable_dir(str(CFG["service"].get("core_runtime_root", "vendor")), VENDOR_ROOT)
RELEASES_ROOT = _resolve_portable_dir(
    str(CFG["service"].get("releases_root", "releases")),
    DATA_HOME / "models",
)
# Profiles: "default" (8780, the user's game) and "test" (8781, fixed environment for scripts).
# A profile has its own prefs file and replay folder so test runs never touch the user's state.
PROFILE = os.environ.get("RIICHI_PROFILE", "default").strip() or "default"
PORT = SERVICE["port"]
REPLAYS_DIR = Path(os.environ.get("REPLAYS_DIR") or (DATA_HOME / "replays")) / ("" if PROFILE == "default" else PROFILE)
DATA_HOME.mkdir(parents=True, exist_ok=True)
PREFS_PATH = DATA_HOME / (CFG["service"]["user_prefs_file"] if PROFILE == "default" else f"user_prefs.{PROFILE}.json")
UI_DIR = APP_ROOT / "ui"

for _p in (APP_ROOT, VENDOR_ROOT, CORE_ROOT):
    _s = str(_p)
    if _p.exists() and _s not in sys.path:
        sys.path.insert(0, _s)

from control.auto_pilot.controller import AutoPilotController
from control.strategy_router.router import StrategyRouter
from core.coach.explainer import generate_coaching_lesson
from core.events.mjai import UnifiedAction
from core.observation.models import UnifiedObservation
from core.rules.rank import analyze_rank_situation
from core.rules.shanten import analyze_discards
from core.rules.tiles import mjai_to_zh, tiles_mjai_to_counts34
from environments.riichienv.adapter import RiichiEnvAdapter
from evaluation.rating.analyzer import analyze_replay_batch, analyze_replay_rating
from runtime.release_loader import ConsumerReleaseLoader, LoadedRelease
from sdk.schemas.decision import DecisionResponse, StrategyWeights
from services.event_bus.bus import EventBus
from environments.authorized.interface import AuthorizedEnvironmentAdapter
from backend.majsoul_adapter import (
    AIDispatchExecutor,
    MajsoulBridge,
    MajsoulExecutor,
    RealClientExecutor,
    detect_game_window,
    get_game_window_info,
)
from backend.hud_prefs import HudPreferencesStore
from backend.hud_router import build_consumer_hud_analysis, build_hud_router, state_sse_response
from backend.local_guard import LOCAL_ORIGIN_REGEX, LocalGuard
from backend.monitor import MonitorController, build_monitor_router
from backend.training_recorder import replay_collection_enabled
from backend.script_api import (
    CONTRACT_VERSION,
    GAME_MODES,
    ApiError,
    ControlLease,
    build_router,
    error_body,
    resolve_action,
    new_session_id,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from collections import Counter

try:
    import psutil  # type: ignore
except Exception:  # pragma: no cover
    psutil = None  # type: ignore

ACTION_ZH = {
    "discard": "打",
    "riichi": "立直",
    "chi": "吃",
    "pon": "碰",
    "ankan": "暗杠",
    "kakan": "加杠",
    "daiminkan": "大明杠",
    "ron": "荣和",
    "tsumo": "自摸",
    "pass": "跳过",
    "kyushu_kyuhai": "九种九牌",
}


def _act_label(act: Any) -> str:
    if act is None:
        return "-"
    base = ACTION_ZH.get(act.type, act.type)
    if act.tile:
        return f"{base} {mjai_to_zh(act.tile)}"
    return base


def _pct(values: List[float], q: float) -> Optional[float]:
    if not values:
        return None
    vals = sorted(values)
    idx = min(len(vals) - 1, max(0, int(round(q * (len(vals) - 1)))))
    return round(float(vals[idx]), 2)


class GpuPoller:
    """Polls nvidia-smi every few seconds on a daemon thread (started lazily)."""

    def __init__(self, interval_sec: float = 3.0) -> None:
        self.interval_sec = interval_sec
        self.latest: Dict[str, Any] = {"available": False, "note": "not polled yet"}
        self._thread: Optional[threading.Thread] = None

    def ensure_started(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="gpu-poller", daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        while True:
            try:
                out = subprocess.run(
                    [
                        "nvidia-smi",
                        "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                        "--format=csv,noheader,nounits",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=4,
                    creationflags=flags,
                )
                line = (out.stdout or "").strip().splitlines()[0]
                name, util, mem_used, mem_total, temp = [p.strip() for p in line.split(",")]
                self.latest = {
                    "available": True,
                    "name": name,
                    "util_percent": float(util),
                    "mem_used_mb": float(mem_used),
                    "mem_total_mb": float(mem_total),
                    "temp_c": float(temp),
                    "ts_ms": int(time.time() * 1000),
                }
            except Exception as exc:
                self.latest = {"available": False, "note": f"nvidia-smi unavailable: {exc}"}
            time.sleep(self.interval_sec)


class StepReq(BaseModel):
    action_index: Optional[int] = None
    action_key: Optional[str] = None
    source: str = "human"
    expected_state_version: Optional[int] = None


class ResetReq(BaseModel):
    seed: int = 42
    mode: Optional[str] = None  # "east" | "half" | "single"; default: last used
    seat: Optional[int] = None  # focus seat 0..3; default: last used
    opponents: Optional[List[Dict[str, Any]]] = None  # [{"preset":..., "engine": "rule"|"mortal"}] x3


class PracticeReq(BaseModel):
    mode: Optional[str] = None
    seat: Optional[int] = None
    opponents: Optional[List[Dict[str, Any]]] = None


class PresetReq(BaseModel):
    preset: str


class ModelReq(BaseModel):
    model_code: str


class LoadReleaseReq(BaseModel):
    release_id: Optional[str] = None


class AnalyzeReplayReq(BaseModel):
    filename: str
    perspective_seat: int = 0


class UploadReplayReq(BaseModel):
    filename: str = "uploaded_replay.json"
    content: str
    perspective_seat: int = 0


class BatchReplayReq(BaseModel):
    perspective_seat: int = 0
    max_files: int = 6


class AutoPilotPatchReq(BaseModel):
    script_id: Optional[str] = None
    base_think_ms: Optional[int] = None
    jitter_ratio: Optional[float] = None
    adaptive_pacing: Optional[bool] = None
    auto_win: Optional[bool] = None
    confirm_before_riichi: Optional[bool] = None
    confirm_before_call: Optional[bool] = None
    confirm_on_high_danger: Optional[bool] = None
    danger_pause_threshold: Optional[float] = None
    pause_on_human_action: Optional[bool] = None
    auto_new_game: Optional[bool] = None


class MajsoulBackendReq(BaseModel):
    mode: str = "majsoul"
    target_layer: Optional[str] = None
    enable_os_input: Optional[bool] = None


class MajsoulDispatchReq(BaseModel):
    action_key: Optional[str] = None
    target_layer: Optional[str] = None


class MajsoulConnectReq(BaseModel):
    host: Optional[str] = None
    port: Optional[int] = None
    target_layer: Optional[str] = None
    enable_os_input: Optional[bool] = None


class HumanizePatchReq(BaseModel):
    enable_idle_pause: Optional[bool] = None
    idle_min_ms: Optional[int] = None
    idle_max_ms: Optional[int] = None
    think_jitter_ratio: Optional[float] = None
    between_games_delay_ms: Optional[int] = None
    between_games_jitter_ms: Optional[int] = None


DEFAULT_HUMANIZE: Dict[str, Any] = {
    "enable_idle_pause": True,
    "idle_min_ms": 800,
    "idle_max_ms": 3500,
    "think_jitter_ratio": 0.3,
    "between_games_delay_ms": 3000,
    "between_games_jitter_ms": 2000,
}


DEFAULT_OPPONENTS = [
    {"preset": "efficiency_modern", "engine": "rule"},
    {"preset": "fortress_defense", "engine": "rule"},
    {"preset": "rank_konten", "engine": "rule"},
]

CONSUMER_STYLE_CATALOG = [
    {"key": "rank_konten", "label": "段位避四流", "tag": "Rating/避四"},
    {"key": "efficiency_modern", "label": "科学牌效流", "tag": "效率/先制"},
    {"key": "value_burst", "label": "高打点爆发流", "tag": "牌运/高番"},
    {"key": "tempo_call", "label": "速攻副露流", "tag": "快攻/食断"},
    {"key": "fortress_defense", "label": "铁壁避铳流", "tag": "兜牌/防守"},
    {"key": "meta_adaptive", "label": "全能自适应流", "tag": "动态切换"},
    {"key": "beginner_coach", "label": "新手入门教学流", "tag": "含原理讲解"},
]


def _migrate_legacy_settings(source: Path, target: Path, stage: str) -> None:
    """Migrate only missing settings. Retain damaged bytes in the desktop's backup format."""
    try:
        migrate_json(source, target)
    except (ValueError, RecursionError) as exc:
        faults.record(stage, exc)
        try:
            data = source.read_bytes()
            suffix = hashlib.sha256(data).hexdigest()[:16]
            backup = target.with_name(f"{target.stem}.corrupt-{suffix}.bak")
            backup.parent.mkdir(parents=True, exist_ok=True)
            try:
                with backup.open("xb") as output:
                    output.write(data)
                    output.flush()
                    os.fsync(output.fileno())
            except FileExistsError:
                if backup.read_bytes() != data:
                    raise
            defaults = {}
            if target.name == "monitor_config.json":
                defaults = dict(execution_mode="simulation", default_execution_mode="simulation",
                                auto_switch_real_on_game=False, auto_next_enabled=False, record_training_data=False)
            atomic_text(target, json.dumps(defaults) + "\n", create_only=True)
        except OSError as backup_error:
            # Source remains intact. Leave a conflicting destination or backup untouched.
            faults.record(stage + "_backup", backup_error)
    except OSError as exc:
        faults.record(stage, exc)


def _watch_desktop_pipe(rt: Any, fd: int, shutdown: threading.Event, on_stop: Callable) -> None:
    """Only the launcher that created this backend has the write end of this pipe."""
    try:
        if os.read(fd, 1) != b"!":
            return
        shutdown.set()
        # Latch on the reader thread even if the event loop is busy serving a request.
        rt.router.execution_guard.trigger_emergency_stop("desktop_close")
        rt._event_loop.call_soon_threadsafe(on_stop)
    except (OSError, RuntimeError, AttributeError) as exc:
        faults.record("server.desktop_pipe", exc)


class ConsumerRuntime:
    """Lightweight inference + coaching + auto-pilot runtime driven by verified AI Release Bundles."""

    def __init__(self) -> None:
        self.loader = ConsumerReleaseLoader(RELEASES_ROOT)
        self.loaded_release: Optional[LoadedRelease] = None
        self.profile = os.environ.get("RIICHI_PROFILE", PROFILE)
        self.router = StrategyRouter(auto_load_registry=False)
        self.router.set_preset("rank_konten")
        self.game_mode = "half"
        self.opponent_cfg: List[Dict[str, Any]] = [dict(o) for o in DEFAULT_OPPONENTS]
        self.humanize: Dict[str, Any] = dict(DEFAULT_HUMANIZE)
        self.opponents: Dict[int, StrategyRouter] = {}
        self.control = ControlLease()
        self.session_id = ""
        self.session_stats: Dict[str, Any] = {"by_source": Counter(), "matched": 0, "decisions": 0}
        self.last_replay_file: Optional[str] = None

        self.autopilot = AutoPilotController()
        self.autopilot.update_config({"script_id": "mortal_konten"})
        self.event_bus = EventBus()
        self.focus_seat = 0
        self.seed = 42
        self.env = RiichiEnvAdapter(game_mode=GAME_MODES[self.game_mode], seed=self.seed)
        self.terminal_state_version: Optional[int] = None
        self.obs_map: Dict[int, UnifiedObservation] = {}
        self.last_decision: Optional[DecisionResponse] = None
        self.last_coaching: Optional[Dict[str, Any]] = None
        self.live_relay: Optional[Dict[str, Any]] = None
        self._lock = threading.RLock()
        # Live companion telemetry
        self.seq = 0
        self._hud_boot=time.time_ns()//1000
        self._hud_revision=0
        self.started_ts = time.time()
        self.game_index = 0
        self.timeline: List[Dict[str, Any]] = []
        self._timeline_index: Dict[int, int] = {}
        self.strategy_delta: Optional[Dict[str, Any]] = None
        self.decision_latency_ms: deque = deque(maxlen=400)
        self.sidecar_latency_ms: deque = deque(maxlen=400)
        self.request_errors: deque = deque(maxlen=40)
        self.request_error_count = 0
        self.request_count = 0
        self.broadcast_count = 0
        self.gpu = GpuPoller()
        self.execution_backend: str = (
            "majsoul" if str(self.profile).strip().lower() == "default" else "simulator"
        )
        self.majsoul_bridge = MajsoulBridge(use_internal_bot=False)
        self.majsoul_executor = MajsoulExecutor(
            bridge=self.majsoul_bridge,
            target_layer="auto",
            enable_os_input=True,
        )
        self.real_executor = RealClientExecutor(
            bridge=self.majsoul_bridge,
            interaction=self.majsoul_executor.interaction,
            target_layer="auto",
            enable_os_input=True,
        )
        self.majsoul_adapter = AIDispatchExecutor()
        self.majsoul_adapter._bridge = self.majsoul_bridge
        self.majsoul_adapter.executor = self.real_executor
        self.majsoul_adapter._interaction = self.majsoul_executor.interaction
        if str(self.profile).strip().lower() == "test":
            monitor_cfg_path = None
        else:
            monitor_cfg_path = DATA_HOME / "monitor_config.json"
            legacy_mon_cfg = APP_ROOT / "monitor_config.json"
            _migrate_legacy_settings(legacy_mon_cfg, monitor_cfg_path, "server.monitor_migration")
        # P2-02: 统一读写用户数据目录中的 hud_preferences.json，与消费端桌面壳共用同一份配置
        prefs_name = "hud_preferences.json" if str(self.profile).strip().lower() == "default" else f"hud_preferences.{self.profile}.json"
        hud_prefs_path = DATA_HOME / prefs_name
        legacy_prefs_path = APP_ROOT / prefs_name
        _migrate_legacy_settings(legacy_prefs_path, hud_prefs_path, "server.hud_migration")
        self.hud_prefs = HudPreferencesStore(hud_prefs_path)
        self.monitor = MonitorController(self, config_path=monitor_cfg_path)
        self.majsoul_executor.interaction.input_allowed = self.monitor.input_allowed
        self._event_loop: Optional[asyncio.AbstractEventLoop] = None
        self._push_fn: Optional[Callable[[str], Any]] = None
        self._hud_retry = threading.Event()
        self._last_hud_push_ts: float = 0.0
        self._majsoul_connected: bool = False
        self._majsoul_probe_endpoint = None
        self._majsoul_proxy_alive: bool = False
        self._majsoul_last_probe_ts_ms: Optional[int] = None
        self._majsoul_last_connect_ts_ms: Optional[int] = None
        self._majsoul_last_error: Optional[str] = None
        self.majsoul_executor.interaction.on_command = lambda cmd: self.event_bus.record_trace(
            {
                "tag": "COORD",
                "timestamp_ms": int(time.time() * 1000),
                "message": (
                    f"坐标回写 [{cmd.target_layer}] {cmd.action} -> "
                    f"16x9={cmd.coord_16x9} px=({cmd.pixel_xy.get('x')}, {cmd.pixel_xy.get('y')})"
                ),
            }
        )

        self._prefs_read_failed = self._prefs_write_failed = False
        self.replays_dir = REPLAYS_DIR
        self._load_user_prefs()
        self.hot_load_release(None)
        self.reset_game(self.seed)

    def _load_user_prefs(self) -> None:
        if PREFS_PATH.exists():
            try:
                prefs = json.loads(PREFS_PATH.read_text(encoding="utf-8-sig"))
                if "autopilot" in prefs:
                    self.autopilot.update_config(prefs["autopilot"])
                if isinstance(prefs.get("humanize"), dict):
                    self.update_humanize(prefs["humanize"], save=False)
                practice = prefs.get("practice") or {}
                if practice.get("mode") in GAME_MODES:
                    self.game_mode = practice["mode"]
                if isinstance(practice.get("seat"), int) and 0 <= practice["seat"] <= 3:
                    self.focus_seat = practice["seat"]
                if self._valid_opponents(practice.get("opponents")):
                    self.opponent_cfg = [dict(o) for o in practice["opponents"]]
                saved_backend = str(prefs.get("execution_backend") or "").strip().lower()
                if self.profile == "default" and saved_backend in ("simulator", "dry_run", "majsoul"):
                    self.execution_backend = saved_backend
                self._prefs_read_failed = False
                faults.recovered("server.preferences_read")
            except Exception as exc:
                self._prefs_read_failed = True
                faults.record("server.preferences_read", exc)
        if self.profile != "default":
            # the test profile always starts from the same known state
            self.game_mode, self.focus_seat = "east", 0
            self.opponent_cfg = [dict(o) for o in DEFAULT_OPPONENTS]
            self.autopilot.update_config({"enabled": False})

    @staticmethod
    def _valid_opponents(opps: Any) -> bool:
        return (
            isinstance(opps, list)
            and len(opps) == 3
            and all(isinstance(o, dict) and o.get("engine", "rule") in ("rule", "mortal") for o in opps)
        )

    def style_catalog(self) -> List[Dict[str, Any]]:
        return CONSUMER_STYLE_CATALOG

    @staticmethod
    def action_label(act: Any) -> str:
        return _act_label(act)

    def control_view(self) -> Dict[str, Any]:
        return self.control.view(bool(self.autopilot.config.enabled))

    def practice_view(self) -> Dict[str, Any]:
        seats = [(self.focus_seat + i) % 4 for i in (1, 2, 3)]
        return {
            "mode": self.game_mode,
            "riichienv_mode": GAME_MODES[self.game_mode],
            "seat": self.focus_seat,
            "opponents": [dict(o, seat=s) for o, s in zip(self.opponent_cfg, seats)],
            "modes": list(GAME_MODES),
        }

    def _build_opponents(self) -> None:
        self.opponents = {}
        for i, cfg in enumerate(self.opponent_cfg):
            seat = (self.focus_seat + i + 1) % 4
            r = StrategyRouter(auto_load_registry=False)
            preset = cfg.get("preset") or "efficiency_modern"
            if preset in r.presets:
                r.set_preset(preset)
            if cfg.get("engine") == "mortal":
                r.set_model_code("M00")
            self.opponents[seat] = r

    def _opponent_decide(self, seat: int, obs: UnifiedObservation) -> UnifiedAction:
        cfg = self.opponent_cfg[(seat - self.focus_seat - 1) % 4]
        r = self.opponents[seat]
        if cfg.get("engine") == "mortal":
            return r.decide(
                obs,
                mode="auto_agent",
                feature_tensor=self.env.get_feature_tensor(seat, extended=False),
                action_mask=self.env.get_action_mask(seat),
                event_history=self.env.get_raw_new_events(seat),
                prefer_mortal_backbone=True,
            ).recommended_action
        return r.decide(obs, mode="auto_agent", prefer_mortal_backbone=False).recommended_action

    def update_humanize(self, patch: Dict[str, Any], save: bool = True) -> Dict[str, Any]:
        merged = dict(self.humanize)
        for k, v in patch.items():
            if v is not None and k in DEFAULT_HUMANIZE:
                merged[k] = v
        idle_min = max(0, min(10000, int(merged.get("idle_min_ms", 800))))
        idle_max = max(idle_min, min(10000, int(merged.get("idle_max_ms", 3500))))
        merged["enable_idle_pause"] = bool(merged.get("enable_idle_pause", True))
        merged["idle_min_ms"] = idle_min
        merged["idle_max_ms"] = idle_max
        merged["think_jitter_ratio"] = round(max(0.0, min(0.5, float(merged.get("think_jitter_ratio", 0.3)))), 4)
        merged["between_games_delay_ms"] = max(0, min(15000, int(merged.get("between_games_delay_ms", 3000))))
        merged["between_games_jitter_ms"] = max(0, min(5000, int(merged.get("between_games_jitter_ms", 2000))))
        self.humanize = merged
        if self.profile == "default":
            self.autopilot.update_config(
                {
                    "enable_idle_pause": merged["enable_idle_pause"],
                    "idle_min_ms": merged["idle_min_ms"],
                    "idle_max_ms": merged["idle_max_ms"],
                    "jitter_ratio": merged["think_jitter_ratio"],
                    "between_games_delay_ms": max(500, min(10000, merged["between_games_delay_ms"])),
                    "between_games_jitter_ms": merged["between_games_jitter_ms"],
                }
            )
        if save:
            self._save_user_prefs()
        return dict(self.humanize)

    def _save_user_prefs(self) -> bool:
        with self._lock:
            return self._write_user_prefs()

    def _write_user_prefs(self) -> bool:
        try:
            if self._prefs_read_failed:
                return False
            atomic_text(PREFS_PATH,
                json.dumps(
                    {
                        "autopilot": self.autopilot.config.model_dump(exclude={"enabled"}),
                        "humanize": dict(self.humanize),
                        "active_release_id": self.loaded_release.release_id if self.loaded_release else None,
                        "execution_backend": self.execution_backend,
                        "practice": {"mode": self.game_mode, "seat": self.focus_seat, "opponents": self.opponent_cfg},
                    },
                    indent=2,
                    ensure_ascii=False,
                ),
            )
            self._prefs_write_failed = False
            faults.recovered("server.preferences_save")
            return True
        except Exception as exc:
            self._prefs_write_failed = True
            faults.record("server.preferences_save", exc)
            return False

    def hot_load_release(self, release_id: Optional[str] = None) -> Optional[LoadedRelease]:
        """Verify SHA256 and hot-swap frozen AI models + evolved strategy weights without restarting."""
        with self._lock:
            rel = self.loader.load_release(release_id)
            if rel is None:
                return None
            if rel.risk_checkpoint and rel.risk_checkpoint.exists():
                self.router.risk_predictor.load_checkpoint(rel.risk_checkpoint)
            if rel.conditional_checkpoint and rel.conditional_checkpoint.exists():
                self.router.conditional_adapter.load_checkpoint(rel.conditional_checkpoint)
            # Merge evolved presets without clobbering v2 practical style roster
            bundle_presets = rel.strategies.get("presets") or {}
            if bundle_presets:
                merged = dict(self.router.presets)
                merged.update(bundle_presets)
                self.router.presets = merged
            self.loaded_release = rel
            self._save_user_prefs()
            self.event_bus.record_trace(
                {
                    "tag": "MODEL",
                    "timestamp_ms": int(time.time() * 1000),
                    "message": f"已热加载实验室冻结模型包 {rel.release_id}（SHA256 校验通过）",
                }
            )
            self._recompute()
            return rel

    def apply_script(self, script_id: str) -> None:
        with self._lock:
            if script_id == "mortal_konten":
                self.router.set_model_code("M00")
            elif script_id == "hybrid_router":
                if self.router.active_model_code == "M09":
                    self.router.set_model_code("M00")
            elif script_id == "adaptive_meta":
                self.router.set_preset("meta_adaptive")
            elif script_id == "neural_conditional":
                self.router.set_model_code("M09")
            elif script_id == "ultra_safe_fold":
                self.router.set_preset("fortress_defense")
            elif script_id == "speed_efficiency":
                self.router.set_preset("tempo_call")
            self._recompute()

    def reset_game(
        self,
        seed: int = 42,
        mode: Optional[str] = None,
        seat: Optional[int] = None,
        opponents: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            if mode is not None:
                if mode not in GAME_MODES:
                    raise ApiError(400, "bad_request", f"mode must be one of {list(GAME_MODES)}")
                self.game_mode = mode
            if seat is not None:
                if not 0 <= int(seat) <= 3:
                    raise ApiError(400, "bad_request", "seat must be 0..3")
                self.focus_seat = int(seat)
            if opponents is not None:
                if not self._valid_opponents(opponents):
                    raise ApiError(400, "bad_request", "opponents: 3 entries of {preset, engine: rule|mortal}")
                self.opponent_cfg = [{"preset": o.get("preset", "efficiency_modern"), "engine": o.get("engine", "rule")} for o in opponents]
            self.seed = seed
            self.game_index += 1
            self.session_id = new_session_id(self.profile, self.game_index, seed)
            self.session_stats = {"by_source": Counter(), "matched": 0, "decisions": 0}
            self.last_replay_file = None
            self.timeline = []
            self._timeline_index = {}
            self.strategy_delta = None
            self.live_relay = None
            self.router.reset_match()
            self._build_opponents()
            self.env = RiichiEnvAdapter(game_mode=GAME_MODES[self.game_mode], seed=seed)
            self.terminal_state_version = None
            self.obs_map = self.env.reset(seed=seed)
            self._advance_to_focus()
            self._recompute()
            if mode is not None or seat is not None or opponents is not None:
                self._save_user_prefs()
            return self.snapshot()

    def _advance_to_focus(self, max_hops: int = 80) -> None:
        hops = 0
        while not self.env.done() and self.focus_seat not in self.obs_map and hops < max_hops:
            acts = {s: self._opponent_decide(s, o) for s, o in self.obs_map.items()}
            self.obs_map = self.env.step(acts)
            hops += 1

    def _recompute(self) -> None:
        obs = self.obs_map.get(self.focus_seat) or self.env.get_last_observation(self.focus_seat)
        if obs is None:
            self.last_decision = None
            self.last_coaching = None
            return
        feat = self.env.get_feature_tensor(self.focus_seat, extended=False)
        mask = self.env.get_action_mask(self.focus_seat)
        ev_hist = self.env.get_raw_new_events(self.focus_seat)
        dec = self.router.decide(
            obs,
            mode="advisor",
            feature_tensor=feat,
            action_mask=mask,
            event_history=ev_hist,
            prefer_mortal_backbone=True,
        )
        self.last_decision = dec
        self.last_coaching = generate_coaching_lesson(obs, dec.candidates)
        self._record_decision(obs, dec)
        for ev in dec.trace_events[-2:]:
            self.event_bus.record_trace(ev.model_dump())

    def _record_decision(self, obs: UnifiedObservation, dec: DecisionResponse) -> None:
        self.decision_latency_ms.append(float(dec.diagnostics.latency_ms))
        sc_lat = dec.model_raw.get("sidecar_latency_ms") if isinstance(dec.model_raw, dict) else None
        if isinstance(sc_lat, (int, float)) and sc_lat > 0:
            self.sidecar_latency_ms.append(float(sc_lat))
        sv = int(dec.state_version)
        top = [
            {
                "key": c.action.key(),
                "label": _act_label(c.action),
                "type": c.action.type,
                "tile": c.action.tile,
                "final": c.final_score,
                "q_raw": c.metrics.score.get("model_q_raw"),
                "policy": c.metrics.probability.get("policy_probability"),
                "deal_in": c.metrics.probability.get("deal_in_probability"),
            }
            for c in dec.candidates[:8]
        ]
        discard_risks = [
            c.metrics.probability.get("deal_in_probability", 0.0) for c in dec.candidates if c.action.type == "discard"
        ]
        rv = dec.risk_view or {}
        pt = obs.public_table
        rec = {
            "key": dec.recommended_action.key(),
            "label": _act_label(dec.recommended_action),
            "type": dec.recommended_action.type,
            "tile": dec.recommended_action.tile,
            "final": dec.candidates[0].final_score if dec.candidates else None,
        }
        if sv in self._timeline_index:
            entry = self.timeline[self._timeline_index[sv]]
            entry["latest_recommended"] = rec
            entry["latest_preset"] = dec.diagnostics.strategy_preset
            entry["latest_top"] = top
            return
        entry = {
            "idx": len(self.timeline),
            "game_index": self.game_index,
            "state_version": sv,
            "ts_ms": int(time.time() * 1000),
            "round_label": f"{pt.round_wind}{pt.kyoku}局 {pt.honba}本场",
            "kyoku_key": f"{pt.round_wind}{pt.kyoku}-{pt.honba}",
            "turn": pt.turn,
            "remaining_wall": pt.remaining_wall,
            "shanten": obs.own_hand.shanten,
            "hand": list(obs.own_hand.tiles),
            "preset": dec.diagnostics.strategy_preset,
            "model_id": dec.diagnostics.model_id,
            "model_backend": dec.diagnostics.model_backend,
            "weights": dec.diagnostics.active_weights.model_dump(),
            "latency_ms": dec.diagnostics.latency_ms,
            "recommended": rec,
            "mortal_best": (dec.model_raw or {}).get("best_action"),
            "top": top,
            "tenpai_probs": dict(rv.get("tenpai_probs", {})),
            "heuristic_tenpai_probs": dict(rv.get("heuristic_tenpai_probs", {})),
            "table_danger_level": rv.get("table_danger_level"),
            "min_discard_risk": min(discard_risks) if discard_risks else None,
            "max_discard_risk": max(discard_risks) if discard_risks else None,
            "riichi_declared": list(pt.riichi_declared),
            "actual": None,
        }
        self._timeline_index[sv] = len(self.timeline)
        self.timeline.append(entry)
        if len(self.timeline) > 800:
            drop = len(self.timeline) - 800
            self.timeline = self.timeline[drop:]
            self._timeline_index = {e["state_version"]: i for i, e in enumerate(self.timeline)}

    def _record_actual(self, obs: UnifiedObservation, action: UnifiedAction, source: str) -> None:
        sv = int(obs.public_table.state_version)
        pos = self._timeline_index.get(sv)
        if pos is None:
            return
        entry = self.timeline[pos]
        key = action.key()
        rank = None
        score = None
        if self.last_decision is not None:
            for i, c in enumerate(self.last_decision.candidates):
                if c.action.key() == key:
                    rank, score = i + 1, c.final_score
                    break
        best = entry["recommended"].get("final")
        entry["actual"] = {
            "key": key,
            "label": _act_label(action),
            "type": action.type,
            "tile": action.tile,
            "source": source,
            "rank": rank,
            "final": score,
            "score_loss": (round(max(0.0, best - score), 2) if (best is not None and score is not None) else None),
            "matches_recommended": key == entry["recommended"]["key"],
        }

    def capture_strategy_before(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            dec = self.last_decision
            if dec is None:
                return None
            return {
                "state_version": dec.state_version,
                "preset": self.router.active_preset,
                "model_code": self.router.active_model_code,
                "weights": dec.diagnostics.active_weights.model_dump(),
                "scores": {c.action.key(): (i + 1, c.final_score, _act_label(c.action)) for i, c in enumerate(dec.candidates)},
                "recommended": dec.recommended_action.key(),
            }

    def finish_strategy_delta(self, before: Optional[Dict[str, Any]], trigger: str) -> None:
        with self._lock:
            dec = self.last_decision
            if before is None or dec is None or dec.state_version != before["state_version"]:
                self.strategy_delta = None
                return
            items = []
            for i, c in enumerate(dec.candidates):
                k = c.action.key()
                b = before["scores"].get(k)
                items.append(
                    {
                        "key": k,
                        "label": _act_label(c.action),
                        "type": c.action.type,
                        "tile": c.action.tile,
                        "before_rank": b[0] if b else None,
                        "before": b[1] if b else None,
                        "after_rank": i + 1,
                        "after": c.final_score,
                        "delta": (round(c.final_score - b[1], 2) if b else None),
                    }
                )
            self.strategy_delta = {
                "trigger": trigger,
                "ts_ms": int(time.time() * 1000),
                "state_version": dec.state_version,
                "from": {k: before[k] for k in ("preset", "model_code", "weights", "recommended")},
                "to": {
                    "preset": self.router.active_preset,
                    "model_code": self.router.active_model_code,
                    "weights": dec.diagnostics.active_weights.model_dump(),
                    "recommended": dec.recommended_action.key(),
                },
                "recommendation_changed": before["recommended"] != dec.recommended_action.key(),
                "items": items,
            }

    def diagnostics(self) -> Dict[str, Any]:
        self.gpu.ensure_started()
        dl = list(self.decision_latency_ms)
        sl = list(self.sidecar_latency_ms)
        sysinfo: Dict[str, Any] = {"available": psutil is not None}
        if psutil is not None:
            vm = psutil.virtual_memory()
            proc = psutil.Process(os.getpid())
            sysinfo.update(
                {
                    "cpu_percent": psutil.cpu_percent(interval=None),
                    "cpu_count": psutil.cpu_count(),
                    "ram_used_gb": round(vm.used / 1e9, 2),
                    "ram_total_gb": round(vm.total / 1e9, 2),
                    "ram_percent": vm.percent,
                    "backend_rss_mb": round(proc.memory_info().rss / 1e6, 1),
                }
            )
        mortal_st = self.router.models["mortal"].status()  # type: ignore[attr-defined]
        return {
            "seq": self.seq,
            "server_ts_ms": int(time.time() * 1000),
            "uptime_sec": round(time.time() - self.started_ts, 1),
            "ws_clients": self.event_bus.client_count,
            "broadcast_count": self.broadcast_count,
            "request_count": self.request_count,
            "request_error_count": self.request_error_count,
            "recent_errors": list(self.request_errors)[-12:],
            "system": sysinfo,
            "gpu": self.gpu.latest,
            "latency": {
                "decision": {"n": len(dl), "p50": _pct(dl, 0.5), "p95": _pct(dl, 0.95), "p99": _pct(dl, 0.99), "last": dl[-1] if dl else None},
                "mortal_sidecar": {"n": len(sl), "p50": _pct(sl, 0.5), "p95": _pct(sl, 0.95), "p99": _pct(sl, 0.99), "last": sl[-1] if sl else None},
            },
            "release": {
                "loaded_id": self.loaded_release.release_id if self.loaded_release else None,
                "verified": self.loaded_release.verified if self.loaded_release else False,
            },
            "mortal": {"available": mortal_st.available, "mode": mortal_st.mode, "note": mortal_st.note},
            "neural_status": self.router.neural_status(),
            "data_source": self.data_source(),
            "execution_backend": self.execution_backend,
            "majsoul": self.majsoul_executor.get_status(),
        }

    def _probe_majsoul_proxy(
        self,
        host: str,
        port: int,
        force: bool = False,
        timeout: float = 0.08,
    ) -> bool:
        now_ms = int(time.time() * 1000)
        with self._lock:
            last_ms = self._majsoul_last_probe_ts_ms
            cached = self._majsoul_proxy_alive
            if self._majsoul_probe_endpoint != (host, port):
                last_ms = None
        if not force and last_ms is not None and (now_ms - last_ms) < 5000:
            return cached
        try:
            alive = probe("relay", relay_url(host, port), timeout)["status"] == "running"
        except ValueError:
            alive = False
        with self._lock:
            state = self.majsoul_executor.state
            if (state.proxy_host, state.proxy_port) != (host, port):
                return False
            self._majsoul_probe_endpoint = (host, port)
            self._majsoul_proxy_alive = alive
            self._majsoul_last_probe_ts_ms = int(time.time() * 1000)
        return alive

    def majsoul_bridge_status(self, refresh_probe: bool = False, include_window: bool = False) -> Dict[str, Any]:
        with self._lock:
            st = self.majsoul_executor.state
            host, port = st.proxy_host, st.proxy_port
            win_age = time.monotonic() - float(getattr(self, "_win_probe_mono", 0.0) or 0.0)
            need_win = bool(include_window or refresh_probe or st.game_pid is None or win_age >= 2.0)
        alive = self._probe_majsoul_proxy(host, port, force=refresh_probe)
        win = detect_game_window() if need_win else getattr(self, "_win_probe_cache", None)
        with self._lock:
            st = self.majsoul_executor.state
            if win is not None:
                self._win_probe_cache = win
                self._win_probe_mono = time.monotonic()
                st.game_pid = win.get("pid")
                st.game_window_title = win.get("title", "")
            bridge = self.majsoul_bridge
            bridge_ready = bridge is not None
            if bridge_ready:
                st.seat = bridge.seat
                st.is_3p = bridge.is_3p
            st.bridge_ready = bridge_ready
            win_detected = bool(win.get("detected")) if win is not None else bool(st.game_pid and st.game_window_title)
            mon = getattr(self, "monitor", None)
            relay_hb_alive = bool(
                mon is not None
                and getattr(mon, "_relay_seen", None) is not None
                and (time.monotonic() - float(mon._relay_seen)) < SERVICE["heartbeat_timeout_s"]
            )
            self._majsoul_connected = bool(alive and relay_hb_alive)
            if self._majsoul_connected:
                self._majsoul_last_error = None
            return {
                "mounted": bridge_ready,
                "bridge_class": type(bridge).__name__ if bridge_ready else None,
                "bridge_ready": bridge_ready,
                "connected": self._majsoul_connected,
                "proxy": f"{host}:{port}",
                "proxy_host": host,
                "proxy_port": port,
                "proxy_alive": alive,
                "relay_connected": bool(relay_hb_alive),
                "execution_backend": self.execution_backend,
                "interaction_target": self.majsoul_executor.interaction.target_layer,
                "seat": bridge.seat if bridge_ready else None,
                "is_3p": bridge.is_3p if bridge_ready else False,
                "account_id": bridge.accountId if bridge_ready else 0,
                "all_ready": bool(bridge.AllReady) if bridge_ready else False,
                "syncing": bool(bridge.syncing) if bridge_ready else False,
                "doras": list(bridge.doras) if bridge_ready else [],
                "game_window_detected": win_detected,
                "game_pid": st.game_pid,
                "game_window_title": st.game_window_title,
                "mjai_events_seen": int(getattr(mon, "_stats", {}).get("mjai_events", st.mjai_events_seen)),
                "last_connect_ts_ms": self._majsoul_last_connect_ts_ms,
                "last_probe_ts_ms": self._majsoul_last_probe_ts_ms,
                "last_error": self._majsoul_last_error,
            }

    def connect_majsoul(
        self,
        host: Optional[str] = None,
        port: Optional[int] = None,
        target_layer: Optional[str] = None,
        enable_os_input: Optional[bool] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            st = self.majsoul_executor.state
            eff_host = (host or st.proxy_host or "127.0.0.1").strip()
            eff_port = int(port if port is not None else (st.proxy_port or PROXY))
            if not 1 <= eff_port <= 65535:
                raise ApiError(400, "bad_request", f"invalid proxy port: {eff_port}")
            try:
                relay_url(eff_host, eff_port)
            except ValueError as exc:
                raise ApiError(400, "bad_request", "invalid proxy host") from exc
            st.proxy_host = eff_host
            st.proxy_port = eff_port
            if target_layer is not None or enable_os_input is not None:
                cur_target = target_layer or self.majsoul_executor.interaction.target_layer
                try:
                    self.majsoul_executor.set_interaction_target(cur_target, enable_os_input=enable_os_input)
                except ValueError as exc:
                    raise ApiError(400, "bad_request", str(exc)) from exc
                self.majsoul_adapter.state.interaction_target = self.majsoul_executor.interaction.target_layer

        alive = self._probe_majsoul_proxy(eff_host, eff_port, force=True, timeout=0.5)
        win = get_game_window_info()
        now_ms = int(time.time() * 1000)

        with self._lock:
            st = self.majsoul_executor.state
            st.game_pid = win.get("pid")
            st.game_window_title = win.get("title", "")
            st.bridge_ready = self.majsoul_bridge is not None
            self._majsoul_last_connect_ts_ms = now_ms
            if alive:
                self._majsoul_connected = True
                self._majsoul_last_error = None
                if self.majsoul_adapter._addons is not None:
                    self.majsoul_adapter.start()
                self.event_bus.record_trace(
                    {
                        "tag": "BRIDGE",
                        "timestamp_ms": now_ms,
                        "message": f"MajsoulBridge 已连接代理 {eff_host}:{eff_port}",
                    }
                )
            else:
                self._majsoul_connected = False
                err_msg = f"Proxy {eff_host}:{eff_port} is not reachable"
                self._majsoul_last_error = err_msg
                if err_msg not in st.errors[-5:]:
                    st.errors.append(err_msg)
                self.event_bus.record_trace(
                    {
                        "tag": "BRIDGE",
                        "timestamp_ms": now_ms,
                        "message": f"MajsoulBridge 连接代理失败：{err_msg}",
                    }
                )

        bridge_info = self.majsoul_bridge_status(refresh_probe=False, include_window=False)
        return {
            "ok": alive,
            "status": "connected" if bridge_info["connected"] else ("waiting_heartbeat" if alive else "proxy_unavailable"),
            "connected": bridge_info["connected"],
            "proxy": f"{eff_host}:{eff_port}",
            "majsoul_bridge": bridge_info,
        }

    def majsoul_status(self) -> Dict[str, Any]:
        real_status = self.real_executor.get_status()
        exec_status = self.majsoul_executor.get_status()
        bridge_info = self.majsoul_bridge_status(refresh_probe=True, include_window=True)
        win = real_status.get("game_window") or detect_game_window()
        win_detected = bool(win.get("detected"))
        with self._lock:
            return {
                "execution_backend": self.execution_backend,
                "supported_backends": ["simulator", "dry_run", "majsoul"],
                "game_window_detected": win_detected,
                "win32_window_detected": win_detected,
                "game_window": win,
                "majsoul_bridge": bridge_info,
                "real_executor": real_status,
                **exec_status,
            }

    def executor_status(self) -> Dict[str, Any]:
        real_status = self.real_executor.get_status()
        bridge_info = self.majsoul_bridge_status(refresh_probe=False, include_window=False)
        with self._lock:
            return {
                "execution_backend": self.execution_backend,
                "majsoul_bridge": bridge_info,
                **real_status,
            }

    def _require_input(self) -> None:
        if self.router.execution_guard.is_stopped:
            raise ApiError(423, "guard_stopped", "紧急停止处于激活状态")
        if not self.monitor.input_allowed():
            raise ApiError(409, "read_only", "只读模式下不能发送操作")

    def send_executor_action(self, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        self._require_input()
        req_data = dict(payload or {})
        target_layer = req_data.pop("target_layer", None)
        enable_os_input = req_data.pop("enable_os_input", None)
        if target_layer is not None or enable_os_input is not None:
            cur_target = str(target_layer or self.real_executor.interaction.target_layer)
            try:
                self.real_executor.set_interaction_target(cur_target, enable_os_input=enable_os_input)
            except ValueError as exc:
                raise ApiError(400, "bad_request", str(exc)) from exc

        if isinstance(req_data.get("action"), dict):
            action_dict = dict(req_data["action"])
            for extra_key in ("force_queue", "dry_run", "hand_tiles", "tsumohai", "operation_list"):
                if extra_key in req_data and extra_key not in action_dict:
                    action_dict[extra_key] = req_data[extra_key]
        elif req_data:
            action_dict = req_data
        else:
            action_dict = {"zone": "hand", "index": 6}

        ok = self.real_executor.send_action(action_dict)
        status_now = self.real_executor.get_status()
        last_send = dict(status_now.get("last_send") or {})
        now_ms = int(time.time() * 1000)
        self.event_bus.record_trace(
            {
                "tag": "EXECUTOR",
                "timestamp_ms": now_ms,
                "message": (
                    f"RealClientExecutor send ok={ok} mode={last_send.get('delivery_mode')} "
                    f"fallback={last_send.get('fallback_used')}"
                ),
            }
        )
        if not ok:
            raise ApiError(400, "executor_send_failed", str(last_send.get("error") or "send_action failed"), last_send=last_send)
        return {
            "ok": True,
            "sent": True,
            "delivery_mode": last_send.get("delivery_mode"),
            "delivery_method": last_send.get("delivery_method"),
            "background_used": last_send.get("background_used"),
            "fallback_used": last_send.get("fallback_used"),
            "mapped_coords": last_send.get("mapped_coords"),
            "command": last_send.get("command"),
            "window": last_send.get("window"),
            "executor_status": status_now,
        }

    def get_executor_offsets(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "path": str(self.real_executor.offsets_path),
            "offsets": self.real_executor.get_coord_offsets(),
        }

    def update_executor_offsets(self, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        updated = self.real_executor.update_coord_offsets(dict(payload or {}))
        return {
            "ok": True,
            "path": str(self.real_executor.offsets_path),
            "offsets": updated,
        }

    def set_execution_backend(
        self,
        mode: str,
        target_layer: Optional[str] = None,
        enable_os_input: Optional[bool] = None,
    ) -> Dict[str, Any]:
        if mode not in ("simulator", "dry_run", "majsoul"):
            raise ApiError(400, "bad_request", f"unsupported execution backend: {mode}")
        with self._lock:
            self.execution_backend = mode
            if target_layer is not None or enable_os_input is not None:
                cur_target = target_layer or self.majsoul_executor.interaction.target_layer
                self.majsoul_executor.set_interaction_target(cur_target, enable_os_input=enable_os_input)
            self._save_user_prefs()
            self.event_bus.record_trace(
                {
                    "tag": "BACKEND",
                    "timestamp_ms": int(time.time() * 1000),
                    "message": f"执行后端切换为 {mode} (target={self.majsoul_executor.interaction.target_layer})",
                }
            )
            return self.majsoul_status()

    def dispatch_majsoul_action(self, action_key: Optional[str] = None) -> Dict[str, Any]:
        self._require_input()
        with self._lock:
            obs = self.obs_map.get(self.focus_seat) or self.env.get_last_observation(self.focus_seat)
            if obs is None:
                raise ApiError(409, "not_your_turn", "no active observation to dispatch")
            key = action_key or (self.last_decision.recommended_action.key() if self.last_decision else None)
            if not key:
                raise ApiError(400, "bad_request", "missing action_key and no active decision")
            res = self.majsoul_executor.execute_action_key(
                action_key=key,
                hand_tiles=list(obs.own_hand.tiles),
                tsumohai=obs.own_hand.drawn_tile,
                seat=obs.seat,
            )
            return res.to_dict()

    def data_source(self) -> Dict[str, Any]:
        return {
            "active": "riichienv",
            "label": "本地 RiichiEnv 模拟对局",
            "seed": self.seed,
            "execution_backend": self.execution_backend,
            "majsoul_bridge_mounted": True,
            "sources": [
                {"id": "riichienv", "label": "本地 RiichiEnv 模拟对局", "status": "active"},
                {"id": "mjai_replay", "label": "MJAI / MjSoulReplay 离线牌谱", "status": "review"},
                {
                    "id": "authorized",
                    "label": "授权测试环境 (environments/authorized)",
                    "status": "enabled" if AuthorizedEnvironmentAdapter.ENABLED_BY_DEFAULT else "disabled_by_default",
                },
            ],
        }

    def step_focus(
        self,
        action_index: Optional[int] = None,
        action_key: Optional[str] = None,
        source: str = "human",
        expected_state_version: Optional[int] = None,
        strict: bool = False,
    ) -> Dict[str, Any]:
        """Execute the focus seat's action. Returns what was executed.

        strict=True (script API): an action_key/index that is not legal raises 422 illegal_action
        instead of falling back to the recommended action.
        """
        with self._lock:
            if source == "human":
                self.autopilot.notify_human_action()
                if self.control.active():
                    self.control.revoke("human_takeover")
            elif source == "autopilot" and self.control.active():
                raise ApiError(409, "control_conflict", "a script holds the control lease")
            if self.env.done():
                if strict:
                    raise ApiError(409, "game_over", "the game is finished")
                return {"executed": None, "done": True}
            if self.router.execution_guard.is_stopped:
                raise ApiError(423, "guard_stopped", "紧急停止处于激活状态")
            if self.focus_seat not in self.obs_map:
                raise ApiError(409, "not_your_turn", "the focus seat has no action to take now")

            acts: Dict[int, UnifiedAction] = {}
            for seat, obs in self.obs_map.items():
                if seat == self.focus_seat:
                    chosen = None
                    why = None
                    explicit = bool(action_key) or action_index is not None
                    if action_key:
                        chosen, why = resolve_action(obs.legal_actions, action_key)
                    elif action_index is not None and 0 <= action_index < len(obs.legal_actions):
                        chosen = obs.legal_actions[action_index]
                    cur_ver = int(obs.public_table.state_version)
                    if expected_state_version is not None and expected_state_version != cur_ver:
                        raise ApiError(409, "stale_state",
                                       f"state_version {expected_state_version} is stale; current is {cur_ver}",
                                       current_state_version=cur_ver)
                    # An explicit action that is not legal is an error for scripts and the UI alike: never
                    # silently substitute the recommended action. AutoPilot keeps the old fallback.
                    if chosen is None and explicit and (strict or source != "autopilot"):
                        legal_keys = list(dict.fromkeys(a.key() for a in obs.legal_actions))
                        raise ApiError(
                            422,
                            "illegal_action",
                            f"{'ambiguous' if why == 'ambiguous' else 'not a legal'} action now: "
                            f"{action_key if action_key is not None else action_index}",
                            reason=why or "illegal",
                            legal_keys=legal_keys,
                        )
                    if chosen is None:
                        feat = self.env.get_feature_tensor(seat, extended=False)
                        mask = self.env.get_action_mask(seat)
                        ev_hist = self.env.get_raw_new_events(seat)
                        chosen = self.router.decide(
                            obs,
                            mode="auto_agent",
                            feature_tensor=feat,
                            action_mask=mask,
                            event_history=ev_hist,
                            prefer_mortal_backbone=True,
                        ).recommended_action
                    val = self.router.validator.validate(chosen, obs, expected_state_version=expected_state_version)
                    if val.stale:
                        raise ApiError(409, "stale_state", val.reason,
                                       current_state_version=int(obs.public_table.state_version))
                    acts[seat] = val.action
                    self._record_actual(obs, val.action, source)
                    rec_key = self.last_decision.recommended_action.key() if self.last_decision else None
                    rank = None
                    if self.last_decision is not None:
                        for i, c in enumerate(self.last_decision.candidates):
                            if c.action.key() == val.action.key():
                                rank = i + 1
                                break
                    executed = {
                        "requested": action_key if action_key else action_index,
                        "applied_at_state_version": cur_ver,
                        "key": val.action.key(),
                        "type": val.action.type,
                        "tile": val.action.tile,
                        "label": _act_label(val.action),
                        "source": source,
                        "matched_recommendation": val.action.key() == rec_key,
                        "rank_in_candidates": rank,
                    }
                    # These observations belong to self.env, never to the game window.
                    # Only Monitor may dispatch a live decision after round validation.
                    self.session_stats["by_source"][source] += 1
                    self.session_stats["decisions"] += 1
                    if executed["matched_recommendation"]:
                        self.session_stats["matched"] += 1
                else:
                    acts[seat] = self._opponent_decide(seat, obs)

            self.obs_map = self.env.step(acts)
            if not self.env.done():
                self._advance_to_focus()
            if self.env.done():
                # No new observation follows the last action, so the decision point's version would stay
                # where it was. Every executed action must move state_version forward, the final one too.
                self.terminal_state_version = cur_ver + 1
                self._save_finished_replay()
            self._recompute()
            return executed

    def _save_finished_replay(self) -> None:
        self.last_replay_file = None
        if not replay_collection_enabled():
            return
        try:
            p = REPLAYS_DIR / f"consumer_{self.game_mode}_seed_{self.seed}_{time.time_ns()}.jsonl"
            atomic_text(p, self.env.export_mjai_jsonl(), create_only=True)
            self.last_replay_file = str(p)
            faults.recovered("server.replay_save")
        except Exception as exc:
            faults.record("server.replay_save", exc)

    def autopilot_context(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "done": self.env.done(),
                "seed": self.seed,
                "focus_seat": self.focus_seat,
                "ranks": self.env.ranks(),
                "guard_stopped": self.router.execution_guard.is_stopped,
                "observation": self.obs_map.get(self.focus_seat),
                "decision": self.last_decision,
            }

    def state_version_now(self) -> int:
        """Version of what a client sees now: the focus seat's decision point, or the terminal version."""
        if self.env.done() and self.terminal_state_version is not None:
            return self.terminal_state_version
        obs = self.obs_map.get(self.focus_seat) or self.env.get_last_observation(self.focus_seat)
        return int(obs.public_table.state_version) if obs else 0

    def ingest_live_hud(self, payload: Optional[Dict[str, Any]]) -> None:
        with self._lock:
            if payload is None:
                self.live_relay = None
                return
            incoming=payload.get("decision_epoch")
            previous=(self.live_relay or {}).get("decision_epoch")
            if incoming is not None and previous is not None and incoming<previous: return
            table = dict(payload.get("table") or {})
            old = self.live_relay or {}
            received = time.monotonic()
            if table.get("total_events_processed") is not None and table.get("total_events_processed") == (old.get("table") or {}).get("total_events_processed"):
                received = old.get("event_mono", received)
            self.live_relay = {
                "event_mono": received,
                "decision_epoch":payload.get("decision_epoch"),
                "event": payload.get("event") or "state",
                "mjai_event": payload.get("mjai_event"),
                "table": table,
                "decision_analysis": dict(payload.get("decision_analysis") or {}),
                "risk_analysis": dict(payload.get("risk_analysis") or {}),
                "ts_ms": int(payload.get("ts_ms") or int(time.time() * 1000)),
            }

    def notify_hud_push(self, evt: str = "live_hud") -> None:
        """Schedule an immediate SSE/WS broadcast from any worker thread."""
        loop = self._event_loop
        push_fn = self._push_fn
        if loop is None or push_fn is None or loop.is_closed():
            return
        def delivered(future):
            if future.cancelled():
                return
            error = future.exception()
            if error is None:
                self._hud_retry.clear()
                faults.recovered("server.hud_push")
            else:
                self._hud_retry.set()
                faults.record("server.hud_push", error)

        work = None
        try:
            work = push_fn(evt)
            future = asyncio.run_coroutine_threadsafe(work, loop)
        except Exception as exc:
            if asyncio.iscoroutine(work):
                work.close()
            self._hud_retry.set()
            faults.record("server.hud_push", exc)
            return
        future.add_done_callback(delivered)

    @staticmethod
    def _obs_dump(obs: Any, to_act: bool) -> Dict[str, Any]:
        d = obs.strip_oracle().model_dump()
        if not to_act:
            d["legal_actions"] = []
        return d

    def snapshot(self) -> Dict[str, Any]:
        bridge_snap = self.majsoul_bridge_status(refresh_probe=False, include_window=False)
        monitor_snap = self.monitor.get_status()
        with self._lock:
            obs = self.obs_map.get(self.focus_seat) or self.env.get_last_observation(self.focus_seat)
            to_act = self.focus_seat in self.obs_map and not self.env.done()
            live = dict(self.live_relay) if isinstance(self.live_relay, dict) else None
            live_table = dict(live.get("table") or {}) if live else None
            # An attached relay can have a heartbeat before ActionNewRound.
            # Never fill gaps in its snapshot with the local practice game.
            round_pending = bool(monitor_snap.get("round_sync_pending"))
            if live_table and live_table.get("kyoku_active"):
                hand = live_table.get("hero_hand")
                melds = live_table.get("hero_melds", [])
                if (not isinstance(hand, list) or not isinstance(melds, list)
                        or len(hand) + 3 * len(melds) not in (13, 14)
                        or any(not isinstance(t, str) or not t or t == "?" for t in hand)):
                    round_pending = True
            live_active = live is not None or round_pending or self.execution_backend == "majsoul"
            if round_pending:
                live_table = None
            eff_list = []
            rank_sit = None
            local_dec_an: Dict[str, Any] = {}
            local_risk_an: Dict[str, Any] = {}
            if not live_active and obs:
                h34 = tiles_mjai_to_counts34(obs.own_hand.tiles)
                em = analyze_discards(h34, obs.visible_counts34, melds_count=len(obs.own_hand.melds))
                for eff in sorted(em.values(), key=lambda x: (x.shanten, -x.ukeire_count))[:5]:
                    eff_list.append(
                        {
                            "tile": eff.discard_mjai,
                            "tile_zh": mjai_to_zh(eff.discard_mjai),
                            "shanten": eff.shanten,
                            "ukeire": eff.ukeire_count,
                        }
                    )
                rs = analyze_rank_situation(
                    obs.public_table.scores, obs.seat, obs.public_table.round_wind_index, obs.public_table.kyoku
                )
                rank_sit = {"self_rank": rs.self_rank, "gap_above": rs.score_gap_above, "gap_below": rs.score_gap_below}
                local_dec_an, local_risk_an = build_consumer_hud_analysis(
                    obs,
                    self.last_decision if to_act else None,
                    eff_list,
                )

            preset_w, _ = self.router.get_preset_weights(
                "balanced" if self.router.active_preset in ("adaptive", "meta_adaptive") else self.router.active_preset
            )
            cur_w = self.router.manual_weights or preset_w
            avail_releases = self.loader.list_available()
            lab_latest_id = self.loader.get_current_release_id()
            mortal_st = self.router.models["mortal"].status()  # type: ignore[attr-defined]
            scores_out = (
                list(live_table["scores"])
                if (live_table and isinstance(live_table.get("scores"), list) and len(live_table["scores"]) >= 3)
                else ([] if live_active else self.env.scores())
            )
            eff_dec_an = (
                dict((live or {}).get("decision_analysis") or {})
                if live_active
                else local_dec_an
            )
            eff_risk_an = (
                dict((live or {}).get("risk_analysis") or {})
                if live_active
                else local_risk_an
            )
            transport = (monitor_snap.get("transport") or {}).get("phase")
            syncing = round_pending or transport in ("syncing", "reconnecting")
            if live_active and (not live_table or not live_table.get("kyoku_active") or syncing or monitor_snap["live_model"].get("issue")
                                or (live.get("decision_epoch") is not None
                                    and live["decision_epoch"] != monitor_snap.get("action_epoch"))):
                eff_dec_an, eff_risk_an = {}, {}
            eff_list_out = (
                list((eff_dec_an.get("tile_efficiency") or {}).get("candidates") or [])
                if live_active
                else eff_list
            )

            event_age = round(max(0, time.monotonic() - live["event_mono"]), 1) if live and "event_mono" in live else None
            if not bridge_snap["game_window_detected"]:
                link = "no_window"
            elif not bridge_snap["proxy_alive"]:
                link = "no_proxy"
            elif not bridge_snap["relay_connected"]:
                link = "no_heartbeat"
            elif syncing:
                link = "syncing"
            elif not live_table or not live_table.get("kyoku_active"):
                link = "idle"
            elif event_age is None or event_age >= SERVICE["event_timeout_s"]:
                link = "waiting"
            else:
                link = "live"
            self._hud_revision+=1
            return {
                "hud_boot":self._hud_boot,"hud_revision":self._hud_revision,
                "service": "riichi-consumer-app",
                "profile": self.profile,
                "contract_version": CONTRACT_VERSION,
                "session_id": self.session_id,
                "state_version": self.state_version_now(),
                "to_act": False if live_active else to_act,
                "control": self.control_view(),
                "practice": self.practice_view(),
                "seq": self.seq,
                "server_ts_ms": int(time.time() * 1000),
                "focus_seat": int(live_table["hero_seat"]) if (live_table and live_table.get("hero_seat") is not None) else self.focus_seat,
                "game_index": self.game_index,
                "timeline_total": len(self.timeline),
                "strategy_delta": self.strategy_delta,
                "data_source": self.data_source() if not live_active else {
                    **self.data_source(), "active": "live_relay", "label": "实时中继",
                    "sources": [{"id": "live_relay", "label": "实时中继", "status": link}],
                },
                "majsoul_bridge": bridge_snap,
                "telemetry_source": "live_relay" if live_active else "local_env",
                "hud_binding": dict(getattr(self, "hud_binding", {})),
                "hud_link": {"state": link, "round_sync_pending": round_pending, "event_age_s": event_age,
                             "model_issue": monitor_snap["live_model"].get("issue")},
                "live_ts_ms": live.get("ts_ms") if live else None,
                "live_table": live_table,
                "live_event": live.get("mjai_event") if live and not round_pending else None,
                "model_catalog": [
                    {"code": m.get("code"), "name": m.get("name"), "description": m.get("description", "")}
                    for m in self.router.catalog
                ],
                "seed": self.seed,
                "done": self.env.done(),
                "step_count": self.env.step_count,
                "scores": scores_out,
                "ranks": ([1 + sum(other > score for other in scores_out) for score in scores_out]
                          if live_active else self.env.ranks()),
                # Only a seat that is to act has legal actions or a live decision. At game end (and whenever
                # the focus seat is not to act) both are cleared so a client never sees leftover candidates.
                "observation": None if live_active else (self._obs_dump(obs, to_act) if obs else None),
                "decision": None if live_active else (self.last_decision.model_dump() if (self.last_decision and to_act) else None),
                "decision_analysis": eff_dec_an,
                "risk_analysis": eff_risk_an,
                "coaching": None if live_active else (self.last_coaching if to_act else None),
                "discard_efficiency": eff_list_out,
                "rank_situation": rank_sit,
                "active_model_code": self.router.active_model_code,
                "active_preset": self.router.active_preset,
                "style_catalog": CONSUMER_STYLE_CATALOG,
                "weights": cur_w.model_dump(),
                "neural_status": self.router.neural_status(),
                "mortal_status": {
                    "available": mortal_st.available,
                    "mode": mortal_st.mode,
                    "strength_tier": mortal_st.strength_tier,
                    "note": mortal_st.note,
                },
                "release": {
                    "loaded_id": self.loaded_release.release_id if self.loaded_release else None,
                    "verified": self.loaded_release.verified if self.loaded_release else False,
                    "lab_current_id": lab_latest_id,
                    "update_available": bool(
                        lab_latest_id and (not self.loaded_release or self.loaded_release.release_id != lab_latest_id)
                    ),
                    "available": avail_releases,
                },
                "autopilot": self.autopilot.snapshot(),
                "humanize": dict(self.humanize),
                "guard": self.router.execution_guard.stats,
                "monitor": monitor_snap,
                "live_model": monitor_snap.get("live_model"),
                "hud_preferences": self.hud_prefs.get(include_bg_image=False),
                "anomalies": monitor_snap.get("anomalies", {}),
                "recent_traces": self.event_bus.recent_traces(limit=30),
            }


def create_consumer_app() -> FastAPI:
    app = FastAPI(
        title="RIICHI CONSUMER APP API",
        version="2.0.0",
        description="Lightweight Consumer Konten-Grade Analysis, Beginner Coach, Replay Rating & Auto-Pilot Service",
    )
    # 只接受本机页面（2026-12-12：原来是 allow_origins=["*"]，任何网页都能读写这些接口）
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=LOCAL_ORIGIN_REGEX,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(LocalGuard)  # 最后加的在最外层：先挡掉外部 Host / Origin

    rt = ConsumerRuntime()
    resources = ResourceMonitor(psutil.Process if psutil is not None else None)
    app.state.runtime = rt
    app.state.majsoul_bridge = rt.majsoul_bridge
    rt.hud_binding = {"pid": None, "hwnd": None, "generation": 0}
    rt.hud_gate = asyncio.Lock()

    def check_binding(data):
        for field in ("hwnd", "pid", "generation"):
            supplied = data.get(field)
            if supplied is not None and str(supplied) != str(rt.hud_binding[field]):
                raise HTTPException(status_code=409, detail="stale HUD window")

    rt.check_hud_binding = check_binding

    async def refresh_window():
        async with rt.hud_gate:
            win = await asyncio.to_thread(get_game_window_info)
            pid, hwnd = (win.get("pid"), win.get("hwnd")) if win.get("hwnd") else (None, None)
            old = rt.hud_binding
            if (pid, hwnd) == (old["pid"], old["hwnd"]):
                return
            await asyncio.to_thread(rt.monitor.reset_session)
            with rt._lock:
                rt._win_probe_cache = None
                rt._win_probe_mono = 0.0
                rt.majsoul_bridge._reset_state()
                rt.live_relay = None
                rt.hud_binding = dict(pid=pid, hwnd=hwnd, generation=old["generation"]+1)
            await _push("window_changed")

    refresh_lock = asyncio.Lock()

    async def refresh_hud():
        async with refresh_lock:
            await refresh_window()
            bridge = await asyncio.to_thread(rt.majsoul_bridge_status, True, True)
            monitor = rt.monitor
            # Keep the last good snapshot until the source supplies a newer one.
            with monitor._lock:
                active = monitor.state_engine.kyoku_active
                pending = bool(bridge["game_window_detected"] and bridge["proxy_alive"]
                               and (active or monitor._relay_phase == "online"))
                if pending:
                    monitor._force_resync_requested = True
            engine_ok = False
            try:
                health = await asyncio.wait_for(
                    asyncio.to_thread(monitor.mortal_client.health, timeout=1.0), 2.0)
                engine_ok = bool(health.ok and health.status == "ok")
            except Exception as exc:
                import logging
                logging.getLogger(__name__).warning("HUD engine probe: %s", type(exc).__name__)
            snap = await _push("monitor_reconnected")
            return {"ok": True, "mortal_ok": engine_ok, "proxy_alive": bridge["proxy_alive"],
                    "window_detected": bridge["game_window_detected"], "game_window": rt.hud_binding,
                    "resync_requested": pending, "relay_restarted": False,
                    "auto_next_resumed": False, "status": snap["monitor"], "snapshot": snap}

    rt.refresh_hud = refresh_hud

    async def watch_window():
        retry_at, delay = 0.0, 1.0
        while True:
            await asyncio.sleep(1)
            if rt.watcher_failed:
                _try_start_watcher()
            try:
                await refresh_window()
                faults.recovered("server.window_refresh")
            except Exception as exc:
                faults.record("server.window_refresh", exc)
                continue
            # Retry a fresh snapshot only. Never replay commands or cached events.
            if not rt._hud_retry.is_set():
                retry_at, delay = 0.0, 1.0
            elif time.monotonic() >= retry_at:
                try:
                    await _push("state")
                except Exception:
                    # _push records the failure and keeps the single pending flag.
                    retry_at = time.monotonic() + delay
                    delay = min(30.0, delay * 2)

    @app.get("/api/majsoul/bridge")
    async def bridge_view():
        return {"mounted": app.state.majsoul_bridge is rt.majsoul_bridge, **rt.hud_binding}


    @app.exception_handler(HTTPException)
    async def _http_error(_req: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=error_body(exc))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_req: Request, exc: RequestValidationError) -> JSONResponse:
        errs = [{"loc": list(e.get("loc", [])), "msg": e.get("msg")} for e in exc.errors()]
        return JSONResponse(
            status_code=400,
            content={"detail": errs, "error": {"code": "bad_request", "message": "request validation failed",
                                               "http_status": 400, "fields": errs}},
        )

    @app.middleware("http")
    async def _count_requests(request: Request, call_next):  # type: ignore[no-untyped-def]
        if request.url.path.startswith("/api/") or request.url.path == "/state":
            rt.request_count += 1
        try:
            resp = await call_next(request)
        except Exception as exc:
            rt.request_error_count += 1
            rt.request_errors.append({"ts_ms": int(time.time() * 1000), "path": request.url.path, "status": 500, "detail": type(exc).__name__})
            raise
        if request.url.path in ("/state", "/api/state", "/hud/", "/hud/index.html"):
            resp.headers["Cache-Control"] = "no-store"
        if resp.status_code >= 400 and (request.url.path.startswith("/api/") or request.url.path == "/state"):
            rt.request_error_count += 1
            rt.request_errors.append({"ts_ms": int(time.time() * 1000), "path": request.url.path, "status": resp.status_code})
        return resp

    async def _push(evt: str = "state") -> Dict[str, Any]:
        if rt._event_loop is None:
            rt._event_loop = asyncio.get_running_loop()
        rt.seq += 1
        try:
            snap = rt.snapshot()
            snap["event"] = evt
            await rt.event_bus.broadcast(evt, snap)
        except Exception as exc:
            rt._hud_retry.set()
            faults.record("server.broadcast", exc)
            raise
        rt.broadcast_count += 1
        rt._hud_retry.clear()
        faults.recovered("server.broadcast")
        faults.recovered("server.hud_push")
        return snap

    rt._push_fn = _push

    @app.on_event("startup")
    async def _bind_loop() -> None:
        rt._event_loop = asyncio.get_running_loop()
        if desktop_pipe and sys.stdin is not None:
            threading.Thread(
                target=_watch_desktop_pipe,
                args=(rt, sys.stdin.fileno(), _hud_shutdown, lambda: asyncio.create_task(_stop_for_desktop())),
                name="hud-parent-control", daemon=True,
            ).start()
        try:
            await refresh_window()
            faults.recovered("server.window_refresh")
        except Exception as exc:
            faults.record("server.window_refresh", exc)
        app.state.window_task = asyncio.create_task(watch_window())
        app.state.resource_task = asyncio.create_task(resources.run())

    @app.on_event("shutdown")
    async def _unbind_bridge() -> None:
        _hud_shutdown.set()
        tasks = (app.state.window_task, app.state.resource_task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        rt._event_loop = None
        rt.ingest_live_hud(None)
        app.state.majsoul_bridge = None
        for stage, close in (("watcher", rt.monitor.stop_game_watcher),
                             ("model", rt.monitor.mortal_client.shutdown),
                             ("dependencies", dependencies.close)):
            try:
                await asyncio.to_thread(close)
            except Exception as exc:
                faults.record("server.shutdown_" + stage, exc)

    async def _broadcast_only(evt: str) -> None:
        await _push(evt)

    async def _ap_exec(action: UnifiedAction, ver: int) -> Dict[str, Any]:
        rt.step_focus(action_key=action.key(), source="autopilot", expected_state_version=ver)
        return await _push("autopilot_step")

    async def _ap_reset(next_seed: int) -> Dict[str, Any]:
        rt.reset_game(seed=next_seed)
        return await _push("autopilot_new_game")

    # Never publish the private parent/child session key via HTTP or diagnostics.
    hud_session = os.environ.pop("MT_HUD_SESSION", "").encode("ascii")
    desktop_pipe = os.environ.pop("MT_HUD_CONTROL", "") == "stdin" and bool(hud_session)

    @app.get("/api/monitor/identity")
    async def monitor_identity(challenge: str):
        import hmac
        from fastapi.responses import PlainTextResponse
        if not hud_session or len(challenge) != 32 or any(c not in "0123456789abcdef" for c in challenge):
            raise HTTPException(403, "Invalid session")
        proof = hmac.digest(hud_session, challenge.encode("ascii"), "sha256").hex()
        return PlainTextResponse(proof, headers={"Cache-Control": "no-store"})

    @app.get("/api/health")
    async def health() -> Dict[str, Any]:
        try:
            online = bool(rt.router.models["mortal"].status().available)
            neural = rt.router.neural_status()
            faults.recovered("server.model_status")
            model_status_error = False
        except Exception as exc:
            faults.record("server.model_status", exc)
            online, neural, model_status_error = False, {}, True
        return {
            "status": "ok",
            "product": "mahjongtech-consumer",
            "service": "riichi-consumer-app",
            "version": hud_config.app_version(),
            "resources": resources.snapshot(),
            "fault_history": faults.snapshot(),
            "settings_error": rt.monitor._config_error,
            "preferences_read_failed": rt._prefs_read_failed,
            "watcher_failed": rt.watcher_failed,
            "hud_push_pending": rt._hud_retry.is_set(),
            "preferences_write_failed": rt._prefs_write_failed,
            "pid": os.getpid(),
            "profile": rt.profile,
            "contract_version": CONTRACT_VERSION,
            "session_id": rt.session_id,
            "port": PORT,
            "relay_port": rt.majsoul_executor.state.proxy_port,
            "monitor_port": MONITOR,
            "model_port": hud_config.validate_endpoint(rt.monitor.config.mortal_url,
                rt.monitor.config.mortal_timeout_sec, SERVICE)[1],
            "hud_assets_ok": await asyncio.to_thread(hud_assets_ready, hud_dir),
            "execution_mode": rt.monitor.config.execution_mode,
            "estop": bool(getattr(rt.router.execution_guard, "is_stopped", False)),
            "loaded_release": rt.loaded_release.release_id if rt.loaded_release else None,
            "mortal_konten_online": online,
            "model_status_error": model_status_error,
            "neural_status": neural,
        }

    @app.get("/state")
    @app.get("/api/state")
    async def get_state(request: Request, stream: bool = False):
        accept = (request.headers.get("accept") or "").lower()
        if stream or "text/event-stream" in accept:
            return state_sse_response(rt, request)
        return rt.snapshot()

    @app.get("/api/diagnostics")
    async def get_diagnostics() -> Dict[str, Any]:
        return await asyncio.to_thread(rt.diagnostics)

    @app.get("/api/timeline")
    async def get_timeline(since: int = 0) -> Dict[str, Any]:
        with rt._lock:
            entries = rt.timeline
            start = 0
            if since > 0:
                start = next((i for i, e in enumerate(entries) if e["idx"] >= since), len(entries))
            return {"game_index": rt.game_index, "seed": rt.seed, "total": len(entries), "entries": entries[start:]}

    @app.post("/api/play/reset")
    async def play_reset(req: ResetReq) -> Dict[str, Any]:
        rt.autopilot.stop("新开对局")
        await asyncio.to_thread(rt.reset_game, req.seed, req.mode, req.seat, req.opponents)
        return await _push("reset")

    @app.post("/api/play/practice")
    async def play_practice(req: PracticeReq) -> Dict[str, Any]:
        """Change practice-room settings (mode / seat / opponents) and start a new game with them."""
        rt.autopilot.stop("练习房设置已更改")
        if rt.control.active():
            rt.control.revoke("human_practice_reset")
        await asyncio.to_thread(rt.reset_game, rt.seed + 1, req.mode, req.seat, req.opponents)
        return await _push("reset")

    async def _stop_control(reason, event, *, takeover):
        failures = []
        async def step(name, fn, *args, threaded=False, **kwargs):
            try:
                if threaded:
                    await asyncio.to_thread(fn, *args, **kwargs)
                else:
                    fn(*args, **kwargs)
                faults.recovered("server." + name)
            except Exception as exc:
                faults.record("server." + name, exc)
                failures.append(name)

        if takeover:
            await step("revoke", rt.control.revoke, reason)
        await step("stop", rt.autopilot.stop, reason)
        await step("simulation", rt.monitor.set_execution_mode, "simulation", threaded=True, reason=reason)
        if takeover:
            await step("abort", rt.monitor.abort_auto_next, threaded=True, reason=reason,
                       click_cancel=True, disable_config=True)
        snapshot = await _push(event)
        if failures:
            raise HTTPException(503, detail={"message": "停止操作未全部完成", "failed": failures})
        return snapshot

    @app.post("/api/control/takeover")
    async def control_takeover() -> Dict[str, Any]:
        """UI button: take control back from a script (the script's next call gets 409 control_lost)."""
        return await _stop_control("human_takeover", "control", takeover=True)

    @app.post("/api/play/step")
    async def play_step(req: StepReq) -> Dict[str, Any]:
        if req.source == "script" and rt.control.active():
            raise ApiError(409, "control_conflict", "a script holds the control lease; use /api/v1/script/step")
        executed = await asyncio.to_thread(
            rt.step_focus, req.action_index, req.action_key, req.source, req.expected_state_version
        )
        snap = await _push("step")
        snap["executed"] = executed if isinstance(executed, dict) and "key" in executed else None
        return snap

    @app.post("/api/strategy/preset")
    async def strat_preset(req: PresetReq) -> Dict[str, Any]:
        before = rt.capture_strategy_before()
        previous = (rt.router.active_preset, rt.router.manual_weights,
                    rt.router.active_model_code, rt.router.use_meta_controller)
        try:
            rt.router.set_preset(req.preset)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        preset_to_monitor = {
            "rank_konten": "mortal_raw",
            "mortal_raw": "mortal_raw",
            "value_burst": "lucky_flow",
            "lucky_flow": "lucky_flow",
            "evade_throw": "evade_throw",
        }
        m_strat = preset_to_monitor.get(str(req.preset).strip())
        if m_strat and hasattr(rt, "monitor"):
            try:
                rt.monitor.update_config({"strategy": m_strat})
                faults.recovered("server.strategy")
            except Exception as exc:
                (rt.router.active_preset, rt.router.manual_weights,
                 rt.router.active_model_code, rt.router.use_meta_controller) = previous
                faults.record("server.strategy", exc)
                raise HTTPException(503, "策略同步失败，已保留原预设") from exc
        rt._recompute()
        rt.finish_strategy_delta(before, f"preset:{req.preset}")
        return await _push("strategy")

    @app.post("/api/strategy/weights")
    async def strat_weights(w: StrategyWeights) -> Dict[str, Any]:
        before = rt.capture_strategy_before()
        rt.router.set_manual_weights(w)
        rt._recompute()
        rt.finish_strategy_delta(before, "weights")
        return await _push("strategy")

    @app.post("/api/strategy/model")
    async def strat_model(req: ModelReq) -> Dict[str, Any]:
        before = rt.capture_strategy_before()
        rt.router.set_model_code(req.model_code)
        rt._recompute()
        rt.finish_strategy_delta(before, f"model:{req.model_code}")
        return await _push("strategy")

    # --- Lab Frozen AI Release Hot-Swap ---
    @app.get("/api/releases")
    async def list_releases() -> Dict[str, Any]:
        return rt.snapshot()["release"]

    @app.post("/api/releases/load")
    async def load_release(req: LoadReleaseReq) -> Dict[str, Any]:
        try:
            rel = rt.hot_load_release(req.release_id)
            if rel is None:
                raise HTTPException(status_code=404, detail="No AI Release Bundle found in the configured releases directory")
            return await _push("release_loaded")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # --- Replay & River Rating Analyzer (MJAI + MjSoulReplay) ---
    @app.get("/api/rating/replays")
    async def rating_replays() -> Dict[str, Any]:
        REPLAYS_DIR.mkdir(parents=True, exist_ok=True)
        files = sorted(
            [p.name for p in REPLAYS_DIR.iterdir() if p.suffix.lower() in (".jsonl", ".json")],
            reverse=True,
        )
        return {"replays": files}

    @app.post("/api/rating/analyze")
    async def rating_analyze(req: AnalyzeReplayReq) -> Dict[str, Any]:
        path = (REPLAYS_DIR / Path(req.filename).name).resolve()
        if not path.exists():
            raise HTTPException(status_code=404, detail=f"Replay file not found: {req.filename}")
        report = await asyncio.to_thread(
            analyze_replay_rating, path, req.perspective_seat, rt.router, 120, 8
        )
        return {"report": report}

    @app.post("/api/rating/upload")
    async def rating_upload(req: UploadReplayReq) -> Dict[str, Any]:
        REPLAYS_DIR.mkdir(parents=True, exist_ok=True)
        safe_name = Path(req.filename).name or f"upload_{int(time.time())}.json"
        dst = REPLAYS_DIR / safe_name
        dst.write_text(req.content, encoding="utf-8")
        try:
            report = await asyncio.to_thread(
                analyze_replay_rating, dst, req.perspective_seat, rt.router, 120, 8
            )
            return {"report": report}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"牌谱解析失败: {exc}") from exc

    @app.post("/api/rating/batch")
    async def rating_batch(req: BatchReplayReq) -> Dict[str, Any]:
        REPLAYS_DIR.mkdir(parents=True, exist_ok=True)
        files = sorted(
            [p for p in REPLAYS_DIR.iterdir() if p.suffix.lower() in (".jsonl", ".json")],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )[: max(1, min(12, req.max_files))]
        if not files:
            raise HTTPException(status_code=404, detail="暂无可分析的离线牌谱文件")
        try:
            report = await asyncio.to_thread(
                analyze_replay_batch, list(reversed(files)), req.perspective_seat, rt.router, 60
            )
            return {"batch": report}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"批量分析失败: {exc}") from exc

    # --- Full-Auto Play Script Controls ---
    @app.post("/api/autopilot/config")
    async def ap_config(req: AutoPilotPatchReq) -> Dict[str, Any]:
        patch = req.model_dump(exclude_none=True)
        rt.autopilot.update_config(patch)
        if "script_id" in patch:
            rt.apply_script(str(patch["script_id"]))
        if not rt._save_user_prefs():
            raise HTTPException(503, "偏好设置仅在内存中生效，未写入磁盘")
        return await _push("autopilot_config")

    @app.get("/api/autopilot/status")
    async def ap_status() -> Dict[str, Any]:
        ap_view = rt.autopilot.snapshot()
        mon_st = rt.monitor.get_status()
        exec_st = rt.real_executor.get_status()
        ctrl = rt.control_view()
        mon_running = rt.execution_backend == "majsoul" and mon_st.get("execution_mode") == "real"
        return {
            "ok": True,
            "running": bool(rt.autopilot.config.enabled or mon_running),
            "owner": ctrl.get("owner"),
            "execution_backend": rt.execution_backend,
            "execution_mode": mon_st.get("execution_mode"),
            "last_decision": mon_st.get("last_decision") or (rt.last_decision.recommended_action.key() if rt.last_decision else None),
            "monitor_decisions": (mon_st.get("stats") or {}).get("decisions", 0),
            "cv_grounded": (exec_st.get("send_stats") or {}).get("cv_grounded", 0),
            "autopilot": ap_view,
            "control": ctrl,
        }

    @app.post("/api/autopilot/start")
    async def ap_start(req: Optional[AutoPilotPatchReq] = None) -> Dict[str, Any]:
        if rt.router.execution_guard.is_stopped:
            raise ApiError(423, "guard_stopped", "紧急停止处于激活状态")
        if rt.control.active():
            raise ApiError(409, "control_conflict", f"脚本 {rt.control.holder} 持有控制权", control=rt.control_view())
        if req:
            rt.autopilot.update_config(req.model_dump(exclude_none=True))
        rt.apply_script(rt.autopilot.config.script_id)
        if not rt._save_user_prefs():
            raise HTTPException(503, "偏好设置保存失败，未启动")
        previous_mode = rt.monitor.config.execution_mode
        if rt.execution_backend == "majsoul":
            try:
                await asyncio.to_thread(rt.monitor.set_execution_mode, "real", reason="autopilot_start")
                faults.recovered("server.start_mode")
            except Exception as exc:
                faults.record("server.start_mode", exc)
                raise HTTPException(503, "模式切换失败，未启动") from exc
        try:
            if rt.execution_backend == "majsoul":
                if rt.autopilot.config.enabled:
                    rt.autopilot.stop("实时模式禁止本地托管")
            else:
                rt.autopilot.start(
                    get_turn_context=rt.autopilot_context,
                    execute_action=_ap_exec,
                    reset_next_game=_ap_reset,
                    broadcast_state=_broadcast_only,
                )
            faults.recovered("server.start")
        except Exception as exc:
            faults.record("server.start", exc)
            if rt.execution_backend == "majsoul" and previous_mode != "real":
                try:
                    await asyncio.to_thread(rt.monitor.set_execution_mode, previous_mode, reason="start_failed")
                except Exception as rollback:
                    faults.record("server.start_rollback", rollback)
                    raise HTTPException(503, "启动失败，恢复原模式失败") from rollback
            raise HTTPException(503, "自动操作启动失败") from exc
        return await _push("autopilot_start")

    @app.post("/api/autopilot/stop")
    async def ap_stop() -> Dict[str, Any]:
        return await _stop_control("autopilot_stop", "autopilot_stop", takeover=False)

    @app.post("/api/autopilot/confirm")
    async def ap_confirm() -> Dict[str, Any]:
        rt.autopilot.approve_pending_confirmation()
        return await _push("autopilot_confirm")

    guard_lock = asyncio.Lock()

    async def _latch_stop(reason: str) -> None:
        async with guard_lock:
            rt.router.execution_guard.trigger_emergency_stop(reason)
            try:
                rt.autopilot.notify_emergency_stop(reason)
                rt.control.revoke("emergency_stop")
            finally:
                try:
                    await asyncio.to_thread(rt.monitor.emergency_stop)
                finally:
                    rt.majsoul_executor.interaction.clear_pending_input()

    async def _stop_for_desktop() -> None:
        try:
            await _latch_stop("desktop_close")
        finally:
            # Let the local Uvicorn server run its shutdown hooks within the parent's deadline.
            signal.raise_signal(signal.SIGINT)

    @app.post("/api/guard/stop")
    async def guard_stop() -> Dict[str, Any]:
        await _latch_stop("consumer_kill_switch")
        return await _push("guard_stop")

    @app.post("/api/guard/clear")
    async def guard_clear(payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
        if not isinstance(payload, dict) or payload.get("confirm") is not True:
            raise HTTPException(409, "请先确认解除急停")
        async with guard_lock:
            if _hud_shutdown.is_set():
                raise HTTPException(409, "后端正在关闭")
            if rt.router.execution_guard.is_stopped:
                if rt.autopilot.config.enabled or rt.monitor.config.execution_mode != "simulation":
                    raise HTTPException(409, "自动操作尚未停止，请再次急停")
                rt.router.execution_guard.clear_emergency_stop()
        return await _push("guard_clear")

    # --- Majsoul Bridge & Coordinate Execution Backend ---
    @app.get("/api/majsoul/status")
    async def majsoul_status() -> Dict[str, Any]:
        return await asyncio.to_thread(rt.majsoul_status)

    @app.post("/api/majsoul/connect")
    async def majsoul_connect(req: Optional[MajsoulConnectReq] = None) -> Dict[str, Any]:
        res = await asyncio.to_thread(
            rt.connect_majsoul,
            req.host if req else None,
            req.port if req else None,
            req.target_layer if req else None,
            req.enable_os_input if req else None,
        )
        await _push("majsoul_connect")
        return res

    @app.post("/api/majsoul/backend")
    async def majsoul_backend(req: MajsoulBackendReq) -> Dict[str, Any]:
        st = rt.set_execution_backend(
            mode=req.mode,
            target_layer=req.target_layer,
            enable_os_input=req.enable_os_input,
        )
        await _push("backend_switched")
        return st

    @app.post("/api/majsoul/dispatch")
    async def majsoul_dispatch(req: MajsoulDispatchReq) -> Dict[str, Any]:
        if req.target_layer:
            rt.majsoul_executor.set_interaction_target(req.target_layer)
        return rt.dispatch_majsoul_action(req.action_key)

    # --- RealClientExecutor Status & Manual Send ---
    @app.get("/api/executor/status")
    async def executor_status() -> Dict[str, Any]:
        return await asyncio.to_thread(rt.executor_status)

    @app.post("/api/executor/send")
    async def executor_send(payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
        res = await asyncio.to_thread(rt.send_executor_action, payload)
        await _push("executor_sent")
        return res

    @app.get("/api/executor/offsets")
    async def executor_get_offsets() -> Dict[str, Any]:
        return await asyncio.to_thread(rt.get_executor_offsets)

    @app.post("/api/executor/offsets")
    async def executor_set_offsets(payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
        try:
            res = await asyncio.to_thread(rt.update_executor_offsets, payload)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await _push("executor_offsets_updated")
        return res

    @app.post("/api/executor/background-mode")
    async def executor_set_background_mode(payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
        data = dict(payload or {})
        mode = str(data.get("background_mode") or data.get("click_delivery_mode") or "").strip().lower()
        if not mode:
            raise HTTPException(status_code=400, detail="background_mode is required")
        delivery_map = {"send_input": "foreground", "foreground": "foreground", "post_message": "post_message", "auto": "auto"}
        if mode not in delivery_map:
            raise HTTPException(status_code=400, detail=f"Invalid background_mode '{mode}'")
        cfg = await asyncio.to_thread(rt.monitor.update_config, {"click_delivery_mode": delivery_map[mode]})
        await _push("executor_background_mode_updated")
        return {
            "ok": True,
            "background_mode": rt.real_executor.interaction.background_mode,
            "click_delivery_mode": cfg["click_delivery_mode"],
        }

    @app.get("/api/humanize")
    async def get_humanize() -> Dict[str, Any]:
        return {"humanize": dict(rt.humanize)}

    @app.post("/api/humanize")
    async def set_humanize(req: HumanizePatchReq) -> Dict[str, Any]:
        updated = rt.update_humanize(req.model_dump(exclude_none=True), save=True)
        await _push("humanize_updated")
        return {"humanize": updated}

    # --- Consumer Floating HUD, Auto-Review, Epsilon Strategy & One-Click Deploy Control (additive) ---
    @app.get("/api/strategy/epsilon")
    async def get_strategy_epsilon() -> Dict[str, Any]:
        return rt.monitor.get_epsilon_config()

    @app.put("/api/strategy/epsilon")
    @app.post("/api/strategy/epsilon")
    async def set_strategy_epsilon(payload: Dict[str, Any] = Body(default_factory=dict)) -> Dict[str, Any]:
        try:
            eps = payload.get("epsilon")
            en = payload.get("enabled")
            res = rt.monitor.set_epsilon_config(
                epsilon=float(eps) if eps is not None else None,
                enabled=bool(en) if en is not None else None,
            )
            await _push("strategy_epsilon_updated")
            return res
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    _floating_hud_proc: Dict[str, Any] = {
        "proc": None,
        "pid": None,
        "api_base": None,
        "desired_running": False,
        "restart_count": 0,
        "max_restarts": 3,
        "stopped_manually": False,
        "last_exit_code": None,
        "watchdog_started": False,
    }
    _hud_lock = threading.Lock()
    _hud_shutdown = threading.Event()

    def _ensure_hud_watchdog_running() -> None:
        with _hud_lock:
            if _floating_hud_proc["watchdog_started"]:
                return
            _floating_hud_proc["watchdog_started"] = True
        threading.Thread(target=_hud_watchdog_loop, name="floating-hud-watchdog", daemon=True).start()

    def _spawn_floating_hud_sync(api_base: str) -> Dict[str, Any]:
        with _hud_lock:
            if _hud_shutdown.is_set() or _floating_hud_proc["stopped_manually"]:
                return {"ok": False, "stopped": True}
            proc = _floating_hud_proc.get("proc")
            if proc is not None and proc.poll() is None:
                _floating_hud_proc["desired_running"] = True
                _floating_hud_proc["stopped_manually"] = False
                return {"ok": True, "already_running": True, "pid": proc.pid, "api_base": _floating_hud_proc.get("api_base")}
            script = APP_ROOT / "tools" / "floating_hud.py"
            if not script.is_file():
                raise FileNotFoundError("Floating HUD entry point unavailable")
            py_exe = Path(sys.executable)
            pyw = py_exe.with_name("pythonw.exe")
            exe = str(pyw if pyw.exists() else py_exe)
            flags = 0x08000000 if os.name == "nt" else 0
            p = subprocess.Popen(
                [exe, str(script), "--api-base", api_base],
                cwd=str(APP_ROOT),
                creationflags=flags,
            )
            _floating_hud_proc["proc"] = p
            _floating_hud_proc["pid"] = p.pid
            _floating_hud_proc["api_base"] = api_base
            _floating_hud_proc["desired_running"] = True
            _floating_hud_proc["stopped_manually"] = False
            res = {"ok": True, "started": True, "pid": p.pid, "api_base": api_base}
        faults.recovered("server.floating_start")
        _ensure_hud_watchdog_running()
        return res

    def _hud_watchdog_loop() -> None:
        api_base = f"http://127.0.0.1:{PORT}"
        if str(rt.profile).strip().lower() != "test" and os.environ.get("RIICHI_AUTO_HUD", "0").strip() == "1":
            if _hud_shutdown.wait(1.0):
                return
            with _hud_lock:
                if not _floating_hud_proc["stopped_manually"]:
                    _floating_hud_proc["desired_running"] = True
            try:
                _spawn_floating_hud_sync(api_base)
            except Exception as exc:
                faults.record("server.floating_start", exc)
        while not _hud_shutdown.wait(0.5):
            need_revive = False
            target_base = api_base
            with _hud_lock:
                desired = bool(_floating_hud_proc.get("desired_running"))
                manual = bool(_floating_hud_proc.get("stopped_manually"))
                proc = _floating_hud_proc.get("proc")
                if proc is not None:
                    rc = proc.poll()
                    if rc is None:
                        continue
                    _floating_hud_proc["last_exit_code"] = rc
                    _floating_hud_proc["proc"] = None
                    _floating_hud_proc["pid"] = None
                restarts = int(_floating_hud_proc.get("restart_count") or 0)
                max_r = int(_floating_hud_proc.get("max_restarts") or 3)
                if desired and not manual and restarts < max_r:
                    _floating_hud_proc["restart_count"] = restarts + 1
                    target_base = _floating_hud_proc.get("api_base") or api_base
                    need_revive = True
            if need_revive:
                try:
                    _spawn_floating_hud_sync(target_base)
                except Exception as exc:
                    faults.record("server.floating_start", exc)

    if str(rt.profile).strip().lower() != "test":
        _ensure_hud_watchdog_running()

    @app.get("/api/floating-hud/status")
    async def floating_hud_status() -> Dict[str, Any]:
        with _hud_lock:
            proc = _floating_hud_proc.get("proc")
            rc = proc.poll() if proc is not None else None
            running = bool(proc is not None and rc is None)
            if proc is not None and rc is not None:
                _floating_hud_proc["last_exit_code"] = rc
                _floating_hud_proc["proc"] = None
                _floating_hud_proc["pid"] = None
            return {
                "ok": True,
                "running": running,
                "desired_running": bool(_floating_hud_proc.get("desired_running")),
                "pid": _floating_hud_proc.get("pid") if running else None,
                "api_base": _floating_hud_proc.get("api_base") or f"http://127.0.0.1:{PORT}",
                "restart_count": int(_floating_hud_proc.get("restart_count") or 0),
                "max_restarts": int(_floating_hud_proc.get("max_restarts") or 3),
                "last_exit_code": _floating_hud_proc.get("last_exit_code"),
                "script": str(APP_ROOT / "tools" / "floating_hud.py"),
            }

    @app.post("/api/floating-hud/start")
    async def floating_hud_start(payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
        api_base = str((payload or {}).get("api_base") or f"http://127.0.0.1:{PORT}").rstrip("/")
        with _hud_lock:
            _floating_hud_proc["restart_count"] = 0
            _floating_hud_proc["desired_running"] = True
            _floating_hud_proc["stopped_manually"] = False
            _floating_hud_proc["api_base"] = api_base
        try:
            return await asyncio.to_thread(_spawn_floating_hud_sync, api_base)
        except Exception as exc:
            faults.record("server.floating_start", exc)
            raise HTTPException(503, "独立悬浮窗启动失败") from exc

    @app.post("/api/floating-hud/stop")
    async def floating_hud_stop() -> Dict[str, Any]:
        with _hud_lock:
            _floating_hud_proc["desired_running"] = False
            _floating_hud_proc["stopped_manually"] = True
            proc = _floating_hud_proc.get("proc")
        def stop_owned():
            if proc is None or proc.poll() is not None:
                return False
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2)
            return True

        try:
            stopped = await asyncio.to_thread(stop_owned)
        except Exception as exc:
            faults.record("server.floating_stop", exc)
            raise HTTPException(503, "悬浮窗停止失败，保留进程状态") from exc
        with _hud_lock:
            if _floating_hud_proc["proc"] is proc:
                _floating_hud_proc["proc"] = None
                _floating_hud_proc["pid"] = None
        faults.recovered("server.floating_stop")
        return {"ok": True, "stopped": stopped}

    @app.get("/api/review/latest")
    async def review_latest() -> Dict[str, Any]:
        day_tag = time.strftime("%Y%m%d")
        log_path = APP_ROOT / "logs" / f"review-{day_tag}.log"
        return {
            "ok": True,
            "last_review": getattr(rt.monitor, "_last_review_result", None),
            "review_log": str(log_path),
            "log_exists": log_path.exists(),
            "log_size_bytes": log_path.stat().st_size if log_path.exists() else 0,
        }

    @app.post("/api/review/trigger")
    async def review_trigger(payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
        reason = str((payload or {}).get("reason") or "manual_api_trigger")
        return await asyncio.to_thread(
            rt.monitor.trigger_post_match_review,
            reason=reason,
            async_run=False,
            force=True,
        )

    def relay_endpoint():
        with rt._lock:
            st = rt.majsoul_executor.state
            return st.proxy_host, st.proxy_port or PROXY

    health_cache = StatusCache(lambda: rt.monitor.config.mortal_url, MONITOR, relay_endpoint)

    @app.get("/api/deploy/status")
    async def deploy_status(force: bool = False) -> Dict[str, Any]:
        report = await asyncio.to_thread(health_cache.get, force)
        ports = {"backend": PORT, "backend_alive": True}
        for row in report["services"]:
            key = {"relay": "proxy", "research": "monitor", "mortal": "mortal"}[row["name"]]
            ports[f"{key}_{row['port']}"] = row["status"] == "running"
        ms = await asyncio.to_thread(rt.majsoul_status)
        hud_st = await floating_hud_status()
        script = APP_ROOT / "scripts" / "deploy_consumer_env.py"
        return {
            "ok": True, "overall": report["overall"], "ports": ports,
            "checked_at": report["checked_at"],
            "game_window_detected": bool(ms.get("game_window_detected")),
            "bridge_connected": bool((ms.get("majsoul_bridge") or {}).get("connected")),
            "floating_hud": hud_st,
            "deploy_script": str(script) if script.is_file() else None,
        }

    app.include_router(build_router(rt, _push))
    app.include_router(build_hud_router(rt, _push))
    app.include_router(build_monitor_router(rt, _push))

    # 本地服务控制面板：优先读取随包 dist-panel，可通过 CONTROL_PANEL_DIST 覆盖
    from backend.control_panel import build_control_router, dependencies
    dependencies.model_url = lambda: rt.monitor.config.mortal_url
    app.include_router(build_control_router(health_cache))
    panel_dir = Path(os.environ.get("CONTROL_PANEL_DIST") or str(APP_ROOT / "dist-panel"))
    if panel_dir.exists():
        app.mount("/panel", StaticFiles(directory=str(panel_dir), html=True), name="control-panel")

    # 实时对局助手 HUD：优先读取随包部署的 APP_ROOT/dist-hud，可通过 HUD_PANEL_DIST 覆盖
    hud_dir = Path(os.environ.get("HUD_PANEL_DIST") or str(APP_ROOT / "dist-hud"))
    if not hud_dir.exists() and (APP_ROOT / "dist-hud").exists():
        hud_dir = APP_ROOT / "dist-hud"
    if hud_dir.exists():
        app.mount("/hud", StaticFiles(directory=str(hud_dir), html=True), name="hud-panel")

    @app.websocket("/ws/live")
    async def ws_live(ws: WebSocket) -> None:
        await rt.event_bus.connect(ws)
        try:
            await ws.send_json({"event": "connected", "data": rt.snapshot()})
            while True:
                if await ws.receive_text() == "ping":
                    await ws.send_json({"event":"pong"})
        except WebSocketDisconnect:
            rt.event_bus.disconnect(ws)
        except Exception:
            rt.event_bus.disconnect(ws)

    if UI_DIR.exists():
        app.mount("/", StaticFiles(directory=str(UI_DIR), html=True), name="consumer-ui")

    rt.watcher_failed = False
    watcher_retry_at = 0.0
    watcher_delay = 1.0

    def _try_start_watcher():
        nonlocal watcher_retry_at, watcher_delay
        if _hud_shutdown.is_set() or time.monotonic() < watcher_retry_at:
            return
        try:
            rt.monitor.start_game_watcher(interval_sec=1.5)
            rt.watcher_failed = False
            faults.recovered("server.watcher_start")
        except Exception as exc:
            rt.watcher_failed = True
            watcher_retry_at = time.monotonic() + watcher_delay
            watcher_delay = min(60.0, watcher_delay * 2)
            faults.record("server.watcher_start", exc)

    if str(rt.profile).strip().lower() != "test":
        _try_start_watcher()

    return app


app = create_consumer_app()
