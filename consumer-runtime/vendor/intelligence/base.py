"""Base interface for L2 Intelligence models (Random, Rule, Mortal, Conditional, Residual)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from core.events.mjai import UnifiedAction
from core.observation.models import UnifiedObservation


@dataclass
class RawActionEstimate:
    """Raw L2 model output for a single legal action prior to L3 score fusion."""

    action: UnifiedAction
    q_value: float                  # Normalized model value Q(o, a) in [0, 1]
    win_prob: float = 0.0           # Estimated win probability P_win(o, a)
    expected_points: float = 0.0    # Expected point return if hand succeeds
    uncertainty: float = 0.15       # Epistemic uncertainty estimate
    source: str = "rule_engine"
    note: str = ""
    q_raw: Optional[float] = None        # Unnormalized backend Q (e.g. Mortal v3 raw output); None if not exposed
    policy_prob: Optional[float] = None  # Backend policy probability pi(a|o); None if not exposed


@dataclass
class ModelEvaluationOutput:
    model_id: str
    backend: str
    estimates: Dict[str, RawActionEstimate] = field(default_factory=dict)  # action.key() -> estimate
    includes_risk_and_rank: bool = False  # True for end-to-end RL models like Mortal (triggers double-counting guard)
    raw_metadata: Dict[str, object] = field(default_factory=dict)


class BaseIntelligenceModel(ABC):
    """Interchangeable L2 decision model contract (P2 acceptance requirement)."""

    model_id: str = "base"
    backend: str = "base"
    includes_risk_and_rank: bool = False

    def reset(self, seat: int = 0) -> None:
        """Reset per-game internal state if the model is stateful."""

    @abstractmethod
    def evaluate(self, obs: UnifiedObservation) -> ModelEvaluationOutput:
        """Evaluate every legal action in obs.legal_actions."""

    def select_action(self, obs: UnifiedObservation) -> UnifiedAction:
        out = self.evaluate(obs)
        if not obs.legal_actions:
            return UnifiedAction(type="pass", actor=obs.seat)
        best = max(
            obs.legal_actions,
            key=lambda a: out.estimates[a.key()].q_value if a.key() in out.estimates else -1.0,
        )
        return best
