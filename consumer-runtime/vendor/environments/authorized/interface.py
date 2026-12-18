"""P8 — Reserved Authorized Environment Adapter Interface.

Design & Compliance Guarantees (Chapter 02 & 11 P8):
  1. Real-time online assistance & auto-play are DISABLED BY DEFAULT.
  2. Activation requires an explicit AuthorizationContract granting permitted capabilities.
  3. Strictly isolated from 1728729701's local skin proxy, certificates, and credentials.
  4. Never exposes or reads non-public opponent hands (oracle_state is unconditionally stripped).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import FrozenSet, Optional

from core.events.mjai import UnifiedAction
from core.observation.models import UnifiedObservation


class AuthorizationRequiredError(PermissionError):
    """Raised when an unauthorized operation is attempted on an external environment."""


@dataclass(frozen=True)
class AuthorizationContract:
    platform_name: str
    authorization_id: str
    allowed_modes: FrozenSet[str] = field(default_factory=lambda: frozenset({"observer"}))
    allow_real_time_advice: bool = False
    allow_auto_execution: bool = False
    share_proxy_or_certs: bool = False  # MUST remain False

    def validate_isolation(self) -> None:
        if self.share_proxy_or_certs:
            raise AuthorizationRequiredError(
                "Isolation violation: authorized adapter cannot share proxy/certificates/credentials."
            )


class AuthorizedEnvironmentAdapter:
    """Reserved P8 interface for explicitly authorized external platforms or tournament arenas."""

    ENABLED_BY_DEFAULT: bool = False

    def __init__(self, contract: Optional[AuthorizationContract] = None) -> None:
        self._contract = contract
        if self._contract is not None:
            self._contract.validate_isolation()

    @property
    def is_authorized(self) -> bool:
        return self._contract is not None and bool(self._contract.authorization_id)

    def assert_mode_allowed(self, mode: str) -> None:
        if not self.is_authorized or self._contract is None:
            raise AuthorizationRequiredError(
                f"Mode '{mode}' blocked: AuthorizedEnvironmentAdapter is disabled by default "
                "and requires an explicit AuthorizationContract."
            )
        if mode not in self._contract.allowed_modes:
            raise AuthorizationRequiredError(
                f"Mode '{mode}' is not permitted by contract '{self._contract.authorization_id}'."
            )
        if mode == "advisor" and not self._contract.allow_real_time_advice:
            raise AuthorizationRequiredError("Real-time advice is disabled in this contract.")
        if mode == "auto_agent" and not self._contract.allow_auto_execution:
            raise AuthorizationRequiredError("Auto-execution is disabled in this contract.")

    def sanitize_observation(self, obs: UnifiedObservation) -> UnifiedObservation:
        """Unconditionally strip any oracle/hidden state before returning."""
        return obs.strip_oracle().model_copy(update={"source_env": "authorized"})

    def submit_action(self, action: UnifiedAction, mode: str) -> None:
        self.assert_mode_allowed(mode)
        if mode != "auto_agent":
            raise AuthorizationRequiredError(
                f"Action submission requires 'auto_agent' mode (current='{mode}')."
            )
        raise NotImplementedError(
            "Platform-specific transport is intentionally reserved for P8 authorized integration."
        )
