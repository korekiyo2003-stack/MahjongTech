"""Potential yaku detection and hand value estimator for explainable UI & scoring."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Sequence

from core.rules.tiles import (
    HONOR_INDICES,
    YAOCHUU_INDICES,
    count_dora_in_hand,
    tiles_mjai_to_counts34,
)


@dataclass(frozen=True)
class HandValueEstimate:
    potential_yaku: List[str]
    dora_count: int
    estimated_han: float
    expected_win_points: int
    value_score: float  # normalized in [0, 1]


def estimate_hand_value(
    hand_mjai: Sequence[str],
    melds_tiles: Sequence[Sequence[str]],
    dora_indicators_mjai: Sequence[str],
    round_wind_idx: int = 0,  # 0=E, 1=S, 2=W, 3=N
    seat_wind_idx: int = 0,   # 0=E, 1=S, 2=W, 3=N
    is_riichi: bool = False,
    is_dealer: bool = False,
) -> HandValueEstimate:
    """Estimate potential yaku and expected winning point value for current hand."""
    all_tiles = list(hand_mjai)
    for meld in melds_tiles:
        all_tiles.extend(meld)

    counts = tiles_mjai_to_counts34(all_tiles)
    is_closed = len(melds_tiles) == 0
    yaku: List[str] = []
    han = 0.0

    # Dora + Red fives
    dora_cnt = count_dora_in_hand(all_tiles, dora_indicators_mjai)
    han += dora_cnt
    if dora_cnt > 0:
        yaku.append(f"宝牌×{dora_cnt}")

    if is_riichi:
        yaku.append("立直")
        han += 1.5  # Riichi + ippatsu/uradora expectation
    elif is_closed:
        yaku.append("门前清(立直潜力)")
        han += 1.0

    # Tanyao (all simples)
    yaochuu_cnt = sum(counts[i] for i in YAOCHUU_INDICES)
    if yaochuu_cnt == 0:
        yaku.append("断幺九")
        han += 1.0
    elif yaochuu_cnt <= 2:
        yaku.append("断幺潜力")
        han += 0.35

    # Yakuhai (dragons + round/seat winds)
    yakuhai_indices = {31: "白", 32: "发", 33: "中"}
    round_t34 = 27 + (round_wind_idx % 4)
    seat_t34 = 27 + (seat_wind_idx % 4)
    wind_names = {27: "东", 28: "南", 29: "西", 30: "北"}

    for idx, label in yakuhai_indices.items():
        if counts[idx] >= 3:
            yaku.append(f"役牌({label})")
            han += 1.0
        elif counts[idx] == 2:
            yaku.append(f"役牌对({label})")
            han += 0.45

    for idx in {round_t34, seat_t34}:
        weight = (1 if idx == round_t34 else 0) + (1 if idx == seat_t34 else 0)
        if counts[idx] >= 3:
            yaku.append(f"风牌({wind_names[idx]})")
            han += float(weight)
        elif counts[idx] == 2:
            yaku.append(f"风牌对({wind_names[idx]})")
            han += 0.4 * weight

    # Flush potential (Honitsu / Chinitsu)
    suit_totals = [sum(counts[0:9]), sum(counts[9:18]), sum(counts[18:27])]
    honor_total = sum(counts[i] for i in HONOR_INDICES)
    max_suit = max(suit_totals)
    if max_suit >= 11 and honor_total == 0:
        yaku.append("清一色")
        han += 5.0 if not is_closed else 6.0
    elif max_suit + honor_total >= 11 and max_suit >= 7:
        yaku.append("混一色")
        han += 2.0 if not is_closed else 3.0

    # Chiitoitsu / Toitoi
    pairs = sum(1 for c in counts if c >= 2)
    triplets = sum(1 for c in counts if c >= 3)
    if is_closed and pairs >= 5:
        yaku.append("七对子")
        han += 2.0
    if triplets >= 3:
        yaku.append("对对和")
        han += 2.0

    # Pinfu potential (closed, no honor pairs/triplets)
    if is_closed and honor_total <= 2 and triplets == 0:
        yaku.append("平和潜力")
        han += 0.6

    # Map estimated han to expected winning points
    rounded_han = max(1, min(13, int(round(han))))
    base_points_table = {
        1: 1300,
        2: 2600,
        3: 5200,
        4: 7700,
        5: 8000,
        6: 12000,
        7: 12000,
        8: 16000,
        9: 16000,
        10: 16000,
        11: 24000,
        12: 24000,
        13: 32000,
    }
    expected_pts = base_points_table[rounded_han]
    if is_dealer:
        expected_pts = int(expected_pts * 1.5)

    value_score = min(1.0, max(0.15, han / 7.5))
    return HandValueEstimate(
        potential_yaku=yaku[:6],
        dora_count=dora_cnt,
        estimated_han=round(han, 2),
        expected_win_points=expected_pts,
        value_score=round(value_score, 4),
    )
