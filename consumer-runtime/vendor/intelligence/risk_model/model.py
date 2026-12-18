"""Deal-in Risk Prediction Module (L2 Intelligence, Track T2 & Experiment E02).

Provides:
  - DealInRiskNet: PyTorch MLP predicting per-tile P_deal-in(o, t) with BCE Loss
    and post-hoc temperature scaling calibration.
  - RiskModel: Unified interface combining public danger features and optional
    trained neural checkpoint, outputting calibrated probability & uncertainty.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
try:
    import torch
    import torch.nn as nn
    _NN_BASE = nn.Module
except ImportError:
    torch = None  # type: ignore[assignment]
    nn = None  # type: ignore[assignment]
    _NN_BASE = object

from core.observation.models import UnifiedObservation
from core.rules.tiles import dora_indicator_to_dora, is_honor, is_terminal, mjai_to_tile34, tile_rank
from intelligence.device import inference_device

RISK_FEATURE_DIM = 14


def extract_tile_risk_features(obs: UnifiedObservation, tile_mjai: str) -> np.ndarray:
    """Extract a 14-D strictly public feature vector for deal-in probability estimation."""
    t34 = mjai_to_tile34(tile_mjai)
    rank = tile_rank(t34) or 0
    vis = obs.visible_counts34[t34] / 4.0
    dora_set = {
        dora_indicator_to_dora(mjai_to_tile34(ind))
        for ind in obs.public_table.dora_indicators
        if ind and ind != "?"
    }
    opp_riichi_cnt = sum(
        1 for s in range(4) if s != obs.seat and obs.public_table.riichi_declared[s]
    )
    opp_melds_max = max(
        (len(obs.public_table.melds[s]) for s in range(4) if s != obs.seat),
        default=0,
    )
    heuristic_p = obs.opponent_belief.danger_by_tile.get(tile_mjai, 0.1)
    max_tenpai_p = max(obs.opponent_belief.tenpai_probs.values(), default=0.0)
    is_genbutsu_any = float(
        any(tile_mjai in obs.public_table.discards[s] for s in range(4) if s != obs.seat)
    )
    is_middle = float(rank in (4, 5, 6))
    is_outer = float(rank in (2, 3, 7, 8))

    return np.array(
        [
            heuristic_p,
            max_tenpai_p,
            opp_riichi_cnt / 3.0,
            opp_melds_max / 4.0,
            min(1.0, obs.public_table.turn / 18.0),
            min(1.0, obs.public_table.remaining_wall / 70.0),
            vis,
            float(t34 in dora_set),
            float(is_honor(t34)),
            float(is_terminal(t34)),
            is_middle,
            is_outer,
            is_genbutsu_any,
            float(obs.own_hand.shanten <= 0),
        ],
        dtype=np.float32,
    )


class DealInRiskNet(_NN_BASE):
    """Compact neural deal-in risk estimator with learnable calibration temperature."""

    def __init__(self, in_dim: int = RISK_FEATURE_DIM, hidden_dim: int = 64) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(in_dim, hidden_dim),
            nn.LayerNorm(hidden_dim),
            nn.SiLU(),
            nn.Dropout(0.1),
            nn.Linear(hidden_dim, hidden_dim // 2),
            nn.SiLU(),
            nn.Linear(hidden_dim // 2, 1),
        )
        # Learnable log-temperature for post-hoc probability calibration (ECE / Brier)
        self.log_temperature = nn.Parameter(torch.zeros(1))

    def forward_logits(self, x: torch.Tensor) -> torch.Tensor:
        logits = self.net(x).squeeze(-1)
        temp = torch.exp(self.log_temperature).clamp(0.25, 5.0)
        return logits / temp

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return torch.sigmoid(self.forward_logits(x))


@dataclass(frozen=True)
class RiskPrediction:
    tile: str
    deal_in_prob: float
    safety_score: float
    uncertainty: float
    source: str
    reason: str


class RiskPredictor:
    """Predicts calibrated P_deal-in(o, t) and safety f_safety = 1 - P_deal-in."""

    def __init__(
        self,
        checkpoint_path: Optional[str | Path] = None,
        device: Optional[str] = None,
    ) -> None:
        self.device = inference_device(device)
        self._model: Optional[DealInRiskNet] = None
        self._source = "heuristic_danger_matrix"
        if checkpoint_path and Path(checkpoint_path).exists():
            self.load_checkpoint(checkpoint_path)

    def load_checkpoint(self, path: str | Path) -> None:
        model = DealInRiskNet().to(self.device)
        state = torch.load(str(path), map_location=self.device, weights_only=True)
        model.load_state_dict(state["model_state_dict"] if "model_state_dict" in state else state)
        model.eval()
        self._model = model
        self._source = f"neural_risk:{Path(path).name}"

    def predict_tile(self, obs: UnifiedObservation, tile_mjai: str) -> RiskPrediction:
        heuristic_p = float(obs.opponent_belief.danger_by_tile.get(tile_mjai, 0.08))
        reason = obs.opponent_belief.danger_reasons.get(tile_mjai, "常规评估")

        if self._model is not None:
            feats = extract_tile_risk_features(obs, tile_mjai)
            with torch.no_grad():
                x = torch.from_numpy(feats).unsqueeze(0).to(self.device)
                p = float(self._model(x).item())
            # Blend tiny safety floor for strict genbutsu
            if reason.startswith("立直现物"):
                p = min(p, 0.01)
            p = round(min(0.95, max(0.0, p)), 4)
            uncertainty = round(min(0.25, abs(p - heuristic_p) * 0.5 + 0.04), 4)
            return RiskPrediction(
                tile=tile_mjai,
                deal_in_prob=p,
                safety_score=round(1.0 - p, 4),
                uncertainty=uncertainty,
                source=self._source,
                reason=reason,
            )

        p = round(min(0.90, max(0.0, heuristic_p)), 4)
        return RiskPrediction(
            tile=tile_mjai,
            deal_in_prob=p,
            safety_score=round(1.0 - p, 4),
            uncertainty=0.08,
            source=self._source,
            reason=reason,
        )

    def predict_hand(self, obs: UnifiedObservation) -> Dict[str, RiskPrediction]:
        out: Dict[str, RiskPrediction] = {}
        for tile in set(obs.own_hand.tiles):
            if tile and tile != "?":
                out[tile] = self.predict_tile(obs, tile)
        return out
