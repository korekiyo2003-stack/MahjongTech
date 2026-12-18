"""Event-sourced unified GameStateStore (L1 Perception & State)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

from core.events.mjai import MjaiEvent, parse_mjai_event
from core.observation.models import MeldView, PublicTableView
from core.rules.tiles import mjai_to_tile34

WIND_MAP = {"E": 0, "S": 1, "W": 2, "N": 3}


@dataclass
class GameStateStore:
    """Reconstructs and tracks complete public + own-hand state from MJAI event streams."""

    game_id: str = "local-sim"
    self_seat: int = 0
    state_version: int = 0
    round_wind: str = "E"
    kyoku: int = 1
    honba: int = 0
    kyotaku: int = 0
    oya: int = 0
    turn: int = 0
    remaining_wall: int = 70
    scores: List[int] = field(default_factory=lambda: [25000, 25000, 25000, 25000])
    dora_indicators: List[str] = field(default_factory=list)
    hands: List[List[str]] = field(default_factory=lambda: [[], [], [], []])
    drawn_tile: Optional[str] = None
    discards: List[List[str]] = field(default_factory=lambda: [[], [], [], []])
    tsumogiri_flags: List[List[bool]] = field(default_factory=lambda: [[], [], [], []])
    melds: List[List[MeldView]] = field(default_factory=lambda: [[], [], [], []])
    riichi_declared: List[bool] = field(default_factory=lambda: [False, False, False, False])
    genbutsu_by_seat: Dict[int, Set[int]] = field(
        default_factory=lambda: {0: set(), 1: set(), 2: set(), 3: set()}
    )
    last_discard: Optional[str] = None
    last_actor: Optional[int] = None
    event_history: List[MjaiEvent] = field(default_factory=list)

    def reset(self, game_id: Optional[str] = None, self_seat: int = 0) -> None:
        if game_id is not None:
            self.game_id = game_id
        self.self_seat = self_seat
        self.state_version = 0
        self.round_wind = "E"
        self.kyoku = 1
        self.honba = 0
        self.kyotaku = 0
        self.oya = 0
        self.turn = 0
        self.remaining_wall = 70
        self.scores = [25000, 25000, 25000, 25000]
        self.dora_indicators = []
        self.hands = [[], [], [], []]
        self.drawn_tile = None
        self.discards = [[], [], [], []]
        self.tsumogiri_flags = [[], [], [], []]
        self.melds = [[], [], [], []]
        self.riichi_declared = [False, False, False, False]
        self.genbutsu_by_seat = {0: set(), 1: set(), 2: set(), 3: set()}
        self.last_discard = None
        self.last_actor = None
        self.event_history.clear()

    def apply_event(self, raw_event: str | Dict | MjaiEvent) -> MjaiEvent:
        ev = raw_event if isinstance(raw_event, MjaiEvent) else parse_mjai_event(raw_event)
        self.event_history.append(ev)
        self.state_version += 1

        etype = ev.type
        if etype == "start_game":
            self.scores = [25000, 25000, 25000, 25000]
        elif etype == "start_kyoku":
            self.round_wind = ev.bakaze or "E"
            self.kyoku = int(ev.kyoku or 1)
            self.honba = int(ev.honba or 0)
            self.kyotaku = int(ev.kyotaku or 0)
            self.oya = int(ev.oya or 0)
            if ev.scores:
                self.scores = list(ev.scores)
            self.dora_indicators = [ev.dora_marker] if ev.dora_marker else []
            self.discards = [[], [], [], []]
            self.tsumogiri_flags = [[], [], [], []]
            self.melds = [[], [], [], []]
            self.riichi_declared = [False, False, False, False]
            self.genbutsu_by_seat = {0: set(), 1: set(), 2: set(), 3: set()}
            self.turn = 0
            self.remaining_wall = 70
            self.drawn_tile = None
            self.last_discard = None
            self.last_actor = None
            if ev.tehais:
                self.hands = [list(h) for h in ev.tehais]
            else:
                self.hands = [[], [], [], []]
        elif etype == "tsumo" and ev.actor is not None:
            self.remaining_wall = max(0, self.remaining_wall - 1)
            if ev.actor == self.oya:
                self.turn += 1
            if ev.pai and ev.pai != "?":
                self.hands[ev.actor].append(ev.pai)
                if ev.actor == self.self_seat:
                    self.drawn_tile = ev.pai
        elif etype == "dahai" and ev.actor is not None and ev.pai:
            seat = ev.actor
            self.discards[seat].append(ev.pai)
            self.tsumogiri_flags[seat].append(bool(ev.tsumogiri))
            self.last_discard = ev.pai
            self.last_actor = seat
            t34 = mjai_to_tile34(ev.pai)
            # Own discard is always genbutsu against self; any discard after riichi is genbutsu against riichi players
            self.genbutsu_by_seat[seat].add(t34)
            for other in range(4):
                if self.riichi_declared[other]:
                    self.genbutsu_by_seat[other].add(t34)
            if ev.pai in self.hands[seat]:
                self.hands[seat].remove(ev.pai)
            if seat == self.self_seat:
                self.drawn_tile = None
        elif etype in ("chi", "pon", "daiminkan", "ankan", "kakan") and ev.actor is not None:
            seat = ev.actor
            tiles = list(ev.consumed)
            if ev.pai:
                tiles.append(ev.pai)
            self.melds[seat].append(
                MeldView(
                    type=etype,
                    tiles=tiles,
                    called_tile=ev.pai,
                    from_seat=ev.target,
                )
            )
            for c_tile in ev.consumed:
                if c_tile in self.hands[seat]:
                    self.hands[seat].remove(c_tile)
            if etype == "kakan" and ev.pai and ev.pai in self.hands[seat]:
                self.hands[seat].remove(ev.pai)
        elif etype == "reach" and ev.actor is not None:
            self.riichi_declared[ev.actor] = True
        elif etype == "reach_accepted" and ev.actor is not None:
            self.riichi_declared[ev.actor] = True
            self.kyotaku += 1
            if 0 <= ev.actor < 4:
                self.scores[ev.actor] -= 1000
        elif etype == "dora" and ev.dora_marker:
            self.dora_indicators.append(ev.dora_marker)
        elif etype in ("hora", "ryukyoku") and ev.deltas:
            for i in range(min(4, len(ev.deltas))):
                self.scores[i] += int(ev.deltas[i])

        return ev

    def to_public_table_view(self) -> PublicTableView:
        return PublicTableView(
            round_wind=self.round_wind,
            round_wind_index=WIND_MAP.get(self.round_wind, 0),
            kyoku=self.kyoku,
            honba=self.honba,
            kyotaku=self.kyotaku,
            oya=self.oya,
            turn=max(1, self.turn),
            remaining_wall=self.remaining_wall,
            scores=list(self.scores),
            dora_indicators=list(self.dora_indicators),
            discards=[list(r) for r in self.discards],
            tsumogiri_flags=[list(f) for f in self.tsumogiri_flags],
            melds=[[m.model_copy() for m in seat_melds] for seat_melds in self.melds],
            riichi_declared=list(self.riichi_declared),
            last_discard=self.last_discard,
            last_actor=self.last_actor,
            state_version=self.state_version,
        )
