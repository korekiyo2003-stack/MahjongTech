"""Rule-based deal-in risk & tile safety matrix calculator.

Provides transparent, calibrated baseline deal-in probabilities P_deal-in(o, a)
strictly from public information (genbutsu, suji, kabe, live dora, turn, riichi, melds).
Never accesses opponents' hidden hands.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Sequence, Set

from core.rules.tiles import (
    dora_indicator_to_dora,
    is_honor,
    is_terminal,
    suji_partners,
    tile34_to_mjai,
    tile_rank,
)


@dataclass(frozen=True)
class TileDangerEntry:
    tile34: int
    tile_mjai: str
    deal_in_prob: float       # P_deal-in in [0, 1]
    safety_score: float       # f_safety = 1 - P_deal-in
    is_genbutsu_all: bool
    is_suji_safe: bool
    is_dora: bool
    reason: str


def estimate_opponent_tenpai_probs(
    self_seat: int,
    riichi_declared: Sequence[bool],
    melds_counts: Sequence[int],
    turn: int,
) -> Dict[int, float]:
    """Estimate each opponent's tenpai probability strictly from public signals."""
    probs: Dict[int, float] = {}
    turn_factor = min(1.0, max(0.0, (turn - 2) / 14.0))
    for seat in range(4):
        if seat == self_seat:
            continue
        if riichi_declared[seat]:
            probs[seat] = 1.0
        else:
            meld_boost = min(0.55, melds_counts[seat] * 0.22)
            base = 0.03 + 0.38 * (turn_factor ** 1.4) + meld_boost
            probs[seat] = round(min(0.92, max(0.02, base)), 4)
    return probs


def compute_tile_danger_matrix(
    self_seat: int,
    visible34: Sequence[int],
    genbutsu_by_seat: Dict[int, Set[int]],
    discards_by_seat: Dict[int, Sequence[int]],
    riichi_declared: Sequence[bool],
    melds_counts: Sequence[int],
    dora_indicators34: Sequence[int],
    turn: int,
) -> Dict[int, TileDangerEntry]:
    """Compute per-tile deal-in risk P_deal-in(o, t) across all 34 tile types."""
    tenpai_probs = estimate_opponent_tenpai_probs(
        self_seat=self_seat,
        riichi_declared=riichi_declared,
        melds_counts=melds_counts,
        turn=turn,
    )
    dora_set = {dora_indicator_to_dora(ind) for ind in dora_indicators34}
    active_threats = [s for s in range(4) if s != self_seat]

    matrix: Dict[int, TileDangerEntry] = {}
    for t34 in range(34):
        is_dora = t34 in dora_set
        rank = tile_rank(t34)
        vis = visible34[t34]

        # Kabe (no-chance / one-chance wall blocking)
        kabe_discount = 1.0
        if t34 < 27 and rank is not None:
            suit = (t34 // 9) * 9
            if rank == 1 and visible34[suit + 1] >= 4:
                kabe_discount = 0.35
            elif rank == 9 and visible34[suit + 7] >= 4:
                kabe_discount = 0.35
            elif rank == 2 and visible34[suit + 2] >= 4:
                kabe_discount = 0.45
            elif rank == 8 and visible34[suit + 6] >= 4:
                kabe_discount = 0.45

        # Combine independent opponent deal-in probabilities: 1 - prod(1 - p_s)
        survive_prob = 1.0
        genbutsu_all_riichi = True
        any_riichi = any(riichi_declared[s] for s in active_threats)
        suji_safe_all = True
        reasons: List[str] = []

        for seat in active_threats:
            seat_genbutsu = genbutsu_by_seat.get(seat, set())
            seat_discards = set(discards_by_seat.get(seat, []))
            p_tenpai = tenpai_probs[seat]

            if t34 in seat_genbutsu:
                # 100% safe against this opponent (genbutsu)
                p_seat = 0.0
            else:
                if riichi_declared[seat]:
                    genbutsu_all_riichi = False

                # Base wait-hit probability given opponent is tenpai
                if is_honor(t34):
                    if vis >= 3:
                        base_hit = 0.012
                    elif vis == 2:
                        base_hit = 0.032
                    elif vis == 1:
                        base_hit = 0.068
                    else:
                        base_hit = 0.115
                elif is_terminal(t34):
                    base_hit = 0.075
                elif rank in (2, 8):
                    base_hit = 0.115
                elif rank in (3, 7):
                    base_hit = 0.145
                else:
                    # Middle tiles 4, 5, 6 carry highest ryanmen exposure
                    base_hit = 0.185

                # Suji check against this opponent's discards
                partners = suji_partners(t34)
                is_suji_here = False
                if partners:
                    if rank in (4, 5, 6):
                        is_suji_here = all(p in seat_discards for p in partners)
                    else:
                        is_suji_here = any(p in seat_discards for p in partners)
                if is_suji_here:
                    base_hit *= 0.42
                else:
                    suji_safe_all = False

                # Apply kabe & dora multipliers
                base_hit *= kabe_discount
                if is_dora:
                    base_hit *= 1.38
                if vis >= 3 and not is_honor(t34):
                    base_hit *= 0.65

                p_seat = min(0.55, p_tenpai * base_hit)

            survive_prob *= (1.0 - p_seat)

        p_deal_in = round(min(0.85, max(0.0, 1.0 - survive_prob)), 4)
        safety = round(1.0 - p_deal_in, 4)

        if any_riichi and genbutsu_all_riichi:
            reasons.append("立直现物")
        elif p_deal_in <= 0.025:
            reasons.append("高安全度")
        elif suji_safe_all and t34 < 27:
            reasons.append("筋牌")
        if kabe_discount < 0.6:
            reasons.append("壁牌保护")
        if is_dora:
            reasons.append("宝牌高危")
        if not reasons:
            reasons.append("中张生张" if (rank in (4, 5, 6)) else "常规无筋")

        matrix[t34] = TileDangerEntry(
            tile34=t34,
            tile_mjai=tile34_to_mjai(t34),
            deal_in_prob=p_deal_in,
            safety_score=safety,
            is_genbutsu_all=genbutsu_all_riichi and any_riichi,
            is_suji_safe=suji_safe_all and (t34 < 27),
            is_dora=is_dora,
            reason=" / ".join(reasons),
        )
    return matrix
