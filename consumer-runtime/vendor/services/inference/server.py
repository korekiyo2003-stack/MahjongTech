"""RIICHI AI LAB — Unified FastAPI & WebSocket Backend Service (L4 Interaction Bridge).

Exposes all Chapter 07.1 interfaces + Live Edge-Case Auto-Pilot + CUDA Model Telemetry:
  - Observation API     : GET  /api/simulator/state
  - Inference API       : POST /api/inference/decide
  - Strategy API        : GET/POST /api/strategy/{config,preset,weights,model,mode,restore-default}
  - Auto-Pilot API      : GET/POST /api/autopilot/{status,config,start,stop,confirm}
  - Monitor API         : WS   /ws/monitor
  - Simulator Action API: POST /api/simulator/{reset,step,auto-step}
  - Guard / Kill Switch : GET/POST /api/guard/{status,stop,clear}
  - Replay Lab API      : GET/POST /api/replay/{list,load,frame}
  - Training & Registry : GET/POST /api/training/{start,jobs,curves}, /api/registry/{models,promote,rollback}
  - Research Center API : GET/POST /api/experiments/{list,run}
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from control.auto_pilot.controller import AutoPilotConfig, AutoPilotController
from control.strategy_router.router import StrategyRouter
from core.events.mjai import UnifiedAction
from core.observation.models import UnifiedObservation
from core.rules.rank import analyze_rank_situation
from core.rules.shanten import analyze_discards
from core.rules.tiles import mjai_to_zh, tiles_mjai_to_counts34
from environments.replay.env import ReplayEnvironment
from environments.riichienv.adapter import RiichiEnvAdapter
from evaluation.ablation.suite import run_experiment
from registry.registry import ModelRegistry
from sdk.schemas.decision import DecisionResponse, OperatingMode, StrategyWeights
from services.event_bus.bus import EventBus
from services.telemetry.monitor import TelemetryService
from training.imitation_learning.train_conditional import train_conditional_policy
from training.imitation_learning.train_opponent import train_opponent_gru
from training.imitation_learning.train_risk import train_risk_model

PROJECT_ROOT = Path(__file__).resolve().parents[2]
REPLAYS_DIR = PROJECT_ROOT / "datasets" / "replays"
REPORTS_DIR = PROJECT_ROOT / "experiments" / "reports"
EXPERIMENTS_CFG = PROJECT_ROOT / "configs" / "experiments" / "e01_e12.yaml"
DESKTOP_DIST = PROJECT_ROOT / "apps" / "desktop" / "dist"


# ---------------------------------------------------------------------------
# Request DTOs
# ---------------------------------------------------------------------------
class ResetRequest(BaseModel):
    seed: int = 42
    game_mode: str = "4p-red-half"
    mode: OperatingMode = "advisor"
    focus_seat: int = 0


class StepRequest(BaseModel):
    action_index: Optional[int] = None
    action_key: Optional[str] = None
    auto_advance_opponents: bool = True
    source: str = "human"  # human | ai_button | autopilot


class AutoStepRequest(BaseModel):
    steps: int = Field(default=10, ge=1, le=300)


class PresetRequest(BaseModel):
    preset: str


class ModelSwitchRequest(BaseModel):
    model_code: str


class ModeSwitchRequest(BaseModel):
    mode: OperatingMode


class GuardStopRequest(BaseModel):
    reason: str = "manual_ui_kill_switch"


class ReplayLoadRequest(BaseModel):
    filename: str
    perspective_seat: int = 0


class PromoteRequest(BaseModel):
    model_code: str
    version: str
    stage: str = "accepted"


class RollbackRequest(BaseModel):
    model_code: str


class TrainingStartRequest(BaseModel):
    track: str = "T2_RISK"  # T2_RISK | T3_CONDITIONAL | T4_OPPONENT
    epochs: int = Field(default=15, ge=1, le=100)
    num_games: int = Field(default=6, ge=1, le=50)


class ExperimentRunRequest(BaseModel):
    experiment_id: str = "E04"
    quick: bool = True


class AutoPilotPatchRequest(BaseModel):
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


# ---------------------------------------------------------------------------
# Stateful Lab Runtime Container
# ---------------------------------------------------------------------------
class LabRuntime:
    """Holds active simulator session, strategy routers, Auto-Pilot, Replay Lab, and background jobs."""

    def __init__(self) -> None:
        self.focus_seat: int = 0
        self.mode: OperatingMode = "advisor"
        self.seed: int = 42
        self.game_mode: str = "4p-red-half"

        self.router = StrategyRouter(auto_load_registry=True)
        self.opponent_routers: Dict[int, StrategyRouter] = {
            s: StrategyRouter(auto_load_registry=False) for s in range(4)
        }
        self.opponent_routers[1].set_preset("aggressive")
        self.opponent_routers[2].set_preset("defensive")
        self.opponent_routers[3].set_preset("rank_master")

        self.autopilot = AutoPilotController()
        self.event_bus = EventBus()
        self.telemetry = TelemetryService()
        self.registry = ModelRegistry()

        self.env = RiichiEnvAdapter(game_mode=self.game_mode, seed=self.seed)
        self.obs_map: Dict[int, UnifiedObservation] = {}
        self.last_decision: Optional[DecisionResponse] = None

        self.replay_env: Optional[ReplayEnvironment] = None
        self.replay_filename: Optional[str] = None

        self.training_jobs: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.RLock()

        self.reset_simulator(seed=self.seed, mode=self.mode)

    def apply_autopilot_script(self, script_id: str) -> None:
        """Align StrategyRouter with the chosen Auto-Pilot script cleanly."""
        with self._lock:
            if script_id == "adaptive_meta":
                self.router.set_preset("adaptive")
            elif script_id == "neural_conditional":
                self.router.reload_registered_models()
                self.router.set_model_code("M09")
            elif script_id == "ultra_safe_fold":
                self.router.set_model_code("M03")
                self.router.set_manual_weights(
                    StrategyWeights(model_value=0.15, tile_efficiency=0.10, safety=0.60, rank_value=0.15)
                )
            elif script_id == "speed_efficiency":
                self.router.set_preset("speed")
            # hybrid_router keeps user's exact live console sliders/model untouched
            self._recompute_focus_decision()

    def reset_simulator(
        self,
        seed: int = 42,
        game_mode: str = "4p-red-half",
        mode: OperatingMode = "advisor",
        focus_seat: int = 0,
    ) -> Dict[str, Any]:
        with self._lock:
            self.seed = seed
            self.game_mode = game_mode
            self.mode = mode
            self.focus_seat = focus_seat
            self.router.active_mode = mode
            self.router.reset_match()
            for r in self.opponent_routers.values():
                r.reset_match()

            self.env = RiichiEnvAdapter(game_mode=game_mode, seed=seed)
            self.obs_map = self.env.reset(seed=seed)
            self._advance_until_focus_turn()
            self._recompute_focus_decision()
            return self.get_snapshot()

    def _advance_until_focus_turn(self, max_hops: int = 80) -> None:
        hops = 0
        while (
            not self.env.done()
            and self.focus_seat not in self.obs_map
            and hops < max_hops
        ):
            acts: Dict[int, UnifiedAction] = {}
            for seat, obs in self.obs_map.items():
                dec = self.opponent_routers[seat].decide(obs, mode="auto_agent")
                acts[seat] = dec.recommended_action
            self.obs_map = self.env.step(acts)
            hops += 1

    def _recompute_focus_decision(self) -> Optional[DecisionResponse]:
        obs = self.obs_map.get(self.focus_seat) or self.env.get_last_observation(self.focus_seat)
        if obs is None:
            self.last_decision = None
            return None
        feat = self.env.get_feature_tensor(self.focus_seat, extended=False)
        mask = self.env.get_action_mask(self.focus_seat)
        dec = self.router.decide(
            obs,
            mode=self.mode,
            feature_tensor=feat,
            action_mask=mask,
        )
        self.last_decision = dec
        self.telemetry.record_decision(dec.model_dump())
        for ev in dec.trace_events:
            self.event_bus.record_trace(ev.model_dump())
        return dec

    def step_focus(
        self,
        action_index: Optional[int] = None,
        action_key: Optional[str] = None,
        auto_advance_opponents: bool = True,
        source: str = "human",
        expected_state_version: Optional[int] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            if source == "human":
                self.autopilot.notify_human_action()
            if self.env.done():
                return self.get_snapshot()
            if self.router.execution_guard.is_stopped:
                raise HTTPException(
                    status_code=423,
                    detail=f"ExecutionGuard emergency stop active: {self.router.execution_guard.stats['stop_reason']}",
                )

            actions: Dict[int, UnifiedAction] = {}
            for seat, obs in self.obs_map.items():
                if seat == self.focus_seat:
                    chosen: Optional[UnifiedAction] = None
                    if action_key:
                        for a in obs.legal_actions:
                            if a.key() == action_key:
                                chosen = a
                                break
                    elif action_index is not None and 0 <= action_index < len(obs.legal_actions):
                        chosen = obs.legal_actions[action_index]
                    if chosen is None:
                        feat = self.env.get_feature_tensor(seat, extended=False)
                        mask = self.env.get_action_mask(seat)
                        dec = self.router.decide(obs, mode=self.mode, feature_tensor=feat, action_mask=mask)
                        chosen = dec.recommended_action
                    val = self.router.validator.validate(
                        chosen, obs, expected_state_version=expected_state_version
                    )
                    if val.stale:
                        raise HTTPException(status_code=409, detail=val.reason)
                    actions[seat] = val.action
                else:
                    dec = self.opponent_routers[seat].decide(obs, mode="auto_agent")
                    actions[seat] = dec.recommended_action

            self.obs_map = self.env.step(actions)
            if auto_advance_opponents and not self.env.done():
                self._advance_until_focus_turn()
            if self.env.done():
                self._save_current_replay()
            self._recompute_focus_decision()
            return self.get_snapshot()

    def auto_step(self, steps: int = 10) -> Dict[str, Any]:
        with self._lock:
            if self.router.execution_guard.is_stopped:
                raise HTTPException(status_code=423, detail="ExecutionGuard emergency stop is active.")
            for _ in range(steps):
                if self.env.done():
                    break
                acts: Dict[int, UnifiedAction] = {}
                for seat, obs in self.obs_map.items():
                    r = self.router if seat == self.focus_seat else self.opponent_routers[seat]
                    feat = self.env.get_feature_tensor(seat, extended=False) if seat == self.focus_seat else None
                    mask = self.env.get_action_mask(seat) if seat == self.focus_seat else None
                    dec = r.decide(obs, mode="auto_agent", feature_tensor=feat, action_mask=mask)
                    acts[seat] = dec.recommended_action
                self.obs_map = self.env.step(acts)
            if self.env.done():
                self._save_current_replay()
            else:
                self._advance_until_focus_turn()
            self._recompute_focus_decision()
            return self.get_snapshot()

    def _save_current_replay(self) -> Optional[Path]:
        try:
            REPLAYS_DIR.mkdir(parents=True, exist_ok=True)
            path = REPLAYS_DIR / f"sim_seed_{self.seed}_{int(time.time())}.jsonl"
            path.write_text(self.env.export_mjai_jsonl(), encoding="utf-8")
            return path
        except Exception:
            return None

    def get_turn_context_for_autopilot(self) -> Dict[str, Any]:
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

    def get_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            obs = self.obs_map.get(self.focus_seat) or self.env.get_last_observation(self.focus_seat)
            discard_efficiency_list: List[Dict[str, Any]] = []
            rank_sit = None
            if obs is not None:
                hand34 = tiles_mjai_to_counts34(obs.own_hand.tiles)
                eff_map = analyze_discards(
                    hand34,
                    obs.visible_counts34,
                    melds_count=len(obs.own_hand.melds),
                )
                for eff in sorted(eff_map.values(), key=lambda x: (x.shanten, -x.ukeire_count))[:8]:
                    discard_efficiency_list.append(
                        {
                            "tile": eff.discard_mjai,
                            "tile_zh": mjai_to_zh(eff.discard_mjai),
                            "shanten": eff.shanten,
                            "ukeire": eff.ukeire_count,
                            "effective_tiles": eff.effective_tiles[:10],
                            "normalized_efficiency": eff.normalized_efficiency,
                        }
                    )
                rs = analyze_rank_situation(
                    scores=obs.public_table.scores,
                    self_seat=obs.seat,
                    round_wind=obs.public_table.round_wind_index,
                    kyoku=obs.public_table.kyoku,
                )
                rank_sit = {
                    "self_rank": rs.self_rank,
                    "score_gap_above": rs.score_gap_above,
                    "score_gap_below": rs.score_gap_below,
                    "is_all_last": rs.is_all_last,
                }

            return {
                "game_id": self.env.game_id,
                "seed": self.seed,
                "mode": self.mode,
                "focus_seat": self.focus_seat,
                "done": self.env.done(),
                "step_count": self.env.step_count,
                "scores": self.env.scores(),
                "ranks": self.env.ranks(),
                "observation": obs.model_dump() if obs else None,
                "decision": self.last_decision.model_dump() if self.last_decision else None,
                "discard_efficiency": discard_efficiency_list,
                "rank_situation": rank_sit,
                "strategy": self.get_strategy_config(),
                "autopilot": self.autopilot.snapshot(),
                "guard": self.router.execution_guard.stats,
                "telemetry": self.telemetry.snapshot(),
                "recent_traces": self.event_bus.recent_traces(limit=60),
            }

    def get_strategy_config(self) -> Dict[str, Any]:
        preset_w, _ = self.router.get_preset_weights(
            "balanced" if self.router.active_preset == "adaptive" else self.router.active_preset
        )
        cur_w = self.router.manual_weights or preset_w
        mortal_status = self.router.models["mortal"].status()  # type: ignore[attr-defined]
        return {
            "active_mode": self.mode,
            "active_model_code": self.router.active_model_code,
            "active_preset": self.router.active_preset,
            "use_meta_controller": self.router.use_meta_controller,
            "use_opponent_model": self.router.use_opponent_model,
            "manual_override": self.router.manual_weights is not None,
            "weights": cur_w.model_dump(),
            "presets": self.router.presets,
            "catalog": self.router.catalog,
            "neural_status": self.router.neural_status(),
            "mortal_status": {
                "available": mortal_status.available,
                "mode": mortal_status.mode,
                "note": mortal_status.note,
            },
        }


# ---------------------------------------------------------------------------
# FastAPI App Factory
# ---------------------------------------------------------------------------
def create_app() -> FastAPI:
    app = FastAPI(
        title="RIICHI AI LAB API",
        version="0.2.0",
        description="Unified Inference, Strategy Control, Auto-Pilot, Monitor WebSocket, Replay Lab, Training & Research API",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    runtime = LabRuntime()
    app.state.runtime = runtime

    async def _push_snapshot(event_type: str = "state_update") -> Dict[str, Any]:
        snap = runtime.get_snapshot()
        await runtime.event_bus.broadcast(event_type, snap)
        return snap

    async def _broadcast_only(event_type: str) -> None:
        await _push_snapshot(event_type)

    async def _autopilot_execute(action: UnifiedAction, state_ver: int) -> Dict[str, Any]:
        runtime.step_focus(
            action_key=action.key(),
            auto_advance_opponents=True,
            source="autopilot",
            expected_state_version=state_ver,
        )
        return await _push_snapshot("autopilot_step")

    async def _autopilot_reset(next_seed: int) -> Dict[str, Any]:
        runtime.reset_simulator(seed=next_seed, mode="auto_agent", focus_seat=runtime.focus_seat)
        return await _push_snapshot("autopilot_new_game")

    @app.get("/api/health")
    async def health() -> Dict[str, Any]:
        return {
            "status": "ok",
            "service": "riichi-ai-lab",
            "version": "0.2.0",
            "ws_clients": runtime.event_bus.client_count,
            "neural_status": runtime.router.neural_status(),
            "autopilot_status": runtime.autopilot.status,
            "telemetry": runtime.telemetry.snapshot(),
        }

    @app.get("/api/telemetry")
    async def telemetry() -> Dict[str, Any]:
        return {
            "system": runtime.telemetry.snapshot(),
            "recent_decisions": runtime.telemetry.recent_decision_logs(limit=25),
        }

    # --- Simulator & Observation APIs ---
    @app.get("/api/simulator/state")
    async def simulator_state() -> Dict[str, Any]:
        return runtime.get_snapshot()

    @app.post("/api/simulator/reset")
    async def simulator_reset(req: ResetRequest) -> Dict[str, Any]:
        runtime.autopilot.stop("新开对局，已重置全自动托管")
        runtime.reset_simulator(
            seed=req.seed,
            game_mode=req.game_mode,
            mode=req.mode,
            focus_seat=req.focus_seat,
        )
        return await _push_snapshot("simulator_reset")

    @app.post("/api/simulator/step")
    async def simulator_step(req: StepRequest) -> Dict[str, Any]:
        runtime.step_focus(
            action_index=req.action_index,
            action_key=req.action_key,
            auto_advance_opponents=req.auto_advance_opponents,
            source=req.source,
        )
        return await _push_snapshot("simulator_step")

    @app.post("/api/simulator/auto-step")
    async def simulator_auto_step(req: AutoStepRequest) -> Dict[str, Any]:
        runtime.auto_step(steps=req.steps)
        return await _push_snapshot("simulator_auto_step")

    # --- Auto-Pilot APIs (Manual ON/OFF, Adaptive Thinking, Confirmation Gates) ---
    @app.get("/api/autopilot/status")
    async def autopilot_status() -> Dict[str, Any]:
        return runtime.autopilot.snapshot()

    @app.post("/api/autopilot/config")
    async def autopilot_config(req: AutoPilotPatchRequest) -> Dict[str, Any]:
        patch = req.model_dump(exclude_none=True)
        runtime.autopilot.update_config(patch)
        if "script_id" in patch:
            runtime.apply_autopilot_script(str(patch["script_id"]))
        return await _push_snapshot("autopilot_config_updated")

    @app.post("/api/autopilot/start")
    async def autopilot_start(req: Optional[AutoPilotPatchRequest] = None) -> Dict[str, Any]:
        if runtime.router.execution_guard.is_stopped:
            raise HTTPException(status_code=423, detail="紧急停止处于激活状态，请先解除急停再开启全自动打牌")
        if req is not None:
            patch = req.model_dump(exclude_none=True)
            runtime.autopilot.update_config(patch)
        runtime.mode = "auto_agent"
        runtime.router.active_mode = "auto_agent"
        runtime.apply_autopilot_script(runtime.autopilot.config.script_id)
        runtime.event_bus.record_trace(
            {
                "tag": "CONTROL",
                "timestamp_ms": int(time.time() * 1000),
                "message": (
                    f"全自动托管已开启 · 脚本={runtime.autopilot.config.script_id} · "
                    f"基础思考间隔={runtime.autopilot.config.base_think_ms}ms "
                    f"(±{int(runtime.autopilot.config.jitter_ratio * 100)}%)"
                ),
            }
        )
        runtime.autopilot.start(
            get_turn_context=runtime.get_turn_context_for_autopilot,
            execute_action=_autopilot_execute,
            reset_next_game=_autopilot_reset,
            broadcast_state=_broadcast_only,
        )
        return await _push_snapshot("autopilot_started")

    @app.post("/api/autopilot/stop")
    async def autopilot_stop() -> Dict[str, Any]:
        runtime.autopilot.stop("用户手动关闭全自动打牌")
        if runtime.mode == "auto_agent":
            runtime.mode = "advisor"
            runtime.router.active_mode = "advisor"
        runtime.event_bus.record_trace(
            {
                "tag": "CONTROL",
                "timestamp_ms": int(time.time() * 1000),
                "message": "全自动托管已关闭，切回 Advisor 建议模式",
            }
        )
        return await _push_snapshot("autopilot_stopped")

    @app.post("/api/autopilot/confirm")
    async def autopilot_confirm() -> Dict[str, Any]:
        runtime.autopilot.approve_pending_confirmation()
        return await _push_snapshot("autopilot_confirmed")

    # --- Stateless Inference API ---
    @app.post("/api/inference/decide")
    async def inference_decide(obs: UnifiedObservation) -> Dict[str, Any]:
        dec = runtime.router.decide(obs, mode=runtime.mode)
        runtime.telemetry.record_decision(dec.model_dump())
        return dec.model_dump()

    # --- Strategy API ---
    @app.get("/api/strategy/config")
    async def strategy_config() -> Dict[str, Any]:
        return runtime.get_strategy_config()

    @app.post("/api/strategy/preset")
    async def strategy_preset(req: PresetRequest) -> Dict[str, Any]:
        try:
            runtime.router.set_preset(req.preset)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        runtime._recompute_focus_decision()
        return await _push_snapshot("strategy_updated")

    @app.post("/api/strategy/weights")
    async def strategy_weights(weights: StrategyWeights) -> Dict[str, Any]:
        runtime.router.set_manual_weights(weights)
        runtime._recompute_focus_decision()
        return await _push_snapshot("strategy_updated")

    @app.post("/api/strategy/model")
    async def strategy_model(req: ModelSwitchRequest) -> Dict[str, Any]:
        runtime.router.set_model_code(req.model_code)
        runtime._recompute_focus_decision()
        return await _push_snapshot("strategy_updated")

    @app.post("/api/strategy/mode")
    async def strategy_mode(req: ModeSwitchRequest) -> Dict[str, Any]:
        if req.mode != "auto_agent" and runtime.autopilot.config.enabled:
            runtime.autopilot.stop(f"切换至 {req.mode} 模式，自动托管已停止")
        runtime.mode = req.mode
        runtime.router.active_mode = req.mode
        runtime._recompute_focus_decision()
        return await _push_snapshot("mode_updated")

    @app.post("/api/strategy/restore-default")
    async def strategy_restore_default() -> Dict[str, Any]:
        runtime.router.restore_default_strategy()
        runtime._recompute_focus_decision()
        return await _push_snapshot("strategy_updated")

    # --- Execution Guard / Kill Switch ---
    @app.get("/api/guard/status")
    async def guard_status() -> Dict[str, Any]:
        return runtime.router.execution_guard.stats

    @app.post("/api/guard/stop")
    async def guard_stop(req: GuardStopRequest) -> Dict[str, Any]:
        runtime.autopilot.notify_emergency_stop(req.reason)
        runtime.router.execution_guard.trigger_emergency_stop(req.reason)
        runtime.event_bus.record_trace(
            {
                "tag": "GUARD",
                "timestamp_ms": int(time.time() * 1000),
                "message": f"紧急停止已激活：{req.reason}",
            }
        )
        return await _push_snapshot("guard_stopped")

    @app.post("/api/guard/clear")
    async def guard_clear() -> Dict[str, Any]:
        runtime.router.execution_guard.clear_emergency_stop()
        runtime.event_bus.record_trace(
            {
                "tag": "GUARD",
                "timestamp_ms": int(time.time() * 1000),
                "message": "紧急停止已解除，恢复安全运行",
            }
        )
        return await _push_snapshot("guard_cleared")

    # --- Model Registry API ---
    @app.get("/api/registry/models")
    async def registry_models(model_code: Optional[str] = None) -> Dict[str, Any]:
        return {
            "models": runtime.registry.list_models(model_code=model_code),
            "neural_status": runtime.router.neural_status(),
        }

    @app.post("/api/registry/promote")
    async def registry_promote(req: PromoteRequest) -> Dict[str, Any]:
        entry = runtime.registry.promote(req.model_code, req.version, stage=req.stage)
        if not entry:
            raise HTTPException(status_code=404, detail="Model version not found")
        reloaded = runtime.router.reload_registered_models()
        runtime._recompute_focus_decision()
        return {"updated": entry, "reloaded": reloaded}

    @app.post("/api/registry/rollback")
    async def registry_rollback(req: RollbackRequest) -> Dict[str, Any]:
        entry = runtime.registry.rollback_to_last_accepted(req.model_code)
        if not entry:
            raise HTTPException(status_code=404, detail="No previous accepted version available for rollback")
        reloaded = runtime.router.reload_registered_models()
        runtime._recompute_focus_decision()
        return {"rolled_back_to": entry, "reloaded": reloaded}

    # --- Replay Lab API ---
    @app.get("/api/replay/list")
    async def replay_list() -> Dict[str, Any]:
        REPLAYS_DIR.mkdir(parents=True, exist_ok=True)
        files = sorted([p.name for p in REPLAYS_DIR.glob("*.jsonl")], reverse=True)
        return {"replays": files, "loaded": runtime.replay_filename}

    @app.post("/api/replay/load")
    async def replay_load(req: ReplayLoadRequest) -> Dict[str, Any]:
        path = (REPLAYS_DIR / Path(req.filename).name).resolve()
        if not path.exists():
            raise HTTPException(status_code=404, detail=f"Replay file not found: {req.filename}")
        runtime.replay_env = ReplayEnvironment.from_jsonl_file(
            path, perspective_seat=req.perspective_seat
        )
        runtime.replay_filename = path.name
        return {
            "filename": path.name,
            "perspective_seat": req.perspective_seat,
            "total_decisions": runtime.replay_env.total_decisions,
            "final_scores": runtime.replay_env.final_scores(),
        }

    @app.get("/api/replay/frame/{step_index}")
    async def replay_frame(step_index: int) -> Dict[str, Any]:
        if runtime.replay_env is None:
            raise HTTPException(status_code=400, detail="No replay loaded")
        frame = runtime.replay_env.get_frame(step_index)
        if frame is None:
            raise HTTPException(status_code=404, detail="Frame index out of range")
        ai_decision = runtime.router.decide(frame.observation, mode="replay_lab")
        matched = (
            ai_decision.recommended_action.type == frame.actual_action.type
            and ai_decision.recommended_action.tile == frame.actual_action.tile
        )
        return {
            "step_index": frame.step_index,
            "total_decisions": runtime.replay_env.total_decisions,
            "actual_action": frame.actual_action.model_dump(),
            "ai_decision": ai_decision.model_dump(),
            "matched": matched,
            "observation": frame.observation.model_dump(),
        }

    # --- Training Center API ---
    @app.get("/api/training/jobs")
    async def training_jobs() -> Dict[str, Any]:
        return {"jobs": list(runtime.training_jobs.values())}

    @app.get("/api/training/curves")
    async def training_curves() -> Dict[str, Any]:
        curves: Dict[str, Any] = {}
        for key in ("T2_RISK", "T3_CONDITIONAL", "T4_OPPONENT"):
            p = REPORTS_DIR / f"latest_train_{key}.json"
            if p.exists():
                try:
                    curves[key] = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    pass
        return {"curves": curves}

    @app.post("/api/training/start")
    async def training_start(req: TrainingStartRequest) -> Dict[str, Any]:
        job_id = f"{req.track.lower()}-{int(time.time())}"
        job_rec: Dict[str, Any] = {
            "job_id": job_id,
            "track": req.track,
            "status": "running",
            "started_at": int(time.time()),
            "params": req.model_dump(),
            "result": None,
            "error": None,
        }
        runtime.training_jobs[job_id] = job_rec

        def _worker() -> None:
            try:
                t_up = req.track.upper()
                if t_up == "T3_CONDITIONAL":
                    res = train_conditional_policy(
                        num_games=req.num_games, epochs=req.epochs, register=True, auto_promote=True
                    )
                elif t_up == "T4_OPPONENT":
                    res = train_opponent_gru(
                        num_games=req.num_games, epochs=req.epochs, register=True, auto_promote=True
                    )
                else:
                    res = train_risk_model(
                        num_games=req.num_games, epochs=req.epochs, register=True, auto_promote=True
                    )
                runtime.router.reload_registered_models()
                job_rec["status"] = "completed"
                job_rec["result"] = res
                job_rec["finished_at"] = int(time.time())
            except Exception as exc:
                job_rec["status"] = "failed"
                job_rec["error"] = f"{type(exc).__name__}: {exc}"
                job_rec["finished_at"] = int(time.time())

        threading.Thread(target=_worker, daemon=True).start()
        return {"job": job_rec}

    # --- Research Experiments Center API (E01–E12) ---
    @app.get("/api/experiments/list")
    async def experiments_list() -> Dict[str, Any]:
        defs = {}
        if EXPERIMENTS_CFG.exists():
            defs = (yaml.safe_load(EXPERIMENTS_CFG.read_text(encoding="utf-8")) or {}).get(
                "experiments", {}
            )
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        reports = []
        for p in sorted(REPORTS_DIR.glob("*.json"), reverse=True)[:30]:
            if p.name.startswith("latest_train_"):
                continue
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                reports.append({"filename": p.name, "summary": data})
            except Exception:
                pass
        return {"definitions": defs, "reports": reports}

    @app.post("/api/experiments/run")
    async def experiments_run(req: ExperimentRunRequest) -> Dict[str, Any]:
        res = await asyncio.to_thread(run_experiment, req.experiment_id, req.quick)
        return {"result": res}

    # --- WebSocket Monitor API ---
    @app.websocket("/ws/monitor")
    async def ws_monitor(websocket: WebSocket) -> None:
        await runtime.event_bus.connect(websocket)
        try:
            await websocket.send_json({"event": "connected", "data": runtime.get_snapshot()})
            while True:
                msg = await websocket.receive_text()
                if msg == "ping":
                    await websocket.send_json({"event": "pong", "data": runtime.telemetry.snapshot()})
        except WebSocketDisconnect:
            runtime.event_bus.disconnect(websocket)
        except Exception:
            runtime.event_bus.disconnect(websocket)

    # Serve built React desktop UI if available
    if DESKTOP_DIST.exists():
        app.mount("/", StaticFiles(directory=str(DESKTOP_DIST), html=True), name="desktop-ui")

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "services.inference.server:app",
        host="127.0.0.1",
        port=8775,
        reload=False,
    )
