"""Tile encoding and Riichi Mahjong tile-domain math utilities.

Canonical 34-tile indexing:
  0..8   : 1m..9m (Manzu / Characters)
  9..17  : 1p..9p (Pinzu / Dots)
  18..26 : 1s..9s (Souzu / Bamboo)
  27..33 : E, S, W, N, P (White), F (Green), C (Red)

Canonical 136-tile indexing (RiichiEnv / Tenhou standard):
  tile34 = tid // 4
  Red fives: 5mr -> tid 16 (4*4+0), 5pr -> tid 52 (13*4+0), 5sr -> tid 88 (22*4+0)
"""

from __future__ import annotations

from typing import Iterable, List, Optional

TILE34_TO_MJAI: tuple[str, ...] = (
    "1m", "2m", "3m", "4m", "5m", "6m", "7m", "8m", "9m",
    "1p", "2p", "3p", "4p", "5p", "6p", "7p", "8p", "9p",
    "1s", "2s", "3s", "4s", "5s", "6s", "7s", "8s", "9s",
    "E", "S", "W", "N", "P", "F", "C",
)

TILE34_TO_ZH: tuple[str, ...] = (
    "1万", "2万", "3万", "4万", "5万", "6万", "7万", "8万", "9万",
    "1筒", "2筒", "3筒", "4筒", "5筒", "6筒", "7筒", "8筒", "9筒",
    "1索", "2索", "3索", "4索", "5索", "6索", "7索", "8索", "9索",
    "东", "南", "西", "北", "白", "发", "中",
)

MJAI_TO_TILE34: dict[str, int] = {name: idx for idx, name in enumerate(TILE34_TO_MJAI)}
MJAI_TO_TILE34.update({
    "5mr": 4, "0m": 4,
    "5pr": 13, "0p": 13,
    "5sr": 22, "0s": 22,
    "1z": 27, "2z": 28, "3z": 29, "4z": 30, "5z": 31, "6z": 32, "7z": 33,
})

RED_FIVE_TIDS: frozenset[int] = frozenset({16, 52, 88})
TERMINAL_INDICES: frozenset[int] = frozenset({0, 8, 9, 17, 18, 26})
HONOR_INDICES: frozenset[int] = frozenset({27, 28, 29, 30, 31, 32, 33})
YAOCHUU_INDICES: frozenset[int] = TERMINAL_INDICES | HONOR_INDICES
SIMPLE_INDICES: frozenset[int] = frozenset(i for i in range(34) if i not in YAOCHUU_INDICES)


def is_red_mjai(tile: str) -> bool:
    return tile in ("5mr", "5pr", "5sr", "0m", "0p", "0s")


def mjai_to_tile34(tile: str) -> int:
    if tile not in MJAI_TO_TILE34:
        raise ValueError(f"Unknown MJAI tile string: {tile!r}")
    return MJAI_TO_TILE34[tile]


def tile34_to_mjai(tile34: int, red: bool = False) -> str:
    if not (0 <= tile34 < 34):
        raise ValueError(f"tile34 out of range [0, 33]: {tile34}")
    base = TILE34_TO_MJAI[tile34]
    if red and tile34 in (4, 13, 22):
        return base + "r"
    return base


def tile34_to_zh(tile34: int, red: bool = False) -> str:
    if not (0 <= tile34 < 34):
        return "?"
    prefix = "赤" if red and tile34 in (4, 13, 22) else ""
    return prefix + TILE34_TO_ZH[tile34]


def mjai_to_zh(tile: str) -> str:
    if tile == "?" or not tile:
        return "?"
    return tile34_to_zh(mjai_to_tile34(tile), red=is_red_mjai(tile))


def tid_to_tile34(tid: int) -> int:
    if not (0 <= tid < 136):
        raise ValueError(f"tid out of range [0, 135]: {tid}")
    return tid // 4


def tid_to_mjai(tid: int) -> str:
    return tile34_to_mjai(tid // 4, red=(tid in RED_FIVE_TIDS))


def mjai_to_default_tid(tile: str) -> int:
    t34 = mjai_to_tile34(tile)
    if is_red_mjai(tile):
        return t34 * 4
    # Avoid red-five copy index 0 for normal 5s
    if t34 in (4, 13, 22):
        return t34 * 4 + 1
    return t34 * 4


def tiles_mjai_to_counts34(tiles: Iterable[str]) -> List[int]:
    counts = [0] * 34
    for t in tiles:
        if t and t != "?":
            counts[mjai_to_tile34(t)] += 1
    return counts


def tids_to_counts34(tids: Iterable[int]) -> List[int]:
    counts = [0] * 34
    for tid in tids:
        counts[tid // 4] += 1
    return counts


def counts34_to_tids(counts34: List[int]) -> List[int]:
    """Convert a 34-tile count array into valid distinct 136-format tids."""
    tids: List[int] = []
    for t34, cnt in enumerate(counts34):
        for copy_idx in range(min(cnt, 4)):
            # For 5m/5p/5s put normal copies (1,2,3) before red (0)
            offset = (copy_idx + 1) % 4 if t34 in (4, 13, 22) else copy_idx
            tids.append(t34 * 4 + offset)
    return tids


def dora_indicator_to_dora(indicator_t34: int) -> int:
    """Return the actual dora tile34 corresponding to a dora indicator tile34."""
    if indicator_t34 < 27:
        suit_start = (indicator_t34 // 9) * 9
        rank = indicator_t34 % 9
        return suit_start + ((rank + 1) % 9)
    if indicator_t34 < 31:
        # Winds: E(27)->S(28)->W(29)->N(30)->E(27)
        return 27 + ((indicator_t34 - 27 + 1) % 4)
    # Dragons: P(31)->F(32)->C(33)->P(31)
    return 31 + ((indicator_t34 - 31 + 1) % 3)


def count_dora_in_hand(
    hand_mjai: Iterable[str],
    dora_indicators_mjai: Iterable[str],
) -> int:
    dora_tiles = [dora_indicator_to_dora(mjai_to_tile34(ind)) for ind in dora_indicators_mjai if ind != "?"]
    total = 0
    for tile in hand_mjai:
        if not tile or tile == "?":
            continue
        t34 = mjai_to_tile34(tile)
        total += sum(1 for d in dora_tiles if d == t34)
        if is_red_mjai(tile):
            total += 1
    return total


def suji_partners(tile34: int) -> List[int]:
    """Return suji partner tile34 indices (e.g. 4m -> [1m, 7m], 1m -> [4m])."""
    if tile34 >= 27:
        return []
    suit = (tile34 // 9) * 9
    rank = tile34 % 9  # 0..8 representing 1..9
    partners: List[int] = []
    if rank >= 3:
        partners.append(suit + rank - 3)
    if rank <= 5:
        partners.append(suit + rank + 3)
    return partners


def is_terminal(tile34: int) -> bool:
    return tile34 in TERMINAL_INDICES


def is_honor(tile34: int) -> bool:
    return tile34 in HONOR_INDICES


def is_yaochuu(tile34: int) -> bool:
    return tile34 in YAOCHUU_INDICES


def tile_suit(tile34: int) -> int:
    """0=man, 1=pin, 2=sou, 3=honor."""
    return 3 if tile34 >= 27 else tile34 // 9


def tile_rank(tile34: int) -> Optional[int]:
    """Return 1..9 for suited tiles, None for honors."""
    return None if tile34 >= 27 else (tile34 % 9) + 1
