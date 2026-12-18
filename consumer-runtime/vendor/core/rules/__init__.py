"""Core Riichi Mahjong rules and exact mathematical calculation package."""

from core.rules.danger import TileDangerEntry, compute_tile_danger_matrix, estimate_opponent_tenpai_probs
from core.rules.rank import RankSituation, analyze_rank_situation, score_action_rank_value
from core.rules.shanten import DiscardEfficiency, analyze_discards, calculate_shanten_34, compute_ukeire_for_13_hand
from core.rules.tiles import (
    TILE34_TO_MJAI,
    TILE34_TO_ZH,
    count_dora_in_hand,
    dora_indicator_to_dora,
    is_red_mjai,
    mjai_to_tile34,
    mjai_to_zh,
    tid_to_mjai,
    tid_to_tile34,
    tile34_to_mjai,
    tile34_to_zh,
    tiles_mjai_to_counts34,
)
from core.rules.yaku import HandValueEstimate, estimate_hand_value

__all__ = [
    "TILE34_TO_MJAI",
    "TILE34_TO_ZH",
    "TileDangerEntry",
    "RankSituation",
    "DiscardEfficiency",
    "HandValueEstimate",
    "analyze_discards",
    "analyze_rank_situation",
    "calculate_shanten_34",
    "compute_tile_danger_matrix",
    "compute_ukeire_for_13_hand",
    "count_dora_in_hand",
    "dora_indicator_to_dora",
    "estimate_hand_value",
    "estimate_opponent_tenpai_probs",
    "is_red_mjai",
    "mjai_to_tile34",
    "mjai_to_zh",
    "score_action_rank_value",
    "tid_to_mjai",
    "tid_to_tile34",
    "tile34_to_mjai",
    "tile34_to_zh",
    "tiles_mjai_to_counts34",
]
