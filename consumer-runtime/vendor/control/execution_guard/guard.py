"""Execution Guard & Safety Protection (L3 Control, Experiment E12).

Enforces:
  1. Operating mode execution permissions across all 6 modes:
     observer | advisor | manual_control | auto_agent | training | replay_lab
  2. Emergency Stop (Kill Switch) halting all execution immediately.
  3. Unverified / training-stage model restriction outside local simulator.
  4. State-version freshness and ActionValidator verification before execution.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from core.action_validator.validator import ActionValidator, ValidationResult
from core.events.mjai import UnifiedAction
from core.observation.models import UnifiedObservation
from sdk.schemas.decision import OperatingMode


@dataclass(frozen=True)
class GuardVerdict:
    allowed_to_execute: bool
    safe_action: Optional[UnifiedAction]
    validation: Optional[ValidationResult]
    blocked_reason: Optional[str] = None
    emergency_stopped: bool = False


class ExecutionGuard:
    """Strict execution safety gate sitting between L3 Decision and L0/L4 Execution."""

    def __init__(self, validator: Optional[ActionValidator] = None) -> None:
        self.validator = validator or ActionValidator()
        self._emergency_stop: bool = False
        self._stop_reason: str = ""
        self._blocked_count: int = 0
        self._executed_count: int = 0

    @property
    def is_stopped(self) -> bool:
        return self._emergency_stop

    @property
    def stats(self) -> dict:
        return {
            "emergency_stopped": self._emergency_stop,
            "stop_reason": self._stop_reason,
            "executed_count": self._executed_count,
            "blocked_count": self._blocked_count,
        }

    def trigger_emergency_stop(self, reason: str = "manual_kill_switch") -> None:
        self._emergency_stop = True
        self._stop_reason = reason

    def clear_emergency_stop(self) -> None:
        self._emergency_stop = False
        self._stop_reason = ""

    def check_execution(
        self,
        mode: OperatingMode,
        obs: UnifiedObservation,
        proposed_action: Optional[UnifiedAction],
        expected_state_version: Optional[int] = None,
        model_stage: str = "accepted",  # accepted | staging | training
        authorized_live: bool = False,
    ) -> GuardVerdict:
        # 1. Kill switch always wins
        if self._emergency_stop:
            self._blocked_count += 1
            return GuardVerdict(
                allowed_to_execute=False,
                safe_action=None,
                validation=None,
                blocked_reason=f"emergency_stop_active:{self._stop_reason}",
                emergency_stopped=True,
            )

        # 2. Mode permission gate: only auto_agent or training may auto-execute actions
        if mode not in ("auto_agent", "training"):
            self._blocked_count += 1
            return GuardVerdict(
                allowed_to_execute=False,
                safe_action=None,
                validation=None,
                blocked_reason=f"execution_disabled_in_mode:{mode}",
            )

        # 3. External / authorized environment safety gate
        if obs.source_env == "authorized":
            if not authorized_live:
                self._blocked_count += 1
                return GuardVerdict(
                    allowed_to_execute=False,
                    safe_action=None,
                    validation=None,
                    blocked_reason="authorized_live_execution_disabled_by_default",
                )
            if model_stage != "accepted":
                self._blocked_count += 1
                return GuardVerdict(
                    allowed_to_execute=False,
                    safe_action=None,
                    validation=None,
                    blocked_reason=f"unverified_model_blocked_on_live:{model_stage}",
                )

        # 4. State freshness & action legality validation
        val = self.validator.validate(
            candidate=proposed_action,
            obs=obs,
            expected_state_version=expected_state_version,
        )
        if val.stale:
            self._blocked_count += 1
            return GuardVerdict(
                allowed_to_execute=False,
                safe_action=None,
                validation=val,
                blocked_reason=val.reason,
            )

        self._executed_count += 1
        return GuardVerdict(
            allowed_to_execute=True,
            safe_action=val.action,
            validation=val,
            blocked_reason=None if val.valid else f"fallback_applied:{val.reason}",
        )
