"""Score-gap and placement (rank) value utilities V_rank(o, a)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Sequence


@dataclass(frozen=True)
class RankSituation:
    self_rank: int            # 1..4
    score_gap_above: int      # >= 0 (0 if already 1st)
    score_gap_below: int      # >= 0 (0 if already 4th)
    is_all_last: bool         # South 4 (or final round)
    is_late_game: bool        # South 2+
    aggression_bias: float    # >0 push harder (e.g. 4th in S4), <0 protect lead (e.g. 1st in S4)
    defense_bias: float       # >0 avoid deal-in strongly


def analyze_rank_situation(
    scores: Sequence[int],
    self_seat: int,
    round_wind: int,   # 0=East, 1=South
    kyoku: int,        # 1..4
) -> RankSituation:
    """Compute current rank, score gaps, and placement pressure."""
    my_score = scores[self_seat]
    # Tie-breaker favors earlier seat index (standard Tenhou / MjSoul rule)
    ordered = sorted(
        range(4),
        key=lambda s: (-scores[s], s),
    )
    rank_idx = ordered.index(self_seat)
    self_rank = rank_idx + 1

    gap_above = (scores[ordered[rank_idx - 1]] - my_score) if rank_idx > 0 else 0
    gap_below = (my_score - scores[ordered[rank_idx + 1]]) if rank_idx < 3 else 0

    is_all_last = (round_wind >= 1 and kyoku >= 4)
    is_late_game = (round_wind >= 1 and kyoku >= 2)

    aggression_bias = 0.0
    defense_bias = 0.0

    if is_all_last:
        if self_rank == 1 and gap_below >= 4000:
            defense_bias = 0.35
            aggression_bias = -0.25
        elif self_rank == 4:
            aggression_bias = 0.40
            defense_bias = -0.20
        elif self_rank == 3 and gap_below <= 3500:
            defense_bias = 0.25
    elif is_late_game:
        if self_rank == 1 and gap_below >= 8000:
            defense_bias = 0.20
            aggression_bias = -0.10
        elif self_rank == 4 and gap_above <= 8000:
            aggression_bias = 0.22

    return RankSituation(
        self_rank=self_rank,
        score_gap_above=int(gap_above),
        score_gap_below=int(gap_below),
        is_all_last=is_all_last,
        is_late_game=is_late_game,
        aggression_bias=round(aggression_bias, 3),
        defense_bias=round(defense_bias, 3),
    )


def score_action_rank_value(
    situation: RankSituation,
    action_type: str,
    tile_efficiency: float,
    safety_score: float,
    value_score: float,
) -> float:
    """Compute V_rank(o, a) in [0, 1] reflecting expected final placement utility."""
    if action_type in ("tsumo", "ron"):
        return 1.0

    if situation.is_all_last:
        if situation.self_rank == 1:
            # Protect 1st: safety and fast cheap hands dominate
            base = 0.55 * safety_score + 0.35 * tile_efficiency + 0.10 * value_score
            if action_type == "riichi" and situation.score_gap_below >= 6000:
                base -= 0.12
        elif situation.self_rank == 4:
            # Must avoid 4th: value and speed dominate over folding
            base = 0.50 * tile_efficiency + 0.35 * value_score + 0.15 * safety_score
            if action_type == "riichi":
                base += 0.10
        else:
            base = 0.40 * safety_score + 0.35 * tile_efficiency + 0.25 * value_score
    else:
        # Normal hanchan: Tenhou-style 4th-avoidance weighting
        w_safe = 0.38 + situation.defense_bias * 0.4
        w_eff = 0.37 + max(0.0, situation.aggression_bias) * 0.3
        w_val = max(0.10, 1.0 - w_safe - w_eff)
        norm = w_safe + w_eff + w_val
        base = (w_safe * safety_score + w_eff * tile_efficiency + w_val * value_score) / norm

    return round(min(1.0, max(0.0, base)), 4)
