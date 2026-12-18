"""Multi-objective Explainable Decision Scoring & Fusion Engine (Chapter 05).

Implements:
    F(o, a) = [Q(o, a), U(o, a), P_win(o, a), P_deal-in(o, a), V_rank(o, a)]^T
    f_safety(o, a) = 1 - P_deal-in(o, a)
    J(a) = 100 * sum_i (w_i * f_i(o, a)),  w_i >= 0,  sum_i w_i = 1

Guarantees:
  - Strict unit separation across score / probability / expected_points / uncertainty.
  - Double-counting guard when baseline Q(o, a) already encodes deal-in & rank terms.
  - Full action-space coverage: discard, chi, pon, kan, riichi, pass, ron, tsumo.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from core.events.mjai import UnifiedAction
from core.observation.models import UnifiedObservation
from core.rules.rank import analyze_rank_situation, score_action_rank_value
from core.rules.shanten import analyze_discards
from core.rules.tiles import mjai_to_tile34, mjai_to_zh, tiles_mjai_to_counts34
from core.rules.yaku import estimate_hand_value
from intelligence.base import ModelEvaluationOutput
from intelligence.risk_model.model import RiskPredictor
from sdk.schemas.decision import CandidateDecision, CandidateMetrics, StrategyWeights


class ScoreFusionEngine:
    """Combines L2 model outputs, tile efficiency, calibrated risk, and rank value."""

    def __init__(
        self,
        risk_predictor: Optional[RiskPredictor] = None,
        double_counting_guard: bool = True,
        baseline_safety_discount: float = 0.5,
        baseline_rank_discount: float = 0.5,
    ) -> None:
        self.risk_predictor = risk_predictor or RiskPredictor()
        self.double_counting_guard = double_counting_guard
        self.baseline_safety_discount = baseline_safety_discount
        self.baseline_rank_discount = baseline_rank_discount

    def effective_weights(
        self,
        weights: StrategyWeights,
        baseline_includes_risk_rank: bool,
    ) -> StrategyWeights:
        """Apply double-counting guard if baseline model already incorporates risk/rank."""
        w = weights.normalized()
        if not (self.double_counting_guard and baseline_includes_risk_rank):
            return w
        adj = StrategyWeights(
            model_value=w.model_value,
            tile_efficiency=w.tile_efficiency,
            safety=w.safety * self.baseline_safety_discount,
            rank_value=w.rank_value * self.baseline_rank_discount,
        )
        return adj.normalized()

    def score_candidates(
        self,
        obs: UnifiedObservation,
        model_output: ModelEvaluationOutput,
        weights: StrategyWeights,
        opponent_aggression_boost: float = 0.0,
    ) -> tuple[List[CandidateDecision], StrategyWeights]:
        eff_w = self.effective_weights(weights, model_output.includes_risk_and_rank)

        hand_tiles = list(obs.own_hand.tiles)
        hand34 = tiles_mjai_to_counts34(hand_tiles)
        visible34 = list(obs.visible_counts34)
        melds_count = len(obs.own_hand.melds)

        has_discard = any(a.type == "discard" for a in obs.legal_actions)
        discard_map = (
            analyze_discards(hand34, visible34, melds_count=melds_count)
            if has_discard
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
        rank_sit = analyze_rank_situation(
            scores=obs.public_table.scores,
            self_seat=obs.seat,
            round_wind=obs.public_table.round_wind_index,
            kyoku=obs.public_table.kyoku,
        )

        # Expected deal-in loss scales with opponent riichi & dora
        opp_riichi_cnt = sum(
            1 for s in range(4) if s != obs.seat and obs.public_table.riichi_declared[s]
        )
        base_deal_in_loss = 5200.0 + 2600.0 * opp_riichi_cnt + 800.0 * len(obs.public_table.dora_indicators)

        candidates: List[CandidateDecision] = []
        for act in obs.legal_actions:
            raw = model_output.estimates.get(act.key())
            q_val = raw.q_value if raw else 0.5
            win_prob = raw.win_prob if raw else 0.1
            exp_win_pts = raw.expected_points if raw else float(hand_val.expected_win_points)
            epistemic_unc = raw.uncertainty if raw else 0.18
            base_note = raw.note if raw else ""

            sh_after: Optional[int] = obs.own_hand.shanten
            ukeire_after: Optional[int] = None
            eff_tiles: List[str] = []

            if act.type == "discard" and act.tile:
                t34 = mjai_to_tile34(act.tile)
                eff_obj = discard_map.get(t34)
                tile_eff = eff_obj.normalized_efficiency if eff_obj else 0.4
                sh_after = eff_obj.shanten if eff_obj else obs.own_hand.shanten
                ukeire_after = eff_obj.ukeire_count if eff_obj else 0
                eff_tiles = list(eff_obj.effective_tiles) if eff_obj else []

                risk = self.risk_predictor.predict_tile(obs, act.tile)
                p_deal_in = min(0.95, max(0.0, risk.deal_in_prob + opponent_aggression_boost * 0.08))
                safety = round(1.0 - p_deal_in, 4)
                risk_note = risk.reason
                risk_unc = risk.uncertainty
                risk_src = risk.source
            elif act.type in ("tsumo", "ron"):
                tile_eff = 1.0
                p_deal_in = 0.0
                safety = 1.0
                win_prob = 1.0
                sh_after = -1
                risk_note = "直接和牌，无放铳风险"
                risk_src = "rule:action_type"
                risk_unc = 0.0
            elif act.type == "riichi":
                tile_eff = 0.85
                # Declaring riichi forfeits future defensive flexibility
                avg_future_risk = 0.14 + 0.08 * opp_riichi_cnt
                p_deal_in = min(0.65, avg_future_risk)
                safety = round(1.0 - p_deal_in, 4)
                risk_note = "立直后全自动摸切，丧失弃和能力"
                risk_src = "rule:action_type"
                risk_unc = 0.12
            elif act.type in ("pon", "chi"):
                # Calling shrinks hand by 3 tiles, reducing defensive tile pool
                tile_eff = min(0.95, max(0.20, q_val + 0.10))
                p_deal_in = min(0.45, 0.12 + 0.10 * opp_riichi_cnt)
                safety = round(1.0 - p_deal_in, 4)
                risk_note = "鸣牌加速但减少防守手牌余量"
                risk_src = "rule:action_type"
                risk_unc = 0.14
            elif act.type in ("ankan", "kakan", "daiminkan"):
                tile_eff = 0.55
                p_deal_in = min(0.50, 0.15 + 0.12 * opp_riichi_cnt)
                safety = round(1.0 - p_deal_in, 4)
                risk_note = "开杠翻新宝牌，可能放大对手打点"
                risk_src = "rule:action_type"
                risk_unc = 0.16
            else:
                # pass or kyushu_kyuhai
                tile_eff = 0.55
                p_deal_in = 0.04
                safety = 0.96
                risk_note = "保持防守弹性"
                risk_src = "rule:action_type"
                risk_unc = 0.05

            rank_val = score_action_rank_value(
                situation=rank_sit,
                action_type=act.type,
                tile_efficiency=tile_eff,
                safety_score=safety,
                value_score=hand_val.value_score,
            )

            # Composite explainable score J(a) = 100 * sum_i w_i * f_i(o, a)
            if act.type in ("tsumo", "ron"):
                final_score = 100.0
            else:
                final_score = 100.0 * (
                    eff_w.model_value * q_val
                    + eff_w.tile_efficiency * tile_eff
                    + eff_w.safety * safety
                    + eff_w.rank_value * rank_val
                )
            final_score = round(min(100.0, max(0.0, final_score)), 2)

            action_label = (
                f"打 {mjai_to_zh(act.tile)}"
                if act.type == "discard" and act.tile
                else act.type.upper()
            )
            expl_parts = [p for p in (base_note, risk_note) if p]
            explanation = f"{action_label}：{'；'.join(expl_parts)}"

            score_extra = {}
            prob_extra = {}
            if raw is not None and raw.q_raw is not None:
                score_extra["model_q_raw"] = round(float(raw.q_raw), 5)
            if raw is not None and raw.policy_prob is not None:
                prob_extra["policy_probability"] = round(float(raw.policy_prob), 5)
            metrics = CandidateMetrics(
                score={
                    "model_score": round(q_val, 4),
                    "tile_efficiency": round(tile_eff, 4),
                    "safety_score": round(safety, 4),
                    "rank_value": round(rank_val, 4),
                    "final_score": final_score,
                    **score_extra,
                },
                probability={
                    "win_probability": round(win_prob, 4),
                    "deal_in_probability": round(p_deal_in, 4),
                    **prob_extra,
                },
                expected_points={
                    "expected_win_points": round(exp_win_pts, 1),
                    "expected_deal_in_loss": round(p_deal_in * base_deal_in_loss, 1),
                },
                uncertainty={
                    "model_epistemic": round(epistemic_unc, 4),
                    "risk_epistemic": round(risk_unc, 4),
                },
            )

            candidates.append(
                CandidateDecision(
                    action=act,
                    legal=True,
                    model_score=round(q_val, 4),
                    tile_efficiency=round(tile_eff, 4),
                    safety_score=round(safety, 4),
                    rank_value=round(rank_val, 4),
                    final_score=final_score,
                    metrics=metrics,
                    shanten_after=sh_after,
                    ukeire_after=ukeire_after,
                    effective_tiles=eff_tiles,
                    explanation=explanation,
                    model_source=(raw.source if raw else "none"),
                    risk_source=risk_src,
                    risk_reason=risk_note,
                )
            )

        candidates.sort(key=lambda c: c.final_score, reverse=True)
        return candidates, eff_w
