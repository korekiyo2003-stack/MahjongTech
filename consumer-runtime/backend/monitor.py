"""Monitor Controller & Real Execution Pipeline (Port 8780).

Coordinates live or replayed Majsoul state -> Mortal (:8790) inference ->
DecisionEngine -> RealClientExecutor (Win32 priority + click_queue fallback),
with execution_mode ("simulation" | "real"), latency telemetry, and anomaly
tracking for HUD and RiichiDesk.
"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
import asyncio
import ctypes
import json
import logging
import os
import secrets
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple
import uuid

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel

import requests
from backend.majsoul_adapter import check_proxy_alive, detect_game_window, enrich_window_info, _input_guard
from backend.screen_vision import (
    CANONICAL_UI_POINTS_720P,
    RANKED_MODE_LABELS,
    RANKED_TIER_LABELS,
    RANKED_TIER_ORDER,
    WindowVisionRecognizer,
    capture_window_client_rgb,
    capture_window_client_rgb_detail,
    capture_window_client_rgb_pair,
    evaluate_ranked_tier_eligibility,
    extract_primary_level,
    queue_timer_signatures_differ,
    resolve_highest_eligible_tier,
)
from PIL import Image
from backend.training_recorder import TrainingDataRecorder, default_training_data_dir

_CORE_1728 = Path(r"D:\LocalAI\1728729701\core")
if str(_CORE_1728) not in sys.path:
    sys.path.insert(0, str(_CORE_1728))

from backend.live_engine_router import LiveEngineRouter  # noqa: E402
from mortal_integration.decision_engine import (  # noqa: E402
    DecisionEngine,
    DecisionResult,
    StrategyManager,
    build_call_tile_info,
    compute_hand_efficiency_metrics,
)
from mortal_integration.mjai_state_engine import MJAIEventStateEngine  # noqa: E402
from mortal_integration.mortal_client import (  # noqa: E402
    MortalClient,
    MortalClientConfig,
    MortalClientError,
)
from mhm.proto import MsgType  # noqa: E402

_logger = logging.getLogger("consumer.monitor")

VALID_EXECUTION_MODES = ("simulation", "real")
VALID_CLICK_DELIVERY_MODES = ("auto", "post_message", "foreground")
VALID_AUTO_NEXT_TIERS = ("auto_highest", "king", "jade", "gold", "silver", "copper")
VALID_AUTO_NEXT_PLAYERS = ("4p", "3p")
VALID_AUTO_NEXT_ROUND_MODES = ("south", "east")  # south=半庄(东南两风), east=东风(一风)

_TRUE_RNG = secrets.SystemRandom()


_PROMPT_KEYS=frozenset(("chi","chi_low","chi_mid","chi_high","pon","kan","daiminkan",
                        "ankan","kakan","reach","riichi","ron","hora","tsumo","zimo","ryukyoku","kyushu_kyuhai"))

def _followup_stage(stage,event,hero):
    """Keep only the unfinished part of this player's current turn."""
    kind=event.get("type")
    if kind in ("dora","reach_accepted","client_operation"): return stage
    if event.get("actor")!=hero: return None
    if kind in ("chi","pon"): return kind
    if kind in ("kan","daiminkan","ankan","kakan"): return "kan"
    if kind in ("reach","riichi"): return "reach"
    if kind=="tsumo" and stage=="kan": return "replacement"
    return None

def _bind_followup(payload, stage, event, hero):
    # Ordinary execution and HUD/watchdog redecisions must share the same layout.
    own = isinstance(event,dict) and event.get("actor")==hero
    if own and event.get("type") in ("chi","pon","reach","riichi"):
        stage = _followup_stage(stage,event,hero)
    if stage not in ("chi","pon","kan","replacement","reach"):
        return
    payload["_followup"]=stage
    if stage in ("chi","pon"):
        payload["_post_call"]=True
        payload["tsumohai"]="?"
        payload["is_new_round"]=payload["_opening"]=False
        if own and event.get("type")==stage:
            payload["_claimed_pai"]=event.get("pai")
    elif stage=="reach":
        payload["_after_riichi"]=True
    # A kan replacement keeps the drawn slot, unlike chi/pon.


def _hud_analysis(decision):
    # Preserve strategy order, but bind the displayed metrics to the dispatched action.
    data=dict(decision.decision_analysis)
    best=decision.best_action
    scores=data.get("action_scores") or {}
    rows=list(data.get("ranked_options") or [])
    if best in scores and not any(r.get("action")==best for r in rows):
        rows.append(dict(scores[best],action=best))
    rows.sort(key=lambda r:(r.get("action")!=best,r.get("rank",999)))
    data.update(best_action=best,ranked_options=[dict(r,rank=i+1) for i,r in enumerate(rows)])
    ev=dict(data.get("expected_value") or {},best_action=best)
    if best in scores:
        item=scores[best]
        ev.update({k:item[k] for k in ("q_raw","q_norm","probability","deal_in_risk") if k in item})
        ev["expected_utility"]=item.get("expected_value",100*float(item.get("q_norm",0)))
    data["expected_value"]=ev
    return data

class TrueRandomDelayController:
    """Cryptographically backed (secrets.SystemRandom) uniform delay generator.

    - Normal decisions: pure uniform 0.0 ~ 5.0 s (OS CSPRNG, no skewed buckets)
    - Long thinking: pure uniform 5.0 ~ 15.0 s, triggered randomly at most once per kyoku.
    """

    def __init__(
        self,
        *,
        normal_min_sec: float = 0.0,
        normal_max_sec: float = 5.0,
        long_min_sec: float = 5.0,
        long_max_sec: float = 15.0,
        max_long_per_round: int = 1,
        long_trigger_prob: float = 0.50,
    ) -> None:
        self.normal_min_sec = max(0.0, float(normal_min_sec))
        self.normal_max_sec = max(self.normal_min_sec, float(normal_max_sec))
        self.long_min_sec = max(0.0, float(long_min_sec))
        self.long_max_sec = max(self.long_min_sec, float(long_max_sec))
        self.max_long_per_round = max(0, int(max_long_per_round))
        self.long_trigger_prob = max(0.0, min(1.0, float(long_trigger_prob)))
        self._lock = threading.RLock()
        self._long_turns={}  # key -> (scheduled eligible draw, eligible draws seen)
        self._long_counts_by_kyoku: Dict[Any, int] = {}
        self._samples_history: Deque[Dict[str, Any]] = deque(maxlen=64)

    def reset_round(self, kyoku_key: Any) -> None:
        with self._lock:
            self._long_turns.pop(kyoku_key,None)
            self._long_counts_by_kyoku.pop(kyoku_key, None)

    def clear_all(self) -> None:
        with self._lock:
            self._long_turns.clear()
            self._long_counts_by_kyoku.clear()

    @staticmethod
    def sample_prompt():
        return dict(kind="prompt",delay_sec=_TRUE_RNG.randint(0,1500)/1000.)

    def sample_delay(
        self,
        kyoku_key: Any = 0,
        *,
        junme: int = 0,
        allow_long: bool = True,
    ) -> Dict[str, Any]:
        with self._lock:
            used_long = int(self._long_counts_by_kyoku.get(kyoku_key, 0))
            can_long = (
                bool(allow_long)
                and self.max_long_per_round > 0
                and used_long < min(1,self.max_long_per_round)
                and self.long_max_sec > self.long_min_sec
            )
            scheduled=seen=0
            if can_long:
                if kyoku_key not in self._long_turns:
                    selected=secrets.randbelow(10000)<round(self.long_trigger_prob*10000)
                    self._long_turns[kyoku_key]=(_TRUE_RNG.randint(1,6) if selected else 0,0)
                scheduled,seen=self._long_turns[kyoku_key]
                seen+=1
                self._long_turns[kyoku_key]=(scheduled,seen)
            if can_long and scheduled==seen:
                lo=max(5000,min(15000,round(1000*self.long_min_sec)))
                hi=max(lo,min(15000,round(1000*self.long_max_sec)))
                delay_sec = _TRUE_RNG.randint(lo,hi)/1000.
                kind = "long_think"
                used_long += 1
                self._long_counts_by_kyoku[kyoku_key] = used_long
            else:
                lo=max(0,min(4999,round(1000*self.normal_min_sec)))
                hi=max(lo,min(4999,round(1000*self.normal_max_sec)))
                delay_sec = _TRUE_RNG.randint(lo,hi)/1000.
                kind = "normal"

            info = {
                "delay_sec": delay_sec,
                "kind": kind,
                "kyoku_key": str(kyoku_key),
                "kyoku_long_delays_used": used_long,
                "ts_ms": int(time.time() * 1000),
            }
            self._samples_history.append(info)
            return info


@dataclass
class MonitorConfig:
    """Configuration for Monitor execution and exception handling."""

    execution_mode: str = "simulation"  # "simulation" | "real"
    default_execution_mode: str = "simulation"  # "simulation" | "real"
    auto_switch_real_on_game: bool = True
    click_delivery_mode: str = "auto"  # "auto" | "post_message" | "foreground"
    random_delay_enabled: bool = True
    normal_delay_min_sec: float = 0.0
    normal_delay_max_sec: float = 5.0
    long_delay_min_sec: float = 5.0
    long_delay_max_sec: float = 15.0
    max_long_delays_per_round: int = 1
    mortal_url: str = field(
        default_factory=lambda: os.environ.get("MORTAL_URL", "http://127.0.0.1:8790")
    )
    mortal_timeout_sec: float = 5.0
    auto_refocus_window: bool = True
    restore_focus_after_click: bool = True
    fallback_to_click_queue: bool = True
    strategy: str = "mortal_raw"
    hero_seat: int = 0
    record_training_data: bool = True
    training_data_dir: str = field(default_factory=default_training_data_dir)
    real_click_settle_sec: float = 0.40
    action_popup_settle_sec: float = 0.65
    new_round_settle_sec: float = 1.35
    riichi_follow_delay_sec: float = 0.70
    click_verify_wait_sec: float = 0.60
    max_click_retries: int = 5
    afk_auto_recover: bool = True
    afk_stall_timeout_sec: float = 8.5
    real_click_redo_delay_sec: float = 1.3
    auto_next_enabled: bool = False
    auto_next_tier: str = "auto_highest"
    auto_next_players: str = "4p"
    auto_next_round_mode: str = "south"
    auto_next_max_games: int = 0
    auto_next_settle_wait_sec: float = 8.0
    epsilon_enabled: bool = True
    epsilon: float = 0.05

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class MonitorConfigPatchReq(BaseModel):
    execution_mode: Optional[str] = None
    default_execution_mode: Optional[str] = None
    auto_switch_real_on_game: Optional[bool] = None
    click_delivery_mode: Optional[str] = None
    random_delay_enabled: Optional[bool] = None
    normal_delay_min_sec: Optional[float] = None
    normal_delay_max_sec: Optional[float] = None
    long_delay_min_sec: Optional[float] = None
    long_delay_max_sec: Optional[float] = None
    max_long_delays_per_round: Optional[int] = None
    mortal_url: Optional[str] = None
    mortal_timeout_sec: Optional[float] = None
    auto_refocus_window: Optional[bool] = None
    restore_focus_after_click: Optional[bool] = None
    fallback_to_click_queue: Optional[bool] = None
    strategy: Optional[str] = None
    hero_seat: Optional[int] = None
    record_training_data: Optional[bool] = None
    training_data_dir: Optional[str] = None
    real_click_settle_sec: Optional[float] = None
    action_popup_settle_sec: Optional[float] = None
    new_round_settle_sec: Optional[float] = None
    riichi_follow_delay_sec: Optional[float] = None
    click_verify_wait_sec: Optional[float] = None
    max_click_retries: Optional[int] = None
    afk_auto_recover: Optional[bool] = None
    afk_stall_timeout_sec: Optional[float] = None
    real_click_redo_delay_sec: Optional[float] = None
    auto_next_enabled: Optional[bool] = None
    auto_next_tier: Optional[str] = None
    auto_next_players: Optional[str] = None
    auto_next_round_mode: Optional[str] = None
    auto_next_max_games: Optional[int] = None
    auto_next_settle_wait_sec: Optional[float] = None
    epsilon_enabled: Optional[bool] = None
    epsilon: Optional[float] = None


class ExecutionModeReq(BaseModel):
    execution_mode: Optional[str] = None
    mode: Optional[str] = None


def _free_pointer_position():
    """Return no position while the user holds a button or the desktop is unavailable."""
    if os.name!="nt":
        return None
    try:
        from ctypes.wintypes import POINT
        pos=POINT()
        user=ctypes.windll.user32
        if any(user.GetAsyncKeyState(k)&0x8000 for k in (1,2,4,5,6)):
            return None
        if user.GetCursorPos(ctypes.byref(pos)):
            return pos.x,pos.y
    except (AttributeError,OSError):
        pass
    return None


def ensure_game_window_focused(
    win: Optional[Dict[str, Any]] = None,
    *,
    auto_refocus: bool = True,
) -> Dict[str, Any]:
    """Check whether the Majsoul HWND is focused and reactivate if unfocused."""
    info = dict(win) if win is not None else detect_game_window()
    hwnd = info.get("hwnd")
    out: Dict[str, Any] = {
        "detected": bool(info.get("detected")) and bool(hwnd),
        "hwnd": int(hwnd) if hwnd else None,
        "was_focused": False,
        "focused": False,
        "refocus_attempted": False,
        "refocused": False,
        "foreground_hwnd_before": None,
        "foreground_hwnd_after": None,
        "error": None,
    }
    if os.name != "nt" or not out["detected"] or not hwnd:
        return out

    hwnd_int = int(hwnd)
    try:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        fg_before = int(u32.GetForegroundWindow() or 0)
        out["foreground_hwnd_before"] = fg_before
        if fg_before == hwnd_int:
            out["was_focused"] = True
            out["focused"] = True
            out["foreground_hwnd_after"] = fg_before
            return out

        if not auto_refocus:
            out["foreground_hwnd_after"] = fg_before
            return out

        out["refocus_attempted"] = True
        if u32.IsIconic(hwnd_int):
            u32.ShowWindow(hwnd_int, 9)  # SW_RESTORE
            time.sleep(0.08)

        fg_tid = int(u32.GetWindowThreadProcessId(fg_before, None) or 0) if fg_before else 0
        target_tid = int(u32.GetWindowThreadProcessId(hwnd_int, None) or 0)
        cur_tid = int(k32.GetCurrentThreadId() or 0)
        attached_fg = False
        attached_target = False
        if fg_tid and cur_tid and fg_tid != cur_tid:
            attached_fg = bool(u32.AttachThreadInput(cur_tid, fg_tid, True))
        if target_tid and cur_tid and target_tid != cur_tid and target_tid != fg_tid:
            attached_target = bool(u32.AttachThreadInput(cur_tid, target_tid, True))
        try:
            u32.ShowWindow(hwnd_int, 5)  # SW_SHOW
            u32.BringWindowToTop(hwnd_int)
            u32.SetForegroundWindow(hwnd_int)
            if int(u32.GetForegroundWindow() or 0) != hwnd_int:
                # Benign ALT tap releases Windows foreground lock when another app briefly stole focus
                u32.keybd_event(0x12, 0, 0, 0)
                u32.keybd_event(0x12, 0, 2, 0)
                u32.BringWindowToTop(hwnd_int)
                u32.SetForegroundWindow(hwnd_int)
        finally:
            if attached_target:
                u32.AttachThreadInput(cur_tid, target_tid, False)
            if attached_fg:
                u32.AttachThreadInput(cur_tid, fg_tid, False)
        time.sleep(0.04)

        fg_after = int(u32.GetForegroundWindow() or 0)
        out["foreground_hwnd_after"] = fg_after
        out["focused"] = fg_after == hwnd_int
        out["refocused"] = out["focused"]
        return out
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out


def restore_window_focus(
    target_hwnd: Optional[int],
    *,
    game_hwnd: Optional[int] = None,
) -> bool:
    """Restore foreground focus to the user's previous non-game window after a Win32 click."""
    if os.name != "nt" or not target_hwnd:
        return False
    t_hwnd = int(target_hwnd)
    if t_hwnd <= 0 or (game_hwnd and t_hwnd == int(game_hwnd)):
        return False
    try:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        if not u32.IsWindow(t_hwnd) or u32.IsIconic(t_hwnd):
            return False
        cur_fg = int(u32.GetForegroundWindow() or 0)
        if cur_fg == t_hwnd:
            return True
        if game_hwnd and cur_fg != int(game_hwnd):
            return False
        fg_tid = int(u32.GetWindowThreadProcessId(cur_fg, None) or 0) if cur_fg else 0
        cur_tid = int(k32.GetCurrentThreadId() or 0)
        attached = False
        if fg_tid and cur_tid and fg_tid != cur_tid:
            attached = bool(u32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            u32.SetForegroundWindow(t_hwnd)
        finally:
            if attached:
                u32.AttachThreadInput(cur_tid, fg_tid, False)
        return int(u32.GetForegroundWindow() or 0) == t_hwnd
    except Exception:
        return False


class MonitorController:
    """Bridges MajsoulBridge -> Mortal (:8790) -> RealClientExecutor for Consumer."""

    def __init__(
        self,
        runtime: Any,
        config: Optional[MonitorConfig] = None,
        config_path: Optional[Path] = None,
    ) -> None:
        self.runtime = runtime
        self.config = config or MonitorConfig()
        self.config_path = Path(config_path) if config_path is not None else None
        self._lock = threading.RLock()

        if self.config_path is not None:
            self._load_persisted_config()

        self.strategy_manager = StrategyManager(initial_strategy=self.config.strategy)
        self.config.strategy = self.strategy_manager.active_name
        self.decision_engine = DecisionEngine(self.strategy_manager)
        self.state_engine = MJAIEventStateEngine(hero_seat=self.config.hero_seat)
        self._reach_inflight=threading.Lock()
        self.mortal_client = self._create_mortal_client()
        self.training_recorder = TrainingDataRecorder(
            output_dir=self.config.training_data_dir,
            enabled=self.config.record_training_data,
        )

        self._round_identity = None
        self._latest_operation_list: List[Dict[str, Any]] = []
        self._latest_decision_analysis: Dict[str, Any] = {}
        self._latest_risk_analysis: Dict[str, Any] = {}
        self._last_decision: Optional[DecisionResult] = None
        self._last_decision_summary: Optional[Dict[str, Any]] = None

        self._stats: Dict[str, Any] = {
            "majsoul_messages": 0,
            "mjai_events": 0,
            "decisions": 0,
            "decisions_skipped": 0,
            "mortal_timeouts": 0,
            "mortal_errors": 0,
            "simulation_records": 0,
            "real_click_attempts": 0,
            "real_clicks_succeeded": 0,
            "win32_clicks": 0,
            "win32_background_clicks": 0,
            "click_queue_fallbacks": 0,
            "clicks_failed": 0,
            "window_unfocused_events": 0,
            "window_refocused": 0,
            "window_refocus_failed": 0,
            "focus_restored_events": 0,
            "redo_clicks": 0,
            "claims_prompted": 0,
            "claims_executed": 0,
            "claims_passed": 0,
            "chi_calls": 0,
            "pon_calls": 0,
            "kan_calls": 0,
            "claim_clicks_succeeded": 0,
            "claim_clicks_failed": 0,
            "auto_real_switches": 0,
            "random_delays_applied": 0,
            "long_think_delays": 0,
            "verified_clicks_succeeded": 0,
            "click_retries": 0,
            "afk_recoveries": 0,
            "auto_next_runs": 0,
            "auto_next_matches_started": 0,
            "auto_next_aborts": 0,
            "auto_next_errors": 0,
            "auto_next_downgrades": 0,
            "self_heal_attempts": 0,
            "self_heal_succeeded": 0,
            "self_heal_failed": 0,
            "auto_reviews_triggered": 0,
            "auto_reviews_succeeded": 0,
            "auto_reviews_failed": 0,
            "epsilon_decisions": 0,
            "epsilon_explored": 0,
            "epsilon_exploited": 0,
        }
        self._decision_latencies_ms: Deque[float] = deque(maxlen=200)
        self._mortal_latencies_ms: Deque[float] = deque(maxlen=200)
        self._claim_latencies_ms: Deque[float] = deque(maxlen=200)
        self._recent_decisions: Deque[Dict[str, Any]] = deque(maxlen=40)
        self._active_anomalies: Dict[str, Dict[str, Any]] = {}
        self._anomaly_history: Deque[Dict[str, Any]] = deque(maxlen=40)
        self._last_mode_change_ts_ms: Optional[int] = None
        self._last_mode_switch_reason: Optional[str] = None
        self._mode_switch_history: Deque[Dict[str, Any]] = deque(maxlen=20)
        self._auto_switched_hwnds: set[int] = set()
        self._manual_override_hwnds: set[int] = set()
        self._last_seen_game_hwnd: Optional[int] = None
        self._last_delay_info: Optional[Dict[str, Any]] = None
        self.delay_controller = TrueRandomDelayController(
            normal_min_sec=self.config.normal_delay_min_sec,
            normal_max_sec=self.config.normal_delay_max_sec,
            long_min_sec=self.config.long_delay_min_sec,
            long_max_sec=self.config.long_delay_max_sec,
            max_long_per_round=self.config.max_long_delays_per_round,
            long_trigger_prob=0.50,
        )
        self._watcher_stop = threading.Event()
        self._managed_pid = None
        self._relay_seen = None
        self._relay_lost = False
        self._game_closed = False
        self._relay_retries = 0
        self._relay_next = 0.
        self._relay_phase = "waiting"
        self._force_resync_requested = False
        self._watcher_thread: Optional[threading.Thread] = None
        self._redo_timer: Optional[threading.Timer] = None
        self._redo_seq: int = 0
        self._action_epoch: int = 0
        self._client_op_verified_epoch: int = -1
        self._awaiting_hero_epoch: int = -1
        self._pending_hero_prompt_since: Optional[float] = None
        self._intentional_delay_until: float = 0.0
        self._recovering_epoch = None
        self._delay_game = 0
        self._fast_hand = None
        self._last_timed_turn = None
        self._busy_turn = None
        self._followup_stage=None
        self._sync_pending = False
        self._last_afk_recover_ts: float = 0.0
        self._verify_cond = threading.Condition(self._lock)
        self._feedback_events=deque(maxlen=64)
        self._feedback_history=deque(maxlen=20)
        self._exec_queue: Deque[Dict[str, Any]] = deque(maxlen=4)
        self._exec_cond = threading.Condition(self._lock)
        self._exec_stop = threading.Event()
        self._exec_thread: Optional[threading.Thread] = None

        logs_root = (
            self.config_path.parent / "logs"
            if self.config_path is not None
            else (Path(__file__).resolve().parents[1] / "logs")
        )
        self._logs_root: Path = logs_root
        self._account_rank_cache_path: Path = logs_root / "account_rank_cache.json"
        self._auto_next_error_log_path: Path = logs_root / "auto_next_errors.log"
        self._match_mjai_events: List[Dict[str, Any]] = []
        self._last_review_result: Optional[Dict[str, Any]] = None
        self._review_triggered_for_game: bool = False
        self._last_self_heal_result: Optional[Dict[str, Any]] = None
        self.vision_recognizer = WindowVisionRecognizer()
        self._hero_level_id: Optional[int] = None
        self._hero_level3_id: Optional[int] = None
        self._hero_gold: Optional[int] = None
        self._match_started_at: float = 0.0
        try:
            if self._account_rank_cache_path.exists():
                _rc = json.loads(self._account_rank_cache_path.read_text(encoding="utf-8-sig"))
                if isinstance(_rc, dict):
                    if _rc.get("hero_level_id") is not None:
                        self._hero_level_id = int(_rc["hero_level_id"])
                    if _rc.get("hero_level3_id") is not None:
                        self._hero_level3_id = int(_rc["hero_level3_id"])
                    if _rc.get("hero_gold") is not None:
                        self._hero_gold = int(_rc["hero_gold"])
        except Exception:
            pass
        self._visual_badge_level_id: Optional[int] = None
        self._visual_badge_source: Optional[str] = None
        self._runtime_blocked_tiers: set[str] = set()
        self._auto_next_control = threading.RLock()
        self._auto_next_cancel = threading.Event()
        self._auto_next_wake_event = threading.Event()
        self._auto_next_thread: Optional[threading.Thread] = None
        self._auto_next_match_started: bool = False
        self._auto_next_match_error: Optional[Dict[str, Any]] = None
        self._match_req_seq: int = 0
        self._match_queue_confirmed: bool = False
        self._match_queue_protocol_confirmed: bool = False
        self._match_queue_confirmed_at: float = 0.0
        self._last_probe_image_path: Path = logs_root / "vision_probe_latest.png"
        self._last_probe_frame_rgb: Optional[Any] = None
        self._auto_next_debug_dir: Path = logs_root / "auto_next_debug"
        self._auto_next_errors: Deque[Dict[str, Any]] = deque(maxlen=30)
        self._auto_next_state: Dict[str, Any] = {
            "active": False,
            "phase": "idle",
            "active_tier": None,
            "tier_label": None,
            "eligible_tiers": list(RANKED_TIER_ORDER),
            "tier_decisions": {t: "Yes" for t in RANKED_TIER_ORDER},
            "downgraded": False,
            "downgrade_reason": None,
            "hero_level_id": None,
            "hero_level3_id": None,
            "visual_badge_level_id": None,
            "rank_source": None,
            "hero_primary_level": None,
            "games_started": 0,
            "games_finished": 0,
            "last_screen": None,
            "last_confidence": 0.0,
            "last_action": None,
            "last_error": None,
            "abort_reason": None,
            "updated_at_ms": int(time.time() * 1000),
        }

        self._sync_executor_delivery_mode()
        self._refresh_tier_eligibility_snapshot()

    def _effective_bg_mode(self) -> str:
        dm = str(self.config.click_delivery_mode or "auto").strip().lower()
        if dm == "foreground":
            return "send_input"
        if dm == "post_message":
            return "post_message"
        return "auto"

    def _sync_executor_delivery_mode(self) -> None:
        executor = getattr(self.runtime, "real_executor", None)
        interaction = getattr(executor, "interaction", None)
        if interaction is not None and hasattr(interaction, "set_background_mode"):
            try:
                interaction.set_background_mode(self._effective_bg_mode())
            except Exception:
                pass

    def _load_persisted_config(self) -> None:
        if self.config_path is None or not self.config_path.exists():
            return
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(raw, dict):
            return
        dm = str(raw.get("default_execution_mode") or "").strip().lower()
        if dm in VALID_EXECUTION_MODES:
            self.config.default_execution_mode = dm
            self.config.execution_mode = dm
        em = str(raw.get("execution_mode") or "").strip().lower()
        if em in VALID_EXECUTION_MODES:
            self.config.execution_mode = em
        if "auto_switch_real_on_game" in raw and raw["auto_switch_real_on_game"] is not None:
            self.config.auto_switch_real_on_game = bool(raw["auto_switch_real_on_game"])
        cdm = str(raw.get("click_delivery_mode") or "").strip().lower()
        if cdm in VALID_CLICK_DELIVERY_MODES:
            self.config.click_delivery_mode = cdm
        if "random_delay_enabled" in raw and raw["random_delay_enabled"] is not None:
            self.config.random_delay_enabled = bool(raw["random_delay_enabled"])
        for fk in (
            "normal_delay_min_sec",
            "normal_delay_max_sec",
            "long_delay_min_sec",
            "long_delay_max_sec",
            "real_click_settle_sec",
            "action_popup_settle_sec",
            "new_round_settle_sec",
            "riichi_follow_delay_sec",
            "click_verify_wait_sec",
            "afk_stall_timeout_sec",
        ):
            if fk in raw and raw[fk] is not None:
                setattr(self.config, fk, max(0.0, float(raw[fk])))
        if "max_long_delays_per_round" in raw and raw["max_long_delays_per_round"] is not None:
            self.config.max_long_delays_per_round = max(0, int(raw["max_long_delays_per_round"]))
        if "strategy" in raw and raw["strategy"]:
            self.config.strategy = str(raw["strategy"]).strip()
        if "max_click_retries" in raw and raw["max_click_retries"] is not None:
            count=int(raw["max_click_retries"])
            self.config.max_click_retries=5 if count==3 and not raw.get("retry_policy_version") else max(1,min(8,count))
        if "auto_refocus_window" in raw and raw["auto_refocus_window"] is not None:
            self.config.auto_refocus_window = bool(raw["auto_refocus_window"])
        if "restore_focus_after_click" in raw and raw["restore_focus_after_click"] is not None:
            self.config.restore_focus_after_click = bool(raw["restore_focus_after_click"])
        if "afk_auto_recover" in raw and raw["afk_auto_recover"] is not None:
            self.config.afk_auto_recover = bool(raw["afk_auto_recover"])
        if "auto_next_enabled" in raw and raw["auto_next_enabled"] is not None:
            self.config.auto_next_enabled = bool(raw["auto_next_enabled"])
        ant = str(raw.get("auto_next_tier") or "").strip().lower()
        if ant in VALID_AUTO_NEXT_TIERS:
            self.config.auto_next_tier = ant
        anp = str(raw.get("auto_next_players") or "").strip().lower()
        if anp in VALID_AUTO_NEXT_PLAYERS:
            self.config.auto_next_players = anp
        anr = str(raw.get("auto_next_round_mode") or "").strip().lower()
        if anr in VALID_AUTO_NEXT_ROUND_MODES:
            self.config.auto_next_round_mode = anr
        if "auto_next_max_games" in raw and raw["auto_next_max_games"] is not None:
            self.config.auto_next_max_games = max(0, int(raw["auto_next_max_games"]))
        if "auto_next_settle_wait_sec" in raw and raw["auto_next_settle_wait_sec"] is not None:
            self.config.auto_next_settle_wait_sec = max(0.0, float(raw["auto_next_settle_wait_sec"]))
        if "epsilon_enabled" in raw and raw["epsilon_enabled"] is not None:
            self.config.epsilon_enabled = bool(raw["epsilon_enabled"])
        if "epsilon" in raw and raw["epsilon"] is not None:
            self.config.epsilon = max(0.0, min(1.0, float(raw["epsilon"])))

    def _save_persisted_config(self) -> None:
        if self.config_path is None:
            return
        try:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "execution_mode": self.config.execution_mode,
                "default_execution_mode": self.config.default_execution_mode,
                "auto_switch_real_on_game": self.config.auto_switch_real_on_game,
                "click_delivery_mode": self.config.click_delivery_mode,
                "auto_refocus_window": self.config.auto_refocus_window,
                "restore_focus_after_click": self.config.restore_focus_after_click,
                "random_delay_enabled": self.config.random_delay_enabled,
                "normal_delay_min_sec": self.config.normal_delay_min_sec,
                "normal_delay_max_sec": self.config.normal_delay_max_sec,
                "long_delay_min_sec": self.config.long_delay_min_sec,
                "long_delay_max_sec": self.config.long_delay_max_sec,
                "max_long_delays_per_round": self.config.max_long_delays_per_round,
                "strategy": self.config.strategy,
                "real_click_settle_sec": self.config.real_click_settle_sec,
                "action_popup_settle_sec": self.config.action_popup_settle_sec,
                "new_round_settle_sec": self.config.new_round_settle_sec,
                "riichi_follow_delay_sec": self.config.riichi_follow_delay_sec,
                "click_verify_wait_sec": self.config.click_verify_wait_sec,
                "retry_policy_version": 2,
                "max_click_retries": self.config.max_click_retries,
                "afk_auto_recover": self.config.afk_auto_recover,
                "afk_stall_timeout_sec": self.config.afk_stall_timeout_sec,
                "auto_next_enabled": self.config.auto_next_enabled,
                "auto_next_tier": self.config.auto_next_tier,
                "epsilon_enabled": self.config.epsilon_enabled,
                "epsilon": self.config.epsilon,
                "auto_next_players": self.config.auto_next_players,
                "auto_next_round_mode": self.config.auto_next_round_mode,
                "auto_next_max_games": self.config.auto_next_max_games,
                "auto_next_settle_wait_sec": self.config.auto_next_settle_wait_sec,
            }
            tmp = self.config_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            tmp.replace(self.config_path)
        except Exception as exc:
            _logger.warning("Failed to persist monitor config: %s", exc)

    def _create_mortal_client(self) -> LiveEngineRouter:
        return LiveEngineRouter(
            mortal_url=self.config.mortal_url,
            timeout_sec=float(self.config.mortal_timeout_sec),
            persist_active=bool(self.config_path is not None),
        )

    def _record_trace(self, tag: str, message: str) -> None:
        bus = getattr(self.runtime, "event_bus", None)
        if bus is None:
            return
        try:
            bus.record_trace(
                {
                    "tag": tag,
                    "timestamp_ms": int(time.time() * 1000),
                    "message": message,
                }
            )
        except Exception:
            pass

    def _record_anomaly(
        self,
        code: str,
        severity: str,
        message: str,
        *,
        active: bool = True,
        details: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        entry = {
            "id": str(uuid.uuid4())[:10],
            "code": code,
            "severity": severity,
            "message": message,
            "active": bool(active),
            "timestamp_ms": int(time.time() * 1000),
            "details": dict(details or {}),
        }
        with self._lock:
            self._anomaly_history.append(entry)
            if active:
                self._active_anomalies[code] = entry
            else:
                self._active_anomalies.pop(code, None)
        self._record_trace("ANOMALY", f"[{code}] {message}")
        return entry

    def _clear_anomaly(self, code: str) -> None:
        with self._lock:
            self._active_anomalies.pop(code, None)

    def clear_anomalies(self) -> Dict[str, Any]:
        with self._lock:
            self._active_anomalies.clear()
            self._anomaly_history.clear()
        return self.get_anomalies()

    def get_anomalies(self) -> Dict[str, Any]:
        with self._lock:
            active = list(self._active_anomalies.values())
            recent = list(self._anomaly_history)
            counts = {
                "active": len(active),
                "total": len(recent),
                "mortal_timeouts": int(self._stats["mortal_timeouts"]),
                "mortal_errors": int(self._stats["mortal_errors"]),
                "window_unfocused": int(self._stats["window_unfocused_events"]),
                "window_refocus_failed": int(self._stats["window_refocus_failed"]),
                "click_fallback": int(self._stats["click_queue_fallbacks"]),
                "click_failed": int(self._stats["clicks_failed"]),
            }
        return {
            "has_anomaly": bool(active),
            "active": active,
            "recent": list(reversed(recent[-12:])),
            "counts": counts,
        }

    def get_config(self) -> Dict[str, Any]:
        with self._lock:
            return self.config.to_dict()

    def invalidate_recommendation(self):
        with self._verify_cond:
            self._action_epoch+=1
            self._last_decision=self._last_decision_summary=None
            self._latest_decision_analysis={}
            self._latest_risk_analysis={}
            self._verify_cond.notify_all()

    def update_config(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(patch, dict):
            raise ValueError("config patch must be an object")
        with self._lock:
            rebuild_client = False
            if "execution_mode" in patch and patch["execution_mode"] is not None:
                mode = str(patch["execution_mode"]).strip().lower()
                if mode not in VALID_EXECUTION_MODES:
                    raise ValueError(
                        f"execution_mode must be one of {VALID_EXECUTION_MODES}, got '{mode}'"
                    )
                if mode != self.config.execution_mode:
                    prev_mode = self.config.execution_mode
                    self.config.execution_mode = mode
                    self._last_mode_change_ts_ms = int(time.time() * 1000)
                    reason = str(patch.get("_reason") or "manual")
                    self._last_mode_switch_reason = reason
                    self._mode_switch_history.append(
                        {
                            "from": prev_mode,
                            "to": mode,
                            "reason": reason,
                            "ts_ms": self._last_mode_change_ts_ms,
                        }
                    )
                    _logger.info(
                        "[Monitor] execution_mode 切换: %s -> %s (reason=%s)",
                        prev_mode,
                        mode,
                        reason,
                    )
                    self._record_trace("MONITOR", f"执行模式切换: {prev_mode} -> {mode} ({reason})")
                    self._save_persisted_config()

            persist_needed = False
            if "default_execution_mode" in patch and patch["default_execution_mode"] is not None:
                dm = str(patch["default_execution_mode"]).strip().lower()
                if dm not in VALID_EXECUTION_MODES:
                    raise ValueError(
                        f"default_execution_mode must be one of {VALID_EXECUTION_MODES}, got '{dm}'"
                    )
                self.config.default_execution_mode = dm
                persist_needed = True

            if "auto_switch_real_on_game" in patch and patch["auto_switch_real_on_game"] is not None:
                self.config.auto_switch_real_on_game = bool(patch["auto_switch_real_on_game"])
                persist_needed = True

            if "click_delivery_mode" in patch and patch["click_delivery_mode"] is not None:
                cdm = str(patch["click_delivery_mode"]).strip().lower()
                if cdm not in VALID_CLICK_DELIVERY_MODES:
                    raise ValueError(
                        f"click_delivery_mode must be one of {VALID_CLICK_DELIVERY_MODES}, got '{cdm}'"
                    )
                self.config.click_delivery_mode = cdm
                self._sync_executor_delivery_mode()
                persist_needed = True

            for dk in (
                "random_delay_enabled",
                "normal_delay_min_sec",
                "normal_delay_max_sec",
                "long_delay_min_sec",
                "long_delay_max_sec",
                "max_long_delays_per_round",
            ):
                if dk in patch and patch[dk] is not None:
                    if dk == "random_delay_enabled":
                        self.config.random_delay_enabled = bool(patch[dk])
                    elif dk == "max_long_delays_per_round":
                        self.config.max_long_delays_per_round = max(0, int(patch[dk]))
                    else:
                        setattr(self.config, dk, max(0.0, float(patch[dk])))
                    persist_needed = True
            self.delay_controller.normal_min_sec = float(self.config.normal_delay_min_sec)
            self.delay_controller.normal_max_sec = max(
                self.delay_controller.normal_min_sec, float(self.config.normal_delay_max_sec)
            )
            self.delay_controller.long_min_sec = float(self.config.long_delay_min_sec)
            self.delay_controller.long_max_sec = max(
                self.delay_controller.long_min_sec, float(self.config.long_delay_max_sec)
            )
            self.delay_controller.max_long_per_round = int(self.config.max_long_delays_per_round)

            if persist_needed:
                self._save_persisted_config()

            if "mortal_url" in patch and patch["mortal_url"] is not None:
                url = str(patch["mortal_url"]).strip()
                if not url:
                    raise ValueError("mortal_url cannot be empty")
                self.config.mortal_url = url
                rebuild_client = True

            if "mortal_timeout_sec" in patch and patch["mortal_timeout_sec"] is not None:
                timeout_val = float(patch["mortal_timeout_sec"])
                if timeout_val <= 0:
                    raise ValueError("mortal_timeout_sec must be > 0")
                self.config.mortal_timeout_sec = timeout_val
                rebuild_client = True

            cfg_persist = False
            if "auto_refocus_window" in patch and patch["auto_refocus_window"] is not None:
                self.config.auto_refocus_window = bool(patch["auto_refocus_window"])
                cfg_persist = True

            if "restore_focus_after_click" in patch and patch["restore_focus_after_click"] is not None:
                self.config.restore_focus_after_click = bool(patch["restore_focus_after_click"])
                cfg_persist = True

            if "fallback_to_click_queue" in patch and patch["fallback_to_click_queue"] is not None:
                self.config.fallback_to_click_queue = bool(patch["fallback_to_click_queue"])

            if "strategy" in patch and patch["strategy"] is not None:
                strategy_name = str(patch["strategy"]).strip()
                if strategy_name not in self.strategy_manager.list_strategies():
                    raise ValueError(f"Unknown strategy '{strategy_name}'")
                if strategy_name!=self.config.strategy: self.invalidate_recommendation()
                self.config.strategy = strategy_name
                self.strategy_manager.set_strategy(strategy_name)
                cfg_persist = True

            if "hero_seat" in patch and patch["hero_seat"] is not None:
                seat = int(patch["hero_seat"])
                if not (0 <= seat <= 3):
                    raise ValueError("hero_seat must be in 0..3")
                self.config.hero_seat = seat
                self.state_engine.hero_seat = seat

            if "record_training_data" in patch and patch["record_training_data"] is not None:
                self.config.record_training_data = bool(patch["record_training_data"])
                self.training_recorder.set_config(enabled=self.config.record_training_data)

            if "training_data_dir" in patch and patch["training_data_dir"] is not None:
                tdir = str(patch["training_data_dir"]).strip()
                if not tdir:
                    raise ValueError("training_data_dir cannot be empty")
                self.config.training_data_dir = tdir
                self.training_recorder.set_config(output_dir=tdir)

            if "real_click_settle_sec" in patch and patch["real_click_settle_sec"] is not None:
                self.config.real_click_settle_sec = max(0.0, float(patch["real_click_settle_sec"]))
                cfg_persist = True

            if "action_popup_settle_sec" in patch and patch["action_popup_settle_sec"] is not None:
                self.config.action_popup_settle_sec = max(0.0, float(patch["action_popup_settle_sec"]))
                cfg_persist = True

            if "new_round_settle_sec" in patch and patch["new_round_settle_sec"] is not None:
                self.config.new_round_settle_sec = max(0.0, float(patch["new_round_settle_sec"]))
                cfg_persist = True

            if "riichi_follow_delay_sec" in patch and patch["riichi_follow_delay_sec"] is not None:
                self.config.riichi_follow_delay_sec = max(0.0, float(patch["riichi_follow_delay_sec"]))
                cfg_persist = True

            if "click_verify_wait_sec" in patch and patch["click_verify_wait_sec"] is not None:
                self.config.click_verify_wait_sec = max(0.0, float(patch["click_verify_wait_sec"]))
                cfg_persist = True

            if "max_click_retries" in patch and patch["max_click_retries"] is not None:
                self.config.max_click_retries = max(1,min(8,int(patch["max_click_retries"])))
                cfg_persist = True

            if "afk_auto_recover" in patch and patch["afk_auto_recover"] is not None:
                self.config.afk_auto_recover = bool(patch["afk_auto_recover"])
                cfg_persist = True

            if "afk_stall_timeout_sec" in patch and patch["afk_stall_timeout_sec"] is not None:
                self.config.afk_stall_timeout_sec = max(2.0, float(patch["afk_stall_timeout_sec"]))
                cfg_persist = True

            if "real_click_redo_delay_sec" in patch and patch["real_click_redo_delay_sec"] is not None:
                self.config.real_click_redo_delay_sec = max(0.0, float(patch["real_click_redo_delay_sec"]))

            if "auto_next_tier" in patch and patch["auto_next_tier"] is not None:
                raw_tier = str(patch["auto_next_tier"]).strip().lower()
                alias_tier = {"auto": "auto_highest", "highest": "auto_highest"}.get(raw_tier, raw_tier)
                if alias_tier not in VALID_AUTO_NEXT_TIERS:
                    raise ValueError(f"auto_next_tier must be one of {VALID_AUTO_NEXT_TIERS}, got '{raw_tier}'")
                if alias_tier != self.config.auto_next_tier:
                    self._runtime_blocked_tiers.clear()
                self.config.auto_next_tier = alias_tier
                cfg_persist = True

            if "auto_next_players" in patch and patch["auto_next_players"] is not None:
                raw_pl = str(patch["auto_next_players"]).strip().lower()
                if raw_pl not in VALID_AUTO_NEXT_PLAYERS:
                    raise ValueError(f"auto_next_players must be one of {VALID_AUTO_NEXT_PLAYERS}, got '{raw_pl}'")
                if raw_pl != self.config.auto_next_players:
                    self._runtime_blocked_tiers.clear()
                self.config.auto_next_players = raw_pl
                cfg_persist = True

            if "auto_next_round_mode" in patch and patch["auto_next_round_mode"] is not None:
                raw_rm = str(patch["auto_next_round_mode"]).strip().lower()
                alias_rm = {"hanchan": "south", "half": "south", "半庄": "south", "tonpu": "east", "东风": "east"}.get(raw_rm, raw_rm)
                if alias_rm not in VALID_AUTO_NEXT_ROUND_MODES:
                    raise ValueError(
                        f"auto_next_round_mode must be 'south'(半庄/东南) or 'east'(东风), got '{raw_rm}'"
                    )
                self.config.auto_next_round_mode = alias_rm
                cfg_persist = True

            if "auto_next_max_games" in patch and patch["auto_next_max_games"] is not None:
                self.config.auto_next_max_games = max(0, int(patch["auto_next_max_games"]))
                cfg_persist = True

            if "auto_next_settle_wait_sec" in patch and patch["auto_next_settle_wait_sec"] is not None:
                self.config.auto_next_settle_wait_sec = max(0.0, float(patch["auto_next_settle_wait_sec"]))
                cfg_persist = True

            stop_auto_next_needed = False
            if "auto_next_enabled" in patch and patch["auto_next_enabled"] is not None:
                enabled_val = bool(patch["auto_next_enabled"])
                self.config.auto_next_enabled = enabled_val
                cfg_persist = True
                if not enabled_val:
                    stop_auto_next_needed = True

            self._refresh_tier_eligibility_snapshot()

            if cfg_persist:
                self._save_persisted_config()

            if rebuild_client:
                self.mortal_client.update_http_config(
                    base_url=self.config.mortal_url,
                    timeout_sec=float(self.config.mortal_timeout_sec),
                )

            if "live_model_id" in patch and patch["live_model_id"] is not None:
                self.mortal_client.set_live_model(str(patch["live_model_id"]))
                self.invalidate_recommendation()

            cfg_out = self.config.to_dict()

        if stop_auto_next_needed:
            self.abort_auto_next(reason="config_disabled", click_cancel=True)
        return cfg_out

    def set_execution_mode(self, mode: str, *, reason: str = "manual") -> Dict[str, Any]:
        with self._lock:
            prev = self.config.execution_mode
            if reason == "manual" and self._last_seen_game_hwnd:
                self._manual_override_hwnds.add(int(self._last_seen_game_hwnd))
            updated = self.update_config({"execution_mode": mode, "_reason": reason})
        if str(updated.get("execution_mode")) == "simulation":
            self.abort_auto_next(reason=f"execution_mode_{reason}", click_cancel=True)
        return {
            "ok": True,
            "previous_mode": prev,
            "execution_mode": updated["execution_mode"],
            "reason": reason,
            "config": updated,
        }

    def maybe_auto_switch_real_mode(
        self,
        win: Optional[Dict[str, Any]] = None,
        *,
        source: str = "window_detect",
    ) -> Dict[str, Any]:
        """Auto-switch execution_mode to 'real' when game window appears or launches."""
        info = enrich_window_info(win if win is not None else detect_game_window())
        executor = getattr(self.runtime, "real_executor", None)
        if executor is not None and hasattr(executor, "_record_window_size_if_changed"):
            try:
                executor._record_window_size_if_changed(info)
            except Exception:
                pass

        detected = bool(info.get("detected"))
        hwnd = int(info.get("hwnd") or 0) if detected and info.get("hwnd") else 0
        with self._lock:
            if not detected or not hwnd:
                if self._last_seen_game_hwnd is not None:
                    self._manual_override_hwnds.discard(self._last_seen_game_hwnd)
                    self._auto_switched_hwnds.discard(self._last_seen_game_hwnd)
                    self._last_seen_game_hwnd = None
                return {
                    "switched": False,
                    "game_detected": False,
                    "execution_mode": self.config.execution_mode,
                }

            self._last_seen_game_hwnd = hwnd
            if not self.config.auto_switch_real_on_game:
                return {
                    "switched": False,
                    "game_detected": True,
                    "hwnd": hwnd,
                    "execution_mode": self.config.execution_mode,
                    "reason": "auto_switch_disabled",
                }
            if hwnd in self._auto_switched_hwnds or hwnd in self._manual_override_hwnds:
                return {
                    "switched": False,
                    "game_detected": True,
                    "hwnd": hwnd,
                    "execution_mode": self.config.execution_mode,
                }
            self._auto_switched_hwnds.add(hwnd)
            if self.config.execution_mode == "real":
                return {
                    "switched": False,
                    "game_detected": True,
                    "hwnd": hwnd,
                    "execution_mode": "real",
                }

            prev = self.config.execution_mode
            self._stats["auto_real_switches"] += 1
            reason = f"auto:{source}:hwnd={hwnd}"
            self.update_config({"execution_mode": "real", "_reason": reason})
            _logger.info(
                "[Monitor] 检测到游戏窗口 (hwnd=%s, %sx%s, title=%s)，自动切换 execution_mode: %s -> real",
                hwnd,
                info.get("width"),
                info.get("height"),
                info.get("title"),
                prev,
            )
            return {
                "switched": True,
                "previous_mode": prev,
                "execution_mode": "real",
                "game_detected": True,
                "hwnd": hwnd,
                "source": source,
            }

    def start_game_watcher(self, interval_sec: float = 1.5) -> None:
        self._ensure_exec_worker_started()
        if self._watcher_thread is not None and self._watcher_thread.is_alive():
            return
        self._watcher_stop.clear()
        poll_s = max(0.5, float(interval_sec))

        def _loop() -> None:
            while not self._watcher_stop.is_set():
                try:
                    res = self.maybe_auto_switch_real_mode(source="watcher")
                    if res.get("switched") and getattr(self.runtime, "event_bus", None) is not None:
                        _logger.info("Monitor auto-switched to real via watcher: %s", res)
                except Exception:
                    pass
                try:
                    self._check_transport()
                    if not self._relay_lost and not self._game_closed:
                        self._check_afk_stall_watchdog()
                    elif (
                        self._game_closed
                        and self.config.auto_next_enabled
                        and self.config.execution_mode == "real"
                        and not self._auto_next_state.get("active")
                        and not (self._auto_next_thread is not None and self._auto_next_thread.is_alive())
                        and self._auto_next_state.get("phase") not in ("aborted", "max_games_reached", "matched_starting", "in_game")
                        and (time.time() * 1000.0 - float(self._auto_next_state.get("updated_at_ms") or 0)) >= 12000.0
                    ):
                        self.start_auto_next_sequence(trigger="watcher_resume", async_run=True, require_enabled=True)
                except Exception:
                    _logger.exception("Monitor watchdog failed")
                self._watcher_stop.wait(poll_s)

        self._watcher_thread = threading.Thread(
            target=_loop,
            name="monitor-game-watcher",
            daemon=True,
        )
        self._watcher_thread.start()

    def _heartbeat(self, active, pid=None):
        if isinstance(pid,int) and pid>0 and pid!=self._managed_pid:
            from backend.control_panel import _service_py_procs
            self._managed_pid=pid if any(proc.pid==pid and "--no-exec-bridge" in
                (proc.info.get("cmdline") or []) for proc in _service_py_procs(False)) else None
        with self._lock:
            self._relay_seen = time.monotonic()
            force_req = bool(getattr(self, "_force_resync_requested", False))
            if not active:
                # Never leave a pre-match force_resync armed into the next match's opening turn!
                if force_req:
                    self._force_resync_requested = False
                force_req = False
            need = bool(active and (force_req or self._relay_lost or self._game_closed or not self.state_engine.game_started))
            if force_req and need:
                self._force_resync_requested = False
            if self._relay_lost and not active and not self._game_closed:
                # 中继已经正常发来大厅心跳（当前不在对局中），立即解除 _relay_lost 锁死，避免下一局所有点击被 0ms 取消
                self._relay_lost = False
                self._relay_next = 0.0
                self._relay_retries = 0
                self._relay_phase = "idle"
                return {"ok":True,"need_resync":False}
            if not need:
                self._relay_next=0.
                self._relay_lost = False
                self._relay_retries = 0
                self._relay_phase = "online" if active else "idle"
            return {"ok":True,"need_resync":need}

    def _check_transport(self):
        now=time.monotonic()
        with self._lock:
            if self._game_closed or not self.state_engine.kyoku_active or self._relay_seen is None:
                return
            if now-self._relay_seen < 8 or now<self._relay_next:
                return
            first=not self._relay_lost
            self._relay_lost=True
            self._relay_phase="reconnecting"
            self._relay_next=now+min(30,3*2**min(4,self._relay_retries))
            self._relay_retries+=1
            if first:
                self._action_epoch+=1
                self._latest_operation_list=[]
                self._pending_hero_prompt_since=None
                self._last_decision=self._last_decision_summary=None
                self._verify_cond.notify_all()
        if first:
            _logger.warning("Telemetry heartbeat expired, invalidated pending actions")
            frame=getattr(self.runtime.real_executor,"_last_client_frame",None)
            if frame is not None:
                try:
                    path=Path(__file__).resolve().parent.parent/"logs"/"disconnect_snapshot.png"
                    path.parent.mkdir(exist_ok=True)
                    Image.fromarray(frame).save(path)
                except Exception:
                    _logger.exception("Could not save last frame")
        # A local relay may have no TCP listener. Only a fresh heartbeat proves recovery.
        if self._managed_pid and self._relay_retries<=3 and self.config.execution_mode=="real":
            from backend.control_panel import recover_relay_if_missing
            if not self._watcher_stop.is_set() and not self._game_closed and recover_relay_if_missing():
                _logger.warning("Restarted missing local relay, awaiting game sync")
        self.runtime.connect_majsoul()

    def stop_game_watcher(self) -> None:
        self._watcher_stop.set()
        t = self._watcher_thread
        if t is not None and t.is_alive():
            t.join(timeout=1.5)
        self._watcher_thread = None
        self._exec_stop.set()
        with self._exec_cond:
            self._exec_queue.clear()
            self._exec_cond.notify_all()
        with self._verify_cond:
            self._verify_cond.notify_all()
        et = self._exec_thread
        if et is not None and et.is_alive():
            et.join(timeout=1.5)
        self._exec_thread = None
        self._auto_next_cancel.set()
        self._auto_next_wake_event.set()
        at = self._auto_next_thread
        if at is not None and at.is_alive():
            at.join(timeout=1.5)
        self._auto_next_thread = None

    def _ensure_exec_worker_started(self) -> None:
        if self._exec_stop.is_set():
            self._exec_stop.clear()
        with self._lock:
            if self._exec_thread is not None and self._exec_thread.is_alive():
                return
            self._exec_thread = threading.Thread(
                target=self._exec_worker_loop,
                name="monitor-real-executor",
                daemon=True,
            )
            self._exec_thread.start()

    def _exec_worker_loop(self) -> None:
        while not self._exec_stop.is_set():
            task: Optional[Dict[str, Any]] = None
            with self._exec_cond:
                while not self._exec_queue and not self._exec_stop.is_set():
                    self._exec_cond.wait(timeout=0.5)
                if self._exec_stop.is_set():
                    break
                if self._exec_queue:
                    task = self._exec_queue.popleft()
            if task is None:
                continue
            try:
                expected_epoch = int(task["expected_epoch"])
                with self._lock:
                    if expected_epoch != self._action_epoch or self.config.execution_mode != "real":
                        if task.get("hand")==MonitorController._hand_key(self) and not task.get("force_queue"):
                            MonitorController._input_failure(self, "expired_in_queue")
                        task.get("summary",{}).update(status="superseded",ok=False,verified=False)
                        continue
                    self._exec_in_flight_epoch = expected_epoch
                try:
                    outcome=self._execute_real_actions(
                        task["actions"],
                        force_queue=bool(task.get("force_queue", False)),
                        expected_epoch=expected_epoch,
                        verify_click=True,
                    )
                finally:
                    with self._lock:
                        if getattr(self, "_exec_in_flight_epoch", None) == expected_epoch:
                            self._exec_in_flight_epoch = None
                with self._lock:
                    summary=task.get("summary",{})
                    summary.update(outcome)
                    summary["status"]=("observed" if outcome.get("observed") else "confirmed" if outcome.get("verified") else
                        "cancelled" if outcome.get("cancelled") else "skipped" if outcome.get("skipped") else
                        "rejected" if not outcome.get("executed") else "unconfirmed")
                    summary["ok"]=bool(outcome.get("verified"))
                if task["actions"] and self._classify_claim_action(task["actions"][0].get("action")) and outcome.get("executed"):
                    with self._lock:
                        self._stats["claim_clicks_succeeded" if outcome.get("verified") else "claim_clicks_failed"]+=1
            except Exception as exc:
                task.get("summary",{}).update(status="error",ok=False,verified=False,error=str(exc))
                _logger.warning("Monitor async click worker error: %s", exc)

    def _check_afk_stall_watchdog(self) -> None:
        if not self.config.afk_auto_recover or self.config.execution_mode != "real":
            return
        now = time.time()
        with self._lock:
            if not self.state_engine.kyoku_active or self._sync_pending or self._recovering_epoch==self._action_epoch:
                return
            cur_epoch = self._action_epoch
            in_flight = (getattr(self, "_exec_in_flight_epoch", None) == cur_epoch) or bool(self._exec_queue)
            if in_flight:
                return
            verified_epoch = self._client_op_verified_epoch
            hero_seat = int(self.state_engine.hero_seat)
            hero_hand = list(self.state_engine.hands[hero_seat]) if 0 <= hero_seat < 4 else []
            has_live_hand_turn = (len(hero_hand) % 3 == 2) and ("?" not in hero_hand)
            has_live_ops = bool(self._latest_operation_list)
            # Re-arm watchdog if hero still holds an actionable 14-tile hand or live prompt after a resync/supersede
            if (
                verified_epoch < cur_epoch
                and (has_live_hand_turn or has_live_ops)
                and (self._pending_hero_prompt_since is None or self._awaiting_hero_epoch != cur_epoch)
            ):
                self._awaiting_hero_epoch = cur_epoch
                self._pending_hero_prompt_since = now
            pending_since = self._pending_hero_prompt_since
            awaiting_epoch = self._awaiting_hero_epoch
            last_rec = self._last_afk_recover_ts
            delay_until = float(self._intentional_delay_until or 0.0)
            stall_limit = float(self.config.afk_stall_timeout_sec or 8.5)
            match_age = now - float(getattr(self, "_last_match_start_ts", 0.0) or 0.0)
            is_opening_window = 0.0 <= match_age <= 25.0 and has_live_hand_turn
            eff_limit = min(stall_limit, 3.2) if is_opening_window else stall_limit
        if delay_until > 0.0 and now < (delay_until + 1.5):
            return
        if (
            pending_since is not None
            and awaiting_epoch == cur_epoch
            and verified_epoch < awaiting_epoch
            and (now - pending_since) >= eff_limit
            and (now - last_rec) >= (2.8 if is_opening_window else max(4.0, stall_limit * 0.75))
        ):
            reason = "opening_turn_recovery" if is_opening_window else "turn_stall_watchdog"
            self._record_trace(
                "RECOVERY",
                f"检测到操作停滞 {now - pending_since:.1f}s ({reason})，自动接手重决策并恢复出牌",
            )
            self.recover_from_afk_or_error(
                reason=reason,
                click_dialog=not is_opening_window,
                redecide=True,
            )

    def recover_from_afk_or_error(
        self,
        *,
        reason: str = "manual_recovery",
        click_dialog: bool = True,
        redecide: bool = True,
        force_queue: bool = False,
    ) -> Dict[str, Any]:
        """Recover from AFK / idle-timeout / connection hiccup by clicking '是/确定' and resuming play."""
        now = time.time()
        with self._lock:
            if click_dialog and now-self._last_afk_recover_ts<2.0:
                return dict(ok=False,reason="recovery_cooldown",dialog_clicks=[],redecided=False,redecide=None)
            self._last_afk_recover_ts = now
            self._stats["afk_recoveries"] += 1
            self._pending_hero_prompt_since = now

        self._record_anomaly(
            "afk_recovery",
            "warning",
            f"触发自动纠错恢复 ({reason})：尝试点击确认'是'并接回对局控制",
            active=False,
            details={"reason": reason, "click_dialog": click_dialog},
        )
        # Keep the original error until a successful action.
        self._clear_anomaly("window_unfocused")

        win = enrich_window_info(detect_game_window())
        dialog_clicks: List[Dict[str, Any]] = []
        if click_dialog and (self.config.execution_mode == "real" or force_queue) and (win.get("detected") or force_queue):
            bg_mode = "send_input" if self.config.auto_refocus_window else self._effective_bg_mode()
            if not force_queue and self.config.auto_refocus_window and win.get("detected"):
                ensure_game_window_focused(win, auto_refocus=True)
            executor=self.runtime.real_executor
            try:
                ok=bool(executor.send_action(dict(action="afk_yes",zone="dialog",button="afk_yes",
                        background_mode=bg_mode,force_queue=bool(force_queue))))
                closed=ok and not force_queue and executor._return_dialog_closed()
                result=getattr(executor,"_last_send_result",None) or {}
                status="CONFIRMED" if closed else ("UNKNOWN" if ok or result.get("status")=="UNKNOWN" else "FAIL")
                dialog_clicks.append(dict(button="afk_yes",ok=ok,closed=closed,status=status))
            except Exception as exc:
                dialog_clicks.append(dict(button="afk_yes",ok=False,error=str(exc)))
            # A new prompt must supply the next decision after recovery.
        if click_dialog:
            if not dialog_clicks:
                return dict(ok=False,status="UNKNOWN",reason="window_unavailable",
                            dialog_clicks=[],redecided=False,redecide=None)
            return dict(ok=bool(dialog_clicks[-1].get("closed")),reason=reason,
                        status=dialog_clicks[-1].get("status","FAIL"),dialog_clicks=dialog_clicks,redecided=False,redecide=None)
        redecide_out: Optional[Dict[str, Any]] = None
        if redecide and self.state_engine.kyoku_active and self.config.execution_mode == "real":
            hero_seat = int(self.state_engine.hero_seat)
            with self._lock:
                has_ops = bool(self._latest_operation_list)
                last_ev = dict(self.state_engine.last_event) if isinstance(self.state_engine.last_event, dict) else None
                pending_self_turn = bool(
                    last_ev
                    and (
                        (last_ev.get("type") == "tsumo" and int(last_ev.get("actor", -1)) == hero_seat)
                        or (last_ev.get("type") in ("chi", "pon") and int(last_ev.get("actor", -1)) == hero_seat)
                    )
                )
            if (has_ops or pending_self_turn) and "?" not in self.state_engine.hands[hero_seat]:
                if not force_queue:
                    MonitorController._input_failure(self, "afk_redecision")
                try:
                    redecide_out = self.decide_now(execute=True, force_queue=force_queue)
                except Exception as exc:
                    _logger.warning("Recovery redecide failed: %s", exc)

        return {
            "ok": True,
            "reason": reason,
            "dialog_clicks": dialog_clicks,
            "redecided": redecide_out is not None and bool(redecide_out.get("ok")),
            "redecide": redecide_out,
        }

    def reset_session(self, hero_seat: Optional[int] = None, is_3p: Optional[bool] = None) -> None:
        with self._lock:
            self.training_recorder.flush_pending(
                state_engine=self.state_engine,
                reason="session_reset",
            )
            seat = self.config.hero_seat if hero_seat is None else int(hero_seat)
            self.state_engine.reset_game(
                hero_seat=seat,
                is_3p=bool(self.runtime.majsoul_bridge.is_3p if is_3p is None else is_3p),
            )
            self._latest_operation_list = []
            self._round_identity = None
            self._followup_stage=None
            self._action_epoch+=1
            self._last_decision_summary=None
            self._pending_hero_prompt_since=None
            self._verify_cond.notify_all()
            self._feedback_events.append((time.monotonic(),self._action_epoch,dict(type="session_reset")))
            self._latest_decision_analysis = {}
            self._latest_risk_analysis = {}
            self._last_decision = None

    def _collect_visible_tiles(self) -> List[str]:
        visible: List[str] = []
        for pile in self.state_engine.discards:
            visible.extend(pile)
        visible.extend(self.state_engine.dora_markers)
        for mlist in self.state_engine.melds:
            for m in mlist:
                if hasattr(m, "pai"):
                    pai = getattr(m, "pai", None)
                    if pai and pai != "?":
                        visible.append(pai)
                    for t in getattr(m, "consumed", None) or ():
                        if t and t != "?":
                            visible.append(t)
                elif isinstance(m, (list, tuple)):
                    visible.extend(t for t in m if t and t != "?")
        return visible

    def _publish_hud(
        self,
        event_type: str,
        *,
        mjai_msg: Optional[Dict[str, Any]] = None,
        decision: Optional[DecisionResult] = None,
        expected_epoch=None,
    ) -> None:
        epoch=self._action_epoch if expected_epoch is None else expected_epoch
        hero_seat = self.state_engine.hero_seat
        try:
            eff = compute_hand_efficiency_metrics(
                hand_tiles=self.state_engine.hands[hero_seat],
                tsumohai=self.state_engine.tsumohai[hero_seat],
                visible_tiles=self._collect_visible_tiles(),
                melds_count=len(self.state_engine.melds[hero_seat]),
            )
        except Exception:
            eff = {"shanten": 0, "current_ukeire": 0, "effective_tiles": [], "by_discard": {}}

        with self._lock:
            if epoch!=self._action_epoch: return
            if decision is not None:
                self._last_decision = decision
                self._latest_decision_analysis = _hud_analysis(decision)
                self._latest_risk_analysis = dict(decision.risk_analysis)
            else:
                self._latest_decision_analysis={}
                self._latest_risk_analysis={}
            dec_an = dict(self._latest_decision_analysis)
            risk_an = dict(self._latest_risk_analysis)

        if not risk_an:
            risk_an = {
                "shanten": eff.get("shanten", 0),
                "effective_ukeire": {
                    "count": eff.get("current_ukeire", 0),
                    "tiles": eff.get("effective_tiles", []),
                    "by_discard": eff.get("by_discard", {}),
                },
                "safe_tiles": [],
                "defense_ranking": [],
                "tenpai_by_seat": {},
                "max_opponent_tenpai": 0.0,
                "table_danger_level": 0.0,
            }
        else:
            risk_an["shanten"] = eff.get("shanten", risk_an.get("shanten", 0))
            risk_an["effective_ukeire"] = {
                "count": eff.get("current_ukeire", 0),
                "tiles": eff.get("effective_tiles", []),
                "by_discard": eff.get("by_discard", {}),
            }

        snap = self.state_engine.get_snapshot()
        payload = {
            "event": event_type,
            "decision_epoch":epoch,
            "mjai_event": dict(mjai_msg) if isinstance(mjai_msg, dict) else None,
            "table": snap,
            "decision_analysis": dec_an,
            "risk_analysis": risk_an,
            "ts_ms": int(time.time() * 1000),
        }
        try:
            self.runtime.ingest_live_hud(payload)
            notify_fn = getattr(self.runtime, "notify_hud_push", None)
            if callable(notify_fn):
                notify_fn(f"hud_{event_type}")
        except Exception:
            pass

    @staticmethod
    def _is_timeout_exception(exc: Exception, elapsed_sec: float, timeout_sec: float) -> bool:
        if isinstance(exc, (requests.Timeout, TimeoutError)):
            return True
        msg = str(exc).lower()
        if "timeout" in msg or "timed out" in msg or "read timed out" in msg:
            return True
        return elapsed_sec >= max(0.05, timeout_sec * 0.95)

    def _resolve_reach(self,seat,events,ops,decision,t0,timeout):
        """Only the caller owns the decision. Late worker results never dispatch."""
        import math
        from mhm.convert import MS_TILE_2_MJAI_TILE
        from backend.training_recorder import _compute_shanten
        state=self.state_engine
        hand=list(state.hands[seat])
        draw=state.tsumohai[seat]
        melds=len(state.melds[seat])
        held=hand+([draw] if len(hand)%3==1 and draw and draw!="?" else [])
        if len(held)!=14-3*melds or "?" in held:
            return None,"incomplete_hand",[]
        reach=[op for op in ops if isinstance(op,dict) and str(op.get("type"))=="7"]
        if ops and not reach: return None,"missing_reach_operation",[]
        def normalize(tile):
            return MS_TILE_2_MJAI_TILE.get(tile,tile)
        options=[]
        for op in reach:
            values=op.get("combination") or []
            if isinstance(values,str): values=[values]
            for value in values:
                options.extend(normalize(t.strip()) for t in str(value).split("|") if t.strip())
        legal=[]
        for tile in dict.fromkeys(options or held):
            if tile not in held: continue
            distance=_compute_shanten(hand,draw,melds,drop_tile=tile)
            if distance==0 or (distance is None and options): legal.append(tile)
        if not legal: return None,"no_legal_reach_discard",[]
        if len(legal)==1: return legal[0],"single_choice",legal
        def tile_of(name):
            parts=str(name).split(":")
            if len(parts)>=2 and parts[0] in ("discard","dahai"):
                return normalize(parts[1].strip())
        def ranked(candidates):
            scores=[]
            for c in candidates:
                tile=tile_of(c.action)
                score=float(c.adjusted_score if decision.strategy_name!="mortal_raw" else c.q_raw)
                if tile in legal and math.isfinite(score): scores.append((score,tile))
            return max(scores,key=lambda pair:pair[0])[1] if scores else None
        fallback=ranked(decision.action_candidates)
        budget=min(.42,timeout,1.65-(time.perf_counter()-t0))
        cause="budget" if budget<=0 else "busy"
        if budget>0 and self._reach_inflight.acquire(blocking=False):
            ready=threading.Event()
            result=[]
            engine=self.mortal_client
            follow=list(events)+[json.dumps(dict(type="reach",actor=seat),separators=(",",":"))]
            def query():
                try:
                    result.append(engine.evaluate(seat=seat,events=follow,at_kan_select=False,timeout=budget))
                except Exception as exc:
                    result.append(exc)
                finally:
                    self._reach_inflight.release()
                    ready.set()
            try:
                threading.Thread(target=query,name="riichi-select",daemon=True).start()
            except RuntimeError:
                self._reach_inflight.release()
                cause="worker_unavailable"
            else:
                cause="timeout"
                if ready.wait(budget):
                    response=result[0]
                    if isinstance(response,Exception):
                        cause=type(response).__name__
                    else:
                        try:
                            # A reach declaration has already been appended. Only discard
                            # candidates belong in this stage, never re-use the reach menu.
                            next_dec=self.decision_engine.decide(response,hand_tiles=hand,
                                last_event=dict(type="reach",actor=seat),operation_list=[dict(type=1)],
                                seat=seat,tsumohai=draw,visible_tiles=self._collect_visible_tiles(),
                                melds_count=melds)
                            selected=tile_of(next_dec.best_action)
                            if selected in legal: return selected,"reach_model",legal
                            cause="invalid_"+str(next_dec.best_action)[:24]
                            if selected is not None:
                                tile=ranked(next_dec.action_candidates)
                                if tile: return tile,"reach_filtered",legal
                        except Exception as exc:
                            cause=type(exc).__name__
        return (fallback,"first_scores_"+cause,legal) if fallback else (None,"no_scored_choice_"+cause,legal)

    def _query_mortal_with_decision(
        self,
        mjai_msg: Dict[str, Any],
        operation_list: Sequence[Dict[str, Any]],
    ) -> Tuple[Optional[DecisionResult], Optional[str], float]:
        players_now = 3 if self.state_engine.is_3p else 4
        if not self.mortal_client.supports_players(players_now):
            self._stats["decisions_skipped"] += 1
            return None, None, 0.0

        hero_seat = self.state_engine.hero_seat
        events = self.state_engine.get_mortal_events()
        timeout_sec = float(self.config.mortal_timeout_sec)
        t0 = time.perf_counter()
        try:
            resp = self.mortal_client.evaluate(
                seat=hero_seat,
                events=events,
                at_kan_select=self.state_engine.at_kan_select,
                timeout=timeout_sec,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            elapsed_sec = elapsed_ms / 1000.0
            if self._is_timeout_exception(exc, elapsed_sec, timeout_sec):
                with self._lock:
                    self._stats["mortal_timeouts"] += 1
                    self._stats["decisions_skipped"] += 1
                self._record_anomaly(
                    "mortal_timeout",
                    "warning",
                    f"Mortal 超时 ({elapsed_ms:.0f}ms / {timeout_sec:.1f}s)，已跳过决策",
                    active=True,
                    details={"elapsed_ms": round(elapsed_ms, 2), "timeout_sec": timeout_sec, "error": str(exc)},
                )
            else:
                with self._lock:
                    self._stats["mortal_errors"] += 1
                    self._stats["decisions_skipped"] += 1
                self._record_anomaly(
                    "mortal_error",
                    "error",
                    f"Mortal 推理失败: {exc}",
                    active=True,
                    details={"elapsed_ms": round(elapsed_ms, 2), "error": str(exc)},
                )
            return None, None, elapsed_ms

        if (elapsed_ms / 1000.0) > timeout_sec:
            with self._lock:
                self._stats["mortal_timeouts"] += 1
                self._stats["decisions_skipped"] += 1
            self._record_anomaly(
                "mortal_timeout",
                "warning",
                f"Mortal 响应耗时 {elapsed_ms:.0f}ms 超过阈值 {timeout_sec:.1f}s，已跳过执行",
                active=True,
                details={"elapsed_ms": round(elapsed_ms, 2), "timeout_sec": timeout_sec},
            )
            return None, None, elapsed_ms

        self._clear_anomaly("mortal_timeout")
        self._clear_anomaly("mortal_error")

        decision = self.decision_engine.decide(
            resp,
            hand_tiles=self.state_engine.hands[hero_seat],
            last_event=self.state_engine.last_event,
            operation_list=list(operation_list),
            seat=hero_seat,
            tsumohai=self.state_engine.tsumohai[hero_seat],
            visible_tiles=self._collect_visible_tiles(),
            melds_count=len(self.state_engine.melds[hero_seat]),
        )

        riichi_discard_tile: Optional[str] = None
        if decision.best_action in ("riichi","reach"):
            riichi_discard_tile,source,allowed=self._resolve_reach(
                hero_seat,events,operation_list,decision,t0,timeout_sec)
            elapsed_ms=(time.perf_counter()-t0)*1000.
            self._publish_input_result("riichi","planning",
                f"{source}:tile={riichi_discard_tile}:legal={','.join(allowed)}:ms={round(elapsed_ms)}")
        elif decision.best_action == "kan":
            kan_ops = [op for op in operation_list if isinstance(op, dict) and op.get("type") in (4, 5, 6)]
            total_kan_combos = sum(len(op.get("combination") or []) for op in kan_ops)
            has_both_4_6 = any(op.get("type") == 4 for op in kan_ops) and any(op.get("type") == 6 for op in kan_ops)
            if total_kan_combos > 1 or has_both_4_6:
                # The initial generic decision may carry the builder's default first entry.
                chosen_tile=None
                try:
                    resp_kan = self.mortal_client.evaluate(
                        seat=hero_seat,
                        events=events,
                        at_kan_select=True,
                        timeout=timeout_sec,
                    )
                    kan_act = str(resp_kan.best_action or "")
                    if kan_act.startswith("discard:"):
                        chosen_tile = kan_act.split(":", 1)[1].strip()
                        decision.call_tile = build_call_tile_info(
                            action="kan",
                            hand_tiles=self.state_engine.hands[hero_seat],
                            last_event=self.state_engine.last_event,
                            operation_list=list(operation_list),
                            seat=hero_seat,
                            explicit_consumed=[chosen_tile],
                        )
                except Exception as exc:
                    _logger.warning("Monitor at_kan_select evaluate failed: %s", exc)
                    chosen_tile=None
                call=decision.call_tile or {}
                candidates=call.get("candidates") or []
                matches=[c for c in candidates if chosen_tile and
                         {t.rstrip("r") for t in c.get("hand_tiles",[])}=={chosen_tile.rstrip("r")}]
                exact=[c for c in matches if chosen_tile in c.get("hand_tiles",[])]
                if exact: matches=exact
                if len(matches)!=1:
                    self._publish_input_result("kan","skipped","ambiguous_kan_selection")
                    return None,None,elapsed_ms
                selected=matches[0]
                call.update(candidate_index=selected["candidate_index"],
                            type={4:"ankan",5:"daiminkan",6:"kakan"}[selected["op_type"]],
                            hand_tiles=list(selected["hand_tiles"]))

        return decision, riichi_discard_tile, elapsed_ms

    def _build_action_payloads(
        self,
        decision: DecisionResult,
        *,
        riichi_discard_tile: Optional[str],
        operation_list: Sequence[Dict[str, Any]],
        force_queue: bool,
    ) -> List[Dict[str, Any]]:
        hero_seat = self.state_engine.hero_seat
        hand_tiles = list(self.state_engine.hands[hero_seat])
        tsumohai = self.state_engine.tsumohai[hero_seat]
        ops = list(operation_list)
        is_new_round_turn = bool(
            self.state_engine.kyoku_active
            and hero_seat == self.state_engine.oya
            and not self.state_engine.discards[hero_seat]
            and not self.state_engine.melds[hero_seat]
        )

        def _base(act: str, pai: Optional[str] = None) -> Dict[str, Any]:
            is_open_hand = not self.state_engine.discards[hero_seat] and not self.state_engine.melds[hero_seat]
            recent_match_start = (
                self._match_started_at > 0.0
                and (time.monotonic() - self._match_started_at) <= 20.0
            )
            p: Dict[str, Any] = {
                "action": act,
                "seat": hero_seat,
                "hand_tiles": hand_tiles,
                "tsumohai": tsumohai,
                "operation_list": ops,
                "force_queue": bool(force_queue),
                "is_new_round": is_new_round_turn,
                "_opening": is_open_hand,
                "_match_opening": bool((is_new_round_turn or is_open_hand) and recent_match_start),
            }
            if isinstance(self.state_engine.last_event, dict):
                p["last_event"] = dict(self.state_engine.last_event)
            if pai:
                p["pai"] = pai
            if decision.call_tile is not None:
                p["call_tile"] = dict(decision.call_tile)
            return p

        best = decision.best_action
        actions: List[Dict[str, Any]] = []
        if best in ("riichi","reach"):
            if not riichi_discard_tile:
                _logger.warning("Missing riichi discard, withholding incomplete action")
                self._publish_input_result("riichi","skipped","missing_follow_discard")
                return []
            actions.append(_base("riichi"))
            if riichi_discard_tile:
                actions.append(_base(f"discard:{riichi_discard_tile}", pai=riichi_discard_tile))
        else:
            actions.append(_base(best))
        return actions

    def _cancel_redo_timer(self) -> None:
        with self._lock:
            self._redo_seq += 1
            t = self._redo_timer
            self._redo_timer = None
        if t is not None:
            try:
                t.cancel()
            except Exception:
                pass

    def _schedule_redo_confirmation(
        self,
        actions: Sequence[Dict[str, Any]],
        *,
        expected_kyoku: int,
        expected_events_count: int,
    ) -> None:
        delay = float(self.config.real_click_redo_delay_sec or 0.0)
        if delay <= 0 or not actions:
            return
        last_act = dict(actions[-1])
        act_name = str(last_act.get("action") or "")
        if act_name == "pass":
            return

        with self._lock:
            if self._redo_timer is not None:
                try:
                    self._redo_timer.cancel()
                except Exception:
                    pass
            self._redo_seq += 1
            seq = self._redo_seq

            def _fire_redo() -> None:
                with self._lock:
                    if seq != self._redo_seq or self.config.execution_mode != "real":
                        return
                    if not self.state_engine.kyoku_active:
                        return
                    if int(self.state_engine.kyoku_count) != int(expected_kyoku):
                        return
                    # Skip redo if table already received hero's action or subsequent events
                    if int(self.state_engine.total_events_processed) > int(expected_events_count):
                        return
                    self._stats["redo_clicks"] += 1
                try:
                    self.runtime.real_executor.send_action(last_act)
                    self._record_trace("MONITOR", f"[REDO] 确认重击 {act_name}")
                except Exception as exc:
                    _logger.warning("Monitor redo click failed: %s", exc)

            timer = threading.Timer(delay, _fire_redo)
            timer.daemon = True
            self._redo_timer = timer
            timer.start()

    def _is_epoch_active(self, expected_epoch: Optional[int]) -> bool:
        if expected_epoch is None:
            return True
        with self._lock:
            return (
                int(expected_epoch) == int(self._action_epoch)
                and self.config.execution_mode == "real"
                and not self._exec_stop.is_set()
                and not self._relay_lost and not self._game_closed and not self._sync_pending
            )

    def _cancellable_sleep(self, duration_sec: float, expected_epoch: Optional[int]) -> bool:
        """Sleep up to duration_sec, aborting immediately if action epoch advances or stopped."""
        wait_s = max(0.0, float(duration_sec))
        if wait_s <= 0.0:
            return self._is_epoch_active(expected_epoch)
        if expected_epoch is None:
            time.sleep(wait_s)
            return True
        deadline = time.monotonic() + wait_s
        with self._verify_cond:
            while True:
                if (
                    int(expected_epoch) != int(self._action_epoch)
                    or self.config.execution_mode != "real"
                    or self._exec_stop.is_set() or self._relay_lost or self._sync_pending or self._game_closed
                ):
                    return False
                timing = getattr(_input_guard, "timing", None)
                if (timing and timing.get("delaying") and not timing["prior_failure"]
                        and vars(self).get("_fast_hand") == timing["hand"]):
                    timing["interrupted"] = self._fast_reason
                    return True
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return True
                self._verify_cond.wait(timeout=min(0.1, rem))

    @staticmethod
    def _judge_action(action,events,hero):
        name=str(action.get("action") or action.get("type") or "").split(":")
        key=name[0].lower()
        if key=="kyushu_kyuhai":
            key="ryukyoku"
        if key.startswith("chi_"):
            key="chi"
        if key in ("cancel","none","skip"):
            key="pass"
        expected=action.get("pai") or (name[1] if len(name)>1 else None)
        call=action.get("call_tile") or {}
        if key=="kan":
            codes={"4":"ankan","5":"daiminkan","6":"kakan"}
            modes={codes[str(o["type"])] for o in action.get("operation_list") or [] if str(o.get("type")) in codes}
            if len(modes)==1: key=next(iter(modes))
            elif call.get("type") in codes.values(): key=call["type"]
        if key in ("kakan","ankan"):
            expected=(call.get("hand_tiles") or [expected])[0]
        if key in ("pon","chi","kan","daiminkan"):
            expected=(action.get("call_tile") or {}).get("table_tile") or expected
        claims={"chi","pon","ankan","kakan","daiminkan","kan","hora"}
        if key=="hora":
            modes={str(o.get("type")) for o in action.get("operation_list") or [] if isinstance(o,dict)} & {"8","9"}
            if len(modes)==1: key="ron" if "9" in modes else "tsumo"
        cancel=False
        declared=False
        events=list(events)
        for i,e in enumerate(events):
            if e.get("type") in ("start_game","start_kyoku","session_reset"):
                events=events[:i]
                break
        for ev in events:
            typ=ev.get("type")
            me=ev.get("actor")==hero
            if key=="ryukyoku" and typ=="ryukyoku":
                if ev.get("reason") in ("exhaustive","abortive_other"):
                    return "mismatch",ev["reason"]
                if ev.get("reason")!="kyushukyuhai" or ev.get("actor") is None:
                    return "unconfirmed","table_advanced_unknown_draw"
                return ("confirmed","kyushukyuhai") if me else ("mismatch","other_player_draw")
            if me and typ in ("reach","reach_accepted"):
                declared=True
                if key in ("riichi","reach") and not action.get("_follow_tile"):
                    return "confirmed",typ
                continue
            if typ=="cancel_request":
                cancel=True
                continue
            if typ in ("start_game","start_kyoku"):
                break
            if me and (typ in claims or typ=="dahai"):
                actual=ev.get("pai") or ev.get("taken") or (ev.get("consumed") or [None])[0]
                detail=f"{typ}:{actual}"
                if key in ("riichi","reach") and typ=="dahai":
                    if actual!=action.get("_follow_tile"):
                        return "mismatch",detail
                    if declared or any(e.get("actor")==hero and e.get("type") in ("reach","reach_accepted") for e in events):
                        return "confirmed","reach_and_"+detail
                    return "unconfirmed","discard_without_reach"
                if key=="pass":
                    return "mismatch",detail
                if typ=="hora" and key in ("ron","tsumo","zimo") and ev.get("target") is None:
                    return "unconfirmed","missing_win_target"
                if typ=="hora" and key in ("ron","tsumo","zimo") and ev.get("target") is not None:
                    if (key=="ron")== (ev["target"]==hero):
                        return "mismatch","wrong_win_type"
                selected=action.get("_selected_hand")
                if key in ("chi","pon") and typ==key and selected and ev.get("consumed"):
                    if sorted(selected)!=sorted(ev["consumed"]):
                        return "mismatch","wrong_consumed_tiles"
                if key=="chi" and name[0] in ("chi_low","chi_mid","chi_high") and actual and ev.get("consumed"):
                    ranks=sorted(int(t[0]) for t in [actual,*ev["consumed"]] if t and t[0].isdigit())
                    if len(ranks)==3 and ranks[("chi_low","chi_mid","chi_high").index(name[0])]!=int(actual[0]):
                        return "mismatch","wrong_chi_variant"
                correct=(key==typ or (key=="discard" and typ=="dahai") or
                         (key=="kan" and typ in ("ankan","kakan","daiminkan")) or
                         (key in ("tsumo","ron","zimo") and typ=="hora"))
                if not correct:
                    return "mismatch",detail
                if expected and actual is None:
                    return "unconfirmed","missing_tile"
                if key=="ankan" and expected and actual and expected.rstrip("r")==actual.rstrip("r"):
                    return "confirmed",detail
                if expected and expected!=actual:
                    return "mismatch",detail
                return "confirmed",detail
            if typ in ("tsumo","dahai","end_kyoku","ryukyoku","end_game") or typ in claims:
                if typ=="hora" and key in ("ron","hora") and not me:
                    continue  # multiple winners may be reported in separate events
                if key=="pass" and cancel:
                    return "confirmed","cancel_request_and_table_advanced"
                return "unconfirmed","table_advanced_without_matching_event"
        return "unconfirmed","cancel_pending" if cancel else "no_matching_event"

    def _outcome(self,action,epoch,since,timeout):
        deadline=time.monotonic()+timeout
        with self._verify_cond:
            while True:
                events=[ev for tick,seq,ev in self._feedback_events if tick>=since and seq>=epoch]
                status,reason=self._judge_action(action,events,int(self.state_engine.hero_seat))
                left=deadline-time.monotonic()
                if status=="unconfirmed" and any(e.get("type") in ("session_reset","start_game","start_kyoku") for e in events):
                    return "unconfirmed","context_closed"
                if status!="unconfirmed" or left<=0 or reason.startswith("table_advanced") or self.config.execution_mode!="real":
                    return status,reason
                self._verify_cond.wait(min(.10,left))

    def _publish_input_result(self,action,status,reason):
        result={"observed":"UNKNOWN","skipped":"SKIPPED","confirmed":"YES","rejected":"NO","mismatch":"NO","unconfirmed":"UNKNOWN"}.get(status,"PENDING")
        entry=dict(action=action,status=status,reason=reason,result=result,timestamp_ms=int(time.time()*1000),
                   attempt_id=getattr(_input_guard,"attempt_id",None),
                   mouse=list(getattr(_input_guard,"receipts",())))
        if status=="planning": entry.update(attempt_id=None,mouse=[])
        if status in ("retrying","rejected","unconfirmed","mismatch","skipped") and self.config.execution_mode=="real":
            MonitorController._input_failure(self, reason, getattr(_input_guard,"timing",None))
        with self._lock:
            if not hasattr(self,"_feedback_history"):
                self._feedback_history=deque(maxlen=20)
            self._feedback_history.append(entry)
        notify=getattr(getattr(self,"runtime",None),"notify_hud_push",None)
        if callable(notify) and status in ("observed","sent","confirmed","retrying","unconfirmed","mismatch","rejected","skipped"):
            try: notify("input_result")
            except Exception: _logger.debug("Feedback push unavailable",exc_info=True)
        self._record_trace("ACTION_RESULT",f"{action} {result} {status}: {reason}")
        try:
            path=Path(__file__).resolve().parent.parent/"logs"/"input_feedback.jsonl"
            path.parent.mkdir(exist_ok=True)
            with path.open("a",encoding="utf8") as out:
                out.write(json.dumps(entry,ensure_ascii=False)+"\n")
        except OSError:
            _logger.warning("Unable to save input feedback")

    def _send_with_recovery(self,executor,action,epoch,force_queue,attempt):
        # A physical press transfers ownership to the receipt checker.
        def current():
            return self._is_epoch_active(epoch) and self._client_op_verified_epoch<epoch
        recoverable=("Pre-press frame rejected: target moved or expired","ambiguous_row",
            "Another window covers the target","Pointer busy","Cursor moved:","Target lost foreground before mouse down","Tile unconfirmed:",
            "SendInput LEFTDOWN failed","Window moved","Window changed during hover",
            "Capture mismatch","Stale client geometry","client unavailable","hand_unverified",
            "Invalid hit geometry","Live verification unavailable:","riichi_prompt_still_open",
            "Visual verification rejected: choice_not_ready","Claim frame arrived after readiness deadline")
        if str(action.get("action")) in ("hora","ron","tsumo","zimo"):
            recoverable+=("Visual verification rejected: claim_missing_or_ambiguous",
                          "Visual verification rejected: chroma_conflict_tsumo",
                          "Visual verification rejected: chroma_conflict_ron")
        act_head = str(action.get("action") or "").split(":")[0].lower()
        if act_head in _PROMPT_KEYS or act_head in ("pass","none","skip"):
            recoverable+=tuple("Visual verification rejected: "+why for why in (
                "claim_missing_or_ambiguous","missing_or_duplicate_intent","stale_frame",
                "uncertain_glyph","flat_glyph","unreadable_glyph","empty_glyph","row_overlap"))
        prior_active=getattr(_input_guard,"active",None)
        started=time.monotonic()
        discard=act_head in ("discard","dahai")
        deadline=started+(12.0 if discard else 4.5)
        hard_stop=started+(15.0 if discard else 4.8)
        if "_prompt_deadline" in action:
            hard_stop=min(hard_stop,action["_prompt_deadline"])
            deadline=min(deadline,hard_stop)
        retries=0
        next_focus=0.
        try:
            while True:
                try:
                    if "_prompt_deadline" in action and time.monotonic()>=hard_stop:
                        raise RuntimeError("Prompt deadline exceeded")
                    return bool(executor.send_action(action))
                except RuntimeError as exc:
                    if (force_queue or epoch is None or _input_guard.press_time is not None
                            or _input_guard.receipts or not any(token in str(exc) for token in recoverable)
                            or not current() or time.monotonic()>=deadline):
                        raise
                    timing = getattr(_input_guard, "timing", None)
                    if timing:
                        MonitorController._input_failure(self, exc, timing)
                        if discard:
                            hard_stop = min(hard_stop, timing["retry_until"])
                            deadline = min(deadline, hard_stop)
                            action["_prompt_deadline"] = hard_stop
                        timing["prepress_retries"] = retries+1
                    with self._lock:
                        self._recovering_epoch=epoch
                    retries+=1
                    self._publish_input_result(action.get("action"),"rejected",f"prepress:{exc}")
                    self._publish_input_result(action.get("action"),"retrying",f"await_stable_window:{retries}:{exc}")
                    previous=None
                    stable=0
                    pointer=None
                    wait_release="Pointer busy" in str(exc)
                    idle_since=None
                    while time.monotonic()<deadline:
                        if not self._cancellable_sleep(.025,epoch) or not current():
                            raise RuntimeError("Recovery cancelled: turn changed or client operation received")
                        try:
                            if wait_release and os.name=="nt" and _free_pointer_position() is None:
                                if timing: timing["window"]="pointer_held"
                                continue
                            wait_release=False
                            window=detect_game_window()
                            hwnd=window.get("hwnd")
                            if timing:
                                timing["window"] = ("minimized" if window.get("minimized") else
                                    "unfocused" if window.get("is_foreground") is False else
                                    "visible" if hwnd or window.get("detected") else "missing")
                            if window.get("minimized") is True or window.get("is_foreground") is False:
                                geometry=None
                                # A passive geometry poll cannot recover a lost foreground.
                                # Only reuse the originally selected window, after pointer idle.
                                if (timing and self.config.auto_refocus_window and hwnd
                                        and hwnd==timing.get("game_hwnd") and window.get("detected")
                                        and not window.get("minimized") and action.get("background_mode")=="send_input"
                                        and timing.get("refocus_attempts",0)<3):
                                    pos=_free_pointer_position()
                                    now=time.monotonic()
                                    if pos is None or pos!=pointer:
                                        pointer=pos
                                        idle_since=now if pos is not None else None
                                    elif (idle_since is not None and now-idle_since>=.12 and next_focus<=now
                                          and now<deadline and current() and (not prior_active or prior_active())):
                                        timing["refocus_attempts"]=timing.get("refocus_attempts",0)+1
                                        next_focus=now+.4
                                        info=ensure_game_window_focused(window,auto_refocus=True)
                                        timing["refocused"]=bool(info.get("focused"))
                                        if info.get("refocused") and info.get("foreground_hwnd_before"):
                                            timing["return_hwnd"]=info["foreground_hwnd_before"]
                                        pointer=idle_since=None
                                        # Re-detect foreground and geometry on subsequent samples.
                            elif hwnd:
                                geometry=(hwnd,executor._client_snapshot(hwnd))
                            elif window.get("detected") and window.get("client_rect"):
                                geometry=tuple(window["client_rect"])
                            else:
                                geometry=None
                        except (RuntimeError,OSError):
                            if timing:
                                timing["window"]="snapshot_error"
                            geometry=None
                        if geometry is not None and previous is not None and geometry!=previous:
                            deadline=min(hard_stop,max(deadline,time.monotonic()+1.5))
                        stable=stable+1 if geometry is not None and geometry==previous else 1
                        previous=geometry
                        if stable>=3 and time.monotonic()<deadline:
                            break
                    else:
                        raise RuntimeError("Recovery expired waiting for stable client")
                    if not current() or (prior_active and not prior_active()): raise RuntimeError("Recovery superseded")
                    with self._lock:
                        self._stats["click_retries"]=self._stats.get("click_retries",0)+1
                    _input_guard.active=lambda: current() and (not prior_active or prior_active())
                    _input_guard.attempt_id=str(time.monotonic_ns())
        finally:
            if retries:
                with self._lock:
                    if self._recovering_epoch==epoch and not attempt:
                        self._recovering_epoch=None

    def _can_repeat_prompt(self, executor, action, epoch, since):
        def unchanged():
            with self._lock:
                return (self._is_epoch_active(epoch) and self._client_op_verified_epoch<epoch
                        and not any(t>=since for t,_,_ in self._feedback_events))
        try:
            return unchanged() and executor.unchanged_prompt(action) is True and unchanged()
        except Exception:
            _input_guard.probe_reason="capture_failed"
            _logger.debug("Post-click check unavailable",exc_info=True)
            return False

    def _recover_missing_receipt(self,executor,action,epoch,since):
        """Probe until a stable target, table receipt, cancellation or the original deadline."""
        deadline=action["_prompt_deadline"]
        probes=0
        reason="deadline"
        next_note=0.
        _input_guard.probe_frame=None
        name=action.get("action","")
        while time.monotonic()<deadline:
            with self._lock:
                events=[e for t,k,e in self._feedback_events if t>=since and k>=epoch]
                status,detail=MonitorController._judge_action(action,events,int(self.state_engine.hero_seat))
                if status!="unconfirmed" or detail!="no_matching_event": return status,detail
                if not self._is_epoch_active(epoch): return "unconfirmed","prompt_closed"
                requested=self._client_op_verified_epoch>=epoch or bool(events)
            if requested:
                # Never press again after a client request; allow time for the matching table event.
                reason="client_request_pending" if not events or all(e.get("type")=="client_operation" for e in events) else "event_pending"
            else:
                probes+=1
                _input_guard.probe_reason="not_visible"
                if self._can_repeat_prompt(executor,action,epoch,since):
                    if time.monotonic()<deadline:
                        kind="meld_row_reacquired" if _input_guard.probe_reason=="meld_row_reacquired" else "reacquired"
                        return "retry",f"{kind}_after_{probes}_probes"
                    break
                reason=_input_guard.probe_reason
                if action.get("_post_call") and reason=="face_changed":
                    action["_unattributed_after_shift"]=True
                # A lost first press leaves the original button visible, not a selector.
                # Never return to that button after a secondary press or on a resume.
                primary=getattr(_input_guard,"primary_target",None)
                if (primary and action.get("_secondary_started") and not action.get("_resume_choice")
                        and len(_input_guard.receipts)==1 and reason=="target_unverified"):
                    pending=_input_guard.last_target
                    _input_guard.last_target=primary
                    try:
                        if self._can_repeat_prompt(executor,action,epoch,since) and time.monotonic()<deadline:
                            _input_guard.last_choice=None
                            return "retry","primary_still_visible"
                    finally:
                        _input_guard.last_target=pending
            if time.monotonic()>=next_note:
                next_note=time.monotonic()+1.
                self._publish_input_result(name,"sent" if requested else "retrying",
                    f"checking:{reason}:probe={probes}:remaining_ms={max(0,round(1000*(deadline-time.monotonic())))}")
                if probes==1 and not requested and name.startswith(("discard:","dahai")):
                    try:
                        from PIL import Image
                        folder=Path(__file__).resolve().parent.parent/"logs"
                        for tag in ("last_hand_frame","probe_frame"):
                            frame=getattr(_input_guard,tag,None)
                            if frame is not None:
                                Image.fromarray(frame[int(.72*len(frame)):]).save(
                                    folder/f"discard_retry_{tag}.png",compress_level=1)
                    except Exception:
                        _logger.debug("Discard recovery crop unavailable",exc_info=True)
            with self._verify_cond:
                left=deadline-time.monotonic()
                if left<=0: break
                if requested:
                    # Bound passive waits without converting an uncertain send into a miss.
                    deadline=min(deadline,time.monotonic()+1.6)
                self._verify_cond.wait(min(.08 if requested else .045,left))
        with self._lock:
            events=[e for t,k,e in self._feedback_events if t>=since and k>=epoch]
        status,detail=MonitorController._judge_action(action,events,int(self.state_engine.hero_seat))
        if status!="unconfirmed": return status,detail
        return "unconfirmed",f"deadline:{reason}:probes={probes}"

    def _hand_key(self):
        # Kyotaku and dora can change inside one hand. Epoch changes every event.
        s = self.state_engine
        return (self._delay_game, getattr(s,"bakaze",None), getattr(s,"kyoku",None), getattr(s,"honba",None))

    def _input_failure(self, reason, timing=None):
        with self._lock:
            key = MonitorController._hand_key(self)
            if timing is not None:
                if timing["hand"] != key:
                    return
                timing.setdefault("failure", str(reason)[:160])
                timing.setdefault("retry_until", time.monotonic() + 3.0)
            if timing and timing.get("epoch") == self._action_epoch:
                if vars(self).get("_recovery_turn") != (key, self._action_epoch):
                    self._recovery_turn = (key, self._action_epoch)
                    self._recovery_end = min(timing["retry_until"], timing.get("budget_end",float("inf")))
            self._fast_hand = key
            self._fast_reason = str(reason)[:160]
            if hasattr(self, "_verify_cond"):
                with self._verify_cond:
                    self._verify_cond.notify_all()

    @staticmethod
    def _write_timing(timing, stage):
        try:
            path = Path(__file__).resolve().parent.parent / "logs" / "input_timing.jsonl"
            path.parent.mkdir(exist_ok=True)
            record = dict(timing, stage=stage, timestamp_ms=int(time.time()*1000),
                          elapsed_ms=round((time.monotonic()-timing["start"])*1000))
            with path.open("a", encoding="utf8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False, default=str)+"\n")
        except OSError:
            _logger.warning("Unable to write input timing")

    def _execute_real_actions(self, actions, *, force_queue, expected_epoch=None, verify_click=False):
        if force_queue or not actions:
            return MonitorController._dispatch_timed(self, actions, force_queue=force_queue,
                expected_epoch=expected_epoch, verify_click=verify_click, timing={})
        with self._lock:
            epoch = self._action_epoch if expected_epoch is None else expected_epoch
            key = MonitorController._hand_key(self)
            turn = (key, epoch)
            if epoch != self._action_epoch or vars(self).get("_busy_turn") == turn:
                return dict(executed=False, cancelled=True, ok=False, steps=[], verify_reason="stale_or_busy")
            repeat = vars(self).get("_last_timed_turn") == turn
            safe = vars(self).get("_fast_hand") == key
            now = time.monotonic()
            start = actions[0].get("_prompt_start", now)
            if repeat:
                start = min(start, self._last_turn_start)
            if actions[0].get("_redecision"):
                repeat = True
            if repeat and vars(self).get("_confirmed_turn") == turn:
                return dict(executed=False, cancelled=True, ok=False, steps=[], verify_reason="already_confirmed")
            self._last_turn_start = start
            self._busy_turn = self._last_timed_turn = turn
            timing = dict(hand=key, epoch=epoch, action=actions[0].get("action"), start=start,
                          followup=actions[0].get("_followup"),
                          prior_failure=self._fast_reason if safe else None, repeat=repeat,
                          queued_ms=round(1000*(now-start)), outcome="exception")
        previous = getattr(_input_guard, "timing", None)
        _input_guard.timing = timing
        try:
            result = MonitorController._dispatch_timed(self, actions, force_queue=False,
                expected_epoch=epoch, verify_click=verify_click, timing=timing)
            timing["outcome"] = ("observed" if result.get("observed") else
                                 "confirmed" if result.get("verified") else
                                 "cancelled" if result.get("cancelled") else
                                 "skipped" if result.get("skipped") else "unconfirmed")
            timing["detail"] = result.get("verify_reason")
            return result
        finally:
            _input_guard.timing = previous
            with self._lock:
                if vars(self).get("_busy_turn") == turn:
                    self._busy_turn = None
                if timing["outcome"] in ("confirmed","observed"):
                    self._confirmed_turn = turn
                else:
                    MonitorController._input_failure(self, timing.get("failure") or timing.get("detail")
                                                     or timing["outcome"], timing)
            MonitorController._write_timing(timing, "finished")

    def _dispatch_timed(
        self,
        actions: Sequence[Dict[str, Any]],
        *,
        timing,
        force_queue: bool,
        expected_epoch: Optional[int] = None,
        verify_click: bool = False,
    ) -> Dict[str, Any]:
        executor = self.runtime.real_executor
        if expected_epoch is None and not force_queue:
            expected_epoch=self._action_epoch
        win_info = enrich_window_info(detect_game_window())
        if timing:
            timing["game_hwnd"]=win_info.get("hwnd")
        focus_info: Optional[Dict[str, Any]] = None
        bg_mode = self._effective_bg_mode()
        if hasattr(executor, "interaction") and hasattr(executor.interaction, "set_background_mode"):
            try:
                executor.interaction.set_background_mode(bg_mode)
            except Exception:
                pass

        first_act_key = (
            str(actions[0].get("action") or "").split(":", 1)[0].strip().lower()
            if actions
            else ""
        )
        first_ops = (actions[0].get("operation_list") or []) if actions else []
        has_popup_ops = any(
            isinstance(op, dict) and int(op.get("type") or 0) != 1
            for op in first_ops
        )
        is_popup_action = first_act_key in (
            "pass", "none", "chi", "chi_low", "chi_mid", "chi_high",
            "pon", "kan", "daiminkan", "ankan", "kakan",
            "riichi", "reach", "hora", "zimo", "ron", "ryukyoku", "nukidora",
        ) or has_popup_ops
        is_new_round_act = bool(actions and actions[0].get("is_new_round", False))

        delay_info: Optional[Dict[str, Any]] = None
        settle_floor = 0.0
        if not force_queue and (
            self.config.random_delay_enabled or float(self.config.real_click_settle_sec or 0.0) > 0
        ):
            settle_floor = float(self.config.real_click_settle_sec or 0.0)
            if is_popup_action:
                settle_floor = max(settle_floor, float(self.config.action_popup_settle_sec or 0.65))
            if is_new_round_act:
                cfg_nr = float(self.config.new_round_settle_sec or 0.90)
                nr_floor = max(cfg_nr, 1.35) if cfg_nr >= 0.50 else cfg_nr
                settle_floor = max(settle_floor, nr_floor)

        fast_claim = (first_act_key in ("pass","none","chi","chi_low","chi_mid","chi_high","pon","kan","daiminkan","ankan","kakan","reach","riichi","ron","hora","tsumo","zimo","nukidora")
                      and not is_new_round_act)
        kyushu_offer=any(isinstance(op,dict) and str(op.get("type"))=="10" for op in first_ops)
        if kyushu_offer:
            timing["kyushu_choice"]="declare" if first_act_key in ("ryukyoku","kyushu_kyuhai") else "continue"
        urgent=kyushu_offer or first_act_key in _PROMPT_KEYS or (first_act_key in ("pass","none","skip") and has_popup_ops)
        followup=any(actions[0].get(k) for k in ("_followup","_post_call","_after_riichi","_resume_choice")) if actions else False
        safe = bool(timing.get("prior_failure"))
        if urgent:
            # 雀魂鸣牌/立直/和牌弹窗基础读秒 5s（另加 20s 思考时间），给足 4.5s 预算避免随机延迟后超时
            expires=timing.get("start",actions[0].get("_prompt_start",time.monotonic()))+4.5
            if not safe:
                expires=max(expires,time.monotonic()+1.65)
            actions=[dict(act,_prompt_deadline=expires) for act in actions]
        followup = followup or timing.get("repeat", False)
        if safe:
            end = timing["start"] + 3.
            if timing["repeat"] and vars(self).get("_recovery_turn") == (timing["hand"],expected_epoch):
                end = self._recovery_end
            if timing.get("repeat"):
                # Recovery / AFK / HUD-reconnect retries on a stale turn must receive a fresh 3s budget
                # from now instead of pre-expiring against the original turn start timestamp.
                end = max(end, time.monotonic() + 3.)
            timing["budget_end"] = end
            actions = [dict(act, _prompt_deadline=end) for act in actions]
        if fast_claim or urgent or followup or safe:
            settle_floor = 0.0
        if not force_queue and self.config.random_delay_enabled:
            kyoku_key = timing["hand"]
            # One sample per decision. Retries and secondary clicks share it.
            if followup:
                delay_info=dict(delay_sec=0.0,kind="followup")
            elif first_act_key in ("hora","ron","tsumo","zimo") and any(
                    isinstance(op,dict) and str(op.get("type")) in ("8","9") for op in first_ops):
                # Reserve the prompt for animation, visibility and pre-press checks.
                delay_info=dict(delay_sec=_TRUE_RNG.randint(0,350)/1000.,kind="win_prompt")
            elif safe:
                # 触发异常后本局全部操作（含切牌与鸣牌）严格控制在 0~3s 内完成
                interference=any(k in str(timing.get("prior_failure")) for k in ("Cursor moved","Pointer busy","lost foreground"))
                reserve_ms = 1800 if (interference or urgent) else 1500 if is_new_round_act else 900
                delay_info = dict(kind="safe_hand", delay_sec=_TRUE_RNG.randint(0,3000-reserve_ms)/1000.)
            elif urgent:
                delay_info=TrueRandomDelayController.sample_prompt()
            else:
                delay_info = self.delay_controller.sample_delay(
                    kyoku_key, allow_long=first_act_key in ("discard","dahai") and not is_popup_action)
            delay_sec = float(delay_info["delay_sec"])
            if not followup and (safe or "_prompt_start" in actions[0]):
                # Include inference and queue time in the reaction time.
                delay_sec=max(0.,delay_sec-max(0.,time.monotonic()-timing["start"]))
            settle_floor = 0.0
            timing.update(kind=delay_info["kind"], sampled_ms=round(1000*delay_info["delay_sec"]),
                          wait_ms=round(1000*delay_sec))
            MonitorController._write_timing(timing,"scheduled")
            delay_info["effective_delay_sec"] = round(delay_sec, 3)
            delay_info["settle_floor_sec"] = round(settle_floor, 3)
            with self._lock:
                if not followup: self._stats["random_delays_applied"] += 1
                if delay_info["kind"] == "long_think":
                    self._stats["long_think_delays"] += 1
                self._last_delay_info = dict(delay_info)
                if delay_sec > 0:
                    self._intentional_delay_until = time.time() + delay_sec
            self._record_trace(
                "MONITOR_DELAY",
                f"思考+动画等待 {delay_sec:.2f}s ({delay_info['kind']}, floor={settle_floor:.2f}s, 局={self.state_engine.bakaze}{self.state_engine.kyoku})",
            )
            wait_start = time.monotonic()
            timing["delaying"] = True
            try:
                if delay_sec > 0 and not self._cancellable_sleep(delay_sec, expected_epoch):
                    return {"executed": False, "cancelled": True, "ok": True, "steps": []}
            finally:
                timing["delaying"] = False
                timing["slept_ms"] = round(1000*(time.monotonic()-wait_start))
                with self._lock:
                    self._intentional_delay_until = 0.0
                    if self._pending_hero_prompt_since is not None:
                        self._pending_hero_prompt_since = time.time()
        elif not force_queue and settle_floor > 0:
            with self._lock:
                self._intentional_delay_until = time.time() + settle_floor
            try:
                if not self._cancellable_sleep(settle_floor, expected_epoch):
                    return {"executed": False, "cancelled": True, "ok": True, "steps": []}
            finally:
                with self._lock:
                    self._intentional_delay_until = 0.0
                    if self._pending_hero_prompt_since is not None:
                        self._pending_hero_prompt_since = time.time()

        if expected_epoch is not None and not self._is_epoch_active(expected_epoch):
            return {"executed": False, "cancelled": True, "ok": True, "steps": []}

        if timing and not safe and vars(self).get("_fast_hand")==timing["hand"]:
            safe = True
            _base_end = timing["start"] + 3.
            timing["budget_end"] = max(_base_end, time.monotonic() + 3.) if timing.get("repeat") else _base_end
            actions=[dict(act,_prompt_deadline=timing["budget_end"]) for act in actions]
        if safe and time.monotonic()>=actions[0]["_prompt_deadline"]:
            return dict(executed=False,ok=False,verified=False,steps=[],verify_reason="safe_budget_expired")
        paired=first_act_key in ("riichi","reach") and len(actions)==2
        retry_limit=getattr(self.config,"max_click_retries",5)
        if type(retry_limit) is not int: retry_limit=5
        max_attempts=1+min(8,max(0,retry_limit)) if not force_queue and (len(actions)==1 or paired) else 1
        if not urgent and not safe and max_attempts>1:
            retry_end=time.monotonic()+15.
            actions=[dict(act,_prompt_deadline=retry_end) for act in actions]
        resume_choice=None
        retry_since=None
        step_results: List[Dict[str, Any]] = []
        all_ok = True
        any_fallback = False
        verified = False
        verify_reason = "not_checked"
        hero_seat = int(self.state_engine.hero_seat)
        restore_target_hwnd: Optional[int] = None
        focused_game_hwnd: Optional[int] = None

        try:
            for attempt in range(max_attempts):
                if expected_epoch is not None and not self._is_epoch_active(expected_epoch):
                    return {"executed": False, "cancelled": True, "ok": True, "steps": step_results}

                if attempt > 0:
                    win_info = enrich_window_info(detect_game_window())
                    with self._lock:
                        stopped=self._client_op_verified_epoch>=expected_epoch or any(t>=retry_since for t,_,_ in self._feedback_events)
                    if stopped or time.monotonic()>=actions[-1].get("_prompt_deadline",float("inf")):
                        status,verify_reason=self._outcome(act_payload,expected_epoch,retry_since,0)
                        verified=status=="confirmed"
                        all_ok=verified
                        step_results[-1].update(status=status,reason=verify_reason,ok=verified)
                        self._publish_input_result(act_payload["action"],status,verify_reason)
                        break

                attempt_bg_mode = bg_mode
                if attempt_bg_mode == "auto" and self.config.auto_refocus_window and not bool(win_info.get("minimized")):
                    # Unity ignores PostMessageW when unfocused; refocus and SendInput immediately on visible windows
                    attempt_bg_mode = "send_input"
                elif attempt > 0 and bg_mode == "auto" and self.config.auto_refocus_window:
                    attempt_bg_mode = "send_input"

                if not force_queue:
                    if not win_info.get("detected"):
                        heal = self._self_heal_reconnect("window_missing", details={"window": win_info})
                        if heal.get("ok") and (heal.get("window") or {}).get("detected"):
                            win_info = heal["window"]
                            self._clear_anomaly("window_missing")
                            self._clear_anomaly("self_heal_failed")
                        else:
                            self._record_anomaly(
                                "window_missing",
                                "warning",
                                f"窗口丢失且重连自愈未恢复: {heal.get('reason')}",
                                active=True,
                                details={"window": win_info, "self_heal": heal},
                            )
                            if not bool(self.config.fallback_to_click_queue):
                                self.set_execution_mode("simulation", reason=f"self_heal_failed:{heal.get('reason')}")
                                return {
                                    "executed": False,
                                    "ok": False,
                                    "self_healed": False,
                                    "error": heal.get("reason") or "window_missing_after_reconnect",
                                    "steps": step_results,
                                }
                    else:
                        need_refocus = (attempt_bg_mode == "send_input") and bool(self.config.auto_refocus_window)
                        focus_info = ensure_game_window_focused(win_info, auto_refocus=need_refocus)
                        if not focus_info.get("was_focused") and need_refocus:
                            with self._lock:
                                self._stats["window_unfocused_events"] += 1
                            if focus_info.get("refocused"):
                                if restore_target_hwnd is None and focus_info.get("foreground_hwnd_before"):
                                    restore_target_hwnd = focus_info.get("foreground_hwnd_before")
                                    focused_game_hwnd = focus_info.get("hwnd")
                                with self._lock:
                                    self._stats["window_refocused"] += 1
                                self._clear_anomaly("window_unfocused")
                                self._record_anomaly(
                                    "window_refocused",
                                    "warning",
                                    "检测到游戏窗口失焦，已自动重新激活",
                                    active=False,
                                    details=focus_info,
                                )
                                self._cancellable_sleep(0.08, expected_epoch)
                            else:
                                with self._lock:
                                    self._stats["window_refocus_failed"] += 1
                                self._record_anomaly(
                                    "window_unfocused",
                                    "error",
                                    "窗口或焦点不可用，检查本次点击结果",
                                    active=True,
                                    details=focus_info,
                                )
                        elif focus_info.get("was_focused"):
                            self._clear_anomaly("window_unfocused")

                skip_riichi_btn=attempt>0 and paired
                receipt_outcome=None
                step_results=step_results[:1] if skip_riichi_btn else []
                all_ok=True
                any_fallback=False

                for step_idx, act in enumerate(actions):
                    if skip_riichi_btn and step_idx == 0:
                        continue
                    if step_idx > 0 and not force_queue and not attempt:
                        if first_act_key in ("riichi","reach"):
                            act["_prompt_deadline"]=sequence_start+4.0
                            for button_retry in range(max_attempts-1):
                                if time.monotonic()>=act["_prompt_deadline"] or not self._can_repeat_prompt(executor,actions[0],expected_epoch,sequence_start):
                                    break
                                self._publish_input_result(actions[0]["action"],"retrying","riichi_still_visible")
                                _input_guard.active=lambda:self._is_epoch_active(expected_epoch) and self._client_op_verified_epoch<expected_epoch
                                try:
                                    retry_button=dict(actions[0],_prompt_deadline=act["_prompt_deadline"])
                                    _input_guard.press_time=None
                                    _input_guard.receipts=[]
                                    if not self._send_with_recovery(executor,retry_button,expected_epoch,False,attempt):
                                        raise RuntimeError("riichi retry rejected")
                                    step_results[0]["mouse"]+=list(_input_guard.receipts)
                                    # The discard gate checks that the old prompt has closed.
                                except Exception as exc:
                                    self._publish_input_result(actions[0]["action"],"unconfirmed",str(exc))
                                    return dict(executed=True,ok=False,verified=False,steps=step_results)
                                finally:
                                    _input_guard.active=None
                        step_gap = 0.0 if urgent else float(self.config.riichi_follow_delay_sec or 0.70)
                        if step_gap > 0 and not self._cancellable_sleep(step_gap, expected_epoch):
                            if first_act_key in ("riichi","reach"):
                                request=dict(actions[0],_follow_tile=act.get("pai") or str(act["action"]).split(":")[-1])
                                rs,rr=self._outcome(request,expected_epoch,sequence_start,.35)
                                self._publish_input_result(request["action"],rs,rr)
                                step_results[0].update(status=rs,reason=rr,ok=rs=="confirmed")
                                return dict(executed=True,ok=rs=="confirmed",verified=rs=="confirmed",steps=step_results)
                            return {"executed": False, "cancelled": True, "ok": True, "steps": step_results}
                    with self._lock:
                        self._stats["real_click_attempts"] += 1
                    started=time.monotonic()
                    act_payload = dict(act)
                    dispatch_start=started
                    if resume_choice:
                        act_payload["_resume_choice"]=resume_choice
                    if step_idx and first_act_key in ("riichi","reach"):
                        act_payload["_after_riichi"]=True
                    if step_idx==0:
                        sequence_start=started
                    if not force_queue and ("background_mode" not in act_payload or attempt > 0):
                        act_payload["background_mode"] = attempt_bg_mode
                    if not force_queue and not self._is_epoch_active(expected_epoch):
                        return dict(executed=False,cancelled=True,ok=False,steps=step_results)
                    try:
                        _input_guard.attempt_id=str(time.monotonic_ns())
                        _input_guard.receipts=[]
                        _input_guard.press_time=None
                        _input_guard.last_choice=None
                        _input_guard.primary_target=None
                        _input_guard.capture_count=0
                        _input_guard.capture_ms=0.
                        _input_guard.last_target=None
                        _input_guard.active = lambda: self._is_epoch_active(expected_epoch) and self._client_op_verified_epoch<expected_epoch and (not attempt or (
                            self._client_op_verified_epoch<expected_epoch and not any(t>=retry_since for t,_,_ in list(self._feedback_events))))
                        try:
                            ok=self._send_with_recovery(executor,act_payload,expected_epoch,force_queue,attempt)
                            started=_input_guard.press_time or started
                            if step_idx==0:sequence_start=started
                        finally:
                            _input_guard.active = None
                            if act_payload.get("_secondary_started"):
                                act["_prompt_deadline"]=act_payload["_prompt_deadline"]
                                act["_secondary_started"]=True
                            choice=getattr(_input_guard,"last_choice",None)
                            if isinstance(choice,dict) and choice.get("resolved"):
                                act_payload["_selected_hand"]=choice.get("hand_tiles")
                            press=getattr(_input_guard,"press_time",None)
                            if press:
                                timing.setdefault("first_press_ms",round(1000*(press-timing["start"])))
                            if press and _input_guard.receipts:
                                _input_guard.receipts[-1].update(
                                    capture_count=_input_guard.capture_count,
                                    capture_ms=round(_input_guard.capture_ms,1),
                                    dispatch_to_press_ms=round(1000*(press-dispatch_start)),
                                    decision_to_press_ms=round(1000*(press-actions[0].get("_prompt_start",dispatch_start))))
                        last = executor.get_status().get("last_send") or {}
                    except Exception as exc:
                        ok = False
                        last = dict(error=f"{type(exc).__name__}: {exc}",delivery_mode="error")
                        _logger.exception("Dispatch failed: %s",act_payload.get("action"))
                    delivery_mode = str(last.get("delivery_mode") or ("error" if not ok else "click_queue"))
                    fallback_used = bool(last.get("fallback_used"))
                    background_used = bool(last.get("background_used"))
                    win32_error = last.get("win32_error")
                    if (not ok and not force_queue and not _input_guard.receipts and not _input_guard.press_time
                            and len(actions)==1 and first_act_key in ("discard","dahai","pass","none","skip")
                            and any(msg in str(last.get("error")) for msg in
                                ("Action epoch expired","turn changed or client operation received","Decision superseded"))):
                        # A manual action may have beaten the press. Never credit it to the mouse.
                        with self._verify_cond:
                            def observed_events():
                                return [event for tick,seq,event in self._feedback_events
                                        if tick>=dispatch_start and seq>=expected_epoch]
                            events=observed_events()
                            if events and all(ev.get("type") in ("client_operation","cancel_request") for ev in events):
                                # Wait at most once for an in-flight request. Never restart its clock.
                                self._verify_cond.wait(timeout=.25)
                                events=observed_events()
                            status,detail=MonitorController._judge_action(act_payload,events,int(self.state_engine.hero_seat))
                            timing["epoch_at_cancel"]=self._action_epoch
                            timing["request_seen"]=self._client_op_verified_epoch>=expected_epoch
                            timing["table_events"]=[event.get("type") for event in events][-6:]
                        if status=="confirmed":
                            reason="table_before_press:"+detail
                            self._publish_input_result(act_payload["action"],"observed",reason)
                            return dict(executed=False,ok=True,verified=True,observed=True,verify_reason=reason,
                                        steps=[dict(action=act_payload["action"],status="observed",mouse=[],ok=True)])
                        timing["context_result"]=detail
                    if not ok and not force_queue and getattr(_input_guard,"press_time",None):
                        started=_input_guard.press_time
                        post,why=self._outcome(act_payload,expected_epoch,started,.35 if act_payload.get("_secondary_started") else .8)
                        if step_idx==len(actions)-1 and (post=="confirmed" or _input_guard.receipts):
                            # A driver error after a physical press still requires the same
                            # acknowledgement and re-grounding path as a normal dispatch.
                            receipt_outcome=(post,why)
                            ok=True
                            delivery_mode="win32"
                            fallback_used=False
                            last=dict(last,error=None if post=="confirmed" else last.get("error"))
                        elif post=="confirmed":
                            ok=True
                            delivery_mode="win32"
                            last=dict(last,error=None)
                        else:
                            last=dict(last,error=f"{last.get('error')} / {why}")
                    if not ok and delivery_mode=="skipped":
                        reason=last.get("reason") or last.get("error") or "not_dispatched"
                        key=str(act_payload.get("action") or last.get("intent") or "?")
                        with self._lock:
                            self._stats["intent_skips"]=self._stats.get("intent_skips",0)+1
                            now=time.monotonic()
                            report=now>=getattr(self,"_skip_report_after",0.)
                            if report:
                                self._skip_report_after=now+5.
                        if report:
                            self._publish_input_result(key,"skipped",reason)
                        return dict(executed=bool(step_results),ok=False,verified=False,skipped=True,
                                    verify_reason=reason,steps=step_results+[dict(action=key,ok=False,
                                    delivery_mode="skipped",reason=reason)])
                    if not ok and not last.get("error"):
                        last = dict(last,error=win32_error or "send_action returned False without a reason")

                    _err_str = str(last.get("error") or "")
                    _stale_turn_tokens = (
                        "Prompt deadline exceeded",
                        "Recovery expired",
                        "Decision context changed",
                        "Decision superseded",
                        "Action epoch expired",
                        "Recovery cancelled",
                        "turn changed or client operation received",
                        "Claim frame arrived after readiness deadline",
                        "Decision state changed before press",
                    )
                    _deadline_expired = time.monotonic() >= float(act_payload.get("_prompt_deadline", float("inf")))
                    _is_stale_turn = (
                        _deadline_expired
                        or any(tok in _err_str for tok in _stale_turn_tokens)
                        or (expected_epoch is not None and not self._is_epoch_active(expected_epoch))
                    )
                    _is_visual_miss = "Visual verification rejected:" in _err_str
                    if not ok and _is_stale_turn and not getattr(_input_guard, "press_time", None):
                        # Clean pre-press supersession/expiry (e.g. HUD reconnect or opening deal animation);
                        # never count as a mouse click failure or pollute the red error log.
                        self._publish_input_result(act_payload["action"], "superseded", _err_str)
                        return dict(
                            executed=bool(step_results),
                            ok=False,
                            verified=False,
                            superseded=True,
                            verify_reason=_err_str,
                            steps=step_results + [dict(action=act_payload["action"], ok=False, delivery_mode="superseded", reason=_err_str)],
                        )

                    if not ok and not force_queue and not act_payload.get("_self_heal_retried") and not _is_stale_turn:
                        heal = self._self_heal_reconnect(
                            "click_failed",
                            details={"action": act_payload.get("action"), "error": last.get("error")},
                        )
                        retry_payload = dict(act_payload, _self_heal_retried=True)
                        retry_ok = False
                        try:
                            retry_ok = bool(executor.send_action(retry_payload))
                        except Exception as heal_exc:
                            last = dict(last, error=f"self_heal_retry_exception: {heal_exc}")
                            last_after = {"error": str(heal_exc)}
                        else:
                            last_after = executor.get_status().get("last_send") or {}
                            if retry_ok:
                                ok = True
                                last = last_after or last
                                delivery_mode = str(last.get("delivery_mode") or delivery_mode)
                                fallback_used = bool(last.get("fallback_used", False))
                                win32_error = last.get("win32_error")
                                with self._lock:
                                    self._stats["self_heal_succeeded"] += 1
                                    self._last_self_heal_result = {
                                        "ok": True,
                                        "reason": "click_failed",
                                        "action": act_payload.get("action"),
                                        "retried": True,
                                        "ts_ms": int(time.time() * 1000),
                                    }
                                self._clear_anomaly("self_heal_failed")
                                self._log_self_heal("RECOVERED", f"click_failed 重连并重试一次成功: action={act_payload.get('action')}")
                        if not ok:
                            after_err = str((last_after or {}).get("error") or last.get("error") or "unknown")
                            retry_transient = _is_visual_miss or any(tok in after_err for tok in _stale_turn_tokens)
                            fail_reason = f"click_failed 重连并重试一次仍失败: {after_err}"
                            should_stop_real = (not retry_transient) and (not bool(self.config.fallback_to_click_queue))
                            with self._lock:
                                self._stats["self_heal_failed"] += 1
                                self._last_self_heal_result = {
                                    "ok": False,
                                    "reason": fail_reason,
                                    "action": act_payload.get("action"),
                                    "retried": True,
                                    "stopped": should_stop_real,
                                    "ts_ms": int(time.time() * 1000),
                                }
                            self._record_anomaly("self_heal_failed", "warning" if retry_transient else "error", fail_reason, active=not retry_transient, details={"heal": heal, "last_send": last_after or last})
                            if should_stop_real:
                                self._log_self_heal("STOPPED", fail_reason)
                                self.set_execution_mode("simulation", reason="self_heal_click_retry_failed")
                            else:
                                self._log_self_heal("WARN_KEEP_REAL", fail_reason)

                    with self._lock:
                        if ok:
                            self._stats["real_clicks_succeeded"] += 1
                            if delivery_mode == "win32" and not fallback_used:
                                self._stats["win32_clicks"] += 1
                                if background_used:
                                    self._stats["win32_background_clicks"] += 1
                                self._clear_anomaly("click_failed")
                                self._clear_anomaly("click_fallback")
                                self._clear_anomaly("window_unfocused")
                            else:
                                self._stats["click_queue_fallbacks"] += 1
                                any_fallback = True
                        else:
                            self._stats["clicks_failed"] += 1
                            all_ok = False

                    if ok and fallback_used and not act_payload.get("force_queue"):
                        any_fallback = True
                        reason = win32_error or "queue delivery"
                        self._record_anomaly(
                            "click_fallback",
                            "warning",
                            f"Win32 点击受限已回退到 click_queue: {reason}",
                            active=True,
                            details={"win32_error": win32_error, "action": act_payload.get("action")},
                        )
                    elif not ok:
                        self._record_anomaly(
                            "click_failed",
                            "error",
                            f"动作 {act_payload.get('action')} 点击失败: {last['error']}",
                            active=True,
                            details={"last_send": last},
                        )

                    step_results.append(
                        {
                            "error": last.get("error"),
                            "mouse":list(_input_guard.receipts),
                            "ok": ok,
                            "action": act_payload.get("action"),
                            "delivery_mode": delivery_mode,
                            "delivery_method": last.get("delivery_method"),
                            "background_used": background_used,
                            "fallback_used": fallback_used,
                            "win32_error": win32_error,
                            "mapped_coords": last.get("mapped_coords"),
                        }
                    )

                    if ok and not force_queue and not any_fallback:
                        step_results[-1].update(attempt_id=_input_guard.attempt_id,mouse=list(_input_guard.receipts))
                        self._publish_input_result(act_payload.get("action"),"sent","awaiting_table")
                    if not ok:
                        if timing:
                            timing["terminal_error"]=str(last["error"])[:250]
                            MonitorController._input_failure(self, last["error"], timing)
                        step_results[-1]["status"]="rejected"
                        pressed=getattr(_input_guard,"press_time",None)
                        outcome="unconfirmed" if pressed else "rejected"
                        step_results[-1]["status"]=outcome
                        self._publish_input_result(act_payload.get("action"),outcome,last["error"])
                        if step_idx and first_act_key in ("riichi","reach"):
                            _input_guard.attempt_id=step_results[0].get("attempt_id")
                            _input_guard.receipts=step_results[0].get("mouse",[])
                            self._publish_input_result(actions[0]["action"],"unconfirmed","follow_discard_failed")
                        break

                if (
                    not force_queue
                    and focus_info is not None
                    and not focus_info.get("was_focused")
                    and not focus_info.get("focused")
                    and (any_fallback or not all_ok)
                ):
                    with self._lock:
                        self._stats["window_unfocused_events"] += 1
                        self._stats["window_refocus_failed"] += 1
                    self._record_anomaly(
                        "window_unfocused",
                        "error",
                        "窗口或焦点不可用，检查本次点击结果",
                        active=True,
                        details=focus_info,
                    )

                if actions and not force_queue and expected_epoch is not None and all_ok and not any_fallback:
                    status,verify_reason=receipt_outcome or self._outcome(act_payload,expected_epoch,started,
                                                       max(.5 if paired or act_payload.get("_post_call") or act_payload.get("_secondary_started") else (1.25 if fast_claim else .8),float(self.config.click_verify_wait_sec or .6)))
                    if status=="unconfirmed" and verify_reason=="cancel_pending":
                        # A pass request already left the client. Observe only, never resend it.
                        status,verify_reason=self._outcome(act_payload,expected_epoch,started,.75)
                    if status=="unconfirmed" and verify_reason=="no_matching_event" and max_attempts>1:
                        with self._lock:
                            self._recovering_epoch=expected_epoch
                        MonitorController._input_failure(self, "no_matching_event", timing)
                        if not urgent:
                            act_payload["_prompt_deadline"]=min(act_payload["_prompt_deadline"],timing["retry_until"])
                            actions[-1]["_prompt_deadline"]=act_payload["_prompt_deadline"]
                        status,verify_reason=MonitorController._recover_missing_receipt(
                            self,executor,act_payload,expected_epoch,started)
                    if status=="retry":
                        retry_since=started
                        resume_choice=getattr(_input_guard,"last_choice",None)
                        if attempt+1<max_attempts:
                            self._publish_input_result(act_payload.get("action"),"rejected","no_request_prompt_still_active")
                            self._publish_input_result(act_payload.get("action"),"retrying",verify_reason)
                            continue
                        status,verify_reason="rejected","retry_limit_prompt_still_active"
                    verified=status=="confirmed"
                    if verified and act_payload.get("_unattributed_after_shift"):
                        # Table state is authoritative. A late identical manual discard is
                        # indistinguishable from a delayed client response.
                        status="observed"
                        verify_reason="source_unknown_after_shift:"+verify_reason
                    step_results[-1].update(status=status,reason=verify_reason,ok=verified)
                    self._publish_input_result(act_payload.get("action"),status,verify_reason)
                    if len(actions)>1 and first_act_key in ("riichi","reach"):
                        request=dict(actions[0],_follow_tile=act_payload.get("pai") or str(act_payload["action"]).split(":")[-1])
                        rs,rr=self._outcome(request,expected_epoch,sequence_start,.35)
                        step_results[0].update(status=rs,reason=rr,ok=rs=="confirmed")
                        _input_guard.attempt_id=step_results[0].get("attempt_id")
                        _input_guard.receipts=step_results[0].get("mouse",[])
                        self._publish_input_result(request["action"],rs,rr)
                        if rs!="confirmed":
                            verified=False
                            status,verify_reason=rs,rr
                    if verified:
                        with self._lock:
                            if status=="observed":
                                self._stats["unattributed_discards"]=self._stats.get("unattributed_discards",0)+1
                            else:
                                self._stats["verified_clicks_succeeded"]+=1
                        self._clear_anomaly("click_unconfirmed")
                    elif status=="mismatch":
                        all_ok=False
                        self._record_anomaly("action_mismatch","error",
                            f"动作不一致 {act_payload.get('action')} / {verify_reason}",active=True)
                    else:
                        all_ok=False
                        self._record_anomaly("click_unconfirmed","warning",f"{act_payload.get('action')} / {verify_reason}",active=True)
                        self._record_trace("UNCONFIRMED",f"{act_payload.get('action')} / {verify_reason}")
                break
        finally:
            with self._lock:
                if getattr(self,"_recovering_epoch",None)==expected_epoch:
                    self._recovering_epoch=None
            if timing.get("return_hwnd"):
                restore_target_hwnd=timing["return_hwnd"]
                focused_game_hwnd=timing.get("game_hwnd")
            if not force_queue and self.config.restore_focus_after_click and restore_target_hwnd:
                with self._lock:
                    next_prompt_pending = (self._pending_hero_prompt_since is not None and
                                           self._awaiting_hero_epoch!=expected_epoch)
                if not next_prompt_pending:
                    restored = restore_window_focus(
                        restore_target_hwnd,
                        game_hwnd=focused_game_hwnd or (focus_info.get("hwnd") if focus_info else None),
                    )
                    if focus_info is not None:
                        focus_info["focus_restored"] = bool(restored)
                    if restored:
                        with self._lock:
                            self._stats["focus_restored_events"] += 1

        return {
            "executed": any(step.get("mouse") or step.get("delivery_mode") in ("win32","click_queue") for step in step_results),
            "ok": all_ok,
            "verified": verified,
            "verify_reason": verify_reason,
            "any_fallback": any_fallback,
            "focus": focus_info,
            "think_delay": delay_info,
            "steps": step_results,
        }

    @staticmethod
    def _classify_claim_action(action: Optional[str]) -> Optional[str]:
        act = str(action or "").strip().lower()
        if act in ("chi", "chi_low", "chi_mid", "chi_high") or act.startswith("chi:"):
            return "chi"
        if act == "pon" or act.startswith("pon:"):
            return "pon"
        if act in ("kan", "daiminkan", "ankan", "kakan") or act.startswith(("kan:", "daiminkan:", "ankan:", "kakan:")):
            return "kan"
        return None

    def _record_claim_metrics(
        self,
        decision: DecisionResult,
        record: Dict[str, Any],
        *,
        is_claim_prompt: bool,
    ) -> None:
        claim_kind = self._classify_claim_action(decision.best_action)
        if not is_claim_prompt and claim_kind is None:
            return
        with self._lock:
            self._claim_latencies_ms.append(float(record.get("pipeline_latency_ms") or 0.0))
            if is_claim_prompt:
                self._stats["claims_prompted"] += 1
            if claim_kind is not None:
                self._stats["claims_executed"] += 1
                self._stats[f"{claim_kind}_calls"] += 1
                ex = record.get("execution") or {}
                if not ex.get("async") and ex.get("executed") and not ex.get("any_fallback"):
                    if ex.get("verified"):
                        self._stats["claim_clicks_succeeded"] += 1
                    else:
                        self._stats["claim_clicks_failed"] += 1
            elif str(decision.best_action).lower() == "pass" and is_claim_prompt:
                self._stats["claims_passed"] += 1

    def _dispatch_decision_record(
        self,
        *,
        mjai_msg: Dict[str, Any],
        ops: Sequence[Dict[str, Any]],
        force_queue: bool,
        t_pipe0: float,
        is_claim_prompt: bool = False,
        async_real_click: bool = False,
    ) -> Optional[Dict[str, Any]]:
        ev_type = str(mjai_msg.get("type"))
        with self._lock:
            dispatch_epoch = int(self._action_epoch)
            dispatch_hand = MonitorController._hand_key(self)
            followup=getattr(self,"_followup_stage",None)
            if self.config.execution_mode == "real" and not force_queue:
                self._awaiting_hero_epoch = dispatch_epoch
                self._pending_hero_prompt_since = time.time()

        prompt_start=time.monotonic()
        decision, riichi_discard_tile, mortal_ms = self._query_mortal_with_decision(mjai_msg, ops)
        if decision is None:
            self._publish_hud(f"skipped:{ev_type}", mjai_msg=mjai_msg, decision=None)
            return None

        decision, hand_err = self._validate_decision_against_hand(
            decision, hero_seat=int(self.state_engine.hero_seat)
        )
        mode = self.config.execution_mode
        if hand_err:
            _logger.warning("Decision held-tile check notice: %s", hand_err)
            self._record_anomaly("hand_sync_mismatch", "warning", hand_err, active=(mode == "real"))
            if mode == "real":
                if not force_queue and dispatch_hand==MonitorController._hand_key(self):
                    MonitorController._input_failure(self, "hand_sync_mismatch")
                self._publish_hud(f"skipped:{ev_type}", mjai_msg=mjai_msg, decision=None)
                return None
        else:
            self._clear_anomaly("hand_sync_mismatch")
            self._clear_anomaly("click_unconfirmed")

        decision = self._apply_epsilon_greedy(decision, hero_seat=int(self.state_engine.hero_seat))

        with self._lock:
            if self._action_epoch!=dispatch_epoch:
                if mode=="real" and not force_queue and dispatch_hand==MonitorController._hand_key(self):
                    MonitorController._input_failure(self, "stale_inference")
                _logger.info("Discarded stale inference for epoch %s",dispatch_epoch)
                return None
            if mode=="real" and getattr(decision,"strategy_name",None)=="mortal_raw" and not getattr(decision, "_epsilon_explored", False):
                candidates=getattr(decision,"action_candidates",None)
                if candidates and any(c.q_raw>decision.q_raw+1e-6 for c in candidates):
                    self._publish_input_result(decision.best_action,"skipped","raw_score_conflict")
                    return None
        self._publish_hud(f"decision:{ev_type}", mjai_msg=mjai_msg, decision=decision,expected_epoch=dispatch_epoch)
        action_payloads = self._build_action_payloads(
            decision,
            riichi_discard_tile=riichi_discard_tile,
            operation_list=ops,
            force_queue=force_queue,
        )

        if action_payloads:
            action_payloads[0]["_prompt_start"]=prompt_start
        for payload in action_payloads:
            _bind_followup(payload,followup,mjai_msg,self.state_engine.hero_seat)
        mapped_preview: Optional[Dict[str, Any]] = None
        if action_payloads and not (mode=="real" and async_real_click and not force_queue):
            try:
                mapped_preview = self.runtime.real_executor.coordinate_mapper(action_payloads[0])
            except Exception:
                mapped_preview = None

        if mode == "real" and not action_payloads:
            exec_summary=dict(executed=False,ok=False,verified=False,status="skipped",steps=[])
        elif mode == "real":
            if async_real_click and not force_queue:
                exec_summary = {
                    "executed": False,
                    "async": True, "status": "queued",
                    "ok": None, "verified": False,
                    "steps": [
                        {
                            "ok": None,
                            "action": act.get("action"),
                            "delivery_mode": "async_win32",
                            "fallback_used": False,
                            "mapped_coords": mapped_preview,
                        }
                        for act in action_payloads
                    ],
                }
                self._ensure_exec_worker_started()
                with self._exec_cond:
                    if self._action_epoch!=dispatch_epoch: return None
                    for pending in self._exec_queue:
                        if pending.get("hand")==dispatch_hand and not pending.get("force_queue"):
                            MonitorController._input_failure(self, "superseded_in_queue")
                        pending.get("summary",{}).update(status="superseded",ok=False,verified=False)
                    self._exec_queue.clear()
                    self._exec_queue.append(
                        {
                            "actions": action_payloads, "summary":exec_summary, "hand":dispatch_hand,
                            "force_queue": bool(force_queue),
                            "expected_epoch": dispatch_epoch,
                        }
                    )
                    self._exec_cond.notify_all()
            else:
                exec_summary = self._execute_real_actions(
                    action_payloads,
                    force_queue=force_queue,
                    expected_epoch=dispatch_epoch,
                    verify_click=False,
                )
        else:
            with self._lock:
                self._stats["simulation_records"] += 1
            exec_summary = {
                "executed": False,
                "mode": "simulation",
                "ok": True,
                "steps": [
                    {
                        "ok": True,
                        "action": act.get("action"),
                        "delivery_mode": "simulation",
                        "fallback_used": False,
                        "mapped_coords": mapped_preview,
                    }
                    for act in action_payloads
                ],
            }

        pipeline_ms = (time.perf_counter() - t_pipe0) * 1000.0
        claim_kind = self._classify_claim_action(decision.best_action)
        record = {
            "id": str(uuid.uuid4())[:10],
            "ts_ms": int(time.time() * 1000),
            "event_type": ev_type,
            "is_claim": bool(is_claim_prompt or claim_kind is not None),
            "claim_kind": claim_kind,
            "call_tile": dict(decision.call_tile) if decision.call_tile else None,
            "hero_seat": self.state_engine.hero_seat,
            "best_action": decision.best_action,
            "riichi_discard_tile": riichi_discard_tile,
            "probability": round(float(decision.probability), 4),
            "q_raw": round(float(decision.q_raw), 4),
            "execution_mode": mode,
            "mortal_latency_ms": round(mortal_ms, 2),
            "pipeline_latency_ms": round(pipeline_ms, 2),
            "mapped_coords": mapped_preview,
            "execution": exec_summary,
        }
        with self._lock:
            self._stats["decisions"] += 1
            self._decision_latencies_ms.append(pipeline_ms)
            self._mortal_latencies_ms.append(mortal_ms)
            self._recent_decisions.append(record)
            if self._action_epoch==dispatch_epoch: self._last_decision_summary = record
        self._record_claim_metrics(decision, record, is_claim_prompt=is_claim_prompt)
        self.training_recorder.on_decision(
            state_engine=self.state_engine,
            decision=decision,
            record=record,
            operation_list=ops,
        )
        tag = f"{mode}|claim" if record["is_claim"] else mode
        self._record_trace(
            "MONITOR",
            f"[{tag}] {decision.best_action} prob={record['probability']:.2f} "
            f"mortal={mortal_ms:.1f}ms total={pipeline_ms:.1f}ms",
        )
        return record

    def _normalize_claim_event(
        self,
        mjai_msg: Dict[str, Any],
        ops: Sequence[Dict[str, Any]],
    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        """Convert explicit 'claim' wrapper events into MJAI dahai/tsumo queries + operation_list."""
        ev = dict(mjai_msg)
        eff_ops = list(ops)
        if str(ev.get("type")) != "claim":
            return ev, eff_ops

        hero_seat = int(self.state_engine.hero_seat)
        actor = int(ev.get("actor") if ev.get("actor") is not None else ((hero_seat - 1) % 4))
        pai = str(ev.get("pai") or ev.get("tile") or "")
        claim_kind = str(ev.get("claim_type") or ev.get("claim") or "").strip().lower()
        combos = ev.get("combination") or ev.get("consumed") or []
        combo_str = "|".join(str(x) for x in combos) if isinstance(combos, list) else str(combos or "")
        if not eff_ops:
            op_map = {"chi": 2, "pon": 3, "ankan": 4, "kan": 5, "daiminkan": 5, "kakan": 6, "hora": 8 if actor==hero_seat else 9, "ron": 9, "zimo": 8, "tsumo": 8, "kyushu_kyuhai": 10, "ryukyoku": 10}
            op_code = op_map.get(claim_kind)
            if op_code is not None:
                eff_ops = [{"type": op_code, "combination": [combo_str] if combo_str else []}]

        if claim_kind in ("zimo","tsumo","ryukyoku","kyushu_kyuhai") or (claim_kind=="hora" and any(str(op.get("type"))=="8" for op in eff_ops)):
            actor=hero_seat
        if claim_kind in ("ankan", "kakan") or actor == hero_seat:
            synth = {"type": "tsumo", "actor": hero_seat, "pai": pai or "?"}
        else:
            synth = {"type": "dahai", "actor": actor, "pai": pai or "1m", "tsumogiri": bool(ev.get("tsumogiri", False))}
        last_ev = self.state_engine.last_event
        already_applied = (
            isinstance(last_ev, dict)
            and last_ev.get("type") == synth["type"]
            and last_ev.get("actor") == synth["actor"]
            and last_ev.get("pai") == synth["pai"]
        )
        if not already_applied:
            self.state_engine.apply_event(synth)
        return synth, eff_ops

    def _handle_claim_event(
        self,
        mjai_msg: Dict[str, Any],
        *,
        operation_list: Sequence[Dict[str, Any]],
        allow_query: bool = True,
        force_queue: bool = False,
        async_real_click: bool = False,
        t_pipe0: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """Handle claim opportunities (chi / pon / kan / ron) via Mortal + DecisionEngine + Executor."""
        start_t = time.perf_counter() if t_pipe0 is None else t_pipe0
        query_msg, eff_ops = self._normalize_claim_event(mjai_msg, operation_list)
        ev_type = str(query_msg.get("type"))
        if not allow_query:
            with self._lock:
                self._stats["decisions_skipped"] += 1
            self._publish_hud(ev_type, mjai_msg=query_msg, decision=None)
            return None

        return self._dispatch_decision_record(
            mjai_msg=query_msg,
            ops=eff_ops,
            force_queue=force_queue,
            t_pipe0=start_t,
            is_claim_prompt=True,
            async_real_click=async_real_click,
        )

    def _on_mjai_event(
        self,
        mjai_msg: Dict[str, Any],
        *,
        operation_list: Sequence[Dict[str, Any]],
        allow_query: bool = True,
        force_queue: bool = False,
        async_real_click: bool = False,
        t_pipe0: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """Dispatch applied MJAI event to claim handler, self-turn handler, or HUD telemetry."""
        start_t = time.perf_counter() if t_pipe0 is None else t_pipe0
        ev_type = str(mjai_msg.get("type"))
        actor = mjai_msg.get("actor")
        hero_seat = self.state_engine.hero_seat

        allow_3p = self.mortal_client.supports_players(3)
        players_ok = True if (not self.state_engine.is_3p) else allow_3p
        if ev_type == "claim" or (
            ev_type in ("dahai", "kakan")
            and actor is not None
            and int(actor) != int(hero_seat)
            and self.state_engine.kyoku_active
            and players_ok
        ):
            return self._handle_claim_event(
                mjai_msg,
                operation_list=operation_list,
                allow_query=allow_query,
                force_queue=force_queue,
                async_real_click=async_real_click,
                t_pipe0=start_t,
            )

        if not self.state_engine.should_query_engine(mjai_msg, allow_3p=allow_3p):
            if ev_type in (
                "start_kyoku",
                "tsumo",
                "dahai",
                "chi",
                "pon",
                "daiminkan",
                "kakan",
                "ankan",
                "reach",
                "reach_accepted",
                "dora",
                "hora",
                "ryukyoku",
                "end_kyoku",
                "end_game",
            ):
                self._publish_hud(ev_type, mjai_msg=mjai_msg, decision=None)
            return None

        if not allow_query:
            with self._lock:
                self._stats["decisions_skipped"] += 1
            self._publish_hud(ev_type, mjai_msg=mjai_msg, decision=None)
            return None

        if ev_type == "tsumo" and actor is not None and int(actor) == int(hero_seat):
            if self.state_engine.riichi_declared[int(hero_seat)]:
                has_riichi_action_op = any(
                    isinstance(op, dict) and int(op.get("type") or 0) in (4, 6, 8, 9, 10)
                    for op in operation_list
                )
                if not has_riichi_action_op:
                    # After declaring Riichi without Zimo/Kan/Kyushu ops, Majsoul server auto-tsumogiris cleanly
                    with self._lock:
                        self._pending_hero_prompt_since = None
                        self._awaiting_hero_epoch = -1
                    self._publish_hud(ev_type, mjai_msg=mjai_msg, decision=None)
                    return None

        has_self_kan_op = any(op.get("type") in (4, 6) for op in operation_list if isinstance(op, dict))
        return self._dispatch_decision_record(
            mjai_msg=mjai_msg,
            ops=operation_list,
            force_queue=force_queue,
            t_pipe0=start_t,
            is_claim_prompt=has_self_kan_op,
            async_real_click=async_real_click,
        )

    def process_mjai_event(
        self,
        mjai_msg: Dict[str, Any],
        *,
        seat: Optional[int] = None,
        is_3p: Optional[bool] = None,
        operation_list: Optional[Sequence[Dict[str, Any]]] = None,
        allow_query: bool = True,
        force_queue: bool = False,
        async_real_click: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Apply an MJAI event, optionally query Mortal (:8790), and execute in real/sim mode."""
        t_pipe0 = time.perf_counter()
        if not isinstance(mjai_msg, dict) or not mjai_msg.get("type"):
            return None

        if seat is not None:
            self.state_engine.hero_seat = int(seat)
        if is_3p is not None:
            self.state_engine.is_3p = bool(is_3p)

        ev_type = str(mjai_msg.get("type"))
        with self._lock:
            if ev_type == "start_kyoku":
                fields = ("bakaze", "kyoku", "honba", "kyotaku", "oya", "dora_marker")
                identity = tuple(mjai_msg.get(k) for k in fields)
                if (None not in identity[:4] and self.state_engine.kyoku_active
                        and identity == self._round_identity):
                    return None
            if ev_type != "claim" and not self.state_engine.apply_event(mjai_msg):
                return None
            if ev_type == "start_kyoku":
                self._game_closed=False
                self._sync_pending=False
                self._relay_lost=False
                self._relay_next=0.0
                self._relay_retries=0
                self._relay_phase="online"
                self._round_identity = identity
            elif ev_type == "start_game":
                self._game_closed=False
                self._relay_lost=False
                self._relay_next=0.0
                self._relay_retries=0
                self._relay_phase="online"
                self._round_identity = None
                if self._match_started_at <= 0.0 or (time.monotonic() - self._match_started_at) > 20.0:
                    self._match_started_at = time.monotonic()
            elif ev_type in ("end_game", "end_kyoku", "ryukyoku", "hora"):
                self._round_identity = None
            if ev_type in ("start_kyoku","reach","reach_accepted","chi","pon","ankan","daiminkan","kakan"):
                self._last_decision = self._last_decision_summary = None
                self._latest_decision_analysis = {}
                self._latest_risk_analysis = {}
                if operation_list is None:
                    self._latest_operation_list = []
        self._cancel_redo_timer()

        hero_seat = int(self.state_engine.hero_seat)
        ev_actor = mjai_msg.get("actor")
        unexpected_moqie = False
        with self._verify_cond:
            self._followup_stage=_followup_stage(getattr(self,"_followup_stage",None),mjai_msg,hero_seat)
            self._stats["mjai_events"] += 1
            prev_epoch = self._action_epoch
            self._feedback_events.append((time.monotonic(),prev_epoch,dict(mjai_msg)))
            self._action_epoch += 1
            if (
                ev_type == "dahai"
                and ev_actor is not None
                and int(ev_actor) == hero_seat
                and bool(mjai_msg.get("tsumogiri", False))
                and not bool(self.state_engine.riichi_declared[hero_seat])
                and self._awaiting_hero_epoch == prev_epoch
                and self._client_op_verified_epoch < prev_epoch
                and self.config.execution_mode == "real"
                and self.config.afk_auto_recover
                and not force_queue
            ):
                unexpected_moqie = True
                MonitorController._input_failure(self, "unexpected_hero_moqie")
            if ev_type in ("dahai", "hora", "ryukyoku", "end_kyoku", "end_game"):
                if ev_actor is None or int(ev_actor) == hero_seat or ev_type in ("hora", "ryukyoku", "end_kyoku", "end_game"):
                    self._pending_hero_prompt_since = None
                    self._awaiting_hero_epoch = -1
            if operation_list is not None:
                self._latest_operation_list = list(operation_list)
            ops = list(self._latest_operation_list)
            self._verify_cond.notify_all()

        if unexpected_moqie and async_real_click:
            self._record_trace("AFK_DETECT", "检测到疑似系统自动摸切(挂机)，立即触发确认'是'与恢复接管")
            threading.Thread(
                target=self.recover_from_afk_or_error,
                kwargs={"reason": "unexpected_hero_moqie", "click_dialog": True, "redecide": False},
                daemon=True,
            ).start()

        if ev_type == "start_game":
            with self._lock:
                self._match_mjai_events = [dict(mjai_msg)]
                self._review_triggered_for_game = False
                self._force_resync_requested = False
                self._last_match_start_ts = time.time()
        else:
            with self._lock:
                if len(self._match_mjai_events) < 4000:
                    self._match_mjai_events.append(dict(mjai_msg))

        if ev_type == "start_kyoku":
            with self._lock:
                self._latest_decision_analysis = {}
                self._latest_risk_analysis = {}
                self._last_decision = None
                self._force_resync_requested = False
                if self._auto_next_state.get("phase") == "matched_starting":
                    self._auto_next_state["phase"] = "in_game"
                    self._auto_next_state["active"] = False
                    self._auto_next_state["last_action"] = "已确认对局正式开启，AI 正常接管出牌"
                    self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
            self.training_recorder.start_kyoku(self.state_engine)
        elif ev_type in ("hora", "ryukyoku"):
            self.training_recorder.on_table_outcome_event(mjai_msg, self.state_engine)
        elif ev_type in ("end_kyoku", "end_game"):
            self.training_recorder.on_kyoku_end(self.state_engine, reason=ev_type)
            if ev_type == "end_game":
                self.trigger_post_match_review(reason="end_game", async_run=bool(async_real_click))

        return self._on_mjai_event(
            mjai_msg,
            operation_list=ops,
            allow_query=allow_query,
            force_queue=force_queue,
            async_real_click=async_real_click,
            t_pipe0=t_pipe0,
        )

    @staticmethod
    def _normalize_msg_type(raw_type: Any) -> Any:
        if isinstance(raw_type, MsgType):
            return raw_type
        try:
            return MsgType(int(raw_type))
        except Exception:
            return raw_type

    def _capture_majsoul_round_outcome(self, parse_msg: Dict[str, Any]) -> None:
        if str(parse_msg.get("method") or "") != ".lq.ActionPrototype":
            return
        outer = parse_msg.get("data")
        if not isinstance(outer, dict):
            return
        name = str(outer.get("name") or "")
        inner = outer.get("data")
        if not isinstance(inner, dict):
            return
        if name == "ActionHule":
            hules = inner.get("hules") or []
            delta_scores = inner.get("delta_scores") or []
            if isinstance(hules, list) and hules:
                for h in hules:
                    if not isinstance(h, dict):
                        continue
                    winner = h.get("seat")
                    if not isinstance(winner,int) or not 0<=winner<4:
                        continue
                    is_zimo = bool(h.get("zimo",False))
                    last = self.state_engine.last_event or {}
                    source = last.get("actor") if last.get("type") in ("dahai","kakan","ankan") else None
                    losses = [seat for seat,delta in enumerate(delta_scores)
                              if seat!=winner and isinstance(delta,(int,float)) and delta<0]
                    if source is None or source==winner:
                        source=losses[0] if len(losses)==1 else None
                    outcome=dict(type="hora",actor=winner,zimo=is_zimo,target=winner if is_zimo else source,
                                 deltas=list(delta_scores) if delta_scores else None)
                    # ActionHule is translated to end_kyoku only. Preserve the
                    # settlement for confirmation without replaying a second win.
                    with self._verify_cond:
                        self._feedback_events.append((time.monotonic(),self._action_epoch,dict(outcome)))
                        self._verify_cond.notify_all()
                    self.training_recorder.on_table_outcome_event(outcome,self.state_engine)
        elif name in ("ActionNoTile", "ActionLiuJu"):
            scores_arr = inner.get("scores") or []
            delta_scores = inner.get("delta_scores") or []
            if not delta_scores and isinstance(scores_arr, list) and scores_arr and isinstance(scores_arr[0], dict):
                delta_scores = scores_arr[0].get("delta_scores") or []
            # The bridge reduces ActionLiuJu to end_kyoku. Save the specific
            # receipt before that boundary, without feeding a second settlement.
            code=str(inner.get("type"))
            reason=("exhaustive" if name=="ActionNoTile" else
                    "kyushukyuhai" if code=="1" else "abortive_other" if code.isdigit() and code!="0" else "unknown")
            seat=str(inner.get("seat"))
            outcome=dict(type="ryukyoku",reason=reason,deltas=list(delta_scores) if delta_scores else None)
            if reason=="kyushukyuhai" and seat in ("0","1","2","3"):
                outcome["actor"]=int(seat)
            with self._verify_cond:
                self._feedback_events.append((time.monotonic(),self._action_epoch,dict(outcome)))
                self._verify_cond.notify_all()
            self.training_recorder.on_table_outcome_event(outcome,self.state_engine)

    def process_majsoul_message(
        self,
        parse_msg: Dict[str, Any],
        *,
        force_queue: bool = False,
        async_real_click: bool = False,
    ) -> Dict[str, Any]:
        """Translate a parsed Majsoul WS message through majsoul_bridge and run Monitor pipeline."""
        with self._lock:
            self._stats["majsoul_messages"] += 1
            self._relay_seen=time.monotonic()
            if self._relay_lost and self.state_engine.kyoku_active:
                self._relay_lost = False
                self._relay_next = 0.0
                self._relay_retries = 0
                self._relay_phase = "online"

        msg = dict(parse_msg)
        if "type" in msg:
            msg["type"] = self._normalize_msg_type(msg["type"])

        bridge = self.runtime.majsoul_bridge
        method = str(msg.get("method") or "")

        if method in (".lq.FastTest.inputOperation", ".lq.FastTest.inputChiPengGang", ".lq.FastTest.clearLeaving"):
            with self._verify_cond:
                payload=msg.get("data") or {}
                # A delayed RPC response from the preceding pon must not consume the discard epoch.
                if msg.get("type")==MsgType.Res or method.endswith("clearLeaving"):
                    return dict(ok=True,method=method,client_confirmed=False,mjai_events=[],decisions=[])
                self._feedback_events.append((time.monotonic(),self._action_epoch,dict(type="client_operation",method=method)))
                if method.endswith("inputChiPengGang") and isinstance(payload,dict) and (payload.get("cancelOperation") is True or payload.get("cancel_operation") is True):
                    self._feedback_events.append((time.monotonic(),self._action_epoch,dict(type="cancel_request")))
                self._client_op_verified_epoch = max(self._client_op_verified_epoch, self._action_epoch)
                self._pending_hero_prompt_since = None
                self._verify_cond.notify_all()
            return {"ok": True, "method": method, "client_confirmed": True, "mjai_events": [], "decisions": []}

        if method in (".lq.NotifyAFKResult", ".lq.PlayerLeaving"):
            ldata = msg.get("data") if isinstance(msg.get("data"), dict) else {}
            lseat = ldata.get("seat")
            hero_seat = int(self.state_engine.hero_seat)
            is_hero_leaving = (lseat is None) or (int(lseat) == hero_seat)
            self._record_trace("AFK_NOTIFY", f"收到雀魂托管/挂机通知 ({method}: {ldata})，立即自动点击确认并接手")
            if is_hero_leaving and self.config.afk_auto_recover and not force_queue:
                if async_real_click:
                    threading.Thread(
                        target=self.recover_from_afk_or_error,
                        kwargs={"reason": method.lstrip(".lq."), "click_dialog": True, "redecide": True},
                        daemon=True,
                    ).start()
                else:
                    self.recover_from_afk_or_error(reason=method.lstrip(".lq."), click_dialog=True, redecide=False, force_queue=force_queue)
            return {"ok": True, "method": method, "afk_recovered": is_hero_leaving, "mjai_events": [], "decisions": []}

        if method == ".lq.NotifyPlayerConnectionState":
            pdata = msg.get("data") if isinstance(msg.get("data"), dict) else {}
            pseat = pdata.get("seat")
            pstate = pdata.get("state")
            if pseat is not None and int(pseat) == int(self.state_engine.hero_seat):
                self._record_trace("CONN_STATE", f"自家连接状态变更: seat={pseat}, state={pstate}")
                if self.config.afk_auto_recover and not force_queue and str(pstate) in ("2", "3", "4", "RECONNECT", "LEAVING"):
                    if async_real_click:
                        threading.Thread(
                            target=self.recover_from_afk_or_error,
                            kwargs={"reason": f"connection_state_{pstate}", "click_dialog": True, "redecide": True},
                            daemon=True,
                        ).start()
            return {"ok": True, "method": method, "mjai_events": [], "decisions": []}

        if method in (".lq.FastTest.authGame",".lq.FastTest.syncGame",".lq.FastTest.enterGame"):
            with self._verify_cond:
                if method == ".lq.FastTest.authGame":
                    self._force_resync_requested = False
                    self._last_match_start_ts = time.time()
                if msg.get("type")==MsgType.Req or method==".lq.FastTest.authGame":
                    self._sync_pending=True
                    self._action_epoch+=1
                    self._pending_hero_prompt_since=None
                    self._latest_operation_list=[]
                    self._followup_stage=None
                    self._feedback_events.append((time.monotonic(),self._action_epoch,dict(type="session_reset")))
                    self._verify_cond.notify_all()
                elif msg.get("type")==MsgType.Res:
                    self._sync_pending=False
        if method==".lq.ActionPrototype" and isinstance(msg.get("data"),dict) and isinstance(msg["data"].get("data"),dict):
            if not msg["data"]["data"].get("_schema_missing"):
                self._sync_pending=False
        if method == ".lq.FastTest.authGame":
            member = msg.get("member")
            if member and not bridge.accountId:
                try:
                    bridge.accountId = int(member)
                except Exception:
                    pass
            msg_data = msg.get("data")
            if (
                msg.get("type") == MsgType.Res
                and isinstance(msg_data, dict)
                and bridge.accountId == 0
                and isinstance(msg_data.get("seat_list"), list)
            ):
                non_zero = [int(s) for s in msg_data["seat_list"] if int(s or 0) > 0]
                if len(non_zero) == 1:
                    bridge.accountId = non_zero[0]

        # Sync active tablecloth / tile-face skin IDs into isolated SkinProfileManager
        if method in (".lq.Lobby.fetchAllCommonViews", ".lq.Lobby.saveCommonViews", ".lq.Lobby.useCommonView") and isinstance(msg_data, dict):
            try:
                from backend.skin_profiles import get_skin_profile_manager
                smgr = get_skin_profile_manager()
                if method == ".lq.Lobby.saveCommonViews" and isinstance(msg_data.get("views"), list):
                    smgr.update_from_view_slots(msg_data["views"])
                elif method == ".lq.Lobby.fetchAllCommonViews" and isinstance(msg_data.get("views"), list):
                    use_i = int(msg_data.get("use", 0) or 0)
                    vlist = msg_data["views"]
                    if 0 <= use_i < len(vlist) and isinstance(vlist[use_i], dict):
                        smgr.update_from_view_slots(vlist[use_i].get("values") or [])
                elif method == ".lq.Lobby.useCommonView":
                    smgr.refresh_from_relay_account(bridge.accountId or None)
            except Exception:
                pass

        # Capture ranked eligibility levels & lobby queue feedback for Auto-Next
        msg_data = msg.get("data")
        if method in (
            ".lq.Lobby.login",
            ".lq.Lobby.emailLogin",
            ".lq.Lobby.oauth2Login",
            ".lq.Lobby.fastLogin",
            ".lq.Lobby.fetchAccountInfo",
            ".lq.NotifyAccountUpdate",
        ) and isinstance(msg_data, dict):
            self._ingest_account_rank_payload(msg_data)

        # Lobby re-login after network drop / reconnect popup invalidates any prior server-side match queue!
        if method in (
            ".lq.Lobby.login",
            ".lq.Lobby.emailLogin",
            ".lq.Lobby.oauth2Login",
            ".lq.Lobby.fastLogin",
        ) and msg.get("type") == MsgType.Res:
            should_resume_after_relogin = False
            with self._lock:
                had_stale_queue = bool(self._match_queue_confirmed or self._match_queue_protocol_confirmed)
                self._match_queue_confirmed = False
                self._match_queue_protocol_confirmed = False
                self._auto_next_match_error = None
                self._auto_next_state["cancel_pending"] = False
                if had_stale_queue or self._auto_next_state.get("phase") in ("matching", "reconnecting"):
                    self._auto_next_state["phase"] = "navigating"
                    self._auto_next_state["last_action"] = "检测到断线重登，已清空失效队列并自动恢复匹配"
                    self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                in_active_game = bool(self.state_engine.kyoku_active and not self._game_closed)
                thread_alive = bool(self._auto_next_thread is not None and self._auto_next_thread.is_alive())
                if (
                    async_real_click
                    and not force_queue
                    and self.config.auto_next_enabled
                    and self.config.execution_mode == "real"
                    and not in_active_game
                    and not thread_alive
                    and not self._auto_next_state.get("active")
                    and str(self._auto_next_state.get("abort_reason") or "") != "hud_manual_abort"
                ):
                    should_resume_after_relogin = True
            self._auto_next_wake_event.set()
            if should_resume_after_relogin:
                threading.Thread(
                    target=self.start_auto_next_sequence,
                    kwargs={"trigger": "reconnect_recovery", "async_run": True, "require_enabled": True},
                    daemon=True,
                    name="auto-next-relogin-recovery",
                ).start()

        if method in (".lq.Lobby.matchGame", ".lq.Lobby.startUnifiedMatch"):
            if msg.get("type") == MsgType.Req:
                with self._lock:
                    self._match_req_seq += 1
                    self._match_queue_confirmed = True
                    self._match_queue_protocol_confirmed = True
                    self._match_queue_confirmed_at = time.monotonic()
                self._auto_next_wake_event.set()
            elif msg.get("type") == MsgType.Res and isinstance(msg_data, dict):
                err_obj = msg_data.get("error")
                if isinstance(err_obj, dict) and err_obj:
                    self._handle_match_game_error(err_obj)
                elif err_obj:
                    self._handle_match_game_error({"error": str(err_obj)})
                else:
                    with self._lock:
                        if self._match_req_seq == 0:
                            self._match_req_seq += 1
                        self._match_queue_confirmed = True
                        self._match_queue_protocol_confirmed = True
                        self._match_queue_confirmed_at = time.monotonic()
                    self._auto_next_wake_event.set()

        if method == ".lq.Lobby.fetchCurrentMatchInfo" and msg.get("type") == MsgType.Res and isinstance(msg_data, dict):
            has_active_match = bool(
                msg_data.get("match_info")
                or msg_data.get("in_match")
                or (isinstance(msg_data.get("matches"), list) and len(msg_data.get("matches") or []) > 0)
            )
            if has_active_match:
                with self._lock:
                    self._match_req_seq += 1
                    self._match_queue_confirmed = True
                    self._match_queue_protocol_confirmed = True
                    self._match_queue_confirmed_at = time.monotonic()
                self._auto_next_wake_event.set()

        if method in (".lq.Lobby.cancelMatch", ".lq.Lobby.cancelUnifiedMatch") and msg.get("type") == MsgType.Res:
            with self._lock:
                if isinstance(msg_data,dict) and msg_data.get("error"):
                    return {"ok":False,"reason":"cancel_rejected","mjai_events":[],"decisions":[]}
                self._match_queue_confirmed = False
                self._match_queue_protocol_confirmed = False
                self._auto_next_state["cancel_pending"]=False
                if self._auto_next_state.get("phase") == "matching":
                    self._auto_next_state["phase"] = "cancelled"
                    self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
            self._auto_next_wake_event.set()

        if method == ".lq.NotifyMatchGameStart":
            with self._lock:
                if self._auto_next_state.get("active") or self._auto_next_state.get("phase") == "matching":
                    self._stats["auto_next_matches_started"] += 1
                    self._auto_next_state["games_started"] = int(self._auto_next_state.get("games_started", 0)) + 1
                    self._auto_next_state["phase"] = "matched_starting"
                    self._auto_next_state["last_action"] = "匹配成功，正在进入对局"
                    self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                self._auto_next_match_started = True
                self._match_started_at = time.monotonic()
                self._match_queue_confirmed = False
                self._match_queue_protocol_confirmed = False
                self._auto_next_state["cancel_pending"]=False
            self._clear_anomaly("auto_next_match_error")
            self._auto_next_wake_event.set()
            return {"ok": True, "method": method, "matched": True, "mjai_events": [], "decisions": []}

        if method in (".lq.NotifyGameEndResult", ".lq.NotifyGameTerminate"):
            with self._lock:
                if self._game_closed:
                    return {"ok":True,"game_ended":True,"duplicate":True}
                self._game_closed=True
                self._delay_game+=1
                self._followup_stage=None
                self._round_identity=None
                self._relay_lost=False
                self._relay_phase="ended"
                self._feedback_events.append((time.monotonic(),self._action_epoch,dict(type="end_game")))
                self._action_epoch+=1
                self._pending_hero_prompt_since=None
                self._latest_operation_list=[]
                self._verify_cond.notify_all()
                self._auto_next_state["games_finished"] = int(self._auto_next_state.get("games_finished", 0)) + 1
                self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                should_start = bool(
                    self.config.auto_next_enabled
                    and self.config.execution_mode == "real"
                    and not force_queue
                )
            self._record_trace("GAME_END", f"对局结束 ({method})，auto_next={self.config.auto_next_enabled}")
            review_res = self.trigger_post_match_review(reason=method, async_run=bool(async_real_click))
            if should_start:
                result=self.start_auto_next_sequence(trigger=method.removeprefix(".lq."), async_run=bool(async_real_click),require_enabled=True)
                should_start=bool(result.get("started"))
            return {"ok": True, "method": method, "game_ended": True, "auto_next_started": should_start, "auto_review": review_res, "mjai_events": [], "decisions": []}

        self._capture_majsoul_round_outcome(msg)
        events = bridge.feed_events(msg) or []
        batch_ops = ()
        if method in (".lq.ActionPrototype", ".lq.FastTest.syncGame", ".lq.FastTest.enterGame"):
            op = bridge.operation if isinstance(bridge.operation, dict) else {}
            op_list = op.get("operation_list") or []
            op_seat = op.get("seat")
            with self._lock:
                if op_list and (op_seat is None or int(op_seat) == int(bridge.seat)):
                    batch_ops = tuple(dict(o) for o in op_list if isinstance(o,dict))
                self._latest_operation_list = list(batch_ops)

        decisions_out: List[Dict[str, Any]] = []
        for idx, ev in enumerate(events):
            ev_type = ev.get("type")
            if ev_type == "start_game" and self.state_engine.game_started:
                self.reset_session(hero_seat=bridge.seat, is_3p=bridge.is_3p)
            if (
                ev_type == "tsumo"
                and ev.get("pai") not in (None, "", "?")
                and ev.get("actor") is not None
                and int(ev["actor"]) != int(bridge.seat)
            ):
                real_seat = int(ev["actor"])
                old_seat = int(bridge.seat)
                if (
                    0 <= old_seat < 4
                    and 0 <= real_seat < 4
                    and self.state_engine.hands[old_seat]
                    and "?" not in self.state_engine.hands[old_seat]
                    and all(t == "?" for t in self.state_engine.hands[real_seat])
                ):
                    self.state_engine.hands[real_seat] = list(self.state_engine.hands[old_seat])
                    self.state_engine.hands[old_seat] = ["?"] * len(self.state_engine.hands[real_seat])
                bridge.seat = real_seat
                self.state_engine.hero_seat = real_seat
            eff_seat = (
                int(bridge.seat)
                if (bridge.accountId > 0 or not self.state_engine.game_started)
                else int(self.state_engine.hero_seat)
            )
            if eff_seat != int(bridge.seat):
                bridge.seat = eff_seat
            # reach, reach_accepted and dora can precede the playable event.
            # Intermediate processing intentionally clears the live list.
            is_last = idx == (len(events) - 1)
            allow_query = bool(
                is_last
                and (
                    batch_ops
                    or ev_type == "tsumo"
                    or (
                        ev_type in ("chi", "pon")
                        and ev.get("actor") is not None
                        and int(ev.get("actor")) == eff_seat
                    )
                )
            )
            res = self.process_mjai_event(
                ev,
                seat=eff_seat,
                is_3p=bridge.is_3p,
                operation_list=list(batch_ops) if is_last else [],
                allow_query=allow_query,
                force_queue=force_queue,
                async_real_click=(async_real_click and is_last),
            )
            if res is not None:
                decisions_out.append(res)

        return {
            "ok": True,
            "method": method,
            "mjai_events": events,
            "decisions": decisions_out,
        }

    @staticmethod
    def _extract_ev_and_shanten(
        best_action: Optional[str],
        decision_analysis: Optional[Dict[str, Any]],
        risk_analysis: Optional[Dict[str, Any]],
    ) -> Tuple[Optional[int], Optional[int], Optional[float], Optional[float]]:
        dec = decision_analysis or {}
        risk = risk_analysis or {}
        shanten = risk.get("shanten")
        ukeire_obj = risk.get("effective_ukeire")
        ukeire = ukeire_obj.get("count") if isinstance(ukeire_obj, dict) else None
        ev_val: Optional[float] = None
        q_raw_val: Optional[float] = None
        action_scores = dec.get("action_scores")
        if isinstance(action_scores, dict) and best_action and best_action in action_scores:
            entry = action_scores[best_action]
            if isinstance(entry, dict):
                ev_val = entry.get("expected_value")
                q_raw_val = entry.get("q_raw")
        if ev_val is None and isinstance(dec.get("ranked_options"), list) and dec["ranked_options"]:
            top = dec["ranked_options"][0]
            if isinstance(top, dict):
                ev_val = top.get("expected_value", top.get("q_norm"))
                q_raw_val = top.get("q_raw", q_raw_val)
        return (
            int(shanten) if shanten is not None else None,
            int(ukeire) if ukeire is not None else None,
            round(float(ev_val), 2) if ev_val is not None else None,
            round(float(q_raw_val), 5) if q_raw_val is not None else None,
        )

    def _validate_decision_against_hand(
        self,
        decision: DecisionResult,
        *,
        hero_seat: int,
    ) -> Tuple[DecisionResult, Optional[str]]:
        """Ensure any discard decision matches an actual tile held by hero (prevent stale/phantom discards)."""
        best = str(decision.best_action or "")
        if not best.startswith("discard:"):
            return decision, None
        target_tile = best.split(":", 1)[1].strip()
        hand = list(self.state_engine.hands[hero_seat])
        tsumo = self.state_engine.tsumohai[hero_seat]
        held = hand + ([tsumo] if (tsumo and tsumo != "?") else [])
        if "?" in hand or not held:
            return decision, f"当前手牌包含未知占位牌 {hand}，拒绝执行无依据切牌 ({best})"

        if target_tile.split(":")[0] in held:
            return decision,None
        return decision,f"Exact discard {target_tile} absent from current hand"

    def resync_majsoul_messages(
        self,
        messages: Sequence[Dict[str, Any]],
        *,
        force_queue: bool = True,
        state_only: bool = False,
    ) -> Dict[str, Any]:
        """Restore current round. Automatic recovery never dispatches a buffered action."""
        if not messages:
            return {"ok": False, "replayed": 0, "kyoku_active": self.state_engine.kyoku_active}
        bridge = self.runtime.majsoul_bridge
        hero_seat = int(bridge.seat if bridge.seat is not None else self.state_engine.hero_seat)
        self.reset_session(hero_seat=hero_seat, is_3p=bool(bridge.is_3p))
        bridge._reset_state()
        total = len(messages)
        replayed = 0
        last_out: Optional[Dict[str, Any]] = None
        for idx, raw_msg in enumerate(messages):
            if not isinstance(raw_msg, dict) or "method" not in raw_msg:
                continue
            is_final = (idx == total - 1)
            if state_only or not is_final:
                # Apply cleanly without sending clicks for past historical actions
                prev_mode = self.config.execution_mode
                try:
                    msg = dict(raw_msg)
                    if "type" in msg:
                        msg["type"] = self._normalize_msg_type(msg["type"])
                    if str(msg.get("method") or "") == ".lq.FastTest.authGame":
                        member = msg.get("member")
                        if member and not bridge.accountId:
                            try:
                                bridge.accountId = int(member)
                            except Exception:
                                pass
                    evs = bridge.feed_events(msg) or []
                    for ev in evs:
                        if ev.get("type") == "start_game" and self.state_engine.game_started:
                            self.reset_session(hero_seat=bridge.seat, is_3p=bridge.is_3p)
                        self.process_mjai_event(
                            ev,
                            seat=bridge.seat,
                            is_3p=bridge.is_3p,
                            operation_list=[],
                            allow_query=False,
                            force_queue=True,
                        )
                    replayed += 1
                finally:
                    self.config.execution_mode = prev_mode
            else:
                last_out = self.process_majsoul_message(raw_msg, force_queue=force_queue)
                replayed += 1
        snap = self.state_engine.get_snapshot()
        final_ops = list((getattr(bridge, "operation", None) or {}).get("operation_list") or [])
        with self._lock:
            if final_ops:
                self._latest_operation_list = final_ops
            if self.state_engine.kyoku_active:
                hs = int(self.state_engine.hero_seat)
                h_tiles = list(self.state_engine.hands[hs]) if 0 <= hs < 4 else []
                h_actionable = (len(h_tiles) % 3 == 2) and ("?" not in h_tiles)
                if final_ops or h_actionable:
                    self._awaiting_hero_epoch = int(self._action_epoch)
                    self._pending_hero_prompt_since = time.time()
        self._publish_hud("resync", mjai_msg=self.state_engine.last_event, decision=self._last_decision)
        return {
            "ok": True,
            "replayed": replayed,
            "kyoku_active": self.state_engine.kyoku_active,
            "hero_seat": self.state_engine.hero_seat,
            "hero_hand": snap.get("hero_hand"),
            "last_decisions": last_out.get("decisions") if isinstance(last_out, dict) else [],
        }

    def decide_now(
        self,
        *,
        execute: Optional[bool] = None,
        force_queue: bool = False,
    ) -> Dict[str, Any]:
        """Run an immediate on-demand decision on current live/runtime table state (for HUD 立即决策)."""
        t0 = time.perf_counter()
        self.maybe_auto_switch_real_mode(source="decide_now")
        query_epoch=self._action_epoch
        query_start=time.monotonic()

        decision: Optional[DecisionResult] = None
        riichi_discard: Optional[str] = None
        mortal_ms = 0.0
        source = "live_state_engine"
        focus_seat = int(getattr(self.runtime, "focus_seat", 0) or 0)
        has_live_telemetry = bool(
            self.state_engine.total_events_processed > 0
            or self._stats.get("majsoul_messages", 0) > 0
            or getattr(self.runtime, "live_relay", None) is not None
        )

        if self.state_engine.kyoku_active and (
            self.state_engine.total_events_processed > 0
            or bool(self.state_engine.hands[self.state_engine.hero_seat])
        ):
            hero_seat = int(self.state_engine.hero_seat)
            hand_now = list(self.state_engine.hands[hero_seat])
            if "?" in hand_now or not hand_now:
                return {
                    "ok": False,
                    "error": f"当前手牌未同步完整 ({len(hand_now)}张)，请等待发牌/重同步或下一局开始",
                    "execution_mode": self.config.execution_mode,
                    "total_decisions": 0,
                    "decisions": [],
                    "anomalies": self.get_anomalies(),
                }
            ops = list(self._latest_operation_list)
            last_ev = self.state_engine.last_event or {"type": "tsumo", "actor": hero_seat}
            decision, riichi_discard, mortal_ms = self._query_mortal_with_decision(last_ev, ops)
            if decision is not None:
                decision, hand_err = self._validate_decision_against_hand(decision, hero_seat=hero_seat)
                if hand_err:
                    return {
                        "ok": False,
                        "error": hand_err,
                        "execution_mode": self.config.execution_mode,
                        "total_decisions": 0,
                        "decisions": [],
                        "anomalies": self.get_anomalies(),
                    }
                with self._lock:
                    if query_epoch!=self._action_epoch:
                        return dict(ok=False,error="牌局已更新，已丢弃旧建议",decisions=[])
                self._publish_hud("decide_now", mjai_msg=last_ev, decision=decision,expected_epoch=query_epoch)
        elif has_live_telemetry:
            # Live Majsoul stream exists, NEVER fall back to fake offline seed=42 dummy hand!
            return {
                "ok": False,
                "error": "对局中尚未同步本局完整手牌 (ActionNewRound)，等待同步或下一局开始后再试",
                "execution_mode": self.config.execution_mode,
                "total_decisions": 0,
                "decisions": [],
                "anomalies": self.get_anomalies(),
            }
        if decision is None and not has_live_telemetry:
            # Fallback 1: ONLY when no live Majsoul relay is active (local practice env preview / API smoke)
            snap = {}
            try:
                snap = self.runtime.snapshot() if hasattr(self.runtime, "snapshot") else {}
            except Exception:
                snap = {}

            obs_map = getattr(self.runtime, "obs_map", None)
            obs = obs_map.get(focus_seat) if isinstance(obs_map, dict) else None
            if obs is not None and obs.own_hand.tiles:
                source = "consumer_local_env"
                tiles = list(obs.own_hand.tiles)
                tsumo = obs.own_hand.drawn_tile or (tiles[-1] if len(tiles) % 3 == 2 else None)
                tehais_13 = list(tiles[:-1] if (tsumo and len(tiles) % 3 == 2 and tiles[-1] == tsumo) else tiles[:13])
                winds = ("E", "S", "W", "N")
                rw = winds[obs.public_table.round_wind_index % 4]
                dora_m = obs.public_table.dora_indicators[0] if obs.public_table.dora_indicators else "1m"
                tehais_all = [["?"] * 13 for _ in range(4)]
                tehais_all[focus_seat] = tehais_13
                synth_events = [
                    json.dumps({"type": "start_game"}, separators=(",", ":")),
                    json.dumps(
                        {
                            "type": "start_kyoku",
                            "bakaze": rw,
                            "dora_marker": dora_m,
                            "kyoku": int(obs.public_table.kyoku),
                            "honba": int(obs.public_table.honba),
                            "kyotaku": int(obs.public_table.kyotaku),
                            "oya": int(obs.public_table.oya),
                            "scores": list(obs.public_table.scores),
                            "tehais": tehais_all,
                        },
                        separators=(",", ":"),
                    ),
                ]
                if tsumo:
                    synth_events.append(
                        json.dumps({"type": "tsumo", "actor": focus_seat, "pai": tsumo}, separators=(",", ":"))
                    )
                t_m0 = time.perf_counter()
                try:
                    resp = self.mortal_client.evaluate(
                        seat=focus_seat,
                        events=synth_events,
                        at_kan_select=False,
                        timeout=float(self.config.mortal_timeout_sec),
                    )
                    mortal_ms = (time.perf_counter() - t_m0) * 1000.0
                    self._clear_anomaly("mortal_timeout")
                    self._clear_anomaly("mortal_error")
                    decision = self.decision_engine.decide(
                        resp,
                        hand_tiles=tehais_13,
                        last_event={"type": "tsumo", "actor": focus_seat, "pai": tsumo or ""},
                        seat=focus_seat,
                        tsumohai=tsumo,
                        melds_count=len(obs.own_hand.melds),
                    )
                except Exception as exc:
                    mortal_ms = (time.perf_counter() - t_m0) * 1000.0
                    _logger.debug("decide_now Mortal fallback to runtime last_decision: %s", exc)

                if decision is None:
                    last_dec = getattr(self.runtime, "last_decision", None)
                    dec_an = dict(snap.get("decision_analysis") or {})
                    risk_an = dict(snap.get("risk_analysis") or {})
                    best_act = None
                    if last_dec is not None:
                        act_type = getattr(getattr(last_dec, "action", None), "type", None) or "discard"
                        tile = getattr(getattr(last_dec, "action", None), "tile", None)
                        best_act = f"{act_type}:{tile}" if tile else str(act_type)
                    if not best_act and snap.get("discard_efficiency"):
                        top_eff = snap["discard_efficiency"][0]
                        best_act = f"discard:{top_eff['tile']}"
                    if best_act:
                        sh, uk, ev_v, qr = self._extract_ev_and_shanten(best_act, dec_an, risk_an)
                        if uk is None and snap.get("discard_efficiency"):
                            sh = snap["discard_efficiency"][0].get("shanten")
                            uk = snap["discard_efficiency"][0].get("ukeire")
                        elapsed_ms = (time.perf_counter() - t0) * 1000.0
                        summary = {
                            "ok": True,
                            "source": "consumer_local_fallback",
                            "execution_mode": self.config.execution_mode,
                            "best_action": best_act,
                            "mortal_best_action": best_act,
                            "shanten": sh,
                            "ukeire": uk,
                            "ev": ev_v,
                            "q_raw": qr,
                            "mortal_latency_ms": round(mortal_ms, 2),
                            "pipeline_latency_ms": round(elapsed_ms, 2),
                            "executed": False,
                            "decision_analysis": dec_an,
                            "risk_analysis": risk_an,
                            "timestamp_ms": int(time.time() * 1000),
                        }
                        with self._lock:
                            self._last_decision_summary = dict(summary)
                        return {
                            "ok": True,
                            "execution_mode": self.config.execution_mode,
                            "source": "consumer_local_fallback",
                            "total_decisions": 1,
                            "avg_mortal_latency_ms": round(mortal_ms, 2),
                            "avg_decision_latency_ms": round(elapsed_ms, 2),
                            "elapsed_ms": round(elapsed_ms, 2),
                            "decisions": [summary],
                            "recommendation": summary,
                            "anomalies": self.get_anomalies(),
                        }

        if decision is None:
            if self._last_decision_summary:
                prev = dict(self._last_decision_summary)
                prev["source"] = "cached_last_decision"
                return {
                    "ok": True,
                    "execution_mode": self.config.execution_mode,
                    "source": "cached_last_decision",
                    "total_decisions": 1,
                    "avg_mortal_latency_ms": float(prev.get("mortal_latency_ms") or 0.0),
                    "avg_decision_latency_ms": float(prev.get("pipeline_latency_ms") or 0.0),
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "decisions": [prev],
                    "recommendation": prev,
                    "anomalies": self.get_anomalies(),
                }
            return {
                "ok": False,
                "error": "当前暂无活跃对局或可决策手牌",
                "execution_mode": self.config.execution_mode,
                "total_decisions": 0,
                "decisions": [],
                "anomalies": self.get_anomalies(),
            }

        should_exec = bool(execute) if execute is not None else (self.config.execution_mode == "real")
        exec_res: Dict[str, Any] = {"executed": False}
        hero_seat = int(self.state_engine.hero_seat if self.state_engine.game_started else focus_seat)
        if should_exec:
            with self._lock:
                if self._action_epoch!=query_epoch:
                    return dict(ok=False,error="牌局已更新，已取消旧操作",decisions=[])
                cur_epoch = query_epoch
                is_live_stream = self._stats.get("majsoul_messages", 0) > 0
            actions = self._build_action_payloads(
                decision,
                riichi_discard_tile=riichi_discard,
                operation_list=self._latest_operation_list,
                force_queue=force_queue,
            )
            if actions:
                actions[0]["_prompt_start"]=query_start
                actions[0]["_redecision"]=True
                for payload in actions:
                    _bind_followup(payload,self._followup_stage,payload.get("last_event"),self.state_engine.hero_seat)
                exec_res = self._execute_real_actions(
                    actions,
                    force_queue=force_queue,
                    expected_epoch=cur_epoch,
                    verify_click=(not force_queue and is_live_stream),
                )

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        sh, uk, ev_v, qr = self._extract_ev_and_shanten(
            decision.best_action,
            decision.decision_analysis,
            decision.risk_analysis,
        )
        summary = {
            "ok": True,
            "source": source,
            "execution_mode": self.config.execution_mode,
            "best_action": decision.best_action,
            "mortal_best_action": decision.mortal_best_action,
            "shanten": sh,
            "ukeire": uk,
            "ev": ev_v,
            "q_raw": qr,
            "mortal_latency_ms": round(mortal_ms, 2),
            "pipeline_latency_ms": round(elapsed_ms, 2),
            "executed": bool(exec_res.get("executed")),
            "click_ok": exec_res.get("ok"),
            "delivery": exec_res.get("steps"),
            "decision_analysis": decision.decision_analysis,
            "risk_analysis": decision.risk_analysis,
            "timestamp_ms": int(time.time() * 1000),
        }
        with self._lock:
            if query_epoch!=self._action_epoch:
                return dict(ok=True,executed=bool(exec_res.get("executed")),decisions=[summary],superseded=True)
            self._last_decision = decision
            self._latest_decision_analysis = _hud_analysis(decision)
            self._latest_risk_analysis = dict(decision.risk_analysis)
            self._last_decision_summary = dict(summary)
        return {
            "ok": True,
            "execution_mode": self.config.execution_mode,
            "source": source,
            "total_decisions": 1,
            "avg_mortal_latency_ms": round(mortal_ms, 2),
            "avg_decision_latency_ms": round(elapsed_ms, 2),
            "elapsed_ms": round(elapsed_ms, 2),
            "decisions": [summary],
            "recommendation": summary,
            "anomalies": self.get_anomalies(),
        }

    def run_round(
        self,
        items: Sequence[Dict[str, Any]],
        *,
        reset: bool = True,
        hero_seat: Optional[int] = None,
        force_queue: bool = False,
    ) -> Dict[str, Any]:
        """Process a batch of Majsoul protocol dicts or MJAI events and return metrics."""
        t0 = time.perf_counter()
        if reset:
            self.reset_session(hero_seat=hero_seat)

        start_decisions = len(self._recent_decisions)
        baseline_stats = dict(self._stats)
        flushed_before = int(self.training_recorder.get_stats()["flushed_count"])
        round_decisions: List[Dict[str, Any]] = []
        processed_events = 0

        for item in items:
            if not isinstance(item, dict):
                continue
            if "method" in item:
                out = self.process_majsoul_message(item, force_queue=force_queue)
                processed_events += len(out.get("mjai_events") or [])
                round_decisions.extend(out.get("decisions") or [])
            else:
                ev = item.get("mjai_event") if isinstance(item.get("mjai_event"), dict) else item
                op_list = item.get("operation_list")
                allow_query = bool(item.get("allow_query", True))
                res = self.process_mjai_event(
                    ev,
                    seat=hero_seat,
                    operation_list=op_list if isinstance(op_list, list) else None,
                    allow_query=allow_query,
                    force_queue=force_queue,
                )
                processed_events += 1
                if res is not None:
                    round_decisions.append(res)

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        n_dec = len(round_decisions)
        avg_mortal = (
            sum(d["mortal_latency_ms"] for d in round_decisions) / n_dec if n_dec else 0.0
        )
        avg_pipe = (
            sum(d["pipeline_latency_ms"] for d in round_decisions) / n_dec if n_dec else 0.0
        )

        click_attempts = int(self._stats["real_click_attempts"] - baseline_stats["real_click_attempts"])
        clicks_ok = int(self._stats["real_clicks_succeeded"] - baseline_stats["real_clicks_succeeded"])
        win32_ok = int(self._stats["win32_clicks"] - baseline_stats["win32_clicks"])
        fallbacks = int(self._stats["click_queue_fallbacks"] - baseline_stats["click_queue_fallbacks"])
        click_failed = int(self._stats["clicks_failed"] - baseline_stats["clicks_failed"])
        mortal_timeouts = int(self._stats["mortal_timeouts"] - baseline_stats["mortal_timeouts"])
        success_rate = (clicks_ok / click_attempts) if click_attempts > 0 else None
        self.training_recorder.flush_pending(
            state_engine=self.state_engine,
            reason="run_round_complete",
        )
        flushed_samples = int(self.training_recorder.get_stats()["flushed_count"]) - flushed_before

        return {
            "ok": True,
            "execution_mode": self.config.execution_mode,
            "processed_items": len(items),
            "processed_mjai_events": processed_events,
            "total_decisions": n_dec,
            "avg_mortal_latency_ms": round(avg_mortal, 2),
            "avg_decision_latency_ms": round(avg_pipe, 2),
            "elapsed_ms": round(elapsed_ms, 2),
            "click_attempts": click_attempts,
            "clicks_succeeded": clicks_ok,
            "win32_clicks": win32_ok,
            "click_queue_fallbacks": fallbacks,
            "clicks_failed": click_failed,
            "click_success_rate": round(success_rate, 4) if success_rate is not None else None,
            "mortal_timeouts": mortal_timeouts,
            "training_samples_flushed": flushed_samples,
            "training_recorder": self.training_recorder.get_stats(),
            "anomalies": self.get_anomalies(),
            "decisions": round_decisions if n_dec <= 100 else round_decisions[max(0, start_decisions):][-100:],
        }

    # ---------------------------------------------------------------- 全自动连续匹配（Auto-Next）引擎

    def _log_auto_next_error(
        self,
        code: str,
        message: str,
        *,
        severity: str = "error",
        details: Optional[Dict[str, Any]] = None,
        exc: Optional[BaseException] = None,
    ) -> Dict[str, Any]:
        """Log severe Auto-Next errors persistently to disk, HUD anomalies, and state."""
        tb_str = None
        if exc is not None:
            tb_str = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-2400:]
        now_ms = int(time.time() * 1000)
        entry = {
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
            "timestamp_ms": now_ms,
            "severity": str(severity),
            "code": str(code),
            "message": str(message),
            "tier": self._auto_next_state.get("active_tier") or self.config.auto_next_tier,
            "players": self.config.auto_next_players,
            "round_mode": self.config.auto_next_round_mode,
            "phase": self._auto_next_state.get("phase"),
            "details": dict(details or {}),
            "traceback": tb_str,
        }
        if severity in ("error", "critical"):
            _logger.error("[AutoNext:%s] %s | %s", code, message, entry["details"])
        else:
            _logger.warning("[AutoNext:%s] %s | %s", code, message, entry["details"])

        with self._lock:
            self._stats["auto_next_errors"] += 1
            self._auto_next_errors.append(entry)
            self._auto_next_state["last_error"] = {
                "code": entry["code"],
                "severity": entry["severity"],
                "message": entry["message"],
                "timestamp_ms": now_ms,
            }
            self._auto_next_state["updated_at_ms"] = now_ms

        self._record_anomaly(
            code,
            severity,
            message,
            active=(severity in ("error", "critical")),
            details=entry["details"],
        )
        try:
            self._auto_next_error_log_path.parent.mkdir(parents=True, exist_ok=True)
            with self._auto_next_error_log_path.open("a", encoding="utf-8") as fp:
                fp.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception as write_exc:
            _logger.warning("Failed to append auto_next_errors.log: %s", write_exc)
        self._save_auto_next_debug_snapshot(code=str(code), now_ms=now_ms)
        return entry

    def _save_auto_next_debug_snapshot(self, *, code: str, now_ms: int) -> None:
        frame = getattr(self, "_last_probe_frame_rgb", None)
        if frame is None:
            return
        try:
            dbg_dir = self._auto_next_debug_dir
            dbg_dir.mkdir(parents=True, exist_ok=True)
            safe_code = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in str(code))[:40]
            out_path = dbg_dir / f"{now_ms}_{safe_code}.png"
            Image.fromarray(frame, mode="RGB").save(out_path)
            existing = sorted(dbg_dir.glob("*.png"), key=lambda p: p.stat().st_mtime)
            for old in existing[:-24]:
                old.unlink(missing_ok=True)
        except Exception:
            pass

    def _refresh_tier_eligibility_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            players = self.config.auto_next_players
            if players == "3p":
                level_id = self._hero_level3_id
                rank_source = "telemetry" if level_id is not None else None
            else:
                real_level_id = self._hero_level_id
                visual_level_id = self._visual_badge_level_id if real_level_id is None else None
                level_id = real_level_id if real_level_id is not None else visual_level_id
                rank_source = (
                    "telemetry"
                    if real_level_id is not None
                    else (self._visual_badge_source or "visual_badge")
                    if visual_level_id is not None
                    else None
                )
            blocked = set(self._runtime_blocked_tiers)
            res = resolve_highest_eligible_tier(
                requested_tier=self.config.auto_next_tier,
                players=players,
                hero_level_id=level_id,
                blocked_tiers=sorted(blocked),
            )
            tier_decisions: Dict[str, str] = {}
            for t in RANKED_TIER_ORDER:
                chk = evaluate_ranked_tier_eligibility(t, players=players, hero_level_id=level_id)
                tier_decisions[t] = "No" if (t in blocked or not chk["eligible"]) else "Yes"
            eligible_tiers = [t for t in RANKED_TIER_ORDER if tier_decisions[t] == "Yes"]
            selected_tier = res["resolved_tier"] if res.get("eligible") else None
            primary_level = extract_primary_level(level_id, players=players)
            out = {
                **res,
                "tier_decisions": tier_decisions,
                "eligible_tiers": eligible_tiers,
                "selected_tier": selected_tier,
                "primary_level": primary_level,
                "rank_source": rank_source,
            }
            self._auto_next_state["eligible_tiers"] = eligible_tiers
            self._auto_next_state["tier_decisions"] = tier_decisions
            self._auto_next_state["active_tier"] = selected_tier
            self._auto_next_state["tier_label"] = RANKED_TIER_LABELS.get(selected_tier or "", selected_tier)
            self._auto_next_state["downgraded"] = bool(res.get("downgraded"))
            self._auto_next_state["downgrade_reason"] = res.get("reason")
            self._auto_next_state["hero_level_id"] = self._hero_level_id
            self._auto_next_state["hero_level3_id"] = self._hero_level3_id
            self._auto_next_state["visual_badge_level_id"] = self._visual_badge_level_id
            self._auto_next_state["rank_source"] = rank_source
            self._auto_next_state["hero_primary_level"] = primary_level
            self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
            return out

    def _ingest_visual_badge_rank(self, analysis: Optional[Any]) -> None:
        if analysis is None:
            return
        det = getattr(analysis, "details", None) or {}
        badge_pri = det.get("detected_badge_primary")
        if badge_pri not in (1, 2, 3):
            return
        synth_lid = 10000 + int(badge_pri) * 100 + 1
        badge_src = str(det.get("detected_badge_source") or "crest_badge")
        changed = False
        with self._lock:
            if self._hero_level_id is None and self._visual_badge_level_id != synth_lid:
                self._visual_badge_level_id = synth_lid
                self._visual_badge_source = badge_src
                changed = True
        if changed:
            self._record_trace(
                "RANK_BADGE_ESTIMATE",
                f"从左上角段位徽章识别账号为等级 {badge_pri} ({badge_src})，直接锁定匹配候选",
            )

    def _ingest_account_rank_payload(self, data: Dict[str, Any]) -> None:
        acc = data.get("account") if isinstance(data.get("account"), dict) else data
        if not isinstance(acc, dict):
            return
        # NotifyAccountUpdate wraps updates under "update" -> "numerical" / "level"
        upd = acc.get("update") if isinstance(acc.get("update"), dict) else None
        if upd is not None:
            acc = upd
        updated = False
        lv = acc.get("level")
        if isinstance(lv, dict) and lv.get("id"):
            try:
                self._hero_level_id = int(lv["id"])
                self._visual_badge_level_id = None
                self._visual_badge_source = None
                updated = True
            except Exception:
                pass
        lv3 = acc.get("level3")
        if isinstance(lv3, dict) and lv3.get("id"):
            try:
                self._hero_level3_id = int(lv3["id"])
                updated = True
            except Exception:
                pass
        if "gold" in acc and acc.get("gold") is not None:
            try:
                self._hero_gold = int(acc["gold"])
            except Exception:
                pass
        numerical = acc.get("numerical")
        if isinstance(numerical, list):
            for item in numerical:
                if isinstance(item, dict) and int(item.get("id") or 0) == 100002 and item.get("final") is not None:
                    try:
                        self._hero_gold = int(item["final"])
                    except Exception:
                        pass
        if updated:
            self._runtime_blocked_tiers.clear()
            snap = self._refresh_tier_eligibility_snapshot()
            try:
                self._account_rank_cache_path.parent.mkdir(parents=True, exist_ok=True)
                self._account_rank_cache_path.write_text(
                    json.dumps(
                        {
                            "hero_level_id": self._hero_level_id,
                            "hero_level3_id": self._hero_level3_id,
                            "hero_gold": self._hero_gold,
                            "updated_at_ms": int(time.time() * 1000),
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
            except Exception:
                pass
            self._record_trace(
                "RANK_SYNC",
                f"已同步账号段位 (4p={self._hero_level_id}, 3p={self._hero_level3_id}, gold={self._hero_gold}), 当前最优段位场={snap.get('selected_tier')}",
            )

    def _handle_match_game_error(self, err_obj: Dict[str, Any]) -> None:
        code = None
        try:
            code = int(err_obj.get("code")) if err_obj.get("code") is not None else None
        except Exception:
            code = None
        err_blob = (str(err_obj.get("json_param") or "") + " " + str(err_obj)).lower()
        is_client_outdated = bool(code == 151 or "standalonewindows" in err_blob or "版本过旧" in err_blob)
        is_maintenance = bool(
            code in (103, 1004, 1008)
            or any(k in err_blob for k in ("ip not allowed", "maintenance", "maint", "维护", "維護", "伺服器"))
        )
        with self._lock:
            cur_tier = self._auto_next_state.get("active_tier")
            self._auto_next_match_error = dict(err_obj, _maintenance=is_maintenance, _client_outdated=is_client_outdated)
            self._match_queue_confirmed = False
            self._match_queue_protocol_confirmed = False
            if not is_maintenance and not is_client_outdated and cur_tier in RANKED_TIER_ORDER:
                self._runtime_blocked_tiers.add(str(cur_tier))
                self._stats["auto_next_downgrades"] += 1
        self._refresh_tier_eligibility_snapshot()
        if is_client_outdated:
            self._log_auto_next_error(
                "auto_next_client_outdated",
                f"雀魂客户端版本过旧 (code={code})，请重启游戏更新到最新版本，保留 {cur_tier} 段位资格",
                severity="error",
                details={"tier": cur_tier, "error": err_obj},
            )
        elif is_maintenance:
            self._log_auto_next_error(
                "auto_next_server_maintenance",
                f"检测到雀魂服务器维护/临时限流 (code={code})，保留 {cur_tier} 段位资格，稍后自动重试",
                severity="warning",
                details={"tier": cur_tier, "error": err_obj},
            )
        else:
            self._log_auto_next_error(
                "auto_next_match_error",
                f"雀魂匹配返回错误 (tier={cur_tier}): {err_obj}，已自动标记为 No 并尝试降级可打最高段位",
                severity="warning",
                details={"tier": cur_tier, "error": err_obj},
            )
        self._auto_next_wake_event.set()

    def _get_interaction_bridge(self) -> Optional[Any]:
        executor = getattr(self.runtime, "real_executor", None)
        return getattr(executor, "interaction", None)

    def _vision_capture_and_analyze(
        self,
        *,
        expected_phase: Optional[str] = None,
        save_debug: bool = False,
    ) -> Tuple[Optional[Any], Optional[Dict[str, Any]]]:
        win = enrich_window_info(detect_game_window())
        if not win.get("detected") or not win.get("hwnd"):
            return None, win
        if bool(win.get("minimized")) and self.config.auto_refocus_window:
            ensure_game_window_focused(win, auto_refocus=True)
            time.sleep(0.25)
            win = enrich_window_info(detect_game_window())
        pair_det = capture_window_client_rgb_detail(win)
        if pair_det is None:
            return None, win
        frame_720, raw_16x9, tx_meta = pair_det
        cur_csize = tuple(tx_meta.get("client_size") or ()) if isinstance(tx_meta, dict) else ()
        if cur_csize and getattr(self, "_last_cv_client_size", None) != cur_csize:
            self._last_cv_client_size = cur_csize
            self._last_cv_calibration = None
            try:
                loc = self.runtime.real_executor._get_cv_locator()
                if loc is not None:
                    loc._last_hand_cache = None
                    loc._last_btn_cache = None
            except Exception:
                pass
        self._last_probe_frame_rgb = frame_720
        if save_debug:
            try:
                self._last_probe_image_path.parent.mkdir(parents=True, exist_ok=True)
                Image.fromarray(frame_720, mode="RGB").save(self._last_probe_image_path)
            except Exception:
                pass
        analysis = self.vision_recognizer.analyze_screen_state(
            frame_720,
            expected_phase=expected_phase,
            ocr_rgb=raw_16x9,
            viewport_transform=tx_meta,
        )
        cal_dict = (getattr(analysis, "details", None) or {}).get("cv_calibration")
        if isinstance(cal_dict, dict) and cal_dict.get("valid"):
            self._last_cv_calibration = dict(cal_dict)
        with self._lock:
            self._auto_next_state["last_screen"] = analysis.screen
            self._auto_next_state["last_confidence"] = round(float(analysis.confidence), 3)
            if isinstance(cal_dict, dict):
                self._auto_next_state["cv_calibration"] = cal_dict
            self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
        return analysis, win

    def _auto_next_click(
        self,
        vx: float,
        vy: float,
        label: str,
        *,
        force_foreground_fallback: bool = True,
        window_info: Optional[Dict[str, Any]] = None,
        client_xy_override: Optional[Tuple[float, float]] = None,
    ) -> bool:
        if label!="cancel_match" and (self._auto_next_cancel.is_set() or self._auto_next_match_started): return False
        bridge = self._get_interaction_bridge()
        if bridge is None or not hasattr(bridge, "click_viewport_xy"):
            self._log_auto_next_error("auto_next_no_bridge", f"交互桥未就绪，无法点击 {label}", severity="error")
            return False
        cfg_bg = self._effective_bg_mode()
        bg_mode = "post_message" if cfg_bg == "post_message" and not force_foreground_fallback else "send_input"
        click_kw: Dict[str, Any] = {
            "zone": "direct",
            "background_mode": bg_mode,
            "window_info": window_info,
        }
        if client_xy_override is not None:
            click_kw["client_xy_override"] = client_xy_override
        previous=getattr(_input_guard,"check",None)
        def guard():
            if label=="cancel_match" and not self._auto_next_state.get("cancel_pending"):
                raise RuntimeError("Queue already closed")
            if self._auto_next_match_started or (label!="cancel_match" and self._auto_next_cancel.is_set()):
                raise RuntimeError("Navigation cancelled before press")
            if window_info and window_info.get("hwnd") and window_info.get("client_rect"):
                if tuple(window_info["client_rect"])!=tuple(self.runtime.real_executor._client_snapshot(window_info["hwnd"])[:4]):
                    raise RuntimeError("Window moved while navigating")
        _input_guard.check=guard
        try:
            res=bridge.click_viewport_xy(vx,vy,**click_kw)
        except RuntimeError as exc:
            if self._auto_next_cancel.is_set() and label!="cancel_match": return False
            res=dict(ok=False,error=str(exc))
        finally:
            _input_guard.check=previous
        ok = bool(res.get("ok"))
        with self._lock:
            self._auto_next_state["last_action"] = f"click:{label} ({int(round(vx))},{int(round(vy))}) [{res.get('delivery_method', bg_mode)}]"
            self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
        if not ok:
            self._log_auto_next_error(
                "auto_next_click_failed",
                f"点击 {label} 失败: {res.get('error')}",
                severity="warning",
                details={"label": label, "xy": [vx, vy], "result": res},
            )
        return ok

    def _auto_next_scroll(
        self,
        vx: float,
        vy: float,
        delta_notches: int,
        *,
        force_foreground_fallback: bool = True,
        window_info: Optional[Dict[str, Any]] = None,
    ) -> bool:
        if (self._auto_next_cancel.is_set() or self._auto_next_match_started): return False
        bridge = self._get_interaction_bridge()
        if bridge is None or not hasattr(bridge, "scroll_viewport_xy"):
            return False
        cfg_bg = self._effective_bg_mode()
        bg_mode = "post_message" if cfg_bg == "post_message" and not force_foreground_fallback else "send_input"
        res = bridge.scroll_viewport_xy(
            vx,
            vy,
            delta_notches=int(delta_notches),
            zone="direct",
            background_mode=bg_mode,
            window_info=window_info,
        )
        return bool(res.get("ok"))

    def _auto_next_drag(
        self,
        vx0: float,
        vy0: float,
        vx1: float,
        vy1: float,
        *,
        window_info: Optional[Dict[str, Any]] = None,
    ) -> bool:
        if (self._auto_next_cancel.is_set() or self._auto_next_match_started): return False
        bridge = self._get_interaction_bridge()
        if bridge is None or not hasattr(bridge, "drag_viewport_xy"):
            return False
        res = bridge.drag_viewport_xy(vx0, vy0, vx1, vy1, zone="direct", window_info=window_info)
        return bool(res.get("ok"))

    def _apply_last_cv_calibration(self, vx: float, vy: float) -> Tuple[float, float]:
        cal = getattr(self, "_last_cv_calibration", None)
        if isinstance(cal, dict) and cal.get("valid") and int(cal.get("inliers", 0)) >= 2:
            sx = float(cal.get("scale_x", 1.0))
            sy = float(cal.get("scale_y", 1.0))
            ox = float(cal.get("offset_x", 0.0))
            oy = float(cal.get("offset_y", 0.0))
            if 0.90 <= sx <= 1.12 and 0.90 <= sy <= 1.12 and abs(ox) <= 85.0 and abs(oy) <= 65.0:
                return (sx * float(vx) + ox, sy * float(vy) + oy)
        return (float(vx), float(vy))

    def _pick_target_xy(self, analysis: Optional[Any], target_key: str, canonical_key: Optional[str] = None) -> Tuple[float, float]:
        if analysis is not None and isinstance(getattr(analysis, "targets", None), dict):
            tgt = analysis.targets.get(target_key)
            if tgt is not None:
                return (float(tgt.x_1280), float(tgt.y_720))
        ck = canonical_key or target_key
        if ck in CANONICAL_UI_POINTS_720P:
            return self._apply_last_cv_calibration(*CANONICAL_UI_POINTS_720P[ck])
        return (640.0, 360.0)

    def _pick_target_click_args(
        self,
        analysis: Optional[Any],
        target_key: str,
        canonical_key: Optional[str] = None,
    ) -> Tuple[float, float, Dict[str, Any]]:
        vx, vy = self._pick_target_xy(analysis, target_key, canonical_key)
        extra: Dict[str, Any] = {}
        if analysis is not None and isinstance(getattr(analysis, "targets", None), dict):
            tgt = analysis.targets.get(target_key)
            if tgt is not None and getattr(tgt, "raw_x", None) is not None and getattr(tgt, "raw_y", None) is not None:
                extra["client_xy_override"] = (float(tgt.raw_x), float(tgt.raw_y))
        return vx, vy, extra

    def _pick_drawer_scroll_anchor(self, analysis: Optional[Any]) -> Tuple[float, float]:
        """Compute scroll point inside ranked/mode drawer from detected cards rather than rigid coords."""
        if analysis is not None and isinstance(getattr(analysis, "targets", None), dict):
            pts = [
                (float(t.x_1280), float(t.y_720))
                for k, t in analysis.targets.items()
                if (k.startswith("tier_") or k.startswith("round_")) and getattr(t, "score", 0.0) >= 0.72
            ]
            if pts:
                return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
        return self._apply_last_cv_calibration(*CANONICAL_UI_POINTS_720P["tier_scroll_anchor"])

    def _step_cancel_sleep(self, sec: float, *, wake_on_event: bool = False) -> bool:
        """Wait up to sec seconds; returns True if cancelled/aborted."""
        if self._auto_next_cancel.is_set():
            return True
        if sec <= 0:
            return False
        if wake_on_event:
            self._auto_next_wake_event.wait(timeout=float(sec))
            self._auto_next_wake_event.clear()
            return self._auto_next_cancel.is_set()
        return self._auto_next_cancel.wait(timeout=float(sec))

    def start_auto_next_sequence(
        self,
        *,
        trigger: str = "manual",
        async_run: bool = True,
        require_enabled: bool = False,
    ) -> Dict[str, Any]:
        """Start automatic post-match settlement + ranked matchmaking loop."""
        with self._lock:
            if require_enabled and not self.config.auto_next_enabled:
                return {"ok":False,"reason":"disabled","auto_next":self.get_auto_next_status()}
            if self._auto_next_state.get("cancel_pending"):
                if trigger in ("manual", "manual_lobby", "reconnect_recovery", "hud_reconnect") or not self._match_queue_protocol_confirmed:
                    self._auto_next_state["cancel_pending"] = False
                else:
                    return {"ok":False,"reason":"cancel_pending","auto_next":self.get_auto_next_status()}
            if self._auto_next_state.get("active") or (self._auto_next_thread is not None and self._auto_next_thread.is_alive()):
                if self._auto_next_cancel.is_set():
                    return {"ok":False,"reason":"stopping","auto_next":self.get_auto_next_status()}
                return {"ok": True, "already_running": True, "auto_next": self.get_auto_next_status()}
            max_g = int(self.config.auto_next_max_games or 0)
            started_g = int(self._auto_next_state.get("games_started", 0))
            if max_g > 0 and started_g >= max_g:
                self._auto_next_state["phase"] = "max_games_reached"
                self._auto_next_state["active"] = False
                self._auto_next_state["abort_reason"] = f"已达到最大连续对局数 {max_g}"
                return {"ok": False, "reason": "max_games_reached", "auto_next": self.get_auto_next_status()}

            self._auto_next_cancel.clear()
            self._auto_next_wake_event.clear()
            self._auto_next_match_started = False
            self._match_queue_confirmed = False
            self._match_queue_protocol_confirmed = False
            self._match_queue_confirmed_at = 0.0
            self._auto_next_match_error = None
            self._stats["auto_next_runs"] += 1
            self._auto_next_state["active"] = True
            self._auto_next_state.update(last_error=None,last_screen=None,last_confidence=None)
            self._auto_next_state["abort_reason"] = None
            self._auto_next_state["phase"] = "settling" if trigger != "manual_lobby" else "navigating"
            self._auto_next_state["last_action"] = f"启动自动续局 ({trigger})"
            self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)

        self._refresh_tier_eligibility_snapshot()
        self._clear_anomaly("auto_next_fatal_halt")
        self._clear_anomaly("auto_next_window_unavailable")
        self._record_trace("AUTO_NEXT", f"启动自动连续匹配 ({trigger}, mode={self.config.auto_next_round_mode}, tier={self.config.auto_next_tier})")

        if async_run:
            t = threading.Thread(
                target=self._run_auto_next_loop,
                args=(trigger,),
                name="monitor-auto-next",
                daemon=True,
            )
            with self._lock:
                self._auto_next_thread = t
            t.start()
            return {"ok": True, "started": True, "async": True, "auto_next": self.get_auto_next_status()}

        self._run_auto_next_loop(trigger)
        return {"ok": True, "started": True, "async": False, "auto_next": self.get_auto_next_status()}

    def abort_auto_next(
        self,
        reason: str = "manual_abort",
        *,
        click_cancel: bool = True,
        disable_config: bool = False,
    ) -> Dict[str, Any]:
        """Immediately abort auto-next loop and cancel Majsoul matchmaking queue if queued."""
        was_matching = False
        was_active = False
        with self._lock:
            was_matching = (self._auto_next_state.get("phase") in ("matching","confirming_queue")
                            or bool(self._auto_next_state.get("cancel_pending"))
                            or (self._auto_next_state.get("active") and self._match_queue_confirmed))
            was_active = bool(self._auto_next_state.get("active"))
            self._auto_next_cancel.set()
            self._auto_next_wake_event.set()
            self._stats["auto_next_aborts"] += 1
            self._auto_next_state["active"] = False
            self._auto_next_state["phase"] = "aborted"
            self._auto_next_state["abort_reason"] = str(reason)
            self._auto_next_state["last_action"] = f"已人为中止 ({reason})"
            self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
            if was_matching and click_cancel:
                self._auto_next_state["cancel_pending"]=not self._auto_next_match_started
            if disable_config:
                self.config.auto_next_enabled = False
                self._save_persisted_config()
            th = self._auto_next_thread

        cancel_status="not_requested"
        if click_cancel and was_matching:
            cancel_status="unconfirmed"
            try:
                analysis, win = self._vision_capture_and_analyze(expected_phase="matching")
                if analysis and analysis.screen in ("lobby","tier_list","mode_select") and not self._match_queue_confirmed:
                    cancel_status="confirmed"
                if (analysis and analysis.screen=="matching" and "cancel_match" in analysis.targets
                        and analysis.targets["cancel_match"].grounded
                        and self._auto_next_state.get("cancel_pending") and not self._auto_next_match_started):
                    cx,cy,c_extra=self._pick_target_click_args(analysis,"cancel_match","cancel_match")
                    if self._auto_next_click(cx,cy,"cancel_match",window_info=win,**c_extra):
                        cancel_status="sent"
                        for _ in range(3):
                            time.sleep(.12)
                            after,_win=self._vision_capture_and_analyze(expected_phase=None)
                            if after and after.screen in ("lobby","tier_list","mode_select"):
                                cancel_status="confirmed"
                                break
            except Exception as exc:
                self._log_auto_next_error("auto_next_abort_cancel_err", f"中止并点击取消匹配失败: {exc}", severity="warning", exc=exc)

        if th is not None and th.is_alive() and threading.current_thread() is not th:
            th.join(timeout=1.5)

        with self._lock:
            if self._auto_next_match_started and was_matching:
                cancel_status="match_started"
            elif cancel_status=="confirmed" or (was_matching and click_cancel and not self._auto_next_state.get("cancel_pending")):
                cancel_status="confirmed"
                self._match_queue_confirmed=False
                self._match_queue_protocol_confirmed=False
            self._auto_next_state["cancel_pending"]=cancel_status in ("sent","unconfirmed")
            self._auto_next_state["phase"]="aborted"
        self._record_trace("AUTO_NEXT_ABORT", f"手动/安全中止自动续局 (reason={reason}, was_active={was_active}, was_matching={was_matching})")
        return {"ok": True, "aborted": True, "queue_cancel":cancel_status, "was_active": was_active, "was_matching": was_matching, "auto_next": self.get_auto_next_status()}

    def _wait_for_queue_confirmation(self, req_seq_before: int) -> bool:
        """Verify click entered queue via authoritative matchGame/startUnifiedMatch telemetry or ticking bottom-left MM:SS."""
        first_timer_sec: Optional[int] = None
        first_timer_sig: Optional[str] = None
        dialog_clicks = 0
        chk_idx = 0
        max_checks = 8

        while chk_idx < max_checks:
            _chk_idx = chk_idx
            chk_idx += 1
            if self._auto_next_cancel.is_set() or self._auto_next_match_started:
                return bool(self._auto_next_match_started)
            if self._auto_next_match_error is not None:
                return False
            # Fast-path: if protocol telemetry arrived synchronously during click, skip the 0.8s wait!
            if not (_chk_idx == 0 and self._match_req_seq > req_seq_before and self._match_queue_protocol_confirmed):
                if self._step_cancel_sleep(0.8, wake_on_event=True):
                    return bool(self._auto_next_match_started)
            if self._auto_next_cancel.is_set() or self._auto_next_match_error is not None:
                return False
            if self._auto_next_match_started:
                return True

            telemetry_ok = bool(self._match_req_seq > req_seq_before and self._match_queue_confirmed)
            if telemetry_ok and self._match_queue_protocol_confirmed:
                # Majsoul keeps tier_list/mode_select/lobby visible behind the tiny bottom-left queue widget;
                # protocol startUnifiedMatch/matchGame confirmation without error is authoritative!
                with self._lock:
                    self._auto_next_state["queue_confirmed_by"] = "protocol_telemetry"
                    self._auto_next_state["last_action"] = "已确认入队 (协议 startUnifiedMatch/matchGame 回执)"
                    self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                return True

            q_an, q_win = self._vision_capture_and_analyze(expected_phase="matching")
            q_det = (getattr(q_an, "details", None) or {}) if q_an is not None else {}
            ocr_cnt = int(q_det.get("ocr_lines_count") or 0)
            bl_queue = bool(q_det.get("bottom_left_queue"))
            bl_timer_sec = q_det.get("bottom_left_timer_sec")
            bl_timer_text = q_det.get("bottom_left_timer_text")
            bl_timer_sig = q_det.get("bottom_left_timer_sig")
            telemetry_ok = bool(self._match_req_seq > req_seq_before and self._match_queue_confirmed)

            if first_timer_sec is None and isinstance(bl_timer_sec, int):
                first_timer_sec = bl_timer_sec
            if first_timer_sig is None and isinstance(bl_timer_sig, str):
                first_timer_sig = bl_timer_sig

            timer_incremented = bool(
                first_timer_sec is not None
                and isinstance(bl_timer_sec, int)
                and 0 < (bl_timer_sec - first_timer_sec) <= 25
            )
            pixels_ticked = bool(
                (bl_queue or (q_an is not None and q_an.screen == "matching"))
                and first_timer_sig is not None
                and isinstance(bl_timer_sig, str)
                and queue_timer_signatures_differ(first_timer_sig, bl_timer_sig)
            )
            digits_ticked = timer_incremented or pixels_ticked

            if q_an is not None:
                if digits_ticked:
                    q_lbl = str(q_det.get("queue_status_text") or bl_timer_text or "队列中")
                    with self._lock:
                        self._auto_next_state["queue_confirmed_by"] = "bottom_left_timer_tick"
                        self._auto_next_state["last_action"] = f"已确认入队 (左下角数字跳动 {q_lbl})"
                        self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                    return True
                if q_an.screen == "dialog":
                    if dialog_clicks < 2:
                        dx, dy, d_extra = self._pick_target_click_args(q_an, "dialog_confirm", "dialog_confirm")
                        clicked_ok = self._auto_next_click(
                            dx,
                            dy,
                            "dialog_confirm",
                            force_foreground_fallback=True,
                            window_info=q_win,
                            **d_extra,
                        )
                        if clicked_ok:
                            dialog_clicks += 1
                            max_checks = min(12, max_checks + 3)
                        else:
                            # User cursor moved or mouse held: grant short grace retry without burning dialog_clicks
                            max_checks = min(12, max_checks + 1)
                        first_timer_sec = None
                        first_timer_sig = None
                        with self._lock:
                            self._auto_next_state["last_action"] = (
                                "检测到二次确认弹窗，已点击高亮确认继续匹配" if clicked_ok else "检测到二次确认弹窗，等待鼠标空闲后重试确认"
                            )
                            self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                        continue
                    return False
                if q_an.screen == "wrong_submenu":
                    return False
                if bl_queue or q_an.screen == "matching":
                    # Wait across 2+ checks so we observe ticking MM:SS change unless telemetry+no-timer already confirmed
                    if _chk_idx >= 2 and (telemetry_ok or ocr_cnt == 0 or (first_timer_sec is None and q_an.screen == "matching")):
                        q_lbl = str(q_det.get("queue_status_text") or bl_timer_text or "队列中")
                        with self._lock:
                            self._auto_next_state["queue_confirmed_by"] = "bottom_left_queue" if bl_queue else "matching_overlay"
                            self._auto_next_state["last_action"] = f"已确认入队 ({q_lbl})"
                            self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                        return True

            if telemetry_ok and (q_an is None or q_an.screen not in ("wrong_submenu", "dialog")):
                with self._lock:
                    self._auto_next_state["queue_confirmed_by"] = "protocol_telemetry"
                    self._auto_next_state["last_action"] = "已确认入队 (协议回执)"
                    self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                return True
        return False

    def _wait_for_match_start_or_exit(self, action_text: str) -> None:
        """Block in matching state (up to 10 min for slow 4p South) until NotifyMatchGameStart or exit."""
        with self._lock:
            self._auto_next_state["phase"] = "matching"
            self._auto_next_state["last_action"] = action_text
            self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)

        non_queue_streak = 0
        wait_deadline = time.monotonic() + 600.0
        while time.monotonic() < wait_deadline:
            if self._auto_next_cancel.is_set() or self._auto_next_match_started:
                return
            if self._auto_next_match_error is not None:
                return
            if self._auto_next_wake_event.wait(timeout=4.0):
                self._auto_next_wake_event.clear()
                if self._auto_next_cancel.is_set() or self._auto_next_match_started:
                    return
                if self._auto_next_match_error is not None:
                    return
                # If cancelMatch/cancelUnifiedMatch explicitly cleared protocol confirmation, exit wait cleanly
                if self._auto_next_state.get("phase") == "cancelled":
                    return
            q_an, q_win = self._vision_capture_and_analyze(expected_phase="matching")
            if q_an is not None:
                if q_an.screen == "matching":
                    non_queue_streak = 0
                    det = q_an.details or {}
                    q_lbl = str(det.get("queue_status_text") or det.get("bottom_left_timer_text") or "队列中")
                    with self._lock:
                        self._auto_next_state["last_action"] = f"左下角:{q_lbl} · {action_text}"
                        self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                elif q_an.screen == "dialog":
                    q_det = q_an.details or {}
                    q_dlg_text = str(q_det.get("dialog_text") or " ".join(q_det.get("ocr_sample") or []))
                    q_dlg_norm = q_dlg_text.replace(" ", "").lower()
                    is_q_disconnect = any(
                        kw in q_dlg_norm
                        for kw in (
                            "连接已断", "連接已斷", "断开连接", "斷開連接", "连接错误", "連接錯誤", "连接异常", "連接異常",
                            "连接超时", "連接超時", "请求超时", "請求超時", "网络异常", "網絡異常", "网络错误", "網絡錯誤",
                            "通信异常", "通信異常", "通信错误", "通信錯誤", "发生错误", "發生錯誤", "重连", "重連",
                            "重新连接", "重新連接", "立即重", "请重新登", "請重新登", "掉线", "掉線",
                            "disconnected", "reconnect", "restart", "timeout", "networkerror",
                        )
                    )
                    is_q_maint = any(kw in q_dlg_norm for kw in ("维护", "維護", "错误码", "錯誤碼", "103", "maintenance"))
                    self._log_auto_next_error(
                        "auto_next_queue_dialog",
                        f"匹配队列中检测到弹窗 ({q_dlg_text[:80] or '未知'})，已清空旧队列状态并自动点击确认恢复匹配",
                        severity="warning",
                        details={"dialog_text": q_dlg_text[:160], "disconnect": is_q_disconnect, "maintenance": is_q_maint},
                    )
                    dx, dy, d_extra = self._pick_target_click_args(q_an, "dialog_confirm", "dialog_confirm")
                    self._auto_next_click(dx, dy, "dialog_confirm", force_foreground_fallback=True, window_info=q_win, **d_extra)
                    with self._lock:
                        self._match_queue_confirmed = False
                        self._match_queue_protocol_confirmed = False
                        self._auto_next_state["cancel_pending"] = False
                        self._auto_next_state["phase"] = "maintenance_wait" if is_q_maint else ("reconnecting" if is_q_disconnect else "navigating")
                        self._auto_next_state["last_action"] = (
                            "匹配中断线/重连弹窗，已确认并等待重新进入匹配"
                            if is_q_disconnect
                            else ("匹配中维护弹窗，已确认并等待 45s 重试" if is_q_maint else "匹配中弹窗已确认，正在恢复匹配")
                        )
                        self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                    self._step_cancel_sleep(45.0 if is_q_maint else (6.0 if is_q_disconnect else 1.0))
                    return
                elif q_an.screen == "wrong_submenu":
                    non_queue_streak += 1
                    if non_queue_streak >= 2:
                        with self._lock:
                            self._match_queue_confirmed = False
                            self._match_queue_protocol_confirmed = False
                            self._auto_next_state["phase"] = "navigating"
                        self._log_auto_next_error(
                            "auto_next_queue_lost",
                            f"匹配期间检测到离开大厅进入子菜单 ({(q_an.details or {}).get('wrong_submenu')})，将恢复匹配",
                            severity="warning",
                        )
                        return
                elif q_an.screen in ("lobby", "tier_list", "mode_select", "settlement"):
                    # When protocol startUnifiedMatch/matchGame confirmed queue entry, Majsoul normally keeps
                    # tier_list/mode_select/lobby/settlement visible behind the small bottom-left widget — never drop queue!
                    if self._match_queue_protocol_confirmed and q_an.screen in ("lobby", "tier_list", "mode_select", "settlement"):
                        non_queue_streak = 0
                        with self._lock:
                            elapsed_q = max(0, int(time.monotonic() - self._match_queue_confirmed_at))
                            self._auto_next_state["last_action"] = f"协议队列中 ({elapsed_q}s) · {action_text}"
                            self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                        continue
                    non_queue_streak += 1
                    if non_queue_streak >= 2:
                        with self._lock:
                            self._match_queue_confirmed = False
                            self._match_queue_protocol_confirmed = False
                            self._auto_next_state["phase"] = "navigating"
                        self._log_auto_next_error(
                            "auto_next_queue_lost",
                            f"连续 {non_queue_streak} 次未在左下角看到「队列中/计时数字」状态 (当前={q_an.screen})，将重新点击进入匹配",
                            severity="warning",
                        )
                        return

    def _run_auto_next_loop(self, trigger: str) -> None:
        """Main resilient visual + Win32 loop with infinite self-healing retry when auto_next_max_games == 0."""
        infinite_mode = bool(
            self.config.auto_next_enabled
            and int(self.config.auto_next_max_games or 0) == 0
            and trigger != "vision_probe"
        )
        cycle = 0
        try:
            while not self._auto_next_cancel.is_set() and not self._auto_next_match_started:
                cycle += 1
                outcome = self._run_auto_next_cycle(trigger if cycle == 1 else "infinite_retry")
                if outcome in ("matched", "cancelled", "window_gone"):
                    break
                if not infinite_mode or not self.config.auto_next_enabled:
                    break
                with self._lock:
                    self._runtime_blocked_tiers.clear()
                    self._auto_next_state["phase"] = "navigating"
                    self._auto_next_state["last_action"] = f"无限续局自动恢复重连 (第 {cycle + 1} 轮)"
                    self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                self._refresh_tier_eligibility_snapshot()
                self._log_auto_next_error(
                    "auto_next_infinite_retry",
                    f"自动续局第 {cycle} 轮未完成 ({outcome})，无限续局模式将在 6s 后自动重试",
                    severity="warning",
                    details={"cycle": cycle, "outcome": outcome},
                )
                if self._step_cancel_sleep(6.0):
                    break
        except Exception as exc:
            self._log_auto_next_error(
                "auto_next_unhandled_exception",
                f"自动续局线程发生未捕获严重异常: {exc}",
                severity="critical",
                exc=exc,
            )
            with self._lock:
                self._auto_next_state["phase"] = "error"
        finally:
            with self._lock:
                self._auto_next_state["active"] = False
                if self._auto_next_cancel.is_set():
                    self._auto_next_state["phase"] = "aborted"
                if self._auto_next_state.get("phase") not in ("aborted", "error", "matched_starting", "in_game", "max_games_reached"):
                    if self._auto_next_match_started:
                        self._auto_next_state["phase"] = "matched_starting"
                    elif self._auto_next_cancel.is_set():
                        self._auto_next_state["phase"] = "aborted"
                    else:
                        self._auto_next_state["phase"] = "idle"
                self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)

    def _run_auto_next_cycle(self, trigger: str) -> str:
        """Single 42-step visual + Win32 navigation cycle: Settlement -> PlayAgain / Lobby -> Ranked Tier -> Mode -> Match."""
        if trigger not in ("manual", "manual_lobby", "vision_probe", "infinite_retry"):
            wait_sec = float(self.config.auto_next_settle_wait_sec or 0.0)
            if self._step_cancel_sleep(wait_sec):
                return "cancelled"

        tier_scrolled_pos: Optional[str] = None
        mode_scrolled_pos: Optional[str] = None
        scroll_up_attempts = 0
        scroll_down_attempts = 0
        tier_attempt_counts: Dict[str, int] = {}
        tier_dialog_counts: Dict[str, int] = {}
        unknown_streak = 0
        window_miss_streak = 0
        fatal_streak = 0
        lobby_click_attempts = 0
        settlement_again_attempts = 0
        settle_confirm_rechecks = 0
        settle_neutral_advances = 0
        attempt_tier: Optional[str] = None
        tier_clicked_pending = False

        for step_idx in range(42):
            if self._auto_next_cancel.is_set() or self._auto_next_match_started:
                break

            # If matchGame returned an error asynchronously, handle maintenance backoff or tier reset cleanly
            if self._auto_next_match_error is not None:
                m_err = self._auto_next_match_error
                self._auto_next_match_error = None
                tier_clicked_pending = False
                tier_scrolled_pos = None
                if isinstance(m_err, dict) and m_err.get("_maintenance"):
                    with self._lock:
                        self._auto_next_state["phase"] = "maintenance_wait"
                        self._auto_next_state["last_action"] = "检测到雀魂维护 (code=103)，45s 后自动重试"
                        self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                    if self._step_cancel_sleep(45.0):
                        return "cancelled"
                with self._lock:
                    self._auto_next_state["phase"] = "selecting_tier"

            cur_phase = str(self._auto_next_state.get("phase") or "navigating")
            expected_hint = {
                "settling": "settling",
                "selecting_tier": "selecting_tier",
                "selecting_mode": "selecting_mode",
                "matching": "matching",
            }.get(cur_phase)

            analysis, win = self._vision_capture_and_analyze(
                expected_phase=expected_hint,
                save_debug=(step_idx == 0 or unknown_streak >= 1),
            )
            if analysis is None:
                window_miss_streak += 1
                if window_miss_streak >= 3:
                    self._log_auto_next_error(
                        "auto_next_window_unavailable",
                        "未检测到雀魂游戏窗口或截图失败，已记录并进入恢复等待",
                        severity="error" if window_miss_streak >= 6 else "warning",
                        details={"miss_streak": window_miss_streak, "win": win},
                    )
                miss_limit = 45 if (self.config.auto_next_enabled and int(self.config.auto_next_max_games or 0) == 0) else 7
                if window_miss_streak >= miss_limit:
                    with self._lock:
                        self._auto_next_state["phase"] = "error"
                    return "window_gone"
                if self._step_cancel_sleep(1.5):
                    return "window_gone"
                continue

            if self._auto_next_cancel.is_set() or self._auto_next_match_started: return "matched" if self._auto_next_match_started else "cancelled"
            window_miss_streak = 0
            scr = str(analysis.screen)
            if scr!="unknown":
                unknown_streak=0
            self._ingest_visual_badge_rank(analysis)

            # Update visual tier lock state only for tiers visible in current scroll half
            if scr == "tier_list" and analysis.locked_tiers:
                visible_subset = ("jade", "king") if tier_scrolled_pos == "down" else ("copper", "silver", "gold")
                newly_locked = [t for t in analysis.locked_tiers if t in visible_subset]
                if newly_locked:
                    with self._lock:
                        for lt in newly_locked:
                            if lt not in self._runtime_blocked_tiers:
                                self._stats["auto_next_downgrades"] += 1
                            self._runtime_blocked_tiers.add(lt)

            tier_eval = self._refresh_tier_eligibility_snapshot()
            selected_tier = tier_eval.get("selected_tier")
            if not selected_tier:
                self._log_auto_next_error(
                    "auto_next_no_eligible_tier",
                    f"账号当前没有可进入的段位场 (Yes/No 全否): {tier_eval.get('tier_decisions')}",
                    severity="error",
                    details=tier_eval,
                )
                with self._lock:
                    self._auto_next_state["phase"] = "error"
                return "cancelled"

            # 1. Accidentally inside non-ranked submenu (商店 / 宿舍 / 仓库 / 友人场 / 比赛场...) -> back to lobby!
            if scr == "wrong_submenu":
                tier_clicked_pending = False
                tier_scrolled_pos = None
                sub_name = (analysis.details or {}).get("wrong_submenu") or "子菜单"
                self._record_trace("AUTO_NEXT_RECOVERY", f"检测到误入非目标界面 ({sub_name})，点击左上角返回箭头回到大厅")
                bx, by, b_extra = self._pick_target_click_args(analysis, "back_btn", "back_btn")
                self._auto_next_click(bx, by, "recovery_submenu_back_btn", force_foreground_fallback=True, window_info=win, **b_extra)
                with self._lock:
                    self._auto_next_state["phase"] = "navigating"
                if self._step_cancel_sleep(0.95):
                    return "cancelled"
                continue

            # 2. Modal popup / rank lock notice / reward dialog
            if scr == "dialog":
                det = analysis.details or {}
                dlg_text = str(det.get("dialog_text") or " ".join(det.get("ocr_sample") or []))
                dlg_norm = dlg_text.replace(" ", "")
                is_explicit_tier_reject = any(
                    kw in dlg_norm
                    for kw in ("段位不符", "段位不足", "銅幣不足", "铜币不足", "不足", "未解鎖", "未解锁", "無法進入", "无法进入", "尚未", "條件", "条件", "鎖定", "锁定", "不符合", "達到", "达到")
                )
                is_maintenance_dialog = any(
                    kw in dlg_norm.lower()
                    for kw in ("维护", "維護", "伺服器", "服务器", "错误码", "錯誤碼", "103", "maintenance")
                )
                is_disconnect_dialog = any(
                    kw in dlg_norm.lower()
                    for kw in (
                        "连接已断", "連接已斷", "断开连接", "斷開連接", "连接错误", "連接錯誤", "连接异常", "連接異常",
                        "连接超时", "連接超時", "请求超时", "請求超時", "网络异常", "網絡異常", "网络错误", "網絡錯誤",
                        "通信异常", "通信異常", "通信错误", "通信錯誤", "发生错误", "發生錯誤",
                        "重连", "重連", "重新连接", "重新連接", "立即重", "请重新登", "請重新登", "掉线", "掉線",
                        "disconnected", "reconnect", "restart", "timeout", "networkerror",
                    )
                )
                is_promotion_dialog = any(
                    kw in dlg_norm.lower()
                    for kw in ("晋升", "晉升", "升段", "昇段", "段位提升", "段位晋", "段位晉", "恭喜", "rankup", "promotion")
                )
                is_benign_dialog = is_maintenance_dialog or is_disconnect_dialog or is_promotion_dialog or any(
                    kw in dlg_norm.lower()
                    for kw in (
                        "再來一", "再来一", "要再進行", "要再进行", "匹配對局", "匹配对局",
                        "もう一局", "もう一回", "もう一度", "再戦", "続けて", "次の対局",
                        "playagain", "rematch", "anothergame", "anotherround", "anothermatch",
                        "nextmatch", "continuematching", "matchagain", "queueagain",
                        "重連", "重连", "掉線", "掉线", "網絡", "网络", "連接", "连接",
                        "獎勵", "奖励", "簽到", "签到", "確認退出", "确认退出",
                    )
                )
                if tier_clicked_pending and attempt_tier:
                    tier_dialog_counts[attempt_tier] = tier_dialog_counts.get(attempt_tier, 0) + 1
                    should_block_tier = False
                    if is_explicit_tier_reject:
                        should_block_tier = True
                    elif is_benign_dialog:
                        should_block_tier = False
                    elif self._hero_level_id is None:
                        # Unknown account rank -> treat dialog immediately as tier rejection
                        should_block_tier = True
                    elif tier_dialog_counts[attempt_tier] >= 2:
                        # Rank-eligible tier triggered a dialog twice in a row -> genuinely blocked (e.g. copper/lock)
                        should_block_tier = True

                    if should_block_tier:
                        with self._lock:
                            self._runtime_blocked_tiers.add(attempt_tier)
                            self._stats["auto_next_downgrades"] += 1
                        self._log_auto_next_error(
                            "auto_next_tier_dialog_rejected",
                            f"点击段位场 {attempt_tier} 后出现阻断弹窗，自动标记为 No 并降级选择最高可打段位",
                            severity="warning",
                            details={
                                "rejected_tier": attempt_tier,
                                "dialog_text": dlg_text[:160],
                                "modal_detected": det.get("modal_detected"),
                                "hero_level_id": self._hero_level_id,
                                "hero_gold": self._hero_gold,
                            },
                        )
                        self._refresh_tier_eligibility_snapshot()
                    else:
                        self._record_trace(
                            "AUTO_NEXT_DIALOG",
                            f"点击 {attempt_tier} 后出现非段位阻断弹窗 ({dlg_text[:60] or '无文本'})，点击确认后保留该段位重试",
                        )
                    tier_clicked_pending = False
                dx, dy, d_extra = self._pick_target_click_args(analysis, "dialog_confirm", "dialog_confirm")
                self._auto_next_click(dx, dy, "dialog_confirm", force_foreground_fallback=True, window_info=win, **d_extra)
                if is_maintenance_dialog:
                    with self._lock:
                        self._auto_next_state["phase"] = "maintenance_wait"
                        self._auto_next_state["last_action"] = "检测到服务器维护弹窗，已确认并等待 45s 后重试"
                        self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                    if self._step_cancel_sleep(45.0):
                        return "cancelled"
                    continue
                if is_disconnect_dialog:
                    tier_clicked_pending = False
                    tier_scrolled_pos = None
                    with self._lock:
                        self._match_queue_confirmed = False
                        self._match_queue_protocol_confirmed = False
                        self._auto_next_state["cancel_pending"] = False
                        self._auto_next_state["phase"] = "reconnecting"
                        self._auto_next_state["last_action"] = "检测到断线/重连异常弹窗，已确认并等待自动恢复匹配"
                        self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                    if self._step_cancel_sleep(6.0, wake_on_event=True):
                        return "cancelled"
                    continue
                if is_promotion_dialog:
                    tier_clicked_pending = False
                    tier_scrolled_pos = None
                    with self._lock:
                        self._match_queue_confirmed = False
                        self._match_queue_protocol_confirmed = False
                        self._auto_next_state["phase"] = "navigating"
                        self._auto_next_state["last_action"] = "检测到段位晋升弹窗，已确认并将恢复自动续局"
                        self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                    if self._step_cancel_sleep(1.2):
                        return "cancelled"
                    continue
                if self._step_cancel_sleep(0.85):
                    return "cancelled"
                continue

            # 3. Already inside matchmaking queue (confirmed visually)
            if scr == "matching":
                with self._lock:
                    self._auto_next_state["phase"] = "matching"
                    self._auto_next_state["last_action"] = f"已在匹配队列等待中 ({selected_tier})"
                    self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                if self._step_cancel_sleep(2.5):
                    return "cancelled"
                continue

            # 4. Settlement / daily quest / bond chest / direct '再来一局' requeue
            if scr == "settlement":
                tier_clicked_pending = False
                if "settlement_again" in analysis.targets and settlement_again_attempts < 3:
                    settle_confirm_rechecks = 0
                    settle_neutral_advances = 0
                    with self._lock:
                        req_seq_before = int(self._match_req_seq)
                        self._match_queue_confirmed = False
                        self._match_queue_protocol_confirmed = False
                        self._auto_next_state["phase"] = "confirming_queue"
                    ax, ay, a_extra = self._pick_target_click_args(analysis, "settlement_again", "settlement_again")
                    clicked_again = self._auto_next_click(ax, ay, "settlement_again", force_foreground_fallback=True, window_info=win, **a_extra)
                    if not clicked_again:
                        if self._step_cancel_sleep(0.65):
                            return "cancelled"
                        continue
                    settlement_again_attempts += 1
                    queue_confirmed = self._wait_for_queue_confirmation(req_seq_before)
                    if self._auto_next_cancel.is_set() or self._auto_next_match_started:
                        return "matched" if self._auto_next_match_started else "cancelled"
                    if queue_confirmed:
                        self._wait_for_match_start_or_exit(
                            f"已在结算界面直接再来 ({RANKED_TIER_LABELS.get(selected_tier, selected_tier)})"
                        )
                        settlement_again_attempts = 0
                        continue
                    if self._auto_next_match_error is None:
                        self._log_auto_next_error(
                            "auto_next_settlement_again_unconfirmed",
                            "结算界面点击再来一局后未确认进入匹配队列，将自动回退或重试",
                            severity="warning",
                        )
                    if self._step_cancel_sleep(0.6):
                        return "cancelled"
                    continue

                gift_tgt = analysis.targets.get("gift_box")
                if gift_tgt is not None and getattr(gift_tgt, "grounded", False) and "settlement_again" not in analysis.targets and step_idx % 2 == 0:
                    gx, gy, g_extra = self._pick_target_click_args(analysis, "gift_box", "gift_box")
                    self._auto_next_click(gx, gy, "gift_box", window_info=win, **g_extra)
                    if self._step_cancel_sleep(0.6):
                        return "cancelled"

                conf_tgt = analysis.targets.get("confirm")
                conf_grounded = bool(conf_tgt is not None and getattr(conf_tgt, "grounded", False))
                if not conf_grounded and settle_neutral_advances < 4:
                    # Animation still playing (終局/晉升/点数滚动, no grounded 確認 button yet):
                    # tap a safe neutral upper-center point so we NEVER accidentally click 確認 (1148,650) and skip 再來一場!
                    settle_neutral_advances += 1
                    self._auto_next_click(640.0, 260.0, "settlement_advance_anim", force_foreground_fallback=True, window_info=win)
                    with self._lock:
                        self._auto_next_state["phase"] = "settling"
                    if self._step_cancel_sleep(0.95):
                        return "cancelled"
                    continue

                if conf_grounded and settle_confirm_rechecks == 0 and settlement_again_attempts == 0:
                    # Wait briefly & re-scan once before clicking 確認 so delayed '再來一場' slide-in is never skipped!
                    settle_confirm_rechecks = 1
                    with self._lock:
                        self._auto_next_state["phase"] = "settling"
                        self._auto_next_state["last_action"] = "结算界面确认中，等待「再來一場」按钮就绪"
                        self._auto_next_state["updated_at_ms"] = int(time.time() * 1000)
                    if self._step_cancel_sleep(0.75):
                        return "cancelled"
                    continue

                settle_confirm_rechecks = 0
                settle_neutral_advances = 0
                cx, cy, c_extra = self._pick_target_click_args(analysis, "confirm", "confirm")
                self._auto_next_click(cx, cy, "settlement_confirm", force_foreground_fallback=True, window_info=win, **c_extra)
                with self._lock:
                    self._auto_next_state["phase"] = "settling"
                if self._step_cancel_sleep(1.1):
                    return "cancelled"
                continue

            # 5. Lobby -> Enter Ranked Match Hall
            if scr == "lobby":
                tier_clicked_pending = False
                tier_scrolled_pos = None
                mode_scrolled_pos = None
                settlement_again_attempts = 0
                scroll_up_attempts = 0
                scroll_down_attempts = 0
                lobby_click_attempts += 1
                rx, ry, r_extra = self._pick_target_click_args(analysis, "ranked_entry", "ranked_entry")
                self._auto_next_click(
                    rx,
                    ry,
                    "ranked_entry",
                    force_foreground_fallback=True,
                    window_info=win,
                    **r_extra,
                )
                with self._lock:
                    self._auto_next_state["phase"] = "selecting_tier"
                if self._step_cancel_sleep(1.15):
                    return "cancelled"
                continue

            # 6. Ranked Tier List -> Scroll with top/bottom verification & drag fallback + silent lock detection
            if scr == "tier_list":
                if tier_clicked_pending and attempt_tier == selected_tier:
                    tier_attempt_counts[selected_tier] = tier_attempt_counts.get(selected_tier, 0) + 1
                    if tier_attempt_counts[selected_tier] >= 2:
                        with self._lock:
                            self._runtime_blocked_tiers.add(selected_tier)
                            self._stats["auto_next_downgrades"] += 1
                        self._log_auto_next_error(
                            "auto_next_tier_stay_rejected",
                            f"连续点击段位场 {selected_tier} 后仍停留在段位列表，自动判定为 No 并降级",
                            severity="warning",
                            details={"rejected_tier": selected_tier},
                        )
                        tier_clicked_pending = False
                        tier_eval = self._refresh_tier_eligibility_snapshot()
                        selected_tier = tier_eval.get("selected_tier")
                        if not selected_tier:
                            with self._lock:
                                self._auto_next_state["phase"] = "error"
                            return "cancelled"

                need_pos = "down" if selected_tier in ("jade", "king") else "up"
                copper_tgt = analysis.targets.get("tier_copper")
                silver_tgt = analysis.targets.get("tier_silver")
                gold_tgt = analysis.targets.get("tier_gold")
                sel_tgt = analysis.targets.get(f"tier_{selected_tier}")
                has_top_templates = bool(
                    self.vision_recognizer._templates.get("tier_copper") is not None
                    and analysis.details.get("templates_loaded", 0) > 0
                )
                top_confirmed = any(
                    t is not None and (t.used_template or t.score >= 0.90)
                    for t in (copper_tgt, silver_tgt, gold_tgt)
                )
                sel_confirmed = bool(sel_tgt is not None and (sel_tgt.used_template or sel_tgt.score >= 0.90))

                if need_pos == "up":
                    still_scrolled_down = bool(has_top_templates and not top_confirmed and not sel_confirmed)
                    if (tier_scrolled_pos != "up" or still_scrolled_down) and scroll_up_attempts < 4:
                        sx, sy = self._pick_drawer_scroll_anchor(analysis)
                        if scroll_up_attempts == 0:
                            self._auto_next_scroll(sx, sy, 14, force_foreground_fallback=True, window_info=win)
                        else:
                            self._auto_next_scroll(sx, sy, 12, force_foreground_fallback=True, window_info=win)
                            self._auto_next_drag(sx, 255.0, sx, 585.0, window_info=win)
                        scroll_up_attempts += 1
                        tier_scrolled_pos = "up"
                        if self._step_cancel_sleep(0.65):
                            return "cancelled"
                        continue
                else:
                    still_at_top = bool(copper_tgt is not None and copper_tgt.used_template)
                    if (tier_scrolled_pos != "down" or still_at_top) and scroll_down_attempts < 4:
                        sx, sy = self._pick_drawer_scroll_anchor(analysis)
                        if scroll_down_attempts == 0:
                            self._auto_next_scroll(sx, sy, -12, force_foreground_fallback=True, window_info=win)
                        else:
                            self._auto_next_drag(sx, 565.0, sx, 235.0, window_info=win)
                            self._auto_next_scroll(sx, sy, -8, force_foreground_fallback=True, window_info=win)
                        scroll_down_attempts += 1
                        tier_scrolled_pos = "down"
                        if self._step_cancel_sleep(0.65):
                            return "cancelled"
                        continue

                attempt_tier = selected_tier
                tier_clicked_pending = True
                mode_scrolled_pos = None
                tx, ty, t_extra = self._pick_target_click_args(analysis, f"tier_{selected_tier}", f"tier_{selected_tier}")
                self._auto_next_click(tx, ty, f"tier_{selected_tier}", force_foreground_fallback=True, window_info=win, **t_extra)
                with self._lock:
                    self._auto_next_state["phase"] = "selecting_mode"
                if self._step_cancel_sleep(1.05):
                    return "cancelled"
                continue

            # 7. Mode Select -> 4p/3p East or South (半庄) + protocol/visual queue confirmation
            if scr == "mode_select":
                tier_clicked_pending = False
                players = self.config.auto_next_players
                rmode = self.config.auto_next_round_mode
                mode_key = f"round_{rmode}_{players}"
                if (
                    players == "3p"
                    and mode_scrolled_pos != "mode_3p"
                    and not (mode_key in analysis.targets and analysis.targets[mode_key].score >= 0.90)
                ):
                    sx, sy = self._pick_drawer_scroll_anchor(analysis)
                    self._auto_next_scroll(sx, sy, -12, force_foreground_fallback=True, window_info=win)
                    mode_scrolled_pos = "mode_3p"
                    if self._step_cancel_sleep(0.5):
                        return "cancelled"
                    continue
                if players == "4p" and mode_scrolled_pos == "mode_3p":
                    sx, sy = self._pick_drawer_scroll_anchor(analysis)
                    self._auto_next_scroll(sx, sy, 12, force_foreground_fallback=True, window_info=win)
                    mode_scrolled_pos = "up"
                    if self._step_cancel_sleep(0.5):
                        return "cancelled"
                    continue

                with self._lock:
                    req_seq_before = int(self._match_req_seq)
                    self._match_queue_confirmed = False
                    self._match_queue_protocol_confirmed = False
                    self._auto_next_state["phase"]="confirming_queue"
                mx, my, m_extra = self._pick_target_click_args(analysis, mode_key, mode_key)
                self._auto_next_click(mx, my, mode_key, force_foreground_fallback=True, window_info=win, **m_extra)

                queue_confirmed = self._wait_for_queue_confirmation(req_seq_before)
                if self._auto_next_cancel.is_set() or self._auto_next_match_started:
                    return "matched" if self._auto_next_match_started else "cancelled"
                if not queue_confirmed:
                    if self._auto_next_match_error is None:
                        fatal_streak += 1
                        with self._lock:
                            self._auto_next_state["phase"] = "navigating"
                        self._log_auto_next_error(
                            "auto_next_queue_unconfirmed",
                            f"点击 {mode_key} 后未在左下角检测到「队列中」状态，判定为未成功点击并重试",
                            severity="warning",
                        )
                    continue

                self._wait_for_match_start_or_exit(
                    f"已确认进入匹配 {RANKED_TIER_LABELS.get(selected_tier, selected_tier)} · {players.upper()} {RANKED_MODE_LABELS.get(rmode, rmode)}"
                )
                continue

            # 6. Unknown / Unexpected overlay recovery
            unknown_streak += 1
            fatal_streak += 1
            if unknown_streak >= 3:
                unk_sample = " ".join((analysis.details or {}).get("ocr_sample") or [])
                unk_conf_tgt = analysis.targets.get("confirm") if isinstance(getattr(analysis, "targets", None), dict) else None
                has_grounded_confirm = bool(unk_conf_tgt is not None and getattr(unk_conf_tgt, "grounded", False))
                looks_like_settle_or_rankup = cur_phase == "settling" or has_grounded_confirm or any(
                    tok in unk_sample
                    for tok in ("點", "点", "寶牌", "宝牌", "段位", "晋", "晉", "昇", "升", "終局", "终局", "恭喜", "寶匣", "宝匣", "確認", "确认", "+")
                )
                if has_grounded_confirm:
                    cx, cy, c_extra = self._pick_target_click_args(analysis, "confirm", "confirm")
                    self._auto_next_click(cx, cy, "recovery_settlement_confirm", force_foreground_fallback=True, window_info=win, **c_extra)
                elif looks_like_settle_or_rankup:
                    if settle_neutral_advances < 2:
                        # Advance rank-up / settlement animation safely without risking an accidental click on '確認' (1148,650)
                        settle_neutral_advances += 1
                        self._auto_next_click(640.0, 260.0, "recovery_settlement_advance", force_foreground_fallback=True, window_info=win)
                    else:
                        cx, cy, c_extra = self._pick_target_click_args(analysis, "confirm", "confirm")
                        self._auto_next_click(cx, cy, "recovery_settlement_confirm", force_foreground_fallback=True, window_info=win, **c_extra)
                else:
                    bx, by, b_extra = self._pick_target_click_args(analysis, "back_btn", "back_btn")
                    self._auto_next_click(bx, by, "recovery_back_btn", force_foreground_fallback=True, window_info=win, **b_extra)
                unknown_streak = 0
                self._log_auto_next_error(
                    "auto_next_unknown_screen_recovery",
                    f"连续 3 次未识别当前画面 (step={step_idx})，已尝试{'推进结算/晋升确认' if looks_like_settle_or_rankup else '返回上级大厅界面'}",
                    severity="warning",
                    details={"step": step_idx, "details": analysis.details},
                )
            if fatal_streak >= 14:
                self._log_auto_next_error(
                    "auto_next_fatal_halt",
                    "连续异常次数过多，本轮结束（无限续局模式将自动重连重试）",
                    severity="error",
                    details={"step": step_idx, "screen": scr},
                )
                with self._lock:
                    self._auto_next_state["phase"] = "navigating" if (self.config.auto_next_enabled and int(self.config.auto_next_max_games or 0) == 0) else "error"
                return "fatal_retry" if (self.config.auto_next_enabled and int(self.config.auto_next_max_games or 0) == 0) else "cancelled"
            if self._step_cancel_sleep(1.0):
                return "cancelled"

        if self._auto_next_match_started:
            return "matched" if self._auto_next_match_started else "cancelled"
        if not self._auto_next_cancel.is_set():
            self._log_auto_next_error(
                "auto_next_max_steps_exceeded",
                "自动续局导航步数超出上限，已安全停止",
                severity="error",
            )
            with self._lock:
                self._auto_next_state["phase"] = "error"
        return "max_steps"

    def probe_vision_and_eligibility(self) -> Dict[str, Any]:
        """Run a read-only Win32 screenshot + visual recognition + Yes/No tier probe."""
        analysis, win = self._vision_capture_and_analyze(expected_phase=None, save_debug=True)
        self._ingest_visual_badge_rank(analysis)
        if analysis is not None and analysis.locked_tiers:
            with self._lock:
                for lt in analysis.locked_tiers:
                    self._runtime_blocked_tiers.add(lt)
        tier_eval = self._refresh_tier_eligibility_snapshot()
        return {
            "ok": analysis is not None,
            "reason": None if analysis is not None else "window_unavailable",
            "window": win,
            "probe_image_path": str(self._last_probe_image_path) if self._last_probe_image_path.exists() else None,
            "vision": analysis.to_dict() if analysis is not None else None,
            "tier_eval": tier_eval,
            "auto_next": self.get_auto_next_status(),
        }

    def get_auto_next_status(self) -> Dict[str, Any]:
        with self._lock:
            state = dict(self._auto_next_state)
            state["enabled"] = bool(self.config.auto_next_enabled)
            state["tier"] = self.config.auto_next_tier
            state["players"] = self.config.auto_next_players
            state["round_mode"] = self.config.auto_next_round_mode
            state["max_games"] = int(self.config.auto_next_max_games)
            state["settle_wait_sec"] = float(self.config.auto_next_settle_wait_sec)
            state["hero_gold"] = self._hero_gold
            state["queue_protocol_confirmed"] = bool(self._match_queue_protocol_confirmed)
            state["runtime_blocked_tiers"] = sorted(self._runtime_blocked_tiers)
            state["recent_errors"] = list(self._auto_next_errors)[-6:]
            state["error_log_path"] = str(self._auto_next_error_log_path)
            return state

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            dec_lats = list(self._decision_latencies_ms)
            mortal_lats = list(self._mortal_latencies_ms)
            claim_lats = list(self._claim_latencies_ms)
            stats = dict(self._stats)
            action_epoch=self._action_epoch
            feedback_snapshot=list(self._feedback_history)
            attempts = int(stats["real_click_attempts"])
            succeeded = int(stats["real_clicks_succeeded"])
            click_rate = round(succeeded / attempts, 4) if attempts > 0 else None
            avg_dec_ms = round(sum(dec_lats) / len(dec_lats), 2) if dec_lats else 0.0
            avg_mortal_ms = round(sum(mortal_lats) / len(mortal_lats), 2) if mortal_lats else 0.0
            avg_claim_ms = round(sum(claim_lats) / len(claim_lats), 2) if claim_lats else 0.0
            c_ok = int(stats["claim_clicks_succeeded"])
            c_fail = int(stats["claim_clicks_failed"])
            c_rate = round(c_ok / (c_ok + c_fail), 4) if (c_ok + c_fail) > 0 else None
            last_dec = dict(self._last_decision_summary) if self._last_decision_summary else None
            recent = list(self._recent_decisions)
            cfg = self.config.to_dict()

        active_card = self.mortal_client.get_active_card()
        anomalies = self.get_anomalies()
        try:
            from backend.skin_profiles import get_skin_profile_manager
            skin_prof_status = get_skin_profile_manager().get_status()
        except Exception:
            skin_prof_status = None
        return {
            "skin_profile": skin_prof_status,
            "action_epoch": action_epoch,
            "retry_limit": self.config.max_click_retries,
            "input_feedback": feedback_snapshot,
            "transport": dict(phase=self._relay_phase,retries=self._relay_retries,
                age_sec=None if self._relay_seen is None else round(time.monotonic()-self._relay_seen,2)),
            "execution_mode": cfg["execution_mode"],
            "strategy": self.strategy_manager.active_name,
            "available_strategies": self.strategy_manager.list_strategies(),
            "strategy_weights": self.strategy_manager.active_weights.to_dict(),
            "live_model": {
                "id": self.mortal_client.active_model_id,
                "name": active_card.get("name") or self.mortal_client.active_model_id,
                "family": active_card.get("family") or "mortal",
                "players": int(active_card.get("players") or 4),
                "available_models": self.mortal_client.list_live_models(),
            },
            "config": cfg,
            "stats": stats,
            "metrics": {
                "total_decisions": int(stats["decisions"]),
                "avg_decision_latency_ms": avg_dec_ms,
                "avg_mortal_latency_ms": avg_mortal_ms,
                "click_attempts": attempts,
                "clicks_succeeded": succeeded,
                "click_success_rate": click_rate,
                "win32_clicks": int(stats["win32_clicks"]),
                "click_queue_fallbacks": int(stats["click_queue_fallbacks"]),
                "mortal_timeouts": int(stats["mortal_timeouts"]),
                "claims_prompted": int(stats["claims_prompted"]),
                "claims_executed": int(stats["claims_executed"]),
                "claims_passed": int(stats["claims_passed"]),
                "chi_calls": int(stats["chi_calls"]),
                "pon_calls": int(stats["pon_calls"]),
                "kan_calls": int(stats["kan_calls"]),
                "avg_claim_latency_ms": avg_claim_ms,
                "claim_click_success_rate": c_rate,
            },
            "last_decision": last_dec,
            "recent_decisions": recent[-12:],
            "anomalies": anomalies,
            "training_recorder": self.training_recorder.get_stats(),
            "state_engine": self.state_engine.get_snapshot(),
            "last_mode_change_ts_ms": self._last_mode_change_ts_ms,
            "last_mode_switch_reason": self._last_mode_switch_reason,
            "mode_switch_history": list(self._mode_switch_history),
            "last_delay": dict(self._last_delay_info) if self._last_delay_info else None,
            "auto_next": self.get_auto_next_status(),
            "last_review": dict(self._last_review_result) if self._last_review_result else None,
            "last_self_heal": dict(self._last_self_heal_result) if self._last_self_heal_result else None,
        }

    def _log_self_heal(self, tag: str, message: str) -> None:
        try:
            self._logs_root.mkdir(parents=True, exist_ok=True)
            day = time.strftime("%Y%m%d")
            log_file = self._logs_root / f"self_heal-{day}.log"
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write(f"[{ts}] [{tag}] {message}\n")
        except Exception:
            pass
        self._record_trace("SELF_HEAL", f"[{tag}] {message}")

    def get_epsilon_config(self) -> Dict[str, Any]:
        day = time.strftime("%Y%m%d")
        log_file = self._logs_root / f"epsilon-{day}.log"
        with self._lock:
            return {
                "ok": True,
                "enabled": bool(self.config.epsilon_enabled),
                "epsilon": float(self.config.epsilon),
                "stats": {
                    "total": int(self._stats.get("epsilon_decisions", 0)),
                    "explored": int(self._stats.get("epsilon_explored", 0)),
                    "exploited": int(self._stats.get("epsilon_exploited", 0)),
                },
                "log_file": str(log_file),
                "log_exists": log_file.exists(),
            }

    def set_epsilon_config(
        self,
        *,
        epsilon: Optional[float] = None,
        enabled: Optional[bool] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            if epsilon is not None:
                val = float(epsilon)
                if val < 0.0 or val > 1.0:
                    raise ValueError("epsilon must be between 0.0 and 1.0")
                self.config.epsilon = round(val, 6)
            if enabled is not None:
                self.config.epsilon_enabled = bool(enabled)
            self._save_persisted_config()
        self._record_trace(
            "EPSILON_CFG",
            f"epsilon={self.config.epsilon:.4f} enabled={self.config.epsilon_enabled}",
        )
        return self.get_epsilon_config()

    def _apply_epsilon_greedy(self, decision: DecisionResult, *, hero_seat: int) -> DecisionResult:
        """With probability epsilon pick a valid sub-optimal Mortal candidate; else keep top-1."""
        eps = float(getattr(self.config, "epsilon", 0.05) or 0.0)
        enabled = bool(getattr(self.config, "epsilon_enabled", True))
        top1_action = str(decision.best_action or "")
        if not enabled or eps <= 0.0 or not top1_action:
            setattr(decision, "_epsilon_explored", False)
            return decision

        # Only apply epsilon-greedy exploration on safe discard decisions.
        # Never override hora/tsumo/ron/ryukyoku/riichi/chi/pon/kan/pass actions.
        if not top1_action.startswith("discard:"):
            setattr(decision, "_epsilon_explored", False)
            return decision

        hand = list(self.state_engine.hands[hero_seat])
        tsumo = self.state_engine.tsumohai[hero_seat]
        held = hand + ([tsumo] if (tsumo and tsumo != "?") else [])
        aka_map = {"5mr": "5m", "5pr": "5p", "5sr": "5s"}

        def _is_valid_cand(act: str) -> bool:
            if not act or act == top1_action:
                return False
            if act.startswith("discard:"):
                tile = act.split(":", 1)[1].strip()
                if not held or "?" in hand:
                    return True
                base = aka_map.get(tile, tile)
                return tile in held or any(aka_map.get(h, h) == base for h in held)
            # For non-discard actions, only explore among discard/pass alternatives matching top1 category
            return not top1_action.startswith("discard:") and act in ("none", "pass")

        ranked = list((decision.decision_analysis or {}).get("ranked_options") or [])
        pool: List[Dict[str, Any]] = []
        for opt in ranked:
            act = str(opt.get("action") or "")
            if _is_valid_cand(act):
                pool.append(opt)
                if len(pool) >= 3:
                    break
        if not pool:
            for c in (getattr(decision, "action_candidates", None) or []):
                act = str(getattr(c, "action", "") or "")
                if _is_valid_cand(act):
                    pool.append({"action": act, "q_raw": getattr(c, "q_raw", None), "probability": getattr(c, "probability", None)})
                    if len(pool) >= 3:
                        break

        roll = _TRUE_RNG.random()
        explored = bool(pool and roll < eps)
        chosen_action = top1_action
        chosen_meta: Optional[Dict[str, Any]] = None
        if explored:
            chosen_meta = pool[secrets.randbelow(len(pool))]
            chosen_action = str(chosen_meta["action"])
            decision.best_action = chosen_action
            if chosen_meta.get("q_raw") is not None:
                try:
                    decision.q_raw = float(chosen_meta["q_raw"])
                except Exception:
                    pass
            setattr(decision, "_epsilon_explored", True)
        else:
            setattr(decision, "_epsilon_explored", False)

        with self._lock:
            self._stats["epsilon_decisions"] = int(self._stats.get("epsilon_decisions", 0)) + 1
            if explored:
                self._stats["epsilon_explored"] = int(self._stats.get("epsilon_explored", 0)) + 1
            else:
                self._stats["epsilon_exploited"] = int(self._stats.get("epsilon_exploited", 0)) + 1

        try:
            self._logs_root.mkdir(parents=True, exist_ok=True)
            day = time.strftime("%Y%m%d")
            eps_log = self._logs_root / f"epsilon-{day}.log"
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            entry = {
                "ts": ts,
                "kyoku": f"{self.state_engine.bakaze}{self.state_engine.kyoku}-{self.state_engine.honba}",
                "seat": hero_seat,
                "epsilon": eps,
                "roll": round(roll, 5),
                "mode": "EXPLORE" if explored else "EXPLOIT",
                "explored": explored,
                "mortal_top1": top1_action,
                "chosen": chosen_action,
                "alt_pool": [str(p.get("action")) for p in pool],
            }
            with eps_log.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception:
            pass
        if explored:
            self._record_trace("EPSILON_EXPLORE", f"epsilon={eps:.3f} roll={roll:.4f} top1={top1_action} -> explore={chosen_action}")
        return decision

    def _self_heal_reconnect(self, reason: str, details: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Auto-reconnect Majsoul bridge (/api/majsoul/connect) and re-probe game window once."""
        with self._lock:
            self._stats["self_heal_attempts"] += 1
        conn_res: Dict[str, Any] = {}
        err_msg: Optional[str] = None
        if hasattr(self.runtime, "connect_majsoul"):
            try:
                conn_res = dict(self.runtime.connect_majsoul() or {})
            except Exception as exc:
                err_msg = str(exc)
        win_info = enrich_window_info(detect_game_window())
        win_ok = bool(win_info.get("detected"))
        conn_ok = bool(conn_res.get("connected", True)) if conn_res else True
        ok = win_ok and conn_ok and (err_msg is None)
        out = {
            "ok": ok,
            "reason": err_msg or (None if ok else f"{reason}: connected={conn_ok}, window_detected={win_ok}"),
            "trigger": reason,
            "connect": conn_res,
            "window": win_info,
            "details": dict(details or {}),
            "ts_ms": int(time.time() * 1000),
        }
        with self._lock:
            if ok:
                self._stats["self_heal_succeeded"] += 1
            elif reason == "window_missing":
                self._stats["self_heal_failed"] += 1
            self._last_self_heal_result = {
                "ok": ok,
                "trigger": reason,
                "reason": out["reason"],
                "window_detected": win_ok,
                "ts_ms": out["ts_ms"],
            }
        self._log_self_heal(
            "OK" if ok else "WARN",
            f"trigger={reason} connected={conn_ok} window_detected={win_ok} reason={out['reason']}",
        )
        return out

    def trigger_post_match_review(
        self,
        *,
        reason: str = "NotifyGameEndResult",
        async_run: bool = True,
        force: bool = False,
    ) -> Dict[str, Any]:
        """Automatically export live MJAI replay and feed it into existing Replay Lab rating analyzer."""
        with self._lock:
            if self._review_triggered_for_game and not force:
                return {"ok": True, "skipped": True, "reason": "already_triggered_for_game", "last_review": self._last_review_result}
            self._review_triggered_for_game = True
            self._stats["auto_reviews_triggered"] += 1
            events_copy = list(self._match_mjai_events)
            hero_seat = int(self.state_engine.hero_seat)
            fallback_events = list(self.state_engine.get_mortal_events())

        def _run_review() -> Dict[str, Any]:
            ts_tag = time.strftime("%Y%m%d_%H%M%S")
            day_tag = time.strftime("%Y%m%d")
            self._logs_root.mkdir(parents=True, exist_ok=True)
            review_log = self._logs_root / f"review-{day_tag}.log"
            replays_dir = Path(r"D:\AImajon\RIICHI-LAB\datasets\replays")
            try:
                from backend import server as _srv_mod  # noqa: WPS433
                replays_dir = Path(getattr(_srv_mod, "REPLAYS_DIR", replays_dir))
            except Exception:
                pass
            replays_dir.mkdir(parents=True, exist_ok=True)

            lines: List[str] = []
            if events_copy:
                has_start = any(isinstance(e, dict) and e.get("type") == "start_game" for e in events_copy)
                if not has_start:
                    lines.append(json.dumps({"type": "start_game"}, separators=(",", ":")))
                for ev in events_copy:
                    lines.append(json.dumps(ev, ensure_ascii=False, separators=(",", ":")))
                if not any(isinstance(e, dict) and e.get("type") == "end_game" for e in events_copy):
                    lines.append(json.dumps({"type": "end_game"}, separators=(",", ":")))
            elif fallback_events:
                lines.extend(str(x) for x in fallback_events)
                if not any('"end_game"' in s for s in lines):
                    lines.append(json.dumps({"type": "end_game"}, separators=(",", ":")))

            replay_filename = f"live_match_{ts_tag}.jsonl"
            replay_path: Optional[Path] = None
            report: Optional[Dict[str, Any]] = None
            err_text: Optional[str] = None
            via = "analyze_replay_rating"

            if len(lines) >= 4:
                replay_path = replays_dir / replay_filename
                replay_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            else:
                existing = sorted(
                    [p for p in replays_dir.iterdir() if p.suffix.lower() in (".jsonl", ".json") and p.stat().st_size > 100],
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                if existing:
                    replay_path = existing[0]
                    replay_filename = replay_path.name
                elif lines:
                    replay_path = replays_dir / replay_filename
                    replay_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            if replay_path is not None and replay_path.exists():
                try:
                    router = getattr(self.runtime, "router", None)
                    if router is not None:
                        from evaluation.rating.analyzer import analyze_replay_rating  # noqa: WPS433
                        report = analyze_replay_rating(replay_path, hero_seat, router, 120, 8)
                    else:
                        err_text = "runtime.router unavailable"
                except Exception as exc:
                    err_text = f"analyze_replay_rating failed: {exc}"
            else:
                err_text = "no replay events or files available for post-match review"

            ts_now = time.strftime("%Y-%m-%d %H:%M:%S")
            ok = report is not None and err_text is None
            result = {
                "ok": ok,
                "reason": reason,
                "via": via,
                "hero_seat": hero_seat,
                "replay_file": str(replay_path) if replay_path else None,
                "review_log": str(review_log),
                "event_count": len(lines),
                "error": err_text,
                "timestamp": ts_now,
                "summary": {
                    "overall_rating": (report or {}).get("overall_rating") or (report or {}).get("grade"),
                    "match_rate": (report or {}).get("match_rate") or (report or {}).get("mortal_agreement_rate"),
                    "decisions_analyzed": (report or {}).get("decisions_analyzed") or (report or {}).get("total_decisions"),
                } if isinstance(report, dict) else None,
            }
            try:
                with review_log.open("a", encoding="utf-8") as fh:
                    fh.write(f"[{ts_now}] AUTO REVIEW ({reason}) replay={replay_filename} seat={hero_seat} ok={ok}\n")
                    fh.write(json.dumps(report if ok else result, ensure_ascii=False) + "\n\n")
            except Exception as log_exc:
                result["log_error"] = str(log_exc)

            with self._lock:
                if ok:
                    self._stats["auto_reviews_succeeded"] += 1
                else:
                    self._stats["auto_reviews_failed"] += 1
                self._last_review_result = result
            self._record_trace("AUTO_REVIEW", f"赛后自动复盘 ok={ok} file={replay_filename} log={review_log.name}")
            return result

        if async_run:
            threading.Thread(target=_run_review, name="post-match-review", daemon=True).start()
            return {"ok": True, "queued": True, "reason": reason}
        return _run_review()


async def _autopilot_step_proxy(rt: Any, push: Callable[[str], Any], action: Any, ver: int) -> Any:
    rt.step_focus(action_key=action.key(), source="autopilot", expected_state_version=ver)
    return await push("autopilot_step")


async def _autopilot_reset_proxy(rt: Any, push: Callable[[str], Any], next_seed: int) -> Any:
    rt.reset_game(seed=next_seed)
    return await push("autopilot_new_game")


def build_monitor_router(rt: Any, push: Callable[[str], Any]) -> APIRouter:
    """FastAPI router exposing Monitor config, execution-mode switch, ingest & status."""
    router = APIRouter()

    @router.get("/api/monitor/config")
    async def get_monitor_config() -> Dict[str, Any]:
        cfg = rt.monitor.get_config()
        return {
            "ok": True,
            "execution_mode": cfg["execution_mode"],
            "config": cfg,
            "valid_execution_modes": list(VALID_EXECUTION_MODES),
        }

    @router.post("/api/monitor/config")
    async def update_monitor_config(req: MonitorConfigPatchReq) -> Dict[str, Any]:
        try:
            cfg = rt.monitor.update_config(req.model_dump(exclude_none=True))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await push("monitor_config_updated")
        return {
            "ok": True,
            "execution_mode": cfg["execution_mode"],
            "config": cfg,
            "status": rt.monitor.get_status(),
        }

    @router.get("/api/monitor/execution-mode")
    async def get_execution_mode() -> Dict[str, Any]:
        cfg = rt.monitor.get_config()
        return {
            "ok": True,
            "execution_mode": cfg["execution_mode"],
            "description": (
                "真实执行模式：通过 RealClientExecutor 发送 Win32 / click_queue 点击"
                if cfg["execution_mode"] == "real"
                else "模拟执行模式：只记录决策与映射坐标，不向游戏发送真实点击"
            ),
            "valid_execution_modes": list(VALID_EXECUTION_MODES),
        }

    @router.post("/api/monitor/execution-mode")
    async def set_execution_mode(req: ExecutionModeReq) -> Dict[str, Any]:
        target = req.execution_mode if req.execution_mode is not None else req.mode
        if target is None:
            raise HTTPException(status_code=400, detail="execution_mode is required")
        if str(target).strip().lower() == "real":
            if hasattr(rt, "router") and rt.router.execution_guard.is_stopped:
                rt.router.execution_guard.clear_emergency_stop()
            if hasattr(rt, "control") and rt.control.active():
                try:
                    rt.control.revoke("execution_mode_real")
                except Exception:
                    pass
        try:
            res = rt.monitor.set_execution_mode(target)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if res.get("execution_mode") == "real" and rt.monitor.state_engine.kyoku_active:
            rt.monitor.maybe_auto_switch_real_mode(source="execution_mode_api")
        await push("monitor_execution_mode_changed")
        res["status"] = rt.monitor.get_status()
        return res

    @router.get("/api/monitor/status")
    async def monitor_status() -> Dict[str, Any]:
        st = rt.monitor.get_status()
        st["executor"] = rt.real_executor.get_status()
        st["majsoul_bridge"] = rt.majsoul_bridge_status(refresh_probe=False, include_window=True)
        return st

    @router.post("/api/monitor/anomalies/clear")
    async def clear_anomalies() -> Dict[str, Any]:
        out = rt.monitor.clear_anomalies()
        await push("monitor_anomalies_cleared")
        return {"ok": True, "anomalies": out}

    @router.get("/api/monitor/training-data")
    async def get_training_data_status() -> Dict[str, Any]:
        return {
            "ok": True,
            "recorder": rt.monitor.training_recorder.get_stats(),
            "recent_samples": rt.monitor.training_recorder.get_recent_samples(limit=5),
        }

    @router.post("/api/monitor/training-data/flush")
    async def flush_training_data() -> Dict[str, Any]:
        written = rt.monitor.training_recorder.flush_pending(
            state_engine=rt.monitor.state_engine,
            reason="manual_flush",
        )
        return {
            "ok": True,
            "flushed": written,
            "recorder": rt.monitor.training_recorder.get_stats(),
        }

    @router.post("/api/monitor/heartbeat")
    async def relay_heartbeat(payload: Dict[str,Any]=Body(...)):
        return rt.monitor._heartbeat(bool(payload.get("active")),payload.get("pid"))

    @router.post("/api/monitor/ingest")
    async def monitor_ingest(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
        method = str(payload.get("method") or "")
        outer_name = str((payload.get("data") or {}).get("name") or "") if isinstance(payload.get("data"), dict) else ""
        use_async_click = bool(not payload.get("force_queue", False) and not payload.get("sync_click", False))
        if "method" in payload:
            out = await asyncio.to_thread(
                rt.monitor.process_majsoul_message,
                payload,
                force_queue=bool(payload.get("force_queue", False)),
                async_real_click=use_async_click,
            )
        else:
            ev = payload.get("mjai_event") if isinstance(payload.get("mjai_event"), dict) else payload
            ops = payload.get("operation_list") if isinstance(payload.get("operation_list"), list) else None
            dec = await asyncio.to_thread(
                rt.monitor.process_mjai_event,
                ev,
                seat=payload.get("seat"),
                is_3p=payload.get("is_3p"),
                operation_list=ops,
                allow_query=bool(payload.get("allow_query", True)),
                force_queue=bool(payload.get("force_queue", False)),
                async_real_click=use_async_click,
            )
            out = {"ok": True, "decision": dec}
        await push("monitor_ingested")
        need_resync = bool(
            method == ".lq.ActionPrototype"
            and outer_name != "ActionNewRound"
            and not rt.monitor.state_engine.kyoku_active
        )
        out["need_resync"] = need_resync
        out["kyoku_active"] = rt.monitor.state_engine.kyoku_active
        out["execution_mode"] = rt.monitor.config.execution_mode
        out["anomalies"] = rt.monitor.get_anomalies()
        return out

    @router.post("/api/monitor/recover")
    async def monitor_recover(payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
        req = payload if isinstance(payload, dict) else {}
        if req.get("clear_guard") and hasattr(rt, "router"):
            try:
                rt.router.execution_guard.clear_emergency_stop()
            except Exception:
                pass
        res = await asyncio.to_thread(
            rt.monitor.recover_from_afk_or_error,
            reason=str(req.get("reason") or "manual_recover"),
            click_dialog=bool(req.get("click_dialog", True)),
            redecide=bool(req.get("redecide", True)),
            force_queue=bool(req.get("force_queue", False)),
        )
        await push("monitor_recovered")
        res["status"] = rt.monitor.get_status()
        return res

    @router.post("/api/monitor/reconnect")
    async def monitor_reconnect(payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
        req = payload if isinstance(payload, dict) else {}
        if hasattr(rt, "router"):
            try:
                rt.router.execution_guard.clear_emergency_stop()
            except Exception:
                pass

        def _do_reconnect() -> Dict[str, Any]:
            actions_taken: List[str] = []
            # 1. Clear ALL blocking/transient anomalies (including auto_next maintenance/window errors)
            for code in (
                "click_fallback",
                "click_failed",
                "window_unfocused",
                "window_missing",
                "click_unconfirmed",
                "hand_sync_mismatch",
                "mortal_timeout",
                "mortal_error",
                "self_heal_failed",
                "auto_next_click_failed",
                "auto_next_match_error",
                "auto_next_no_eligible_tier",
                "auto_next_window_unavailable",
                "auto_next_fatal_halt",
                "auto_next_max_steps_exceeded",
                "auto_next_server_maintenance",
                "auto_next_tier_dialog_rejected",
                "auto_next_tier_stay_rejected",
                "auto_next_queue_lost",
                "auto_next_queue_unconfirmed",
                "auto_next_settlement_again_unconfirmed",
                "auto_next_infinite_retry",
            ):
                rt.monitor._clear_anomaly(code)

            # 1b. Purge dead HWND / capture caches & unblock transient tier locks after manual game restart
            try:
                from backend.majsoul_adapter import purge_stale_window_caches
                purged = purge_stale_window_caches()
                if purged:
                    actions_taken.append(f"purged_{purged}_stale_hwnds")
            except Exception:
                pass
            if getattr(rt, "real_executor", None) is not None:
                try:
                    rt.real_executor._last_client_frame = None
                except Exception:
                    pass
            with rt.monitor._lock:
                if rt.monitor._runtime_blocked_tiers:
                    rt.monitor._runtime_blocked_tiers.clear()
                    actions_taken.append("tiers_unblocked")
            rt.monitor._refresh_tier_eligibility_snapshot()

            # 2. Ensure execution_backend is majsoul (default profile) & reconnect MajsoulBridge
            if str(getattr(rt, "profile", "default")).strip().lower() == "default" and hasattr(rt, "set_execution_backend"):
                if getattr(rt, "execution_backend", None) != "majsoul":
                    try:
                        rt.set_execution_backend("majsoul")
                        actions_taken.append("backend->majsoul")
                    except Exception:
                        pass
            if hasattr(rt, "connect_majsoul"):
                try:
                    rt.connect_majsoul()
                    actions_taken.append("bridge_reconnected")
                except Exception:
                    pass

            rt.monitor.start_game_watcher(interval_sec=1.5)
            bridge_info = (
                rt.majsoul_bridge_status(refresh_probe=True, include_window=True)
                if hasattr(rt, "majsoul_bridge_status")
                else {"proxy_alive": check_proxy_alive()}
            )

            # 3. Auto-restart :7878 relay if down (detached via WMI on Windows)
            relay_restarted = False
            if not bool(bridge_info.get("proxy_alive")) and os.name == "nt":
                try:
                    relay_pyw = Path(r"D:\LocalAI\1728729701\core\venv\Scripts\pythonw.exe")
                    relay_svc = Path(r"D:\LocalAI\1728729701\core\service.py")
                    if relay_pyw.exists() and relay_svc.exists():
                        cur_port = int(os.environ.get("RIICHI_PORT", "8780") or 8780)
                        ingest_url = f"http://127.0.0.1:{cur_port}/api/monitor/ingest"
                        cmd = (
                            f'cmd.exe /c "set CONSUMER_MONITOR_INGEST_URL={ingest_url} && '
                            f'{relay_pyw} -u -X utf8 {relay_svc} --no-exec-bridge > '
                            f'D:\\LocalAI\\1728729701\\logs\\relay_skins.out.log 2> '
                            f'D:\\LocalAI\\1728729701\\logs\\relay_skins.err.log"'
                        )
                        ps = (
                            "$s = New-CimInstance -ClassName Win32_ProcessStartup -Property @{ ShowWindow = [uint16]0 } -ClientOnly; "
                            f"Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{{ CommandLine = '{cmd}'; CurrentDirectory = 'D:\\LocalAI\\1728729701\\core'; ProcessStartupInformation = $s }} | Out-Null"
                        )
                        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=False, creationflags=0x08000000)
                        for _ in range(16):
                            time.sleep(0.5)
                            if check_proxy_alive():
                                relay_restarted = True
                                actions_taken.append("relay_7878_restarted")
                                if hasattr(rt, "connect_majsoul"):
                                    try:
                                        rt.connect_majsoul()
                                        actions_taken.append("bridge_reconnected_after_relay")
                                    except Exception:
                                        pass
                                break
                        bridge_info = (
                            rt.majsoul_bridge_status(refresh_probe=True, include_window=True)
                            if hasattr(rt, "majsoul_bridge_status")
                            else {"proxy_alive": check_proxy_alive()}
                        )
                except Exception as exc:
                    _logger.warning("HUD reconnect relay auto-start failed: %s", exc)

            # 4. Flush stale/synthetic table state & trigger immediate resync from :7878 heartbeat
            stale_cleared = False
            with rt.monitor._lock:
                relay_seen = rt.monitor._relay_seen
                relay_age = (time.monotonic() - relay_seen) if relay_seen is not None else 9999.0
                msgs_seen = int(rt.monitor._stats.get("majsoul_messages", 0))
                is_stale = bool(
                    req.get("force_resync")
                    or (rt.monitor.state_engine.kyoku_active and msgs_seen == 0)
                    or relay_age > 8.0
                )
            if is_stale:
                rt.monitor.reset_session(
                    hero_seat=int(rt.monitor.state_engine.hero_seat),
                    is_3p=bool(rt.monitor.state_engine.is_3p),
                )
                if hasattr(rt, "ingest_live_hud"):
                    try:
                        rt.ingest_live_hud(None)
                    except Exception:
                        pass
                with rt.monitor._lock:
                    rt.monitor._force_resync_requested = True
                    # 仅当 7878 代理确实未存活时才置 _relay_lost；代理在线时保持 False，避免新对局/重连点击被 0ms 取消
                    rt.monitor._relay_lost = not bool(bridge_info.get("proxy_alive"))
                    if bool(bridge_info.get("proxy_alive")):
                        rt.monitor._relay_retries = 0
                        rt.monitor._relay_next = 0.0
                        rt.monitor._relay_phase = "online"
                stale_cleared = True
                actions_taken.append("stale_state_cleared_and_resync_requested")
            else:
                # Only request resync if a live kyoku is actually active; never arm a pre-match landmine in lobby!
                with rt.monitor._lock:
                    if rt.monitor.state_engine.kyoku_active:
                        rt.monitor._force_resync_requested = True
                    else:
                        rt.monitor._force_resync_requested = False
                    if bool(bridge_info.get("proxy_alive")):
                        rt.monitor._relay_lost = False
                        rt.monitor._relay_retries = 0
                        rt.monitor._relay_next = 0.0
                        rt.monitor._relay_phase = "online"
                actions_taken.append("resync_requested" if rt.monitor.state_engine.kyoku_active else "lobby_state_verified")

            mortal_health = rt.monitor.mortal_client.health()
            mortal_health_dict = (
                mortal_health.to_dict()
                if hasattr(mortal_health, "to_dict")
                else (dict(mortal_health) if isinstance(mortal_health, dict) else {"ok": bool(getattr(mortal_health, "ok", False))})
            )
            win_info = detect_game_window()
            if not bool(win_info.get("detected")):
                time.sleep(0.35)
                win_info = detect_game_window()
            if bool(win_info.get("detected")):
                # Sync fresh HWND/PID into bridge & executor immediately after manual game restart
                if hasattr(rt, "majsoul_bridge_status"):
                    try:
                        bridge_info = rt.majsoul_bridge_status(refresh_probe=True, include_window=True)
                    except Exception:
                        pass
                actions_taken.append(f"window_bound:pid={win_info.get('pid')}:hwnd={win_info.get('hwnd')}")

            # 5. Restore real mode if paused by transient error while game window is present
            real_restored = False
            if (
                bool(win_info.get("detected"))
                and bool(req.get("restore_real", True))
                and rt.monitor.config.auto_switch_real_on_game
                and rt.monitor.config.execution_mode != "real"
            ):
                rt.monitor.set_execution_mode("real", reason="hud_reconnect")
                real_restored = True
                actions_taken.append("execution_mode->real")

            # 5b. If stale state was cleared while relay is alive, give :7878 heartbeat up to 1.2s to deliver SyncGame
            if stale_cleared and bool(bridge_info.get("proxy_alive")) and not rt.monitor.state_engine.kyoku_active:
                for _ in range(6):
                    time.sleep(0.2)
                    if rt.monitor.state_engine.kyoku_active:
                        actions_taken.append("sync_game_hydrated")
                        break

            recover_out = None
            if bool(req.get("recover_turn", True)) and rt.monitor.state_engine.kyoku_active:
                recover_out = rt.monitor.recover_from_afk_or_error(
                    reason="hud_reconnect",
                    click_dialog=bool(req.get("click_dialog", False)),
                    redecide=True,
                    force_queue=bool(req.get("force_queue", False)),
                )
                actions_taken.append("turn_recovered")

            # 6. Resume auto_next if enabled and stalled in error/idle/aborted/maintenance_wait while in lobby
            auto_next_resumed = False
            if (
                bool(win_info.get("detected"))
                and not rt.monitor.state_engine.kyoku_active
                and bool(rt.monitor.config.auto_next_enabled)
                and rt.monitor.config.execution_mode == "real"
                and not bool(rt.monitor._auto_next_state.get("active"))
                and str(rt.monitor._auto_next_state.get("phase") or "") in ("error", "idle", "aborted", "maintenance_wait")
                and bool(req.get("resume_auto_next", True))
            ):
                an_res = rt.monitor.start_auto_next_sequence(
                    trigger="hud_reconnect",
                    async_run=True,
                    require_enabled=True,
                )
                auto_next_resumed = bool(an_res.get("started"))
                if auto_next_resumed:
                    actions_taken.append("auto_next_resumed")

            rt.monitor._record_trace("HUD_RECONNECT", f"一键重连完成: {','.join(actions_taken)}")
            return {
                "ok": True,
                "mortal_ok": bool(mortal_health_dict.get("ok")),
                "mortal_health": mortal_health_dict,
                "proxy_alive": bool(bridge_info.get("proxy_alive")),
                "relay_restarted": relay_restarted,
                "stale_cleared": stale_cleared,
                "real_restored": real_restored,
                "auto_next_resumed": auto_next_resumed,
                "actions_taken": actions_taken,
                "window_detected": bool(win_info.get("detected")),
                "game_window": win_info,
                "recovery": recover_out,
            }

        res = await asyncio.to_thread(_do_reconnect)
        await push("monitor_reconnected")
        res["status"] = rt.monitor.get_status()
        return res

    @router.post("/api/monitor/strategy")
    async def monitor_set_strategy(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
        name = str(payload.get("strategy") or "").strip()
        model_id = str(payload.get("model_id") or payload.get("live_model_id") or "").strip()
        if not name and not model_id:
            raise HTTPException(status_code=400, detail="strategy or model_id is required")
        if name.startswith("model:"):
            model_id = name.split(":", 1)[1].strip()
            name = ""
        patch_cfg: Dict[str, Any] = {}
        if name:
            patch_cfg["strategy"] = name
        if model_id:
            patch_cfg["live_model_id"] = model_id
        try:
            cfg = await asyncio.to_thread(rt.monitor.update_config, patch_cfg)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if name:
            rt.monitor._record_trace("STRATEGY", f"实盘/HUD 策略已切换为: {name}")
        if model_id:
            rt.monitor._record_trace("ENGINE", f"实时推理模型已切换为: {model_id}")
        await push("monitor_strategy")
        return {
            "ok": True,
            "strategy": cfg["strategy"],
            "live_model_id": rt.monitor.mortal_client.active_model_id,
            "available_strategies": rt.monitor.strategy_manager.list_strategies(),
            "strategy_weights": rt.monitor.strategy_manager.active_weights.to_dict(),
            "status": rt.monitor.get_status(),
        }

    @router.post("/api/monitor/autopilot-toggle")
    async def monitor_autopilot_toggle(payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
        req = payload if isinstance(payload, dict) else {}
        cur_mode = rt.monitor.get_config()["execution_mode"]
        enable = bool(req["enabled"]) if "enabled" in req and req["enabled"] is not None else (cur_mode != "real")
        target_mode = "real" if enable else "simulation"
        if enable:
            if hasattr(rt, "router") and rt.router.execution_guard.is_stopped:
                rt.router.execution_guard.clear_emergency_stop()
            if hasattr(rt, "control") and rt.control.active():
                try:
                    rt.control.revoke("autopilot_override")
                except Exception:
                    pass
        res = await asyncio.to_thread(rt.monitor.set_execution_mode, target_mode, reason="one_click_autopilot")
        # In local practice/sandbox (no live Majsoul relay yet), also drive local AutoPilot loop smoothly
        live_active = bool(getattr(rt, "live_relay", None) is not None or rt.monitor.state_engine.total_events_processed > 0)
        if enable and not live_active and hasattr(rt, "autopilot") and hasattr(rt, "autopilot_context"):
            try:
                if not rt.autopilot.enabled:
                    rt.apply_script(rt.autopilot.config.script_id)
                    rt.autopilot.start(
                        get_turn_context=rt.autopilot_context,
                        execute_action=lambda act, ver: _autopilot_step_proxy(rt, push, act, ver),
                        reset_next_game=lambda seed: _autopilot_reset_proxy(rt, push, seed),
                        broadcast_state=lambda evt: push(evt),
                    )
            except Exception:
                pass
        elif not enable and hasattr(rt, "autopilot"):
            try:
                if rt.autopilot.enabled:
                    rt.autopilot.stop("全自动开关关闭")
            except Exception:
                pass
            await asyncio.to_thread(rt.monitor.abort_auto_next, reason="autopilot_disabled", click_cancel=True)
        # If turning ON during an already-waiting live Majsoul turn, immediately execute current decision
        immediate_dec = None
        if enable and rt.monitor.state_engine.kyoku_active and "?" not in rt.monitor.state_engine.hands[rt.monitor.state_engine.hero_seat]:
            try:
                immediate_dec = await asyncio.to_thread(rt.monitor.decide_now, execute=True)
            except Exception:
                immediate_dec = None
        await push("monitor_autopilot_toggled")
        res["enabled"] = enable
        res["live_active"] = live_active
        res["immediate_decision"] = immediate_dec
        res["status"] = rt.monitor.get_status()
        return res

    @router.post("/api/monitor/resync")
    async def monitor_resync(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
        msgs = payload.get("messages") or []
        if not isinstance(msgs, list):
            raise HTTPException(status_code=400, detail="messages must be a list")
        res = await asyncio.to_thread(
            rt.monitor.resync_majsoul_messages,
            msgs,
            force_queue=bool(payload.get("force_queue", True)),
            state_only=bool(payload.get("state_only",False)),
        )
        if res.get("ok") and res.get("kyoku_active"):
            with rt.monitor._lock:
                rt.monitor._relay_lost=False
                rt.monitor._relay_next=0.
                rt.monitor._relay_retries=0
                rt.monitor._relay_seen=time.monotonic()
                rt.monitor._relay_phase="online"
        await push("monitor_resynced")
        return res

    @router.post("/api/monitor/run-round")
    async def monitor_run_round(payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
        req = payload if isinstance(payload, dict) else {}
        items = req.get("messages") or req.get("events") or req.get("items") or []
        if not isinstance(items, list):
            raise HTTPException(status_code=400, detail="messages/events must be a list")
        if not items:
            out = await asyncio.to_thread(
                rt.monitor.decide_now,
                execute=req.get("execute"),
                force_queue=bool(req.get("force_queue", False)),
            )
            await push("monitor_decide_now")
            return out
        out = await asyncio.to_thread(
            rt.monitor.run_round,
            items,
            reset=bool(req.get("reset", True)),
            hero_seat=req.get("hero_seat"),
            force_queue=bool(req.get("force_queue", False)),
        )
        await push("monitor_round_completed")
        return out

    @router.get("/api/monitor/auto-next")
    async def get_auto_next_status_api() -> Dict[str, Any]:
        return {
            "ok": True,
            "auto_next": rt.monitor.get_auto_next_status(),
            "tier_labels": dict(RANKED_TIER_LABELS),
            "mode_labels": dict(RANKED_MODE_LABELS),
        }

    @router.post("/api/monitor/auto-next/config")
    async def update_auto_next_config_api(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
        req = payload if isinstance(payload, dict) else {}
        patch: Dict[str, Any] = {}
        key_map = {
            "enabled": "auto_next_enabled",
            "auto_next_enabled": "auto_next_enabled",
            "tier": "auto_next_tier",
            "auto_next_tier": "auto_next_tier",
            "players": "auto_next_players",
            "auto_next_players": "auto_next_players",
            "round_mode": "auto_next_round_mode",
            "auto_next_round_mode": "auto_next_round_mode",
            "max_games": "auto_next_max_games",
            "auto_next_max_games": "auto_next_max_games",
            "settle_wait_sec": "auto_next_settle_wait_sec",
            "auto_next_settle_wait_sec": "auto_next_settle_wait_sec",
        }
        for src_k, dst_k in key_map.items():
            if src_k in req and req[src_k] is not None:
                patch[dst_k] = req[src_k]
        try:
            cfg = await asyncio.to_thread(rt.monitor.update_config, patch)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await push("monitor_auto_next_config")
        return {
            "ok": True,
            "config": cfg,
            "auto_next": rt.monitor.get_auto_next_status(),
            "status": rt.monitor.get_status(),
        }

    @router.post("/api/monitor/auto-next/start")
    async def start_auto_next_api(payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
        req = payload if isinstance(payload, dict) else {}
        trigger = str(req.get("trigger") or "manual_lobby")
        def launch():
            with rt.monitor._auto_next_control:
                if rt.monitor.state_engine.kyoku_active and not rt.monitor._game_closed:
                    return dict(ok=False,reason="game_active",auto_next=rt.monitor.get_auto_next_status())
                state=rt.monitor.get_auto_next_status()
                if state.get("cancel_pending"):
                    return dict(ok=False,reason="cancel_pending",auto_next=state)
                if bool(req.get("enable",True)):
                    rt.monitor.update_config({"auto_next_enabled":True})
                return rt.monitor.start_auto_next_sequence(trigger=trigger,async_run=True)
        res=await asyncio.to_thread(launch)
        if not req.get("async_run",True) and res.get("started"):
            task=rt.monitor._auto_next_thread
            if task: await asyncio.to_thread(task.join)
            res.update({"async":False,"auto_next":rt.monitor.get_auto_next_status()})
        await push("monitor_auto_next_started")
        res["status"] = rt.monitor.get_status()
        return res

    @router.post("/api/monitor/auto-next/abort",include_in_schema=False)
    @router.post("/api/monitor/auto-next/stop")
    async def stop_auto_next_api(payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
        req = payload if isinstance(payload, dict) else {}
        reason = str(req.get("reason") or "manual_abort")
        click_cancel = bool(req.get("click_cancel", True))
        disable_config = bool(req.get("disable_config", True))
        def stop():
            with rt.monitor._auto_next_control:
                return rt.monitor.abort_auto_next(reason=reason,click_cancel=click_cancel,disable_config=disable_config)
        res=await asyncio.to_thread(stop)
        await push("monitor_auto_next_stopped")
        res["status"] = rt.monitor.get_status()
        return res

    @router.post("/api/monitor/auto-next/probe",include_in_schema=False)
    @router.post("/api/monitor/auto-next/vision-probe")
    async def auto_next_vision_probe_api() -> Dict[str, Any]:
        res = await asyncio.to_thread(rt.monitor.probe_vision_and_eligibility)
        await push("monitor_auto_next_probe")
        res["status"] = rt.monitor.get_status()
        return res

    return router
