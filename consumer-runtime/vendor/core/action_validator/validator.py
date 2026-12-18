"""Action Validator (L3 Control / Core safety boundary).

Validates candidate actions against:
  1. Complete legal action space (Discard, Chi, Pon, Ankan, Kakan, Daiminkan, Riichi, Pass, Ron, Tsumo).
  2. State version freshness (stale-state protection).
  3. Safe fallback selection when an upstream model proposes an illegal or stale action.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

from core.events.mjai import UnifiedAction
from core.observation.models import UnifiedObservation


@dataclass(frozen=True)
class ValidationResult:
    valid: bool
    stale: bool
    action: UnifiedAction
    fallback_used: bool = False
    reason: str = "ok"


class ActionValidator:
    """Strict legal-action and state-freshness validator."""

    def is_legal(self, candidate: UnifiedAction, legal_actions: Sequence[UnifiedAction]) -> bool:
        target_key = candidate.key()
        for act in legal_actions:
            if act.key() == target_key:
                return True
            # Also match discards where red-five nuance is normalized or raw_action_id matches
            if candidate.raw_action_id is not None and act.raw_action_id == candidate.raw_action_id:
                return True
        return False

    def match_legal_action(
        self, candidate: UnifiedAction, legal_actions: Sequence[UnifiedAction]
    ) -> Optional[UnifiedAction]:
        target_key = candidate.key()
        for act in legal_actions:
            if act.key() == target_key:
                return act
        if candidate.raw_action_id is not None:
            for act in legal_actions:
                if act.raw_action_id == candidate.raw_action_id:
                    return act
        # Secondary match for discard on same tile string
        if candidate.type == "discard" and candidate.tile:
            for act in legal_actions:
                if act.type == "discard" and act.tile == candidate.tile:
                    return act
        return None

    def select_safe_fallback(self, obs: UnifiedObservation) -> UnifiedAction:
        legal = obs.legal_actions
        if not legal:
            return UnifiedAction(type="pass", actor=obs.seat)
        # Never miss a winning hand on fallback
        for act in legal:
            if act.type in ("tsumo", "ron"):
                return act
        # On call opportunity, Pass is the safest default
        for act in legal:
            if act.type == "pass":
                return act
        # On discard turn, pick the legal discard with lowest estimated deal-in risk
        discards = [a for a in legal if a.type == "discard" and a.tile]
        if discards:
            danger = obs.opponent_belief.danger_by_tile
            return min(discards, key=lambda a: danger.get(a.tile or "", 0.5))
        return legal[0]

    def validate(
        self,
        candidate: Optional[UnifiedAction],
        obs: UnifiedObservation,
        expected_state_version: Optional[int] = None,
    ) -> ValidationResult:
        current_ver = obs.public_table.state_version
        stale = (
            expected_state_version is not None
            and expected_state_version != current_ver
        )
        if stale:
            fallback = self.select_safe_fallback(obs)
            return ValidationResult(
                valid=False,
                stale=True,
                action=fallback,
                fallback_used=True,
                reason=f"stale_state: expected={expected_state_version} actual={current_ver}",
            )

        if candidate is None:
            fallback = self.select_safe_fallback(obs)
            return ValidationResult(
                valid=False,
                stale=False,
                action=fallback,
                fallback_used=True,
                reason="missing_candidate_action",
            )

        matched = self.match_legal_action(candidate, obs.legal_actions)
        if matched is not None:
            return ValidationResult(
                valid=True,
                stale=False,
                action=matched,
                fallback_used=False,
                reason="ok",
            )

        fallback = self.select_safe_fallback(obs)
        return ValidationResult(
            valid=False,
            stale=False,
            action=fallback,
            fallback_used=True,
            reason=f"illegal_action:{candidate.key()}",
        )
