"""Phase D: Decision Engine & Multi-Strategy Manager.

Adapts raw Mortal v3 `/evaluate` responses into a strongly-typed
`DecisionResult` with clear semantic separation between:
  - q_raw      : Raw DQN action-value estimate from mortal.onnx
  - q_norm     : Min-max normalized Q-value within [0.15, 0.99]
  - probability: Softmax policy probability over legal actions (sum = 1.0)
  - tenpai     : Opponent tenpai probabilities & 34-tile deal-in wait risk
                 from tenpai.onnx (NOT hero's win rate!)
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import math
from pathlib import Path
import secrets
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

_DECISION_RNG = secrets.SystemRandom()

from .mjai_state_engine import AKA_TO_BASE, TILE34, hand_to_tehai34
from .mortal_client import MortalInferenceResponse

_VENDOR_ROOT = Path(__file__).resolve().parents[1]
if _VENDOR_ROOT.is_dir() and str(_VENDOR_ROOT) not in sys.path:
    sys.path.insert(0, str(_VENDOR_ROOT))

try:
    from core.rules.shanten import (
        analyze_discards as _lab_analyze_discards,
        calculate_shanten_34 as _lab_calculate_shanten_34,
        compute_ukeire_for_13_hand as _lab_compute_ukeire_13,
    )
except Exception:  # pragma: no cover
    _lab_analyze_discards = None
    _lab_calculate_shanten_34 = None
    _lab_compute_ukeire_13 = None

_MS_TO_MJAI_FALLBACK: Dict[str, str] = {
    "0m": "5mr",
    "0p": "5pr",
    "0s": "5sr",
    "1z": "E",
    "2z": "S",
    "3z": "W",
    "4z": "N",
    "5z": "P",
    "6z": "F",
    "7z": "C",
}


def _ms_tile_to_mjai(tile: str) -> str:
    t = str(tile).strip()
    if t in _MS_TO_MJAI_FALLBACK:
        return _MS_TO_MJAI_FALLBACK[t]
    return t


def parse_tile_suit_rank(tile: Optional[str]) -> Optional[Tuple[str, int, bool]]:
    """Return (suit, rank 1..9, is_aka) for numbered tiles (m/p/s), else None."""
    if not tile or tile == "?":
        return None
    t = str(tile).strip()
    is_aka = t.endswith("r")
    base = AKA_TO_BASE.get(t, t[:-1] if is_aka else t)
    if len(base) == 2 and base[0].isdigit() and base[1] in ("m", "p", "s"):
        rank = int(base[0])
        if 1 <= rank <= 9:
            return base[1], rank, is_aka
    return None


def classify_chi_variant(called_tile: Optional[str], hand_pair: Sequence[str]) -> Optional[str]:
    """Classify a 2-tile hand pair relative to called_tile as chi_low / chi_mid / chi_high."""
    if len(hand_pair) != 2:
        return None
    parsed_c = parse_tile_suit_rank(called_tile)
    parsed_0 = parse_tile_suit_rank(hand_pair[0])
    parsed_1 = parse_tile_suit_rank(hand_pair[1])
    if not parsed_c or not parsed_0 or not parsed_1:
        return None
    suit, r_c, _ = parsed_c
    if parsed_0[0] != suit or parsed_1[0] != suit:
        return None
    r1, r2 = sorted((parsed_0[1], parsed_1[1]))
    if [r1, r2] == [r_c + 1, r_c + 2]:
        return "chi_low"
    if [r1, r2] == [r_c - 1, r_c + 1]:
        return "chi_mid"
    if [r1, r2] == [r_c - 2, r_c - 1]:
        return "chi_high"
    return None


def score_chi_combination(
    called_tile: Optional[str],
    hand_pair: Sequence[str],
    hand_tiles: Sequence[str],
) -> float:
    """Deterministically score a Chi candidate by remaining hand shape, tanyao, and aka preservation."""
    remaining = [str(t) for t in hand_tiles if t and t != "?"]
    for used in hand_pair:
        if used in remaining:
            remaining.remove(used)
        elif AKA_TO_BASE.get(used) in remaining:
            remaining.remove(AKA_TO_BASE[used])

    base_counts = Counter(AKA_TO_BASE.get(t, t) for t in remaining)
    score = 0.0
    # Pairs / triplets & adjacent sequence connectivity left in hand
    for tile, cnt in base_counts.items():
        if cnt >= 3:
            score += 5.0
        elif cnt == 2:
            score += 3.0
        parsed = parse_tile_suit_rank(tile)
        if parsed:
            suit, r, _ = parsed
            if base_counts.get(f"{r + 1}{suit}", 0) > 0:
                score += 2.5
            if base_counts.get(f"{r + 2}{suit}", 0) > 0:
                score += 1.0

    # Prefer central/tanyao melds (2..8) over terminal melds (1 or 9) when otherwise tied
    parsed_c = parse_tile_suit_rank(called_tile)
    parsed_pair = [parse_tile_suit_rank(t) for t in hand_pair]
    if parsed_c and all(parsed_pair):
        meld_ranks = [parsed_c[1]] + [p[1] for p in parsed_pair if p]
        if min(meld_ranks) >= 2 and max(meld_ranks) <= 8:
            score += 2.0
        else:
            score -= 1.0

    # If remaining hand keeps an aka dora (5mr/5pr/5sr) instead of exposing it redundantly
    score += 0.8 * sum(1 for t in remaining if t in ("5mr", "5pr", "5sr"))

    # Gentle deterministic tie-break across shapes
    variant = classify_chi_variant(called_tile, hand_pair)
    if variant == "chi_mid":
        score += 0.3
    elif variant == "chi_low":
        score += 0.2
    return round(score, 4)


def _enumerate_hand_chi_pairs(called_tile: str, hand_tiles: Sequence[str]) -> List[List[str]]:
    """Enumerate unique valid 2-tile Chi pairs available in hand_tiles for called_tile."""
    parsed_c = parse_tile_suit_rank(called_tile)
    if not parsed_c:
        return []
    suit, r_c, _ = parsed_c
    tiles_list = [str(t) for t in hand_tiles if t and t != "?"]
    by_rank: Dict[int, List[str]] = {}
    for t in tiles_list:
        p = parse_tile_suit_rank(t)
        if p and p[0] == suit:
            by_rank.setdefault(p[1], [])
            if t not in by_rank[p[1]]:
                by_rank[p[1]].append(t)

    seen: set[Tuple[str, str]] = set()
    pairs: List[List[str]] = []
    for dr1, dr2 in ((1, 2), (-1, 1), (-2, -1)):
        r1, r2 = r_c + dr1, r_c + dr2
        if not (1 <= r1 <= 9 and 1 <= r2 <= 9):
            continue
        for t1 in by_rank.get(r1, []):
            for t2 in by_rank.get(r2, []):
                pair = sorted([t1, t2])
                key = (pair[0], pair[1])
                if key not in seen:
                    seen.add(key)
                    pairs.append(pair)
    return pairs


def select_chi_combination(
    variant: Optional[str],
    table_tile: Optional[str],
    hand_tiles: Optional[Sequence[str]] = None,
    operation_list: Optional[Sequence[Dict[str, Any]]] = None,
    explicit_consumed: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Select the optimal Chi hand-tile pair across Majsoul combinations or hand inference."""
    hand = list(hand_tiles or [])
    raw_combos: List[Tuple[int, List[str]]] = []
    for op in operation_list or []:
        if op.get("type") == 2:
            for idx, combo in enumerate(op.get("combination") or []):
                parts = [_ms_tile_to_mjai(p) for p in str(combo).split("|") if p]
                if len(parts) == 2:
                    raw_combos.append((idx, parts))
            break

    if not raw_combos and table_tile and hand:
        for idx, pair in enumerate(_enumerate_hand_chi_pairs(table_tile, hand)):
            raw_combos.append((idx, pair))

    candidates: List[Dict[str, Any]] = []
    for idx, pair in raw_combos:
        v = classify_chi_variant(table_tile, pair)
        sc = score_chi_combination(table_tile, pair, hand)
        candidates.append({
            "candidate_index": idx,
            "hand_tiles": sorted(pair),
            "variant": v,
            "score": sc,
        })

    if not candidates:
        return {
            "hand_tiles": sorted(str(x) for x in (explicit_consumed or [])),
            "meld_tiles": [],
            "variant": variant,
            "candidate_index": 0,
            "candidates": [],
        }

    chosen = None
    if explicit_consumed:
        target_sorted = sorted(str(x) for x in explicit_consumed)
        for cand in candidates:
            if cand["hand_tiles"] == target_sorted:
                chosen = cand
                break

    if chosen is None and variant in ("chi_low", "chi_mid", "chi_high"):
        matching = [c for c in candidates if c["variant"] == variant]
        if matching:
            chosen = max(matching, key=lambda c: (c["score"], -c["candidate_index"]))

    if chosen is None:
        chosen = max(candidates, key=lambda c: (c["score"], -c["candidate_index"]))

    meld_tiles = list(chosen["hand_tiles"])
    if table_tile:
        meld_tiles.append(str(table_tile))
        meld_tiles.sort(key=lambda t: (parse_tile_suit_rank(t) or ("z", 99, False))[1])

    return {
        "hand_tiles": list(chosen["hand_tiles"]),
        "meld_tiles": meld_tiles,
        "variant": chosen["variant"] or variant,
        "candidate_index": chosen["candidate_index"],
        "candidates": candidates,
    }


def build_call_tile_info(
    action: str,
    hand_tiles: Optional[Sequence[str]] = None,
    last_event: Optional[Dict[str, Any]] = None,
    operation_list: Optional[Sequence[Dict[str, Any]]] = None,
    seat: int = 0,
    explicit_consumed: Optional[Sequence[str]] = None,
) -> Optional[Dict[str, Any]]:
    """Build structured call_tile metadata for chi / pon / kan decisions."""
    act = (action or "").strip()
    if ":" in act and act.split(":", 1)[0] == "chi":
        parts = act.split(":")
        act = "chi"
        if not explicit_consumed and len(parts) >= 3 and parts[2]:
            explicit_consumed = [x for x in parts[2].split(",") if x]
        if not last_event and len(parts) >= 2 and parts[1]:
            last_event = {"type": "dahai", "pai": parts[1], "actor": (seat - 1) % 4}
    elif ":" in act:
        parts = act.split(":")
        act = parts[0]

    table_tile = last_event.get("pai") if isinstance(last_event, dict) else None
    target_seat = last_event.get("actor") if isinstance(last_event, dict) else None

    if act in ("chi", "chi_low", "chi_mid", "chi_high"):
        sel = select_chi_combination(
            variant=act if act in ("chi_low", "chi_mid", "chi_high") else None,
            table_tile=table_tile,
            hand_tiles=hand_tiles,
            operation_list=operation_list,
            explicit_consumed=explicit_consumed,
        )
        return {
            "type": "chi",
            "claim_kind": "chi",
            "variant": sel["variant"] or act,
            "table_tile": table_tile,
            "hand_tiles": sel["hand_tiles"],
            "meld_tiles": sel["meld_tiles"],
            "target_seat": target_seat if target_seat is not None else (seat - 1) % 4,
            "candidate_index": sel["candidate_index"],
            "candidates": sel["candidates"],
            "meld_zone_y": 560.0,
        }

    if act in ("pon", "daiminkan", "kan", "ankan", "kakan"):
        hand = [str(t) for t in (hand_tiles or [])]
        eff_act = act
        if act == "kan":
            op_types_present = [int(op.get("type")) for op in (operation_list or []) if op.get("type") in (4, 5, 6)]
            if isinstance(last_event, dict) and last_event.get("type") == "dahai" and last_event.get("actor") != seat:
                eff_act = "daiminkan"
            elif 5 in op_types_present:
                eff_act = "daiminkan"
            elif 6 in op_types_present and 4 not in op_types_present:
                eff_act = "kakan"
            elif 4 in op_types_present and 6 not in op_types_present:
                eff_act = "ankan"
            elif 6 in op_types_present:
                eff_act = "kakan"
            elif 4 in op_types_present:
                eff_act = "ankan"
        needed = 3 if eff_act == "daiminkan" else (4 if eff_act == "ankan" else (1 if eff_act == "kakan" else 2))
        consumed: List[str] = list(explicit_consumed or [])
        cand_idx = 0
        raw_cand_list: List[Dict[str, Any]] = []
        if operation_list:
            # Majsoul merges kakan (6) + ankan (4) into one button with kakan combos first, then ankan combos
            if act == "kan":
                kan_ops_ordered = sorted(
                    [op for op in operation_list if op.get("type") in (4, 5, 6)],
                    key=lambda o: {5: 0, 6: 1, 4: 2}.get(int(o.get("type") or 0), 9),
                )
            else:
                target_op_t = {"pon": 3, "ankan": 4, "daiminkan": 5, "kakan": 6}.get(eff_act)
                kan_ops_ordered = [op for op in operation_list if op.get("type") == target_op_t]

            target_bases = {AKA_TO_BASE.get(str(x), str(x)) for x in consumed if x and x != "?"}
            flat_idx = 0
            matched_flat = False
            for op in kan_ops_ordered:
                op_t = int(op.get("type") or 0)
                combos = op.get("combination") or []
                for c in combos:
                    parts = [_ms_tile_to_mjai(p) for p in str(c).split("|") if p]
                    raw_cand_list.append({
                        "candidate_index": flat_idx,
                        "op_type": op_t,
                        "hand_tiles": parts,
                    })
                    part_bases = {AKA_TO_BASE.get(str(x), str(x)) for x in parts if x and x != "?"}
                    if target_bases and not matched_flat and (part_bases == target_bases or bool(target_bases & part_bases)):
                        cand_idx = flat_idx
                        matched_flat = True
                        if act == "kan":
                            eff_act = {4: "ankan", 5: "daiminkan", 6: "kakan"}.get(op_t, eff_act)
                        if not consumed:
                            consumed = list(parts)
                    elif not consumed and not matched_flat and flat_idx == 0:
                        consumed = list(parts)
                        if act == "kan":
                            eff_act = {4: "ankan", 5: "daiminkan", 6: "kakan"}.get(op_t, eff_act)
                    flat_idx += 1
        if not consumed and table_tile and hand:
            base = AKA_TO_BASE.get(str(table_tile), str(table_tile))
            matched = [t for t in hand if AKA_TO_BASE.get(t, t) == base]
            consumed = matched[:needed]
        return {
            "type": eff_act,
            "claim_kind": "pon" if eff_act == "pon" else "kan",
            "table_tile": table_tile,
            "hand_tiles": consumed,
            "target_seat": target_seat if target_seat is not None else seat,
            "candidate_index": cand_idx,
            "candidates": raw_cand_list,
            "meld_zone_y": 560.0,
        }

    return None


@dataclass
class ActionCandidate:
    action: str
    q_raw: float
    q_norm: float
    probability: float
    adjusted_score: float
    deal_in_risk: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action,
            "q_raw": self.q_raw,
            "q_norm": self.q_norm,
            "probability": self.probability,
            "adjusted_score": round(self.adjusted_score, 5),
            "deal_in_risk": round(self.deal_in_risk, 4),
        }


@dataclass
class TenpaiSignals:
    tenpai_by_seat: Dict[str, float] = field(default_factory=dict)
    any_wait_prob: Dict[str, float] = field(default_factory=dict)
    furiten_rel: List[float] = field(default_factory=list)
    max_opponent_tenpai: float = 0.0

    @classmethod
    def from_raw(cls, raw: Optional[Dict[str, Any]]) -> "TenpaiSignals":
        if not raw or not isinstance(raw, dict):
            return cls()
        tbs = {str(k): float(v) for k, v in (raw.get("tenpai_by_seat") or {}).items()}
        awp = {str(k): float(v) for k, v in (raw.get("any_wait_prob") or {}).items()}
        fur = [float(x) for x in (raw.get("furiten_rel") or [])]
        max_tp = max(tbs.values()) if tbs else 0.0
        return cls(
            tenpai_by_seat=tbs,
            any_wait_prob=awp,
            furiten_rel=fur,
            max_opponent_tenpai=round(max_tp, 4),
        )

    def tile_risk(self, action_name: str) -> float:
        if not action_name.startswith("discard:"):
            return 0.0
        tile = action_name.split(":", 1)[1]
        base = AKA_TO_BASE.get(tile, tile)
        return float(self.any_wait_prob.get(base, 0.0))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tenpai_by_seat": dict(self.tenpai_by_seat),
            "max_opponent_tenpai": self.max_opponent_tenpai,
            "furiten_rel": list(self.furiten_rel),
            "high_risk_tiles": sorted(
                ((t, p) for t, p in self.any_wait_prob.items() if p >= 0.05),
                key=lambda kv: kv[1],
                reverse=True,
            )[:5],
        }


@dataclass
class StrategyWeights:
    name: str
    q_weight: float = 1.0
    risk_penalty: float = 0.0
    riichi_bonus: float = 0.0
    call_bonus: float = 0.0
    pass_bonus: float = 0.0
    hora_bonus: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "q_weight": self.q_weight,
            "risk_penalty": self.risk_penalty,
            "riichi_bonus": self.riichi_bonus,
            "call_bonus": self.call_bonus,
            "pass_bonus": self.pass_bonus,
            "hora_bonus": self.hora_bonus,
        }


PRESET_STRATEGIES: Dict[str, StrategyWeights] = {
    "mortal_raw": StrategyWeights(
        name="mortal_raw",
        q_weight=1.0,
        risk_penalty=0.0,
        riichi_bonus=0.0,
        call_bonus=0.0,
        pass_bonus=0.0,
        hora_bonus=0.0,
    ),
    "lucky_flow": StrategyWeights(
        name="lucky_flow",
        q_weight=1.0,
        risk_penalty=0.0,
        riichi_bonus=0.0,
        call_bonus=0.0,
        pass_bonus=0.0,
        hora_bonus=0.0,
    ),
    "evade_throw": StrategyWeights(
        name="evade_throw",
        q_weight=1.0,
        risk_penalty=0.0,
        riichi_bonus=0.0,
        call_bonus=0.0,
        pass_bonus=0.0,
        hora_bonus=0.0,
    ),
}


@dataclass
class DecisionResult:
    best_action: str
    action_candidates: List[ActionCandidate]
    q_raw: float
    q_norm: float
    probability: float
    tenpai: TenpaiSignals
    latency_ms: float
    roundtrip_ms: float
    available_actions: List[str]
    model_status: Dict[str, Any]
    strategy_name: str
    strategy_weights: Dict[str, Any]
    mortal_best_action: str
    overridden_by_strategy: bool
    call_tile: Optional[Dict[str, Any]] = None
    decision_analysis: Dict[str, Any] = field(default_factory=dict)
    risk_analysis: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "best_action": self.best_action,
            "mortal_best_action": self.mortal_best_action,
            "overridden_by_strategy": self.overridden_by_strategy,
            "q_raw": self.q_raw,
            "q_norm": self.q_norm,
            "probability": self.probability,
            "action_candidates": [c.to_dict() for c in self.action_candidates],
            "available_actions": list(self.available_actions),
            "tenpai": self.tenpai.to_dict(),
            "latency_ms": self.latency_ms,
            "roundtrip_ms": round(self.roundtrip_ms, 2),
            "model_status": dict(self.model_status),
            "strategy_name": self.strategy_name,
            "strategy_weights": dict(self.strategy_weights),
            "call_tile": self.call_tile,
            "decision_analysis": dict(self.decision_analysis),
            "risk_analysis": dict(self.risk_analysis),
        }


def compute_hand_efficiency_metrics(
    hand_tiles: Optional[Sequence[str]] = None,
    tsumohai: Optional[str] = None,
    visible_tiles: Optional[Sequence[str]] = None,
    melds_count: int = 0,
    mortal_shanten: Optional[int] = None,
    tehai34_override: Optional[Sequence[int]] = None,
) -> Dict[str, Any]:
    """Reuse RIICHI-LAB Rust/cached shanten & ukeire analyzer on current hand without duplicating engine logic."""
    full_hand = [str(t) for t in (hand_tiles or []) if t and t != "?"]
    if tsumohai and tsumohai != "?" and (len(full_hand) % 3 == 1):
        full_hand.append(str(tsumohai))

    if tehai34_override and len(tehai34_override) == 34 and sum(tehai34_override) > 0:
        counts34 = [int(x) for x in tehai34_override]
    else:
        counts34 = hand_to_tehai34(full_hand)

    total_tiles = sum(counts34)
    vis_list = list(full_hand)
    if visible_tiles:
        vis_list.extend(str(t) for t in visible_tiles if t and t != "?")
    visible34 = hand_to_tehai34(vis_list)
    for idx in range(34):
        if counts34[idx] > visible34[idx]:
            visible34[idx] = counts34[idx]

    shanten: Optional[int] = int(mortal_shanten) if isinstance(mortal_shanten, int) else None
    current_ukeire = 0
    effective_tiles: List[str] = []
    by_discard: Dict[str, Dict[str, Any]] = {}
    discard_eff_list: List[Dict[str, Any]] = []

    if total_tiles > 0 and _lab_calculate_shanten_34 is not None:
        if shanten is None:
            try:
                shanten = int(_lab_calculate_shanten_34(counts34, melds_count=melds_count))
            except Exception:
                shanten = None

        if total_tiles % 3 == 2 and _lab_analyze_discards is not None:
            try:
                eff_map = _lab_analyze_discards(counts34, visible34, melds_count=melds_count)
                sorted_eff = sorted(
                    eff_map.values(),
                    key=lambda x: (x.shanten, -x.ukeire_count, x.discard_tile34),
                )
                for eff in sorted_eff:
                    item = {
                        "tile": eff.discard_mjai,
                        "shanten_after": int(eff.shanten),
                        "ukeire": int(eff.ukeire_count),
                        "effective_tiles": list(eff.effective_tiles),
                        "efficiency_score": float(eff.normalized_efficiency),
                    }
                    by_discard[eff.discard_mjai] = item
                    discard_eff_list.append(item)
                if sorted_eff:
                    best = sorted_eff[0]
                    if shanten is None:
                        shanten = int(best.shanten)
                    current_ukeire = int(best.ukeire_count)
                    effective_tiles = list(best.effective_tiles)
            except Exception:
                pass
        elif total_tiles % 3 == 1 and _lab_compute_ukeire_13 is not None:
            try:
                ukeire_cnt, imp34 = _lab_compute_ukeire_13(
                    counts34,
                    visible34,
                    melds_count=melds_count,
                    base_shanten=shanten,
                )
                current_ukeire = int(ukeire_cnt)
                effective_tiles = [TILE34[i] for i in imp34 if 0 <= i < 34]
            except Exception:
                pass

    return {
        "shanten": shanten if shanten is not None else 8,
        "current_ukeire": current_ukeire,
        "effective_tiles": effective_tiles,
        "by_discard": by_discard,
        "candidates": discard_eff_list[:10],
    }


def build_decision_and_risk_analysis(
    candidates: Sequence[ActionCandidate],
    best_action: str,
    mortal_best_action: str,
    overridden_by_strategy: bool,
    tenpai: TenpaiSignals,
    hand_tiles: Optional[Sequence[str]] = None,
    tsumohai: Optional[str] = None,
    visible_tiles: Optional[Sequence[str]] = None,
    melds_count: int = 0,
    mortal_shanten: Optional[int] = None,
    tehai34_override: Optional[Sequence[int]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Build unified decision_analysis and risk_analysis payloads from Mortal outputs + RIICHI-LAB helpers."""
    eff_info = compute_hand_efficiency_metrics(
        hand_tiles=hand_tiles,
        tsumohai=tsumohai,
        visible_tiles=visible_tiles,
        melds_count=melds_count,
        mortal_shanten=mortal_shanten,
        tehai34_override=tehai34_override,
    )
    by_discard = eff_info["by_discard"]
    shanten = int(eff_info["shanten"])

    action_scores: Dict[str, Dict[str, Any]] = {}
    ranked_options: List[Dict[str, Any]] = []
    discard_by_base: Dict[str, ActionCandidate] = {}

    for idx, c in enumerate(candidates):
        ev_score = round(float(c.q_norm) * 100.0, 2)
        act_tile = c.action.split(":", 1)[1] if ":" in c.action else None
        base_tile = AKA_TO_BASE.get(act_tile, act_tile) if act_tile else None
        d_eff = (
            by_discard.get(act_tile) or (by_discard.get(base_tile) if base_tile else None)
            if c.action.startswith("discard:")
            else None
        )
        if c.action.startswith("discard:") and base_tile and base_tile not in discard_by_base:
            discard_by_base[base_tile] = c

        action_scores[c.action] = {
            "q_raw": round(float(c.q_raw), 5),
            "q_norm": round(float(c.q_norm), 4),
            "probability": round(float(c.probability), 5),
            "adjusted_score": round(float(c.adjusted_score), 5),
            "expected_value": ev_score,
            "deal_in_risk": round(float(c.deal_in_risk), 4),
        }
        if idx < 12:
            ranked_options.append({
                "rank": idx + 1,
                "action": c.action,
                "tile": act_tile,
                "q_raw": round(float(c.q_raw), 5),
                "q_norm": round(float(c.q_norm), 4),
                "probability": round(float(c.probability), 5),
                "adjusted_score": round(float(c.adjusted_score), 5),
                "expected_value": ev_score,
                "tile_efficiency": d_eff["efficiency_score"] if d_eff else None,
                "shanten_after": d_eff["shanten_after"] if d_eff else shanten,
                "ukeire_after": d_eff["ukeire"] if d_eff else None,
                "deal_in_risk": round(float(c.deal_in_risk), 4),
            })

    top_cand = candidates[0] if candidates else None
    best_eff = eff_info["candidates"][0] if eff_info["candidates"] else None
    decision_analysis: Dict[str, Any] = {
        "best_action": best_action,
        "mortal_best_action": mortal_best_action,
        "overridden_by_strategy": overridden_by_strategy,
        "action_scores": action_scores,
        "tile_efficiency": {
            "shanten": shanten,
            "current_ukeire": eff_info["current_ukeire"],
            "best_tile": best_eff["tile"] if best_eff else None,
            "effective_tiles": eff_info["effective_tiles"],
            "candidates": eff_info["candidates"],
        },
        "expected_value": {
            "best_action": best_action,
            "mortal_best_action": mortal_best_action,
            "overridden_by_strategy": overridden_by_strategy,
            "q_raw": round(float(top_cand.q_raw), 5) if top_cand else 0.0,
            "q_norm": round(float(top_cand.q_norm), 4) if top_cand else 0.0,
            "probability": round(float(top_cand.probability), 5) if top_cand else 0.0,
            "expected_utility": round(float(top_cand.q_norm) * 100.0, 2) if top_cand else 0.0,
            "deal_in_risk": round(float(top_cand.deal_in_risk), 4) if top_cand else 0.0,
        },
        "ranked_options": ranked_options,
    }

    hand_base_set = {AKA_TO_BASE.get(str(t), str(t)) for t in (hand_tiles or []) if t and t != "?"}
    if tsumohai and tsumohai != "?":
        hand_base_set.add(AKA_TO_BASE.get(str(tsumohai), str(tsumohai)))

    safe_pool_tiles = set(tenpai.any_wait_prob.keys()) | hand_base_set | set(discard_by_base.keys())
    safe_tiles: List[Dict[str, Any]] = []
    for base_t in safe_pool_tiles:
        prob = round(float(tenpai.any_wait_prob.get(base_t, 0.0)), 4)
        cand = discard_by_base.get(base_t)
        in_hand = base_t in hand_base_set or (cand is not None)
        if not in_hand and not tenpai.any_wait_prob:
            continue
        safe_tiles.append({
            "tile": cand.action.split(":", 1)[1] if cand else base_t,
            "base_tile": base_t,
            "deal_in_prob": prob,
            "safety_score": round(max(0.0, 1.0 - prob), 4),
            "in_hand": bool(in_hand),
            "q_norm": round(float(cand.q_norm), 4) if cand else 0.0,
        })
    safe_tiles.sort(
        key=lambda x: (x["deal_in_prob"], 0 if x["in_hand"] else 1, -x["q_norm"], x["tile"])
    )

    def_discards = [c for c in candidates if c.action.startswith("discard:")]
    def_candidates = def_discards if def_discards else [c for c in candidates if c.action == "pass"]
    def_candidates.sort(
        key=lambda c: (float(c.deal_in_risk), -float(c.q_norm), -float(c.adjusted_score))
    )
    defense_ranking: List[Dict[str, Any]] = []
    for idx, c in enumerate(def_candidates[:10]):
        prob = round(float(c.deal_in_risk), 4)
        tile_str = c.action.split(":", 1)[1] if ":" in c.action else c.action
        defense_ranking.append({
            "rank": idx + 1,
            "tile": tile_str,
            "action": c.action,
            "deal_in_prob": prob,
            "safety_score": round(max(0.0, 1.0 - prob), 4),
            "q_raw": round(float(c.q_raw), 5),
            "q_norm": round(float(c.q_norm), 4),
            "probability": round(float(c.probability), 5),
        })

    risk_analysis: Dict[str, Any] = {
        "shanten": shanten,
        "effective_ukeire": {
            "count": eff_info["current_ukeire"],
            "tiles": eff_info["effective_tiles"],
            "by_discard": by_discard,
        },
        "safe_tiles": safe_tiles[:14],
        "defense_ranking": defense_ranking,
        "tenpai_by_seat": dict(tenpai.tenpai_by_seat),
        "max_opponent_tenpai": tenpai.max_opponent_tenpai,
        "table_danger_level": tenpai.max_opponent_tenpai,
    }
    return decision_analysis, risk_analysis


class StrategyManager:
    """Manages active strategy preset, custom weights, and multi-strategy comparison."""

    def __init__(self, initial_strategy: str = "mortal_raw") -> None:
        self._strategies: Dict[str, StrategyWeights] = dict(PRESET_STRATEGIES)
        self._active_name: str = initial_strategy if initial_strategy in self._strategies else "mortal_raw"

    @property
    def active_name(self) -> str:
        return self._active_name

    @property
    def active_weights(self) -> StrategyWeights:
        return self._strategies[self._active_name]

    def list_strategies(self) -> List[str]:
        return list(self._strategies.keys())

    def set_strategy(self, name: str) -> StrategyWeights:
        if name not in self._strategies:
            raise ValueError(f"Unknown strategy '{name}'. Available: {self.list_strategies()}")
        self._active_name = name
        return self._strategies[name]

    def set_custom_strategy(
        self,
        name: str = "custom",
        q_weight: float = 1.0,
        risk_penalty: float = 0.4,
        riichi_bonus: float = 0.0,
        call_bonus: float = 0.0,
        pass_bonus: float = 0.0,
        hora_bonus: float = 0.2,
        activate: bool = True,
    ) -> StrategyWeights:
        w = StrategyWeights(
            name=name,
            q_weight=float(q_weight),
            risk_penalty=float(risk_penalty),
            riichi_bonus=float(riichi_bonus),
            call_bonus=float(call_bonus),
            pass_bonus=float(pass_bonus),
            hora_bonus=float(hora_bonus),
        )
        self._strategies[name] = w
        if activate:
            self._active_name = name
        return w

    def score_action(
        self,
        action: str,
        q_raw: float,
        q_norm: float,
        tenpai: TenpaiSignals,
        weights: Optional[StrategyWeights] = None,
    ) -> float:
        w = weights or self.active_weights
        if w.name in ("mortal_raw", "lucky_flow", "evade_throw") and w.risk_penalty == 0.0 and w.riichi_bonus == 0.0 and w.call_bonus == 0.0:
            return q_raw

        score = w.q_weight * q_norm
        if action.startswith("discard:"):
            risk = tenpai.tile_risk(action)
            # Scale risk penalty by max opponent tenpai threat
            threat_scale = max(0.25, tenpai.max_opponent_tenpai)
            score -= w.risk_penalty * risk * threat_scale
        elif action == "riichi":
            score += w.riichi_bonus
        elif action in ("chi", "chi_low", "chi_mid", "chi_high", "pon", "kan", "daiminkan", "ankan", "kakan"):
            score += w.call_bonus
        elif action == "pass":
            score += w.pass_bonus * max(0.3, tenpai.max_opponent_tenpai)
        elif action == "hora":
            score += w.hora_bonus
        return score


class DecisionEngine:
    """Transforms MortalInferenceResponse into DecisionResult using StrategyManager."""

    def __init__(self, strategy_manager: Optional[StrategyManager] = None) -> None:
        self.strategy_manager = strategy_manager or StrategyManager("mortal_raw")

    def _handle_claim(
        self,
        action: str,
        *,
        hand_tiles: Optional[Sequence[str]] = None,
        last_event: Optional[Dict[str, Any]] = None,
        operation_list: Optional[Sequence[Dict[str, Any]]] = None,
        seat: int = 0,
        explicit_consumed: Optional[Sequence[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Resolve claim action (chi / pon / kan) into meld metadata and candidate selection."""
        return build_call_tile_info(
            action=action,
            hand_tiles=hand_tiles,
            last_event=last_event,
            operation_list=operation_list,
            seat=seat,
            explicit_consumed=explicit_consumed,
        )

    def decide(
        self,
        response: MortalInferenceResponse,
        strategy_name: Optional[str] = None,
        hand_tiles: Optional[Sequence[str]] = None,
        last_event: Optional[Dict[str, Any]] = None,
        operation_list: Optional[Sequence[Dict[str, Any]]] = None,
        seat: Optional[int] = None,
        tsumohai: Optional[str] = None,
        visible_tiles: Optional[Sequence[str]] = None,
        melds_count: int = 0,
    ) -> DecisionResult:
        weights = (
            self.strategy_manager._strategies[strategy_name]
            if strategy_name and strategy_name in self.strategy_manager._strategies
            else self.strategy_manager.active_weights
        )
        tenpai = TenpaiSignals.from_raw(response.tenpai)
        candidates: List[ActionCandidate] = []

        for act_name, metrics in response.actions.items():
            q_raw = float(metrics["q_raw"])
            q_norm = float(metrics["q_norm"])
            prob = float(metrics["prob"])
            risk = tenpai.tile_risk(act_name)
            adj = self.strategy_manager.score_action(
                action=act_name,
                q_raw=q_raw,
                q_norm=q_norm,
                tenpai=tenpai,
                weights=weights,
            )
            candidates.append(
                ActionCandidate(
                    action=act_name,
                    q_raw=q_raw,
                    q_norm=q_norm,
                    probability=prob,
                    adjusted_score=adj,
                    deal_in_risk=risk,
                )
            )

        candidates.sort(key=lambda c: (c.adjusted_score, c.q_raw), reverse=True)
        if candidates:
            chosen = candidates[0]
            if weights.name == "lucky_flow" and len(candidates) >= 2 and candidates[0].action != "hora":
                top_q = candidates[0].q_raw
                pool = [
                    c
                    for c in candidates
                    if (top_q - c.q_raw) <= 0.72
                    and not ((top_q - c.q_raw) > 0.35 and c.deal_in_risk >= 0.14)
                ]
                if len(pool) >= 2:
                    bw = []
                    for c in pool:
                        w_val = math.exp(max(-12.0, min(0.0, (c.q_raw - top_q) / 0.28)))
                        if c.action in ("riichi", "discard:5mr", "discard:5pr", "discard:5sr"):
                            # Mild bias: encourage natural push or avoid discarding aka dora blindly unless Mortal insists
                            w_val *= 1.15 if c.action == "riichi" else 0.72
                        bw.append(max(1e-4, w_val))
                    chosen = _DECISION_RNG.choices(pool, weights=bw, k=1)[0]
            elif weights.name == "evade_throw" and len(candidates) >= 2:
                # Manual rating-dilution throw mode: avoid Mortal #1 to pull down Replay AI similarity
                alt_pool = [c for c in candidates[1:] if c.action != "hora"] or candidates[1:]
                tail_start = max(0, len(alt_pool) // 3)
                chosen = _DECISION_RNG.choice(alt_pool[tail_start:] or alt_pool)
            best_action = chosen.action
            best_q_raw = chosen.q_raw
            best_q_norm = chosen.q_norm
            best_prob = chosen.probability
        else:
            best_action = response.best_action
            best_q_raw = 0.0
            best_q_norm = 0.0
            best_prob = 0.0

        mortal_shanten = response.self_view.get("shanten")
        model_status = {
            "engine": response.engine,
            "seat": response.seat,
            "event_count": response.event_count,
            "skipped_events": response.skipped_events,
            "shanten": mortal_shanten,
        }

        eff_seat = int(response.seat if seat is None else seat)
        call_tile = self._handle_claim(
            best_action,
            hand_tiles=hand_tiles,
            last_event=last_event,
            operation_list=operation_list,
            seat=eff_seat,
        )

        decision_analysis, risk_analysis = build_decision_and_risk_analysis(
            candidates=candidates,
            best_action=best_action,
            mortal_best_action=response.best_action,
            overridden_by_strategy=(best_action != response.best_action),
            tenpai=tenpai,
            hand_tiles=hand_tiles,
            tsumohai=tsumohai,
            visible_tiles=visible_tiles,
            melds_count=melds_count,
            mortal_shanten=int(mortal_shanten) if isinstance(mortal_shanten, int) else None,
            tehai34_override=response.self_view.get("tehai34"),
        )

        return DecisionResult(
            best_action=best_action,
            action_candidates=candidates,
            q_raw=best_q_raw,
            q_norm=best_q_norm,
            probability=best_prob,
            tenpai=tenpai,
            latency_ms=response.engine_latency_ms,
            roundtrip_ms=response.roundtrip_latency_ms,
            available_actions=[c.action for c in candidates],
            model_status=model_status,
            strategy_name=weights.name,
            strategy_weights=weights.to_dict(),
            mortal_best_action=response.best_action,
            overridden_by_strategy=(best_action != response.best_action),
            call_tile=call_tile,
            decision_analysis=decision_analysis,
            risk_analysis=risk_analysis,
        )

    def compare_strategies(
        self,
        response: MortalInferenceResponse,
        strategy_names: Optional[List[str]] = None,
    ) -> Dict[str, Dict[str, Any]]:
        names = strategy_names or self.strategy_manager.list_strategies()
        out: Dict[str, Dict[str, Any]] = {}
        for name in names:
            if name in self.strategy_manager._strategies:
                dr = self.decide(response, strategy_name=name)
                out[name] = {
                    "best_action": dr.best_action,
                    "q_raw": dr.q_raw,
                    "q_norm": dr.q_norm,
                    "probability": dr.probability,
                    "overridden": dr.overridden_by_strategy,
                }
        return out
