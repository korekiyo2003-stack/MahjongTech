"""Unified API & Decision Schemas (Chapter 05.1 & 07.2).

Strictly distinguishes:
  - score            : normalized [0, 1] or [0, 100] ranking indices
  - probability      : calibrated probabilities in [0, 1] (win_prob, deal_in_prob)
  - expected_points  : point-denominated expectations (expected_win_points, expected_deal_in_loss)
  - uncertainty      : epistemic/model uncertainty estimates
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, model_validator

from core.events.mjai import UnifiedAction

OperatingMode = Literal[
    "observer",
    "advisor",
    "manual_control",
    "auto_agent",
    "training",
    "replay_lab",
]


class StrategyWeights(BaseModel):
    """Normalized 4-factor strategy weights satisfying w_i >= 0, sum(w_i) = 1."""

    model_value: float = Field(default=0.40, ge=0.0)
    tile_efficiency: float = Field(default=0.25, ge=0.0)
    safety: float = Field(default=0.20, ge=0.0)
    rank_value: float = Field(default=0.15, ge=0.0)

    def normalized(self) -> "StrategyWeights":
        total = self.model_value + self.tile_efficiency + self.safety + self.rank_value
        if total <= 1e-9:
            return StrategyWeights()
        return StrategyWeights(
            model_value=round(self.model_value / total, 4),
            tile_efficiency=round(self.tile_efficiency / total, 4),
            safety=round(self.safety / total, 4),
            rank_value=round(self.rank_value / total, 4),
        )


class StyleVector(BaseModel):
    """5-D style condition vector c = [c_attack, c_defense, c_speed, c_value, c_rank]."""

    attack: float = Field(default=0.5, ge=0.0, le=1.0)
    defense: float = Field(default=0.5, ge=0.0, le=1.0)
    speed: float = Field(default=0.5, ge=0.0, le=1.0)
    value: float = Field(default=0.5, ge=0.0, le=1.0)
    rank: float = Field(default=0.5, ge=0.0, le=1.0)

    def as_list(self) -> List[float]:
        return [self.attack, self.defense, self.speed, self.value, self.rank]


class CandidateMetrics(BaseModel):
    """Unit-separated metrics preventing conflation of score, probability, points, and uncertainty."""

    score: Dict[str, float] = Field(default_factory=dict)
    probability: Dict[str, float] = Field(default_factory=dict)
    expected_points: Dict[str, float] = Field(default_factory=dict)
    uncertainty: Dict[str, float] = Field(default_factory=dict)


class CandidateDecision(BaseModel):
    """Explainable per-action evaluation record (Chapter 07.2 format)."""

    action: UnifiedAction
    legal: bool = True
    model_score: float = Field(ge=0.0, le=1.0)
    tile_efficiency: float = Field(ge=0.0, le=1.0)
    safety_score: float = Field(ge=0.0, le=1.0)
    rank_value: float = Field(ge=0.0, le=1.0)
    final_score: float = Field(ge=0.0, le=100.0)
    metrics: CandidateMetrics = Field(default_factory=CandidateMetrics)
    shanten_after: Optional[int] = None
    ukeire_after: Optional[int] = None
    effective_tiles: List[str] = Field(default_factory=list)
    explanation: str = ""
    model_source: str = ""   # L2 backend that produced model_score (e.g. mortal_v3_konten, rule_engine)
    risk_source: str = ""    # Risk engine that produced deal_in_probability
    risk_reason: str = ""    # Human-readable risk basis (genbutsu / suji / kabe / ...)


class DecisionDiagnostics(BaseModel):
    valid: bool = True
    stale: bool = False
    fallback_used: bool = False
    reason: str = "ok"
    latency_ms: float = 0.0
    model_id: str = "M01"
    model_backend: str = "hybrid_fusion"
    strategy_preset: str = "balanced"
    active_weights: StrategyWeights = Field(default_factory=StrategyWeights)
    style_vector: StyleVector = Field(default_factory=StyleVector)
    meta_regime: str = "manual_or_fixed"
    double_counting_guarded: bool = True
    baseline_includes_risk_rank: bool = False


class TraceEvent(BaseModel):
    tag: Literal["STATE", "MODEL", "RISK", "CONTROL", "ACTION", "GUARD", "TRAIN"]
    message: str
    timestamp_ms: int = 0
    payload: Dict[str, Any] = Field(default_factory=dict)


class DecisionResponse(BaseModel):
    """Unified L2->L3->L4 Decision Return Format consumed by UI, SDK, Replay Lab, and Arena."""

    game_id: str
    seat: int
    state_version: int
    mode: OperatingMode = "advisor"
    candidates: List[CandidateDecision] = Field(default_factory=list)
    recommended_action: UnifiedAction
    diagnostics: DecisionDiagnostics = Field(default_factory=DecisionDiagnostics)
    trace_events: List[TraceEvent] = Field(default_factory=list)
    # Risk view actually used for scoring (after tenpai.onnx upgrade) plus the public heuristic baseline
    risk_view: Dict[str, Any] = Field(default_factory=dict)
    # Raw backend metadata (engine id, backend best action, sidecar latency)
    model_raw: Dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _ensure_sorted(self) -> "DecisionResponse":
        self.candidates.sort(key=lambda c: c.final_score, reverse=True)
        return self
