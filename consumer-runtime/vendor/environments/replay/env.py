"""Replay Lab environment for stepping through historical MJAI logs (Chapter 02 & 04).

Allows replaying finished matches, inspecting exact board states at every decision point,
comparing actual historical player actions against AI model recommendations, and
computing counterfactual agreement / rank metrics.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.events.mjai import MjaiEvent, UnifiedAction, parse_mjai_event
from core.observation.adapter import ObservationAdapter
from core.observation.models import UnifiedObservation
from core.state_store.store import GameStateStore


@dataclass
class ReplayDecisionFrame:
    step_index: int
    event_index: int
    seat: int
    observation: UnifiedObservation
    actual_action: UnifiedAction
    event: MjaiEvent


class ReplayEnvironment:
    """Steps through a finished MJAI JSONL replay log for Replay Lab analysis."""

    def __init__(
        self,
        events: List[MjaiEvent],
        game_id: str = "replay-session",
        perspective_seat: int = 0,
        allow_oracle: bool = False,
    ) -> None:
        self.events = events
        self.game_id = game_id
        self.perspective_seat = perspective_seat
        self.allow_oracle = allow_oracle
        self._store = GameStateStore(game_id=game_id, self_seat=perspective_seat)
        self._adapter = ObservationAdapter()
        self._frames: List[ReplayDecisionFrame] = []
        self._cursor: int = 0
        self._build_index()

    @classmethod
    def from_jsonl_file(
        cls,
        path: str | Path,
        perspective_seat: int = 0,
        allow_oracle: bool = False,
    ) -> "ReplayEnvironment":
        p = Path(path)
        events: List[MjaiEvent] = []
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            events.append(parse_mjai_event(line))
        return cls(
            events=events,
            game_id=p.stem,
            perspective_seat=perspective_seat,
            allow_oracle=allow_oracle,
        )

    @classmethod
    def from_event_dicts(
        cls,
        event_dicts: List[Dict[str, Any]],
        game_id: str = "replay-memory",
        perspective_seat: int = 0,
        allow_oracle: bool = False,
    ) -> "ReplayEnvironment":
        events = [parse_mjai_event(d) for d in event_dicts]
        return cls(
            events=events,
            game_id=game_id,
            perspective_seat=perspective_seat,
            allow_oracle=allow_oracle,
        )

    def _build_index(self) -> None:
        self._store.reset(game_id=self.game_id, self_seat=self.perspective_seat)
        self._frames.clear()
        step_idx = 0

        for ev_idx, ev in enumerate(self.events):
            # Capture decision point right BEFORE actor performs dahai / reach / chi / pon / kan / hora
            if ev.actor == self.perspective_seat and ev.type in (
                "dahai", "reach", "chi", "pon", "ankan", "kakan", "daiminkan", "hora"
            ):
                own_tiles = [t for t in self._store.hands[self.perspective_seat] if t != "?"]
                # Synthesize legal discard / action space for replay comparison
                legal: List[UnifiedAction] = []
                if ev.type == "dahai":
                    seen = set()
                    for idx, t in enumerate(own_tiles):
                        if t not in seen:
                            seen.add(t)
                            legal.append(UnifiedAction(type="discard", tile=t, actor=self.perspective_seat, raw_action_id=idx))
                    actual = UnifiedAction(
                        type="discard",
                        tile=ev.pai,
                        actor=self.perspective_seat,
                        tsumogiri=ev.tsumogiri,
                    )
                    if actual.tile and actual.tile not in seen:
                        legal.append(actual)
                elif ev.type == "reach":
                    actual = UnifiedAction(type="riichi", actor=self.perspective_seat)
                    legal = [actual, UnifiedAction(type="pass", actor=self.perspective_seat)]
                elif ev.type in ("chi", "pon", "ankan", "kakan", "daiminkan"):
                    actual = UnifiedAction(
                        type=ev.type,  # type: ignore[arg-type]
                        tile=ev.pai,
                        consume_tiles=list(ev.consumed),
                        actor=self.perspective_seat,
                        target=ev.target,
                    )
                    legal = [actual, UnifiedAction(type="pass", actor=self.perspective_seat)]
                else:
                    win_kind = "tsumo" if ev.target == self.perspective_seat else "ron"
                    actual = UnifiedAction(type=win_kind, tile=ev.pai, actor=self.perspective_seat, target=ev.target)
                    legal = [actual, UnifiedAction(type="pass", actor=self.perspective_seat)]

                oracle_hands = [list(h) for h in self._store.hands] if self.allow_oracle else None
                obs = self._adapter.build_from_store(
                    store=self._store,
                    seat=self.perspective_seat,
                    legal_actions=legal,
                    source_env="replay",
                    allow_oracle=self.allow_oracle,
                    oracle_hands=oracle_hands,
                )
                self._frames.append(
                    ReplayDecisionFrame(
                        step_index=step_idx,
                        event_index=ev_idx,
                        seat=self.perspective_seat,
                        observation=obs,
                        actual_action=actual,
                        event=ev,
                    )
                )
                step_idx += 1

            self._store.apply_event(ev)

    @property
    def total_decisions(self) -> int:
        return len(self._frames)

    def get_frame(self, step_index: int) -> Optional[ReplayDecisionFrame]:
        if 0 <= step_index < len(self._frames):
            self._cursor = step_index
            return self._frames[step_index]
        return None

    def next_frame(self) -> Optional[ReplayDecisionFrame]:
        if self._cursor < len(self._frames):
            frame = self._frames[self._cursor]
            self._cursor += 1
            return frame
        return None

    def reset_cursor(self) -> None:
        self._cursor = 0

    def final_scores(self) -> List[int]:
        return list(self._store.scores)
