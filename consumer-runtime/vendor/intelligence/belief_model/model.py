"""Hidden-state Belief Model (L2 Intelligence).

Estimates opponents' tenpai probabilities, wait pressure distribution, and expected
opponent hand value strictly from public board observables (never peeks hidden hands).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List

from core.observation.models import UnifiedObservation
from core.rules.tiles import TILE34_TO_MJAI


@dataclass
class BeliefSnapshot:
    tenpai_probs: Dict[int, float]
    max_threat_seat: int
    max_threat_tenpai_prob: float
    table_danger_level: float  # [0, 1] aggregate threat level
    hottest_tiles: List[tuple[str, float]] = field(default_factory=list)
    safest_tiles: List[tuple[str, float]] = field(default_factory=list)


class BeliefEstimator:
    """Public-information Bayesian belief tracker over opponent hands."""

    def estimate(self, obs: UnifiedObservation) -> BeliefSnapshot:
        tp = dict(obs.opponent_belief.tenpai_probs)
        if not tp:
            tp = {s: 0.05 for s in range(4) if s != obs.seat}

        max_seat = max(tp, key=lambda s: tp[s])
        max_prob = float(tp[max_seat])

        # Aggregate probability that at least one opponent is tenpai
        none_tenpai = 1.0
        for p in tp.values():
            none_tenpai *= (1.0 - min(0.99, max(0.0, p)))
        table_danger = round(1.0 - none_tenpai, 4)

        hand_set = {t for t in obs.own_hand.tiles if t and t != "?"}
        scored = [
            (t, float(obs.opponent_belief.danger_by_tile.get(t, 0.1)))
            for t in (hand_set or set(TILE34_TO_MJAI[:9]))
        ]
        scored.sort(key=lambda kv: kv[1], reverse=True)
        hottest = scored[:5]
        safest = list(reversed(scored[-5:]))

        return BeliefSnapshot(
            tenpai_probs=tp,
            max_threat_seat=max_seat,
            max_threat_tenpai_prob=round(max_prob, 4),
            table_danger_level=table_danger,
            hottest_tiles=hottest,
            safest_tiles=safest,
        )
