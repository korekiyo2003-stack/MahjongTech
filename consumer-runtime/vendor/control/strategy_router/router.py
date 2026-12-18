"""Strategy Router & Unified Decision Orchestrator (L2 -> L3 -> L4).

Coordinates:
  - Model selection across M00–M09, RuleEngine, RandomBaseline, MortalAdapter,
    and trained CUDA ConditionalPolicyAdapter (M09)
  - Auto-loading accepted neural checkpoints from ModelRegistry (T2_RISK & M09)
  - Strategy preset loading (configs/strategies/presets.yaml)
  - Live manual weight overrides (from Strategy Console UI sliders)
  - Adaptive MetaController switching (M07) and Opponent-Aware adjustments (M08)
  - ScoreFusionEngine + ActionValidator + structured [STATE]/[MODEL]/[RISK]/[CONTROL]/[ACTION] trace logs
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import yaml

from control.execution_guard.guard import ExecutionGuard
from control.meta_controller.controller import MetaController
from control.score_fusion.fusion import ScoreFusionEngine
from core.action_validator.validator import ActionValidator
from core.observation.models import UnifiedObservation
from intelligence.base import BaseIntelligenceModel
from intelligence.belief_model.model import BeliefEstimator
from intelligence.conditional_policy.adapter import ConditionalPolicyAdapter
from intelligence.mortal.adapter import MortalModelAdapter
from intelligence.opponent_model.model import OpponentBehaviorTracker
from intelligence.risk_model.model import RiskPredictor
from intelligence.rule_agent.agent import RandomBaselineModel, RuleEngineModel
from registry.registry import ModelRegistry
from sdk.schemas.decision import (
    DecisionDiagnostics,
    DecisionResponse,
    OperatingMode,
    StrategyWeights,
    StyleVector,
    TraceEvent,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PRESETS_PATH = PROJECT_ROOT / "configs" / "strategies" / "presets.yaml"
DEFAULT_CATALOG_PATH = PROJECT_ROOT / "configs" / "models" / "catalog.yaml"


class StrategyRouter:
    """Central L3 orchestrator linking interchangeable L2 models with explainable L3 control."""

    def __init__(
        self,
        presets_path: Path = DEFAULT_PRESETS_PATH,
        catalog_path: Path = DEFAULT_CATALOG_PATH,
        mortal_checkpoint: Optional[Path] = None,
        risk_checkpoint: Optional[Path] = None,
        conditional_checkpoint: Optional[Path] = None,
        auto_load_registry: bool = True,
    ) -> None:
        self._presets_raw = self._load_yaml(presets_path)
        self._catalog_raw = self._load_yaml(catalog_path)

        self.presets: Dict[str, Dict[str, Any]] = self._presets_raw.get("presets", {})
        self.catalog: List[Dict[str, Any]] = self._catalog_raw.get("models", [])

        mc_cfg = self._presets_raw.get("meta_controller", {})
        dc_cfg = mc_cfg.get("double_counting_guard", {})

        # Resolve accepted checkpoints from ModelRegistry if not explicitly supplied
        if auto_load_registry:
            try:
                reg = ModelRegistry()
                if risk_checkpoint is None:
                    active_risk = reg.get_active("T2_RISK")
                    if active_risk and active_risk.get("artifact_path"):
                        p = Path(active_risk["artifact_path"])
                        if p.exists():
                            risk_checkpoint = p
                if conditional_checkpoint is None:
                    active_m09 = reg.get_active("M09")
                    if active_m09 and active_m09.get("artifact_path"):
                        p = Path(active_m09["artifact_path"])
                        if p.exists():
                            conditional_checkpoint = p
            except Exception:
                pass

        self.risk_predictor = RiskPredictor(checkpoint_path=risk_checkpoint)
        self.belief_estimator = BeliefEstimator()
        self.opponent_tracker = OpponentBehaviorTracker()
        self.score_fusion = ScoreFusionEngine(
            risk_predictor=self.risk_predictor,
            double_counting_guard=bool(dc_cfg.get("enabled", True)),
            baseline_safety_discount=float(dc_cfg.get("baseline_safety_discount", 0.5)),
            baseline_rank_discount=float(dc_cfg.get("baseline_rank_discount", 0.5)),
        )
        self.meta_controller = MetaController(
            hysteresis_margin=float(mc_cfg.get("hysteresis_margin", 0.12)),
            min_hold_turns=int(mc_cfg.get("min_hold_turns", 3)),
        )
        self.validator = ActionValidator()
        self.execution_guard = ExecutionGuard(validator=self.validator)

        # Interchangeable L2 model registry
        self.conditional_adapter = ConditionalPolicyAdapter(checkpoint_path=conditional_checkpoint)
        self.models: Dict[str, BaseIntelligenceModel] = {
            "rule_engine": RuleEngineModel(),
            "random": RandomBaselineModel(seed=42),
            "mortal": MortalModelAdapter(checkpoint_path=mortal_checkpoint),
            "conditional": self.conditional_adapter,
        }

        # Active control state
        self.active_mode: OperatingMode = "advisor"
        self.active_model_code: str = "M01"
        self.active_preset: str = self._presets_raw.get("default_preset", "balanced")
        self.manual_weights: Optional[StrategyWeights] = None
        self.use_meta_controller: bool = False
        self.use_opponent_model: bool = False

    def reload_registered_models(self) -> Dict[str, str]:
        """Hot-reload latest accepted T2_RISK and M09 checkpoints from ModelRegistry."""
        loaded: Dict[str, str] = {}
        try:
            reg = ModelRegistry()
            active_risk = reg.get_active("T2_RISK")
            if active_risk and active_risk.get("artifact_path"):
                p = Path(active_risk["artifact_path"])
                if p.exists():
                    self.risk_predictor.load_checkpoint(p)
                    loaded["T2_RISK"] = p.name
            active_m09 = reg.get_active("M09")
            if active_m09 and active_m09.get("artifact_path"):
                p = Path(active_m09["artifact_path"])
                if p.exists():
                    self.conditional_adapter.load_checkpoint(p)
                    loaded["M09"] = p.name
        except Exception:
            pass
        return loaded

    def neural_status(self) -> Dict[str, Any]:
        return {
            "risk_source": self.risk_predictor._source,
            "risk_device": str(self.risk_predictor.device),
            "conditional_loaded": self.conditional_adapter.is_loaded,
            "conditional_checkpoint": self.conditional_adapter.checkpoint_name,
            "conditional_device": str(self.conditional_adapter.device),
        }

    @staticmethod
    def _load_yaml(path: Path) -> Dict[str, Any]:
        if path.exists():
            return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return {}

    def reset_match(self) -> None:
        self.meta_controller.reset()
        self.opponent_tracker.reset()
        for m in self.models.values():
            m.reset()

    def register_model(self, name: str, model: BaseIntelligenceModel) -> None:
        self.models[name] = model

    def get_preset_weights(self, preset_name: str) -> tuple[StrategyWeights, StyleVector]:
        cfg = self.presets.get(preset_name) or self.presets.get("balanced") or {}
        w_dict = cfg.get("weights", {})
        c_dict = cfg.get("style_vector", {})
        return StrategyWeights(**w_dict).normalized(), StyleVector(**c_dict)

    def set_preset(self, preset_name: str) -> StrategyWeights:
        if preset_name in ("adaptive", "meta_adaptive"):
            self.active_preset = "meta_adaptive" if preset_name == "meta_adaptive" else "adaptive"
            self.active_model_code = "M07"
            self.use_meta_controller = True
            self.manual_weights = None
            w, _ = self.get_preset_weights("balanced")
            return w
        if preset_name not in self.presets:
            raise ValueError(f"Unknown strategy preset: {preset_name!r}")
        self.active_preset = preset_name
        if self.active_model_code not in ("M09", "M00"):
            self.active_model_code = self.presets[preset_name].get("code", "M01")
        self.use_meta_controller = False
        self.manual_weights = None
        w, _ = self.get_preset_weights(preset_name)
        return w

    def set_model_code(self, code: str) -> None:
        self.active_model_code = code
        if code in ("M00", "M09", "R00"):
            self.use_meta_controller = False
            self.use_opponent_model = False
        elif code == "M07":
            self.use_meta_controller = True
            self.active_preset = "adaptive"
            self.manual_weights = None
        elif code == "M08":
            self.use_opponent_model = True
        else:
            self.use_meta_controller = False
            for preset_name, cfg in self.presets.items():
                if cfg.get("code") == code:
                    self.active_preset = preset_name
                    self.manual_weights = None
                    break

    def set_manual_weights(self, weights: StrategyWeights) -> StrategyWeights:
        self.manual_weights = weights.normalized()
        return self.manual_weights

    def restore_default_strategy(self) -> StrategyWeights:
        self.manual_weights = None
        self.use_meta_controller = False
        self.use_opponent_model = False
        self.active_model_code = "M01"
        return self.set_preset("balanced")

    def _select_base_model(self, override_model: Optional[str] = None) -> BaseIntelligenceModel:
        if override_model and override_model in self.models:
            return self.models[override_model]
        if self.active_model_code == "M00":
            return self.models["mortal"]
        if self.active_model_code == "M09":
            return self.models["conditional"]
        if self.active_model_code == "R00":
            return self.models["random"]
        return self.models["rule_engine"]

    def decide(
        self,
        obs: UnifiedObservation,
        mode: Optional[OperatingMode] = None,
        override_model: Optional[str] = None,
        override_weights: Optional[StrategyWeights] = None,
        expected_state_version: Optional[int] = None,
        feature_tensor: Optional[np.ndarray] = None,
        action_mask: Optional[np.ndarray] = None,
        event_history: Optional[List[str]] = None,
        prefer_mortal_backbone: bool = True,
    ) -> DecisionResponse:
        t0 = time.perf_counter()
        now_ms = int(time.time() * 1000)
        eff_mode = mode or self.active_mode
        traces: List[TraceEvent] = []

        # Strip oracle unconditionally during decision-making (strict L1 information boundary)
        clean_obs = obs.strip_oracle()
        heuristic_belief = clean_obs.opponent_belief
        tp_onnx_used: Optional[Dict[str, Any]] = None

        traces.append(
            TraceEvent(
                tag="STATE",
                timestamp_ms=now_ms,
                message=(
                    f"新观测已确认 · {clean_obs.public_table.round_wind}{clean_obs.public_table.kyoku}局 "
                    f"第{clean_obs.public_table.turn}巡 · 向听={clean_obs.own_hand.shanten} · 合法动作={len(clean_obs.legal_actions)}"
                ),
            )
        )

        # Resolve strategy weights & style vector first so ConditionalPolicyNet receives active style c
        preset_w, preset_c = self.get_preset_weights(
            "balanced" if self.active_preset == "adaptive" else self.active_preset
        )
        meta_regime = self.active_preset
        meta_reason = f"固定策略预设 ({self.active_preset})"
        active_style = preset_c

        if override_weights is not None:
            requested_w = override_weights.normalized()
            meta_regime = "override"
            meta_reason = "请求级自定义策略权重"
        elif self.manual_weights is not None:
            requested_w = self.manual_weights.normalized()
            meta_regime = "manual_override"
            meta_reason = "人工滑块自定义策略权重"
            # Sync style vector with manual sliders for M09 neural conditioning
            active_style = StyleVector(
                attack=round(min(1.0, requested_w.tile_efficiency + requested_w.model_value * 0.6), 3),
                defense=round(min(1.0, requested_w.safety * 1.4), 3),
                speed=round(min(1.0, requested_w.tile_efficiency * 1.5), 3),
                value=round(min(1.0, requested_w.model_value * 1.5), 3),
                rank=round(min(1.0, requested_w.rank_value * 2.0), 3),
            )
        elif self.use_meta_controller:
            mc_out = self.meta_controller.compute(clean_obs, user_weights=preset_w, user_style=preset_c)
            requested_w = mc_out.weights
            active_style = mc_out.style_vector
            meta_regime = mc_out.regime
            meta_reason = mc_out.reason
        else:
            requested_w = preset_w

        # L2 Intelligence: Base model evaluation
        # When Mortal v3 Konten+ sidecar is online & event_history is supplied, anchor all
        # competitive styles on Mortal's authentic Tenhou Houou Q-values (unless R00/M09 explicitly chosen).
        base_model = self._select_base_model(override_model=override_model)
        mortal_adapter = self.models.get("mortal")
        use_mortal_now = (
            isinstance(mortal_adapter, MortalModelAdapter)
            and event_history
            and prefer_mortal_backbone
            and (override_model == "mortal" or self.active_model_code not in ("R00", "M09"))
            and mortal_adapter.probe_sidecar(force=False)
        )
        if use_mortal_now and isinstance(mortal_adapter, MortalModelAdapter):
            model_out = mortal_adapter.evaluate(
                clean_obs,
                feature_tensor=feature_tensor,
                action_mask=action_mask,
                event_history=event_history,
            )
            # Upgrade opponent tenpai & tile wait probabilities with exact tenpai.onnx when returned
            tp_onnx = model_out.raw_metadata.get("tenpai_onnx") if isinstance(model_out.raw_metadata, dict) else None
            if isinstance(tp_onnx, dict):
                tp_onnx_used = tp_onnx
                tp_seats = tp_onnx.get("tenpai_by_seat")
                any_wait = tp_onnx.get("any_wait_prob")
                if isinstance(tp_seats, dict) and isinstance(any_wait, dict):
                    merged_tp = {int(k): float(v) for k, v in tp_seats.items()}
                    merged_danger = dict(clean_obs.opponent_belief.danger_by_tile)
                    for t_name, wp in any_wait.items():
                        # Respect genbutsu zero-risk while upgrading live wait probability with tenpai.onnx
                        if not clean_obs.opponent_belief.danger_reasons.get(t_name, "").startswith("立直现物"):
                            merged_danger[t_name] = round(float(wp), 4)
                    clean_obs = clean_obs.model_copy(
                        update={
                            "opponent_belief": clean_obs.opponent_belief.model_copy(
                                update={
                                    "tenpai_probs": merged_tp,
                                    "danger_by_tile": merged_danger,
                                    "source": "mortal_tenpai_onnx",
                                }
                            )
                        }
                    )
        elif isinstance(base_model, ConditionalPolicyAdapter):
            model_out = base_model.evaluate(
                clean_obs,
                feature_tensor=feature_tensor,
                action_mask=action_mask,
                style=active_style,
            )
        elif isinstance(base_model, MortalModelAdapter):
            model_out = base_model.evaluate(
                clean_obs,
                feature_tensor=feature_tensor,
                action_mask=action_mask,
                event_history=event_history,
            )
        else:
            model_out = base_model.evaluate(clean_obs)

        traces.append(
            TraceEvent(
                tag="MODEL",
                timestamp_ms=int(time.time() * 1000),
                message=f"模型 {self.active_model_code} ({model_out.backend}) 推理完成，评估 {len(model_out.estimates)} 个候选动作",
            )
        )

        # L2 Belief & Opponent modeling
        belief = self.belief_estimator.estimate(clean_obs)
        opp_boost = 0.0
        if self.use_opponent_model:
            profiles = self.opponent_tracker.update(clean_obs)
            if profiles:
                opp_boost = max(p.aggression for p in profiles.values()) - 0.5
        traces.append(
            TraceEvent(
                tag="RISK",
                timestamp_ms=int(time.time() * 1000),
                message=(
                    f"风险引擎 ({self.risk_predictor._source}) · "
                    f"最高听牌威胁={belief.max_threat_tenpai_prob:.0%} (座{belief.max_threat_seat}) · "
                    f"牌桌综合威胁={belief.table_danger_level:.0%}"
                ),
            )
        )

        # L3 Score Fusion
        candidates, final_w = self.score_fusion.score_candidates(
            obs=clean_obs,
            model_output=model_out,
            weights=requested_w,
            opponent_aggression_boost=opp_boost,
        )
        traces.append(
            TraceEvent(
                tag="CONTROL",
                timestamp_ms=int(time.time() * 1000),
                message=(
                    f"策略权重 [价值={final_w.model_value:.0%}, 效率={final_w.tile_efficiency:.0%}, "
                    f"安全={final_w.safety:.0%}, 排名={final_w.rank_value:.0%}] · {meta_reason}"
                ),
            )
        )

        # L3 Action Validation
        top_candidate = candidates[0].action if candidates else None
        val = self.validator.validate(
            candidate=top_candidate,
            obs=clean_obs,
            expected_state_version=expected_state_version,
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        traces.append(
            TraceEvent(
                tag="ACTION",
                timestamp_ms=int(time.time() * 1000),
                message=(
                    f"合法动作已验证 · 推荐={val.action.type}({val.action.tile or '-'}) · "
                    f"valid={val.valid} stale={val.stale} ({latency_ms:.2f} ms)"
                ),
            )
        )

        diagnostics = DecisionDiagnostics(
            valid=val.valid,
            stale=val.stale,
            fallback_used=val.fallback_used,
            reason=val.reason,
            latency_ms=latency_ms,
            model_id=self.active_model_code,
            model_backend=model_out.backend,
            strategy_preset=self.active_preset,
            active_weights=final_w,
            style_vector=active_style,
            meta_regime=meta_regime,
            double_counting_guarded=self.score_fusion.double_counting_guard,
            baseline_includes_risk_rank=model_out.includes_risk_and_rank,
        )

        used_belief = clean_obs.opponent_belief
        risk_view: Dict[str, Any] = {
            "belief_source": used_belief.source,
            "risk_model_source": self.risk_predictor._source,
            "tenpai_probs": {str(k): float(v) for k, v in used_belief.tenpai_probs.items()},
            "danger_by_tile": dict(used_belief.danger_by_tile),
            "danger_reasons": dict(used_belief.danger_reasons),
            "heuristic_tenpai_probs": {str(k): float(v) for k, v in heuristic_belief.tenpai_probs.items()},
            "heuristic_danger_by_tile": dict(heuristic_belief.danger_by_tile),
            "max_threat_seat": belief.max_threat_seat,
            "max_threat_tenpai_prob": belief.max_threat_tenpai_prob,
            "table_danger_level": belief.table_danger_level,
        }
        if tp_onnx_used:
            if isinstance(tp_onnx_used.get("waits_by_seat"), dict):
                risk_view["waits_by_seat"] = tp_onnx_used["waits_by_seat"]
            if tp_onnx_used.get("furiten_rel") is not None:
                risk_view["furiten_rel"] = tp_onnx_used["furiten_rel"]
        model_raw: Dict[str, Any] = {}
        if isinstance(model_out.raw_metadata, dict):
            for k in ("mode", "engine", "best_action", "sidecar_latency_ms", "note"):
                if k in model_out.raw_metadata:
                    model_raw[k] = model_out.raw_metadata[k]
        model_raw["model_id"] = model_out.model_id
        model_raw["backend"] = model_out.backend

        return DecisionResponse(
            game_id=clean_obs.game_id,
            seat=clean_obs.seat,
            state_version=clean_obs.public_table.state_version,
            mode=eff_mode,
            candidates=candidates,
            recommended_action=val.action,
            diagnostics=diagnostics,
            trace_events=traces,
            risk_view=risk_view,
            model_raw=model_raw,
        )
