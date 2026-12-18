"""Rule Engine & Random Baseline Models (L2 Intelligence).

Includes:
  - RandomBaselineModel: deterministic seeded random agent (E01 lower-bound baseline).
  - RuleEngineModel: exact shanten + ukeire + dora/yaku + call lookahead
    (implements sequential Q(o, pon/chi) ≈ max_{a' in A_discard} Q(o_call, a')).
"""

from __future__ import annotations

import random
from typing import Dict, List

from core.events.mjai import UnifiedAction
from core.observation.models import UnifiedObservation
from core.rules.shanten import analyze_discards, calculate_shanten_34
from core.rules.tiles import (
    count_dora_in_hand,
    dora_indicator_to_dora,
    is_honor,
    is_red_mjai,
    is_yaochuu,
    mjai_to_tile34,
    tiles_mjai_to_counts34,
)
from core.rules.yaku import estimate_hand_value
from intelligence.base import BaseIntelligenceModel, ModelEvaluationOutput, RawActionEstimate


class RandomBaselineModel(BaseIntelligenceModel):
    """Uniform random legal action selector (baseline for P2 & E01)."""

    model_id = "R00_random"
    backend = "random"
    includes_risk_and_rank = False

    def __init__(self, seed: int = 42) -> None:
        self._rng = random.Random(seed)

    def evaluate(self, obs: UnifiedObservation) -> ModelEvaluationOutput:
        estimates: Dict[str, RawActionEstimate] = {}
        for act in obs.legal_actions:
            val = round(self._rng.random(), 4)
            estimates[act.key()] = RawActionEstimate(
                action=act,
                q_value=val,
                win_prob=0.1,
                expected_points=2000.0,
                uncertainty=0.5,
                source="random",
                note="随机基准评分",
            )
        return ModelEvaluationOutput(
            model_id=self.model_id,
            backend=self.backend,
            estimates=estimates,
            includes_risk_and_rank=False,
        )


class RuleEngineModel(BaseIntelligenceModel):
    """Explainable Riichi Mahjong rule engine with sequential call evaluation."""

    model_id = "R01_rule_engine"
    backend = "rule_engine"
    includes_risk_and_rank = False

    def evaluate(self, obs: UnifiedObservation) -> ModelEvaluationOutput:
        hand_tiles = list(obs.own_hand.tiles)
        hand34 = tiles_mjai_to_counts34(hand_tiles)
        visible34 = list(obs.visible_counts34)
        melds_count = len(obs.own_hand.melds)
        dora_set = {
            dora_indicator_to_dora(mjai_to_tile34(ind))
            for ind in obs.public_table.dora_indicators
            if ind and ind != "?"
        }

        cur_shanten = calculate_shanten_34(hand34, melds_count=melds_count)
        discard_analysis = (
            analyze_discards(hand34, visible34, melds_count=melds_count)
            if any(a.type == "discard" for a in obs.legal_actions)
            else {}
        )

        seat_wind_idx = (obs.seat - obs.public_table.oya) % 4
        hand_val = estimate_hand_value(
            hand_mjai=hand_tiles,
            melds_tiles=[m.tiles for m in obs.own_hand.melds],
            dora_indicators_mjai=obs.public_table.dora_indicators,
            round_wind_idx=obs.public_table.round_wind_index,
            seat_wind_idx=seat_wind_idx,
            is_riichi=obs.own_hand.is_riichi,
            is_dealer=(obs.seat == obs.public_table.oya),
        )

        # Estimate base win probability from shanten & remaining wall
        wall_factor = min(1.0, max(0.15, obs.public_table.remaining_wall / 65.0))
        base_win_prob = max(0.02, min(0.65, (0.48 / (max(0, cur_shanten) + 1.0)) * wall_factor))

        estimates: Dict[str, RawActionEstimate] = {}
        for act in obs.legal_actions:
            est = self._evaluate_single(
                act=act,
                obs=obs,
                hand34=hand34,
                visible34=visible34,
                melds_count=melds_count,
                cur_shanten=cur_shanten,
                discard_analysis=discard_analysis,
                dora_set=dora_set,
                hand_val_score=hand_val.value_score,
                expected_pts=float(hand_val.expected_win_points),
                base_win_prob=base_win_prob,
            )
            estimates[act.key()] = est

        return ModelEvaluationOutput(
            model_id=self.model_id,
            backend=self.backend,
            estimates=estimates,
            includes_risk_and_rank=False,
            raw_metadata={
                "shanten": cur_shanten,
                "estimated_han": hand_val.estimated_han,
                "dora_count": hand_val.dora_count,
            },
        )

    def _evaluate_single(
        self,
        act: UnifiedAction,
        obs: UnifiedObservation,
        hand34: List[int],
        visible34: List[int],
        melds_count: int,
        cur_shanten: int,
        discard_analysis: Dict,
        dora_set: set[int],
        hand_val_score: float,
        expected_pts: float,
        base_win_prob: float,
    ) -> RawActionEstimate:
        if act.type in ("tsumo", "ron"):
            return RawActionEstimate(
                action=act,
                q_value=1.0,
                win_prob=1.0,
                expected_points=max(1300.0, expected_pts),
                uncertainty=0.0,
                source=self.backend,
                note="立即可和牌，直接兑现打点收益",
            )

        if act.type == "discard" and act.tile:
            t34 = mjai_to_tile34(act.tile)
            eff_obj = discard_analysis.get(t34)
            eff = eff_obj.normalized_efficiency if eff_obj else 0.35
            sh_after = eff_obj.shanten if eff_obj else cur_shanten
            ukeire = eff_obj.ukeire_count if eff_obj else 0

            # Penalize discarding dora / red fives / yakuhai pairs
            value_penalty = 0.0
            if t34 in dora_set:
                value_penalty += 0.14
            if is_red_mjai(act.tile):
                value_penalty += 0.16
            if not is_yaochuu(t34) and sh_after == cur_shanten:
                # Keeping simples slightly favors tanyao/pinfu shape
                value_penalty += 0.02

            # Slight bonus for shedding isolated honors/terminals early
            shape_bonus = 0.04 if (is_honor(t34) and hand34[t34] == 1) else 0.0
            q_val = min(0.98, max(0.05, 0.72 * eff + 0.24 * hand_val_score + shape_bonus - value_penalty))
            win_p = min(0.75, max(0.02, base_win_prob * (0.75 + 0.5 * eff)))
            return RawActionEstimate(
                action=act,
                q_value=round(q_val, 4),
                win_prob=round(win_p, 4),
                expected_points=expected_pts,
                uncertainty=0.14,
                source=self.backend,
                note=f"向听 {sh_after} · 进张 {ukeire} 枚",
            )

        if act.type == "riichi":
            # Riichi gains ~1.5+ han (riichi + ippatsu + uradora) at cost of 1000 pt & immobility
            opp_riichi = any(
                obs.public_table.riichi_declared[s] for s in range(4) if s != obs.seat
            )
            wall_ok = obs.public_table.remaining_wall >= 16
            q_val = 0.88 if wall_ok else 0.62
            if opp_riichi:
                q_val -= 0.08
            return RawActionEstimate(
                action=act,
                q_value=round(max(0.25, min(0.96, q_val)), 4),
                win_prob=round(min(0.72, base_win_prob * 1.25), 4),
                expected_points=expected_pts * 1.65,
                uncertainty=0.18,
                source=self.backend,
                note="立直提升打点并施加压力，失去改牌能力",
            )

        if act.type in ("pon", "chi"):
            # Sequential lookahead: Q(o, call) ≈ max_{a' in A_discard} Q(o_call, a')
            post_counts = list(hand34)
            for c_tile in act.consume_tiles:
                c34 = mjai_to_tile34(c_tile)
                if post_counts[c34] > 0:
                    post_counts[c34] -= 1
            post_melds = melds_count + 1
            post_discards = analyze_discards(post_counts, visible34, melds_count=post_melds)
            if post_discards:
                best_post = min(
                    post_discards.values(),
                    key=lambda d: (d.shanten, -d.ukeire_count),
                )
                post_shanten = best_post.shanten
                post_eff = best_post.normalized_efficiency
                best_discard_name = best_post.discard_mjai
            else:
                post_shanten = cur_shanten
                post_eff = 0.4
                best_discard_name = "?"

            shanten_gain = cur_shanten - post_shanten
            # Check if hand has open yaku (yakuhai / tanyao / already open / honitsu / dora>=2)
            already_open = melds_count > 0
            called_t34 = mjai_to_tile34(act.tile) if act.tile else -1
            seat_wind_t34 = 27 + ((obs.seat - obs.public_table.oya) % 4)
            round_wind_t34 = 27 + (obs.public_table.round_wind_index % 4)
            is_yakuhai_pon = act.type == "pon" and called_t34 in (31, 32, 33, seat_wind_t34, round_wind_t34)
            menzen_penalty = 0.0 if (already_open or is_yakuhai_pon) else 0.18

            q_val = 0.44 + 0.22 * shanten_gain + 0.18 * post_eff - menzen_penalty
            if is_yakuhai_pon:
                q_val += 0.18
            if obs.own_hand.dora_count >= 2 and shanten_gain >= 1:
                q_val += 0.10
            q_val = min(0.92, max(0.12, q_val))
            return RawActionEstimate(
                action=act,
                q_value=round(q_val, 4),
                win_prob=round(min(0.75, base_win_prob * (1.25 if shanten_gain > 0 else 0.9)), 4),
                expected_points=expected_pts * (0.95 if (already_open or is_yakuhai_pon) else 0.7),
                uncertainty=0.22,
                source=self.backend,
                note=f"副露后向听 {cur_shanten}→{post_shanten}（最优切 {best_discard_name}）",
            )

        if act.type in ("ankan", "kakan", "daiminkan"):
            # Kan adds dora for everyone; favor only when tenpai / high value / ankan
            opp_riichi = any(
                obs.public_table.riichi_declared[s] for s in range(4) if s != obs.seat
            )
            base_kan = 0.58 if act.type == "ankan" else 0.42
            if cur_shanten <= 0:
                base_kan += 0.12
            if opp_riichi:
                base_kan -= 0.28
            return RawActionEstimate(
                action=act,
                q_value=round(max(0.10, min(0.85, base_kan)), 4),
                win_prob=round(base_win_prob, 4),
                expected_points=expected_pts * 1.2,
                uncertainty=0.25,
                source=self.backend,
                note="开杠增加宝牌并摸岭上牌，需警惕对手收益放大",
            )

        if act.type == "pass":
            # Baseline value of preserving closed hand / current strategy
            q_val = 0.60 if melds_count == 0 else 0.52
            return RawActionEstimate(
                action=act,
                q_value=q_val,
                win_prob=round(base_win_prob, 4),
                expected_points=expected_pts,
                uncertainty=0.15,
                source=self.backend,
                note="跳过鸣牌，保留门清及防守手牌弹性",
            )

        # kyushu_kyuhai or other special action
        q_val = 0.72 if cur_shanten >= 4 else 0.25
        return RawActionEstimate(
            action=act,
            q_value=q_val,
            win_prob=0.0,
            expected_points=0.0,
            uncertainty=0.2,
            source=self.backend,
            note="特殊流局选项（九种九牌）",
        )
