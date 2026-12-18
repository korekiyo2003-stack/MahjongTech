"""Strict information-boundary Observation data models (Chapter 02 & 03).

Enforces architectural separation between:
  1. OwnHandView        : Direct observation of self hand.
  2. PublicTableView    : Public discards, melds, riichi declarations, dora, scores.
  3. OpponentBeliefView : Probabilistic estimates of hidden hands/tenpai (never leaked).
  4. OracleStateView    : Complete hidden state — STRICTLY restricted to local simulator
                          and finished replays for training labels / Oracle benchmarks.
"""

from __future__ import annotations

import time
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from core.events.mjai import UnifiedAction


class MeldView(BaseModel):
    type: str
    tiles: List[str] = Field(default_factory=list)
    called_tile: Optional[str] = None
    from_seat: Optional[int] = None


class OwnHandView(BaseModel):
    seat: int
    tiles: List[str] = Field(default_factory=list)
    drawn_tile: Optional[str] = None
    melds: List[MeldView] = Field(default_factory=list)
    is_riichi: bool = False
    is_tenpai: bool = False
    shanten: int = 8
    waits: List[str] = Field(default_factory=list)
    potential_yaku: List[str] = Field(default_factory=list)
    dora_count: int = 0
    estimated_han: float = 0.0
    expected_win_points: int = 0


class PublicTableView(BaseModel):
    round_wind: str = "E"  # "E" | "S" | "W" | "N"
    round_wind_index: int = 0
    kyoku: int = 1         # 1..4
    honba: int = 0
    kyotaku: int = 0       # riichi sticks on table
    oya: int = 0
    turn: int = 0
    remaining_wall: int = 70
    scores: List[int] = Field(default_factory=lambda: [25000, 25000, 25000, 25000])
    dora_indicators: List[str] = Field(default_factory=list)
    discards: List[List[str]] = Field(default_factory=lambda: [[], [], [], []])
    tsumogiri_flags: List[List[bool]] = Field(default_factory=lambda: [[], [], [], []])
    melds: List[List[MeldView]] = Field(default_factory=lambda: [[], [], [], []])
    riichi_declared: List[bool] = Field(default_factory=lambda: [False, False, False, False])
    last_discard: Optional[str] = None
    last_actor: Optional[int] = None
    state_version: int = 0


class OpponentBeliefView(BaseModel):
    """Probabilistic estimates of opponents' hidden state from public signals only."""

    tenpai_probs: Dict[int, float] = Field(default_factory=dict)
    danger_by_tile: Dict[str, float] = Field(default_factory=dict)
    danger_reasons: Dict[str, str] = Field(default_factory=dict)
    opponent_aggression: Dict[int, float] = Field(default_factory=dict)
    source: str = "public_bayesian_heuristic"


class OracleStateView(BaseModel):
    """Complete hidden state ONLY for local simulator training labels / finished replay Oracle."""

    all_hands: List[List[str]] = Field(default_factory=list)
    wall_remaining_tiles: List[str] = Field(default_factory=list)
    authorized_for_training_only: bool = True


class UnifiedObservation(BaseModel):
    """Canonical L1 Observation consumed by L2 Intelligence, L3 Control, L4 UI, and SDK."""

    game_id: str = "local-sim"
    source_env: Literal["riichienv", "replay", "authorized"] = "riichienv"
    seat: int
    own_hand: OwnHandView
    public_table: PublicTableView
    opponent_belief: OpponentBeliefView = Field(default_factory=OpponentBeliefView)
    oracle_state: Optional[OracleStateView] = None
    legal_actions: List[UnifiedAction] = Field(default_factory=list)
    visible_counts34: List[int] = Field(default_factory=lambda: [0] * 34)
    timestamp_ms: int = Field(default_factory=lambda: int(time.time() * 1000))

    def strip_oracle(self) -> "UnifiedObservation":
        """Return a copy guaranteed to contain zero hidden opponent information."""
        if self.oracle_state is None:
            return self
        return self.model_copy(update={"oracle_state": None})
