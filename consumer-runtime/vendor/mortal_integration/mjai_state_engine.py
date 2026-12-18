"""Phase C: Unified Offline MJAI Event & State Engine.

Tracks full Mahjong round (kyoku) state from a stream of MJAI events and
maintains the exact per-kyoku event buffer required by Mortal's stateless
full-kyoku-replay `/evaluate` endpoint.

Note on 4P vs 3P support:
  Mortal v3 (mortal3-b40c192 + libriichi PlayerState) is trained and compiled
  for 4-player (yonma) Mahjong (46 actions including chi_low/mid/high, no
  nukidora). This engine detects 3-player games (3 scores / 3 tehais /
  nukidora events) and flags `mortal_compatible = False` with explicit reason.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

TILE34: Tuple[str, ...] = (
    "1m", "2m", "3m", "4m", "5m", "6m", "7m", "8m", "9m",
    "1p", "2p", "3p", "4p", "5p", "6p", "7p", "8p", "9p",
    "1s", "2s", "3s", "4s", "5s", "6s", "7s", "8s", "9s",
    "E", "S", "W", "N", "P", "F", "C",
)
TILE34_INDEX: Dict[str, int] = {t: i for i, t in enumerate(TILE34)}
AKA_TO_BASE: Dict[str, str] = {"5mr": "5m", "5pr": "5p", "5sr": "5s"}
AKA_INDEX: Dict[str, int] = {"5mr": 0, "5pr": 1, "5sr": 2}


def normalize_tile_to_34(tile: str) -> Optional[int]:
    if not tile or tile == "?":
        return None
    base = AKA_TO_BASE.get(tile, tile)
    return TILE34_INDEX.get(base)


def hand_to_tehai34(tiles: Sequence[str]) -> List[int]:
    counts = [0] * 34
    for t in tiles:
        idx = normalize_tile_to_34(t)
        if idx is not None:
            counts[idx] += 1
    return counts


def hand_akas(tiles: Sequence[str]) -> List[bool]:
    return ["5mr" in tiles, "5pr" in tiles, "5sr" in tiles]


@dataclass
class MeldRecord:
    kind: str  # chi | pon | daiminkan | ankan | kakan
    actor: int
    pai: Optional[str] = None
    consumed: List[str] = field(default_factory=list)
    target: Optional[int] = None


@dataclass
class ConsistencyReport:
    ok: bool
    checks: Dict[str, bool] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "checks": dict(self.checks),
            "warnings": list(self.warnings),
            "errors": list(self.errors),
        }


class MJAIEventStateEngine:
    """Offline MJAI event processor and state tracker."""

    def __init__(self, hero_seat: int = 0, is_3p: bool = False) -> None:
        self.hero_seat = hero_seat
        self.is_3p = is_3p
        self.num_players = 3 if is_3p else 4
        self.reset_game(hero_seat=hero_seat, is_3p=is_3p)

    def reset_game(self, hero_seat: Optional[int] = None, is_3p: Optional[bool] = None) -> None:
        if hero_seat is not None:
            self.hero_seat = hero_seat
        if is_3p is not None:
            self.is_3p = is_3p
        self.num_players = 3 if self.is_3p else 4
        self.game_started = False
        self.game_ended = False
        self.start_game_event: Optional[str] = None
        self.total_events_processed = 0
        self.duplicate_events_dropped = 0
        self.kyoku_count = 0
        self._seen_event_ids: set[str] = set()
        self._reset_kyoku_state()

    def _reset_kyoku_state(self) -> None:
        self.kyoku_active = False
        self.kyoku_ended = False
        self.bakaze = "E"
        self.kyoku = 1
        self.honba = 0
        self.kyotaku = 0
        self.oya = 0
        self.scores: List[int] = [25000] * self.num_players
        self.dora_markers: List[str] = []
        self.hands: List[List[str]] = [[] for _ in range(4)]
        self.tsumohai: List[Optional[str]] = [None] * 4
        self.discards: List[List[str]] = [[] for _ in range(4)]
        self.melds: List[List[MeldRecord]] = [[] for _ in range(4)]
        self.riichi_declared: List[bool] = [False] * 4
        self.riichi_accepted: List[bool] = [False] * 4
        self.junme: List[int] = [0] * 4
        self.current_actor: Optional[int] = None
        self.last_event: Optional[Dict[str, Any]] = None
        self.kyoku_events: List[str] = []
        self.end_reason: Optional[str] = None
        self.at_kan_select: bool = False

    # ---- Compatibility ----

    @property
    def mortal_compatible(self) -> bool:
        return not self.is_3p and (0 <= self.hero_seat <= 3)

    @property
    def compatibility_note(self) -> str:
        if self.is_3p:
            return "Mortal v3 (mortal3-b40c192) supports 4-player (yonma) only; 3-player (sanma) is unsupported."
        return "4-player (yonma) supported by Mortal v3."

    # ---- Event Ingestion ----

    def apply_event(
        self,
        event: Union[str, Dict[str, Any]],
        event_id: Optional[str] = None,
    ) -> bool:
        """Apply a single MJAI event. Returns False if dropped as duplicate."""
        if event_id is not None:
            if event_id in self._seen_event_ids:
                self.duplicate_events_dropped += 1
                return False
            self._seen_event_ids.add(event_id)

        if isinstance(event, str):
            raw_str = event.strip()
            ev = json.loads(raw_str)
        elif isinstance(event, dict):
            ev = dict(event)
            raw_str = json.dumps(ev, separators=(",", ":"), ensure_ascii=False)
        else:
            raise TypeError(f"Unsupported event type: {type(event).__name__}")

        ev_type = ev.get("type")
        if not ev_type:
            raise ValueError("MJAI event missing 'type' field")

        # Detect exact consecutive duplicate of state-mutating singleton events
        if (
            event_id is None
            and self.last_event is not None
            and ev == self.last_event
            and ev_type in ("start_game", "start_kyoku", "end_kyoku", "end_game", "reach", "reach_accepted")
        ):
            self.duplicate_events_dropped += 1
            return False

        self._handle_event(ev, raw_str)
        self.last_event = ev
        self.total_events_processed += 1
        return True

    def apply_events(self, events: Iterable[Union[str, Dict[str, Any]]]) -> int:
        applied = 0
        for ev in events:
            if self.apply_event(ev):
                applied += 1
        return applied

    def _remove_tile(self, seat: int, tile: str) -> None:
        hand = self.hands[seat]
        if tile in hand:
            hand.remove(tile)
        elif "?" in hand:
            hand.remove("?")
        elif tile in AKA_TO_BASE and AKA_TO_BASE[tile] in hand:
            hand.remove(AKA_TO_BASE[tile])

    def _handle_event(self, ev: Dict[str, Any], raw_str: str) -> None:
        ev_type = ev["type"]

        if ev_type == "start_game":
            self.game_started = True
            self.game_ended = False
            if "id" in ev and isinstance(ev["id"], int):
                self.hero_seat = ev["id"]
            self.start_game_event = raw_str
            return

        if ev_type == "start_kyoku":
            self._reset_kyoku_state()
            self.kyoku_active = True
            self.kyoku_count += 1
            self.bakaze = str(ev.get("bakaze", "E"))
            self.kyoku = int(ev.get("kyoku", 1))
            self.honba = int(ev.get("honba", 0))
            self.kyotaku = int(ev.get("kyotaku", 0))
            self.oya = int(ev.get("oya", 0))
            scores = list(ev.get("scores", [25000, 25000, 25000, 25000]))
            tehais = ev.get("tehais", [])
            if len(scores) == 3 or len(tehais) == 3:
                self.is_3p = True
                self.num_players = 3
            self.scores = [int(s) for s in scores]
            dora = ev.get("dora_marker")
            if dora:
                self.dora_markers = [str(dora)]
            for s_idx, hand in enumerate(tehais[:4]):
                self.hands[s_idx] = list(hand)
            self.kyoku_events.append(raw_str)
            return

        if ev_type in ("nukidora", "kita", "nuki"):
            self.is_3p = True
            self.num_players = 3

        # Append all in-kyoku events to replay buffer
        if self.kyoku_active:
            self.kyoku_events.append(raw_str)

        if ev_type == "tsumo":
            actor = int(ev["actor"])
            pai = str(ev["pai"])
            self.current_actor = actor
            self.hands[actor].append(pai)
            self.tsumohai[actor] = pai
            self.junme[actor] += 1
            self.at_kan_select = False

        elif ev_type == "dahai":
            actor = int(ev["actor"])
            pai = str(ev["pai"])
            self.current_actor = actor
            self._remove_tile(actor, pai)
            self.discards[actor].append(pai)
            self.tsumohai[actor] = None
            self.at_kan_select = False

        elif ev_type in ("chi", "pon", "daiminkan"):
            actor = int(ev["actor"])
            pai = str(ev["pai"])
            consumed = [str(c) for c in ev.get("consumed", [])]
            target = ev.get("target")
            self.current_actor = actor
            for c in consumed:
                self._remove_tile(actor, c)
            self.melds[actor].append(
                MeldRecord(kind=ev_type, actor=actor, pai=pai, consumed=consumed, target=target)
            )
            self.tsumohai[actor] = None

        elif ev_type == "ankan":
            actor = int(ev["actor"])
            consumed = [str(c) for c in ev.get("consumed", [])]
            self.current_actor = actor
            for c in consumed:
                self._remove_tile(actor, c)
            self.melds[actor].append(
                MeldRecord(kind="ankan", actor=actor, consumed=consumed)
            )
            self.tsumohai[actor] = None

        elif ev_type == "kakan":
            actor = int(ev["actor"])
            pai = str(ev["pai"])
            consumed = [str(c) for c in ev.get("consumed", [])]
            self.current_actor = actor
            self._remove_tile(actor, pai)
            # Upgrade existing pon meld if present, else append
            upgraded = False
            base_pai = AKA_TO_BASE.get(pai, pai)
            for m in self.melds[actor]:
                if m.kind == "pon" and m.pai and AKA_TO_BASE.get(m.pai, m.pai) == base_pai:
                    m.kind = "kakan"
                    m.consumed.append(pai)
                    upgraded = True
                    break
            if not upgraded:
                self.melds[actor].append(
                    MeldRecord(kind="kakan", actor=actor, pai=pai, consumed=consumed)
                )
            self.tsumohai[actor] = None

        elif ev_type in ("nukidora", "kita", "nuki"):
            actor = int(ev.get("actor", self.hero_seat))
            pai = str(ev.get("pai", "N"))
            self.current_actor = actor
            if 0 <= actor < 4:
                self._remove_tile(actor, pai)
                self.tsumohai[actor] = None
            self.at_kan_select = False

        elif ev_type == "reach":
            actor = int(ev["actor"])
            self.riichi_declared[actor] = True

        elif ev_type == "reach_accepted":
            actor = int(ev["actor"])
            self.riichi_accepted[actor] = True
            self.kyotaku += 1
            if 0 <= actor < len(self.scores):
                self.scores[actor] -= 1000

        elif ev_type == "dora":
            marker = str(ev["dora_marker"])
            self.dora_markers.append(marker)

        elif ev_type in ("hora", "ryukyoku"):
            self.end_reason = ev_type
            deltas = ev.get("deltas")
            if isinstance(deltas, list):
                for i, d in enumerate(deltas[: len(self.scores)]):
                    self.scores[i] += int(d)

        elif ev_type == "end_kyoku":
            self.kyoku_active = False
            self.kyoku_ended = True

        elif ev_type == "end_game":
            self.kyoku_active = False
            self.game_ended = True

    # ---- Mortal Payload & Decision Timing ----

    def get_mortal_events(self) -> List[str]:
        """Return exact event list for Mortal `/evaluate` (full-kyoku replay)."""
        events: List[str] = []
        if self.start_game_event is not None:
            events.append(self.start_game_event)
        else:
            events.append(json.dumps({"type": "start_game"}))
        events.extend(self.kyoku_events)
        return events

    def should_query_engine(self, event: Optional[Dict[str, Any]] = None, *, allow_3p: bool = False) -> bool:
        """Whether hero may need a decision after this event for 4P or 3P engines."""
        ev = event if event is not None else self.last_event
        if not ev or not self.kyoku_active:
            return False
        if not allow_3p and not self.mortal_compatible:
            return False
        if not (0 <= self.hero_seat < (3 if self.is_3p else 4)):
            return False
        ev_type = ev.get("type")
        actor = ev.get("actor")
        if ev_type == "tsumo" and actor == self.hero_seat:
            return True
        if ev_type in ("chi", "pon", "nukidora", "kita", "nuki") and actor == self.hero_seat:
            return True
        if ev_type == "dahai" and actor != self.hero_seat:
            return True
        if ev_type == "kakan" and actor != self.hero_seat:
            return True
        return False

    def should_query_mortal(self, event: Optional[Dict[str, Any]] = None) -> bool:
        """Whether hero may need a decision after this event."""
        return self.should_query_engine(event, allow_3p=False)

    # ---- State Sync & Consistency ----

    @staticmethod
    def _evaluate_consistency(
        hero_hand: Sequence[str],
        meld_count: int,
        kyoku_active: bool,
        mortal_compatible: bool,
        compatibility_note: str,
        mortal_self_view: Optional[Dict[str, Any]] = None,
    ) -> ConsistencyReport:
        checks: Dict[str, bool] = {}
        warnings: List[str] = []
        errors: List[str] = []

        known_tiles = [t for t in hero_hand if t != "?"]
        expected_total = len(hero_hand) + 3 * meld_count
        checks["hand_tile_count_valid"] = expected_total in (13, 14) if kyoku_active else True
        if not checks["hand_tile_count_valid"]:
            errors.append(
                f"Hero tile count + 3*melds = {expected_total} (hand={len(hero_hand)}, melds={meld_count})"
            )

        checks["mortal_4p_compatible"] = mortal_compatible
        if not mortal_compatible:
            warnings.append(compatibility_note)

        if mortal_self_view and "tehai34" in mortal_self_view and known_tiles:
            local_34 = hand_to_tehai34(known_tiles)
            remote_34 = list(mortal_self_view["tehai34"])
            checks["tehai34_matches_mortal"] = local_34 == remote_34
            if not checks["tehai34_matches_mortal"]:
                errors.append("Local hero tehai34 differs from Mortal self_view.tehai34")

            if "akas_in_hand" in mortal_self_view:
                local_akas = hand_akas(known_tiles)
                remote_akas = [bool(x) for x in mortal_self_view["akas_in_hand"]]
                checks["akas_match_mortal"] = local_akas == remote_akas
                if not checks["akas_match_mortal"]:
                    warnings.append(f"Local akas {local_akas} != Mortal akas {remote_akas}")

        ok = len(errors) == 0 and all(checks.values())
        return ConsistencyReport(ok=ok, checks=checks, warnings=warnings, errors=errors)

    def check_consistency(
        self, mortal_self_view: Optional[Dict[str, Any]] = None
    ) -> ConsistencyReport:
        return self._evaluate_consistency(
            hero_hand=self.hands[self.hero_seat],
            meld_count=len(self.melds[self.hero_seat]),
            kyoku_active=self.kyoku_active,
            mortal_compatible=self.mortal_compatible,
            compatibility_note=self.compatibility_note,
            mortal_self_view=mortal_self_view,
        )

    @classmethod
    def check_snapshot_consistency(
        cls,
        snapshot: Dict[str, Any],
        mortal_self_view: Optional[Dict[str, Any]] = None,
    ) -> ConsistencyReport:
        return cls._evaluate_consistency(
            hero_hand=list(snapshot.get("hero_hand") or []),
            meld_count=len(snapshot.get("hero_melds") or []),
            kyoku_active=bool(snapshot.get("kyoku_active", False)),
            mortal_compatible=bool(snapshot.get("mortal_compatible", True)),
            compatibility_note=str(snapshot.get("compatibility_note", "")),
            mortal_self_view=mortal_self_view,
        )

    def get_snapshot(self) -> Dict[str, Any]:
        hero_hand = list(self.hands[self.hero_seat])
        return {
            "hero_seat": self.hero_seat,
            "is_3p": self.is_3p,
            "mortal_compatible": self.mortal_compatible,
            "compatibility_note": self.compatibility_note,
            "bakaze": self.bakaze,
            "kyoku": self.kyoku,
            "honba": self.honba,
            "kyotaku": self.kyotaku,
            "oya": self.oya,
            "scores": list(self.scores),
            "dora_markers": list(self.dora_markers),
            "hero_hand": hero_hand,
            "hero_tsumohai": self.tsumohai[self.hero_seat],
            "hero_melds": [
                {"kind": m.kind, "pai": m.pai, "consumed": m.consumed}
                for m in self.melds[self.hero_seat]
            ],
            "hero_riichi": self.riichi_accepted[self.hero_seat],
            "hero_junme": self.junme[self.hero_seat],
            "hands_count": [len(h) for h in self.hands],
            "discards": [list(d) for d in self.discards],
            "discards_count": [len(d) for d in self.discards],
            "melds": [
                [
                    {
                        "kind": m.kind,
                        "pai": m.pai,
                        "consumed": list(m.consumed),
                        "target": m.target,
                    }
                    for m in mlist
                ]
                for mlist in self.melds
            ],
            "kyoku_active": self.kyoku_active,
            "kyoku_events_count": len(self.kyoku_events),
            "total_events_processed": self.total_events_processed,
            "duplicate_events_dropped": self.duplicate_events_dropped,
            "last_event_type": self.last_event.get("type") if self.last_event else None,
            "last_event": dict(self.last_event) if self.last_event else None,
        }


def load_mjai_jsonl(path: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s:
                events.append(json.loads(s))
    return events
