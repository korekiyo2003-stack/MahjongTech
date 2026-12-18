"""Dynamic Style Meta-Controller with Hysteresis & Hold-Time Protection (Chapter 06.3).

Implements c_t = μ_φ(o_t, c_user):
  - Evaluates game situation (early turn, opponent riichi vs poor hand, South 4 1st/4th,
    high value potential, own riichi constraint).
  - Applies Hysteresis (margin threshold) and Minimum Hold Turns to prevent style chattering.
  - Allows immediate re-evaluation on critical events (opponent riichi, round transitions).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional

from core.observation.models import UnifiedObservation
from core.rules.rank import analyze_rank_situation
from sdk.schemas.decision import StrategyWeights, StyleVector


@dataclass
class MetaControlDecision:
    regime: str
    weights: StrategyWeights
    style_vector: StyleVector
    switched: bool
    reason: str


_REGIME_PROFILES: Dict[str, tuple[StrategyWeights, StyleVector]] = {
    "early_efficiency": (
        StrategyWeights(model_value=0.35, tile_efficiency=0.42, safety=0.10, rank_value=0.13),
        StyleVector(attack=0.70, defense=0.25, speed=0.85, value=0.55, rank=0.40),
    ),
    "defensive_fold": (
        StrategyWeights(model_value=0.20, tile_efficiency=0.08, safety=0.57, rank_value=0.15),
        StyleVector(attack=0.15, defense=0.95, speed=0.20, value=0.25, rank=0.65),
    ),
    "all_last_protect_first": (
        StrategyWeights(model_value=0.25, tile_efficiency=0.15, safety=0.28, rank_value=0.32),
        StyleVector(attack=0.30, defense=0.80, speed=0.65, value=0.25, rank=0.95),
    ),
    "all_last_comeback_fourth": (
        StrategyWeights(model_value=0.38, tile_efficiency=0.27, safety=0.07, rank_value=0.28),
        StyleVector(attack=0.92, defense=0.15, speed=0.70, value=0.90, rank=0.95),
    ),
    "high_value_push": (
        StrategyWeights(model_value=0.45, tile_efficiency=0.28, safety=0.12, rank_value=0.15),
        StyleVector(attack=0.85, defense=0.30, speed=0.60, value=0.92, rank=0.50),
    ),
    "riichi_locked": (
        StrategyWeights(model_value=0.50, tile_efficiency=0.20, safety=0.15, rank_value=0.15),
        StyleVector(attack=0.80, defense=0.20, speed=0.80, value=0.80, rank=0.50),
    ),
    "balanced": (
        StrategyWeights(model_value=0.40, tile_efficiency=0.25, safety=0.20, rank_value=0.15),
        StyleVector(attack=0.50, defense=0.50, speed=0.50, value=0.50, rank=0.50),
    ),
}


class MetaController:
    """Supervisory switching controller with hysteresis and dwell-time constraints."""

    def __init__(
        self,
        hysteresis_margin: float = 0.12,
        min_hold_turns: int = 3,
        user_blend: float = 0.25,
    ) -> None:
        self.hysteresis_margin = hysteresis_margin
        self.min_hold_turns = min_hold_turns
        self.user_blend = user_blend

        self._current_regime: str = "balanced"
        self._current_urgency: float = 0.50
        self._last_switch_turn: int = -99
        self._last_kyoku_key: tuple[int, int, int] = (-1, -1, -1)
        self._last_opp_riichi_count: int = 0

    def reset(self) -> None:
        self._current_regime = "balanced"
        self._current_urgency = 0.50
        self._last_switch_turn = -99
        self._last_kyoku_key = (-1, -1, -1)
        self._last_opp_riichi_count = 0

    def _propose_regime(self, obs: UnifiedObservation) -> tuple[str, float, str]:
        pub = obs.public_table
        hand = obs.own_hand
        opp_riichi_cnt = sum(
            1 for s in range(4) if s != obs.seat and pub.riichi_declared[s]
        )
        rank_sit = analyze_rank_situation(
            scores=pub.scores,
            self_seat=obs.seat,
            round_wind=pub.round_wind_index,
            kyoku=pub.kyoku,
        )

        # 1. Own riichi declared -> legal action constraint takes over
        if hand.is_riichi:
            return "riichi_locked", 1.0, "自家已立直，由合法动作约束接管"

        # 2. South 4 (All-Last) extreme placement pressure
        if rank_sit.is_all_last and rank_sit.self_rank == 1 and rank_sit.score_gap_below >= 4000:
            return "all_last_protect_first", 0.92, "南四局暂居第一，优先确保排名稳定性"
        if rank_sit.is_all_last and rank_sit.self_rank == 4:
            return "all_last_comeback_fourth", 0.94, "南四局暂居第四，提高逆转打点与进攻权重"

        # 3. Opponent riichi vs poor hand -> strong defense
        if opp_riichi_cnt > 0 and hand.shanten >= 2:
            return (
                "defensive_fold",
                0.90,
                f"对手立直({opp_riichi_cnt}家)且自身 {hand.shanten} 向听，提高防守权重",
            )
        if opp_riichi_cnt > 0 and hand.shanten == 1 and hand.estimated_han < 3.0:
            return (
                "defensive_fold",
                0.78,
                "对手立直且自身一向听打点偏低，倾向稳健防守",
            )

        # 4. High value potential hand -> push speed/value balance
        if hand.estimated_han >= 4.0 and hand.shanten <= 1:
            return (
                "high_value_push",
                0.82,
                f"手牌具备高打点潜力（约 {hand.estimated_han:.1f} 番），平衡速度与打点收益",
            )

        # 5. Early turns, nobody riichi -> maximize efficiency
        if pub.turn <= 6 and opp_riichi_cnt == 0:
            return "early_efficiency", 0.72, "早巡且无人立直，侧重牌效率与手牌发展"

        return "balanced", 0.55, "常规中盘局势，保持均衡策略"

    def compute(
        self,
        obs: UnifiedObservation,
        user_weights: Optional[StrategyWeights] = None,
        user_style: Optional[StyleVector] = None,
    ) -> MetaControlDecision:
        pub = obs.public_table
        kyoku_key = (pub.round_wind_index, pub.kyoku, pub.honba)
        opp_riichi_cnt = sum(
            1 for s in range(4) if s != obs.seat and pub.riichi_declared[s]
        )

        # Critical event check: bypass dwell-time & hysteresis on round change or new opponent riichi
        critical_event = (
            kyoku_key != self._last_kyoku_key
            or opp_riichi_cnt > self._last_opp_riichi_count
            or obs.own_hand.is_riichi
        )
        self._last_kyoku_key = kyoku_key
        self._last_opp_riichi_count = opp_riichi_cnt

        proposed_regime, proposed_urgency, proposed_reason = self._propose_regime(obs)

        turns_held = pub.turn - self._last_switch_turn
        switched = False
        if proposed_regime != self._current_regime:
            allow_switch = critical_event or (
                turns_held >= self.min_hold_turns
                and (proposed_urgency - self._current_urgency) >= self.hysteresis_margin
            )
            if allow_switch:
                self._current_regime = proposed_regime
                self._current_urgency = proposed_urgency
                self._last_switch_turn = pub.turn
                switched = True
                reason = proposed_reason
            else:
                reason = (
                    f"滞回保护生效：维持 {self._current_regime} "
                    f"(已保持 {max(0, turns_held)} 巡，候选 {proposed_regime} 未达切换阈值)"
                )
        else:
            self._current_urgency = proposed_urgency
            reason = proposed_reason

        base_w, base_c = _REGIME_PROFILES.get(self._current_regime, _REGIME_PROFILES["balanced"])

        # Blend gently with user preference c_user so manual bias remains respected
        if user_weights is not None:
            uw = user_weights.normalized()
            b = self.user_blend
            blended_w = StrategyWeights(
                model_value=(1 - b) * base_w.model_value + b * uw.model_value,
                tile_efficiency=(1 - b) * base_w.tile_efficiency + b * uw.tile_efficiency,
                safety=(1 - b) * base_w.safety + b * uw.safety,
                rank_value=(1 - b) * base_w.rank_value + b * uw.rank_value,
            ).normalized()
        else:
            blended_w = base_w.normalized()

        if user_style is not None:
            b = self.user_blend
            blended_c = StyleVector(
                attack=round((1 - b) * base_c.attack + b * user_style.attack, 3),
                defense=round((1 - b) * base_c.defense + b * user_style.defense, 3),
                speed=round((1 - b) * base_c.speed + b * user_style.speed, 3),
                value=round((1 - b) * base_c.value + b * user_style.value, 3),
                rank=round((1 - b) * base_c.rank + b * user_style.rank, 3),
            )
        else:
            blended_c = base_c

        return MetaControlDecision(
            regime=self._current_regime,
            weights=blended_w,
            style_vector=blended_c,
            switched=switched,
            reason=reason,
        )
