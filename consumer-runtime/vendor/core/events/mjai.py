"""Standard MJAI event protocol models and JSONL serialization helpers."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

MjaiEventType = Literal[
    "start_game",
    "start_kyoku",
    "tsumo",
    "dahai",
    "chi",
    "pon",
    "daiminkan",
    "ankan",
    "kakan",
    "reach",
    "reach_accepted",
    "dora",
    "hora",
    "ryukyoku",
    "end_kyoku",
    "end_game",
    "none",
]

ActionKind = Literal[
    "discard",
    "chi",
    "pon",
    "ankan",
    "kakan",
    "daiminkan",
    "riichi",
    "pass",
    "ron",
    "tsumo",
    "kyushu_kyuhai",
]


class MjaiEvent(BaseModel):
    """Unified MJAI event container preserving arbitrary protocol fields."""

    model_config = ConfigDict(extra="allow")

    type: str
    actor: Optional[int] = None
    target: Optional[int] = None
    pai: Optional[str] = None
    consumed: List[str] = Field(default_factory=list)
    tsumogiri: Optional[bool] = None
    bakaze: Optional[str] = None
    dora_marker: Optional[str] = None
    kyoku: Optional[int] = None
    honba: Optional[int] = None
    kyotaku: Optional[int] = None
    oya: Optional[int] = None
    scores: Optional[List[int]] = None
    tehais: Optional[List[List[str]]] = None
    deltas: Optional[List[int]] = None
    meta: Dict[str, Any] = Field(default_factory=dict)

    def to_mjai_dict(self) -> Dict[str, Any]:
        raw = self.model_dump(exclude_none=True)
        if not raw.get("consumed"):
            raw.pop("consumed", None)
        if not raw.get("meta"):
            raw.pop("meta", None)
        return raw

    def to_jsonl(self) -> str:
        return json.dumps(self.to_mjai_dict(), ensure_ascii=False, separators=(",", ":"))


class UnifiedAction(BaseModel):
    """Canonical action representation across simulator, replay, UI, and SDK."""

    type: ActionKind
    tile: Optional[str] = None
    consume_tiles: List[str] = Field(default_factory=list)
    actor: Optional[int] = None
    target: Optional[int] = None
    tsumogiri: Optional[bool] = None
    raw_action_id: Optional[int] = None
    encoded_action_id: Optional[int] = None

    def key(self) -> str:
        c = ",".join(sorted(self.consume_tiles))
        return f"{self.type}:{self.tile or ''}:{c}"

    def to_mjai_event(self, actor: Optional[int] = None) -> Dict[str, Any]:
        act_seat = actor if actor is not None else (self.actor or 0)
        if self.type == "discard":
            ev: Dict[str, Any] = {"type": "dahai", "actor": act_seat, "pai": self.tile}
            if self.tsumogiri is not None:
                ev["tsumogiri"] = self.tsumogiri
            return ev
        if self.type == "pass":
            return {"type": "none"}
        if self.type == "riichi":
            return {"type": "reach", "actor": act_seat}
        if self.type in ("chi", "pon", "daiminkan"):
            return {
                "type": self.type,
                "actor": act_seat,
                "target": self.target if self.target is not None else ((act_seat - 1) % 4),
                "pai": self.tile,
                "consumed": list(self.consume_tiles),
            }
        if self.type == "ankan":
            return {"type": "ankan", "actor": act_seat, "consumed": list(self.consume_tiles)}
        if self.type == "kakan":
            return {
                "type": "kakan",
                "actor": act_seat,
                "pai": self.tile,
                "consumed": list(self.consume_tiles),
            }
        if self.type in ("ron", "tsumo"):
            return {
                "type": "hora",
                "actor": act_seat,
                "target": act_seat if self.type == "tsumo" else (self.target if self.target is not None else act_seat),
                "pai": self.tile,
            }
        if self.type == "kyushu_kyuhai":
            return {"type": "ryukyoku", "actor": act_seat, "reason": "kyushukyuhai"}
        return {"type": "none"}


def parse_mjai_event(raw: str | Dict[str, Any]) -> MjaiEvent:
    """Parse a JSON string or dict into a validated MjaiEvent."""
    if isinstance(raw, str):
        data = json.loads(raw)
    elif isinstance(raw, dict):
        data = dict(raw)
    else:
        raise TypeError(f"Unsupported MJAI event payload type: {type(raw)}")
    return MjaiEvent.model_validate(data)


def serialize_mjai_event(event: MjaiEvent | Dict[str, Any]) -> str:
    if isinstance(event, MjaiEvent):
        return event.to_jsonl()
    return json.dumps(event, ensure_ascii=False, separators=(",", ":"))
