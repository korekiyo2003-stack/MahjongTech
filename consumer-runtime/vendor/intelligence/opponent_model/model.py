"""Opponent Modeling Module (L2 Intelligence, Track T4 & Experiment E07).

Combines:
  - OpponentBehaviorTracker: online statistical tracker of opponent call frequency,
    riichi aggression, and push-rate against riichi.
  - OpponentGRUModel: PyTorch GRU sequence encoder for T4 sequence learning.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict

try:
    import torch
    import torch.nn as nn
    _NN_BASE = nn.Module
except ImportError:
    torch = None  # type: ignore[assignment]
    nn = None  # type: ignore[assignment]
    _NN_BASE = object

from core.observation.models import UnifiedObservation


@dataclass
class OpponentProfile:
    seat: int
    aggression: float     # [0, 1] higher -> pushes more / calls more
    call_tendency: float  # [0, 1]
    riichi_rate: float    # [0, 1]
    estimated_tenpai_bias: float


class OpponentBehaviorTracker:
    """Online opponent behavioral profiler across rounds in a match."""

    def __init__(self) -> None:
        self._turns_observed: Dict[int, int] = {0: 0, 1: 0, 2: 0, 3: 0}
        self._calls_observed: Dict[int, int] = {0: 0, 1: 0, 2: 0, 3: 0}
        self._riichi_observed: Dict[int, int] = {0: 0, 1: 0, 2: 0, 3: 0}

    def reset(self) -> None:
        for s in range(4):
            self._turns_observed[s] = 0
            self._calls_observed[s] = 0
            self._riichi_observed[s] = 0

    def update(self, obs: UnifiedObservation) -> Dict[int, OpponentProfile]:
        profiles: Dict[int, OpponentProfile] = {}
        for seat in range(4):
            if seat == obs.seat:
                continue
            self._turns_observed[seat] += 1
            meld_cnt = len(obs.public_table.melds[seat])
            if meld_cnt > 0:
                self._calls_observed[seat] += 1
            if obs.public_table.riichi_declared[seat]:
                self._riichi_observed[seat] += 1

            n = max(1, self._turns_observed[seat])
            # Smoothed Beta-Binomial priors
            call_rate = (self._calls_observed[seat] + 1.5) / (n + 5.0)
            riichi_rate = (self._riichi_observed[seat] + 0.8) / (n + 5.0)
            aggression = min(1.0, max(0.1, 0.35 + 0.45 * call_rate + 0.55 * riichi_rate))
            tenpai_bias = (aggression - 0.5) * 0.15

            profiles[seat] = OpponentProfile(
                seat=seat,
                aggression=round(aggression, 4),
                call_tendency=round(call_rate, 4),
                riichi_rate=round(riichi_rate, 4),
                estimated_tenpai_bias=round(tenpai_bias, 4),
            )
        return profiles


class OpponentGRUModel(_NN_BASE):
    """Sequence model (T4) encoding opponent discard/call sequences into latent style & tenpai logits."""

    def __init__(self, event_dim: int = 48, hidden_dim: int = 64) -> None:
        super().__init__()
        self.gru = nn.GRU(input_size=event_dim, hidden_size=hidden_dim, num_layers=2, batch_first=True)
        self.tenpai_head = nn.Linear(hidden_dim, 1)
        self.aggression_head = nn.Linear(hidden_dim, 1)

    def forward(self, seq: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        out, _ = self.gru(seq)
        last = out[:, -1, :]
        tenpai_prob = torch.sigmoid(self.tenpai_head(last)).squeeze(-1)
        aggression = torch.sigmoid(self.aggression_head(last)).squeeze(-1)
        return tenpai_prob, aggression
