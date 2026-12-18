"""Exact shanten calculation and ukeire (tile efficiency) analysis.

Uses riichienv's Rust shanten calculator when available and also provides
an exact pure-Python fallback supporting standard, chiitoitsu, and kokushi hands.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, List, Optional, Sequence, Tuple

from core.rules.tiles import (
    YAOCHUU_INDICES,
    counts34_to_tids,
    tile34_to_mjai,
)

try:
    import riichienv as _riichienv
except ImportError:  # pragma: no cover
    _riichienv = None


def _shanten_chiitoitsu(counts: Sequence[int]) -> int:
    pairs = sum(1 for c in counts if c >= 2)
    kinds = sum(1 for c in counts if c >= 1)
    shanten = 6 - pairs
    if kinds < 7:
        shanten += 7 - kinds
    return shanten


def _shanten_kokushi(counts: Sequence[int]) -> int:
    kinds = sum(1 for idx in YAOCHUU_INDICES if counts[idx] >= 1)
    has_pair = any(counts[idx] >= 2 for idx in YAOCHUU_INDICES)
    return 13 - kinds - (1 if has_pair else 0)


def _shanten_regular_py(counts_in: Sequence[int], melds_count: int = 0) -> int:
    """Exact recursive backtracking shanten for standard 4-meld + 1-pair hands."""
    counts = list(counts_in)
    best = 8 - 2 * melds_count

    def scan_groups(idx: int, mentsu: int, taatsu: int, has_pair: bool) -> None:
        nonlocal best
        # Prune upper bound
        max_taatsu = min(taatsu, 4 - mentsu)
        cur = 8 - 2 * mentsu - max_taatsu - (1 if has_pair else 0)
        if cur < best:
            best = cur
        if best <= -1:
            return

        while idx < 34 and counts[idx] == 0:
            idx += 1
        if idx >= 34:
            return

        # 1. Triplet (koutsu)
        if counts[idx] >= 3:
            counts[idx] -= 3
            scan_groups(idx, mentsu + 1, taatsu, has_pair)
            counts[idx] += 3

        # 2. Sequence (shuntsu)
        if idx < 27 and (idx % 9) <= 6 and counts[idx + 1] > 0 and counts[idx + 2] > 0:
            counts[idx] -= 1
            counts[idx + 1] -= 1
            counts[idx + 2] -= 1
            scan_groups(idx, mentsu + 1, taatsu, has_pair)
            counts[idx] += 1
            counts[idx + 1] += 1
            counts[idx + 2] += 1

        # 3. Pair as taatsu (only if mentsu + taatsu < 4)
        if counts[idx] >= 2 and mentsu + taatsu < 4:
            counts[idx] -= 2
            scan_groups(idx, mentsu, taatsu + 1, has_pair)
            counts[idx] += 2

        # 4. Ryanmen / penchan taatsu
        if idx < 27 and (idx % 9) <= 7 and counts[idx + 1] > 0 and mentsu + taatsu < 4:
            counts[idx] -= 1
            counts[idx + 1] -= 1
            scan_groups(idx, mentsu, taatsu + 1, has_pair)
            counts[idx] += 1
            counts[idx + 1] += 1

        # 5. Kanchan taatsu
        if idx < 27 and (idx % 9) <= 6 and counts[idx + 2] > 0 and mentsu + taatsu < 4:
            counts[idx] -= 1
            counts[idx + 2] -= 1
            scan_groups(idx, mentsu, taatsu + 1, has_pair)
            counts[idx] += 1
            counts[idx + 2] += 1

        # 6. Skip this tile
        scan_groups(idx + 1, mentsu, taatsu, has_pair)

    # Try each pair as head
    for i in range(34):
        if counts[i] >= 2:
            counts[i] -= 2
            scan_groups(0, melds_count, 0, True)
            counts[i] += 2

    # Try without head
    scan_groups(0, melds_count, 0, False)
    return best


@lru_cache(maxsize=65536)
def _cached_shanten_34(counts_tuple: Tuple[int, ...], melds_count: int) -> int:
    total_tiles = sum(counts_tuple)
    if total_tiles == 0:
        return 8

    # Prefer Rust riichienv shanten for ALL valid closed/melded hand counts (1..14 tiles)
    expected_melds = (14 - total_tiles) // 3
    if _riichienv is not None and total_tiles <= 14 and (total_tiles % 3 in (1, 2)) and melds_count == expected_melds:
        try:
            tids = counts34_to_tids(list(counts_tuple))
            return int(_riichienv.calculate_shanten(tids))
        except Exception:
            pass

    regular = _shanten_regular_py(counts_tuple, melds_count=melds_count)
    if melds_count == 0 and total_tiles >= 13:
        return min(regular, _shanten_chiitoitsu(counts_tuple), _shanten_kokushi(counts_tuple))
    return regular


def calculate_shanten_34(counts34: Sequence[int], melds_count: int = 0) -> int:
    """Compute exact shanten for a 34-tile hand count array (Rust-accelerated + LRU cached).

    Returns:
      -1: Complete winning hand (agari)
       0: Tenpai
      >=1: Shanten number
    """
    return _cached_shanten_34(tuple(counts34), melds_count)


@dataclass(frozen=True)
class DiscardEfficiency:
    discard_tile34: int
    discard_mjai: str
    shanten: int
    ukeire_count: int
    effective_tiles: List[str]
    normalized_efficiency: float  # U(o, a) in [0, 1]


def compute_ukeire_for_13_hand(
    hand34: Sequence[int],
    visible34: Sequence[int],
    melds_count: int = 0,
    base_shanten: Optional[int] = None,
) -> tuple[int, List[int]]:
    """Return (ukeire_tile_count, list_of_improving_tile34) for a 13/10/7/4/1-tile hand."""
    shanten = (
        base_shanten
        if base_shanten is not None
        else calculate_shanten_34(hand34, melds_count=melds_count)
    )
    if shanten <= -1:
        return 0, []

    counts = list(hand34)
    improving: List[int] = []
    ukeire = 0
    for t34 in range(34):
        remaining = max(0, 4 - visible34[t34])
        if remaining == 0 or counts[t34] >= 4:
            continue
        counts[t34] += 1
        new_shanten = calculate_shanten_34(counts, melds_count=melds_count)
        counts[t34] -= 1
        if new_shanten < shanten:
            improving.append(t34)
            ukeire += remaining
    return ukeire, improving


@lru_cache(maxsize=8192)
def _cached_analyze_discards(
    hand_tuple: Tuple[int, ...],
    visible_tuple: Tuple[int, ...],
    melds_count: int,
) -> Tuple[Tuple[int, DiscardEfficiency], ...]:
    counts = list(hand_tuple)
    raw_results: List[tuple[int, int, int, List[int]]] = []
    min_shanten = 8
    max_ukeire_at_min = 1

    for t34 in range(34):
        if counts[t34] <= 0:
            continue
        counts[t34] -= 1
        sh = _cached_shanten_34(tuple(counts), melds_count)
        ukeire, improving = compute_ukeire_for_13_hand(
            counts, visible_tuple, melds_count=melds_count, base_shanten=sh
        )
        counts[t34] += 1
        raw_results.append((t34, sh, ukeire, improving))
        if sh < min_shanten:
            min_shanten = sh
            max_ukeire_at_min = max(1, ukeire)
        elif sh == min_shanten:
            max_ukeire_at_min = max(max_ukeire_at_min, ukeire)

    items: List[Tuple[int, DiscardEfficiency]] = []
    for t34, sh, ukeire, improving in raw_results:
        shanten_delta = sh - min_shanten
        if shanten_delta == 0:
            rel = ukeire / max(1, max_ukeire_at_min)
            norm = 0.55 + 0.45 * rel
        elif shanten_delta == 1:
            rel = min(1.0, ukeire / max(1, max_ukeire_at_min * 1.5))
            norm = 0.20 + 0.30 * rel
        else:
            norm = max(0.05, 0.18 - 0.06 * (shanten_delta - 2))

        items.append(
            (
                t34,
                DiscardEfficiency(
                    discard_tile34=t34,
                    discard_mjai=tile34_to_mjai(t34),
                    shanten=sh,
                    ukeire_count=ukeire,
                    effective_tiles=[tile34_to_mjai(x) for x in improving],
                    normalized_efficiency=round(min(1.0, max(0.0, norm)), 4),
                ),
            )
        )
    return tuple(items)


def analyze_discards(
    hand34: Sequence[int],
    visible34: Sequence[int],
    melds_count: int = 0,
) -> Dict[int, DiscardEfficiency]:
    """Analyze every unique discard candidate in a 14/11/8/5/2-tile hand (LRU cached)."""
    return dict(_cached_analyze_discards(tuple(hand34), tuple(visible34), melds_count))
