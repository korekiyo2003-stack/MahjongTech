"""Script interface v1 for independent automation scripts (contract: D:\\AImajon\\SCRIPT_INTERFACE.md).

Everything here works on the Consumer's local RiichiEnv game only. A script:
  1. acquires the control lease           POST /api/v1/control/acquire
  2. resets a game (seed, mode, seat)     POST /api/v1/script/reset
  3. reads Observation + Decision         GET  /api/v1/script/observation
  4. sends an Action, gets ActionResult   POST /api/v1/script/step
  5. reads the final result               GET  /api/v1/script/result
  6. releases the lease                   POST /api/v1/control/release

Control: exactly one controller acts for the focus seat at a time.
  owner = "script"    while a script holds an unexpired lease (renewed by every script call)
  owner = "autopilot" while the built-in AutoPilot runs
  owner = "human"     otherwise (Companion / UI clicks)
A human action in the UI revokes a script lease (code control_lost on the script's next call),
the same way it pauses the AutoPilot. The emergency stop (guard) blocks every executor (423).
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import Counter
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

CONTRACT_VERSION = "1.1"
GAME_MODES = {"east": "4p-red-east", "half": "4p-red-half", "single": "4p-red-single"}
DEFAULT_LEASE_TTL = 30.0


class ApiError(HTTPException):
    """HTTPException carrying a stable machine-readable code (see SCRIPT_INTERFACE.md §9)."""

    def __init__(self, status: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(status_code=status, detail=message)
        self.code = code
        self.extra = extra


STATUS_CODES = {400: "bad_request", 404: "not_found", 409: "stale_state", 422: "illegal_action",
                423: "guard_stopped", 500: "internal_error", 503: "engine_unavailable"}


def error_body(exc: HTTPException) -> Dict[str, Any]:
    code = getattr(exc, "code", None) or STATUS_CODES.get(exc.status_code, "error")
    err = {"code": code, "message": str(exc.detail), "http_status": exc.status_code}
    err.update(getattr(exc, "extra", {}) or {})
    return {"detail": exc.detail, "error": err}


# ----------------------------------------------------------------------------- control lease
class ControlLease:
    def __init__(self) -> None:
        self.holder: Optional[str] = None
        self.label: str = ""
        self.since_ms: int = 0
        self.expires_ms: int = 0
        self.ttl_sec: float = DEFAULT_LEASE_TTL
        self.revoked: Optional[Dict[str, Any]] = None  # last revocation (client, reason, ts)

    @staticmethod
    def _now() -> int:
        return int(time.time() * 1000)

    def active(self) -> bool:
        return self.holder is not None and self._now() < self.expires_ms

    def renew(self) -> None:
        if self.holder:
            self.expires_ms = self._now() + int(self.ttl_sec * 1000)

    def grant(self, client_id: str, ttl: float, label: str = "") -> None:
        self.holder, self.label, self.ttl_sec = client_id, label, ttl
        self.since_ms = self._now()
        self.renew()
        if self.revoked and self.revoked.get("client_id") == client_id:
            self.revoked = None  # the new holder's own old revocation no longer applies

    def revoke(self, reason: str) -> None:
        if self.holder:
            self.revoked = {"client_id": self.holder, "reason": reason, "ts_ms": self._now()}
        self.holder = None
        self.expires_ms = 0

    def check(self, client_id: Optional[str]) -> None:
        """Raise unless `client_id` currently holds the lease."""
        if not client_id:
            raise ApiError(400, "bad_request", "client_id is required for script calls")
        if self.active() and self.holder == client_id:
            self.renew()
            return
        if self.revoked and self.revoked.get("client_id") == client_id:
            raise ApiError(409, "control_lost", f"control was taken away: {self.revoked['reason']}", revoked=self.revoked)
        if self.holder == client_id and not self.active():
            raise ApiError(409, "control_lost", "lease expired (no script call within ttl_sec)")
        raise ApiError(409, "control_required", "acquire the control lease first: POST /api/v1/control/acquire")

    def view(self, autopilot_enabled: bool) -> Dict[str, Any]:
        active = self.active()
        owner = "script" if active else ("autopilot" if autopilot_enabled else "human")
        return {
            "owner": owner,
            "holder": self.holder if active else None,
            "label": self.label if active else "",
            "since_ms": self.since_ms if active else None,
            "expires_ms": self.expires_ms if active else None,
            "ttl_sec": self.ttl_sec,
            "last_revoked": self.revoked,
        }


# ----------------------------------------------------------------------------- request models
class AcquireReq(BaseModel):
    client_id: str = Field(min_length=1, max_length=80)
    label: str = ""
    ttl_sec: float = Field(default=DEFAULT_LEASE_TTL, ge=5, le=3600)
    force: bool = False


class ReleaseReq(BaseModel):
    client_id: str


class OpponentSpec(BaseModel):
    preset: str = "efficiency_modern"
    engine: Literal["rule", "mortal"] = "rule"


class ScriptResetReq(BaseModel):
    client_id: str
    seed: int = 42
    mode: Literal["east", "half", "single"] = "east"
    seat: int = Field(default=0, ge=0, le=3)
    opponents: Optional[List[OpponentSpec]] = Field(default=None, description="3 entries, for seats seat+1..seat+3")
    preset: Optional[str] = Field(default=None, description="strategy preset for the focus seat (clears manual weights)")


class ScriptStepReq(BaseModel):
    client_id: str
    session_id: str
    state_version: int
    action_key: Optional[str] = None
    action_index: Optional[int] = None


# ----------------------------------------------------------------------------- views
def resolve_action(legal: List[Any], key: str) -> "tuple[Any, Optional[str]]":
    """Find the legal action a key names.

    The exact form is type:tile:consume (consume sorted, comma separated), e.g. discard:9m:, riichi::,
    chi:3m:4m,5m. Short forms are accepted when they name exactly one legal action: riichi, pass,
    discard:9m, pon:5p, ron:3p. Returns (action, None) or (None, reason) for unknown/ambiguous keys.
    """
    key = (key or "").strip()
    by_key: Dict[str, Any] = {}
    for a in legal:
        by_key.setdefault(a.key(), a)
    if key in by_key:
        return by_key[key], None
    parts = key.split(":")
    if len(parts) > 3 or not parts[0]:
        return None, "malformed"
    if len(parts) == 3:
        norm = ":".join([parts[0], parts[1], ",".join(sorted(x for x in parts[2].split(",") if x))])
        if norm in by_key:
            return by_key[norm], None
        return None, "illegal"
    typ, tile = parts[0], (parts[1] if len(parts) == 2 else None)
    hits = [a for k, a in by_key.items() if k.split(":")[0] == typ and (tile is None or k.split(":")[1] == tile)]
    if len(hits) == 1:
        return hits[0], None
    if len(hits) > 1:
        return None, "ambiguous"
    return None, "illegal"


def focus_view_event(ev: Dict[str, Any], seat: int) -> Dict[str, Any]:
    """An MJAI event as the focus seat may see it: other seats' draws and starting hands are hidden."""
    t = ev.get("type")
    if t == "tsumo" and ev.get("actor") != seat:
        return dict(ev, pai="?")
    if t == "start_kyoku" and isinstance(ev.get("tehais"), list):
        return dict(ev, tehais=[h if i == seat else ["?"] * len(h) for i, h in enumerate(ev["tehais"])])
    return dict(ev)


def _cand_view(i: int, c: Any) -> Dict[str, Any]:
    m = c.metrics
    return {
        "rank": i + 1,
        "key": c.action.key(),
        "type": c.action.type,
        "tile": c.action.tile,
        "consume": list(c.action.consume_tiles),
        "final_score": c.final_score,
        "model_score": c.model_score,
        "tile_efficiency": c.tile_efficiency,
        "safety_score": c.safety_score,
        "rank_value": c.rank_value,
        "q_raw": m.score.get("model_q_raw"),
        "policy_prob": m.probability.get("policy_probability"),
        "deal_in_prob": m.probability.get("deal_in_probability"),
        "win_prob": m.probability.get("win_probability"),
        "shanten_after": c.shanten_after,
        "ukeire_after": c.ukeire_after,
        "model_source": c.model_source,
        "risk_source": c.risk_source,
    }


def observation_view(rt: Any) -> Dict[str, Any]:
    """Compact, versioned Observation + Decision for scripts (no hidden information)."""
    from core.rules.tiles import mjai_to_zh  # local import: core is on sys.path via server.py

    with rt._lock:
        seat = rt.focus_seat
        to_act = seat in rt.obs_map and not rt.env.done()
        obs = rt.obs_map.get(seat) or rt.env.get_last_observation(seat)
        dec = rt.last_decision if to_act else None
        pt = obs.public_table if obs else None
        out: Dict[str, Any] = {
            "contract_version": CONTRACT_VERSION,
            "session_id": rt.session_id,
            "state_version": rt.state_version_now(),
            "seq": rt.seq,
            "to_act": to_act,
            "game": {
                "mode": rt.game_mode,
                "seed": rt.seed,
                "game_index": rt.game_index,
                "focus_seat": seat,
                "done": rt.env.done(),
                "step_count": rt.env.step_count,
                "scores": rt.env.scores(),
                "ranks": rt.env.ranks(),
            },
            "control": rt.control_view(),
            "guard_stopped": rt.router.execution_guard.is_stopped,
        }
        if pt is not None:
            out["game"]["round"] = {
                "wind": pt.round_wind, "kyoku": pt.kyoku, "honba": pt.honba, "kyotaku": pt.kyotaku,
                "oya": pt.oya, "turn": pt.turn, "remaining_wall": pt.remaining_wall,
            }
        if obs is not None:
            oh = obs.own_hand
            out["observation"] = {
                "seat": obs.seat,
                "hand": list(oh.tiles),
                "drawn_tile": oh.drawn_tile,
                "melds": [m.model_dump() for m in oh.melds],
                "is_riichi": oh.is_riichi,
                "shanten": oh.shanten,
                "waits": list(oh.waits),
                "dora_indicators": list(pt.dora_indicators),
                "discards": [list(d) for d in pt.discards],
                "tsumogiri": [list(t) for t in pt.tsumogiri_flags],
                "melds_by_seat": [[m.model_dump() for m in ms] for ms in pt.melds],
                "riichi_declared": list(pt.riichi_declared),
                "last_discard": pt.last_discard,
                "last_actor": pt.last_actor,
                "visible_counts34": list(obs.visible_counts34),
            }
        legal: List[Dict[str, Any]] = []
        if obs is not None and to_act:
            seen = set()
            for i, a in enumerate(obs.legal_actions):
                k = a.key()
                if k in seen:  # RiichiEnv lists each physical tile; identical keys are the same action
                    continue
                seen.add(k)
                legal.append({"index": i, "key": k, "type": a.type, "tile": a.tile,
                              "consume": list(a.consume_tiles), "label": rt.action_label(a)})
        out["legal_actions"] = legal
        if dec is not None:
            rv = dec.risk_view or {}
            out["decision"] = {
                "recommended_key": dec.recommended_action.key(),
                "recommended_label": rt.action_label(dec.recommended_action),
                "preset": dec.diagnostics.strategy_preset,
                "weights": dec.diagnostics.active_weights.model_dump(),
                "model": {
                    "strategy_code": dec.diagnostics.model_id,
                    "backend": dec.diagnostics.model_backend,
                    "mortal_mode": (dec.model_raw or {}).get("mode"),
                    "mortal_best": (dec.model_raw or {}).get("best_action"),
                    "sidecar_latency_ms": (dec.model_raw or {}).get("sidecar_latency_ms"),
                    "decision_latency_ms": dec.diagnostics.latency_ms,
                },
                "candidates": [_cand_view(i, c) for i, c in enumerate(dec.candidates)],
                "risk": {
                    "belief_source": rv.get("belief_source"),
                    "risk_model_source": rv.get("risk_model_source"),
                    "tenpai_by_seat": rv.get("tenpai_probs"),
                    "danger_by_tile": rv.get("danger_by_tile"),
                    "waits_by_seat": rv.get("waits_by_seat"),
                    "max_threat_seat": rv.get("max_threat_seat"),
                    "table_danger_level": rv.get("table_danger_level"),
                },
            }
        else:
            out["decision"] = None
        return out


def _mjai_counts(log: List[Dict[str, Any]]) -> Dict[str, int]:
    c = Counter(ev.get("type") for ev in log)
    return {
        "kyoku": c.get("start_kyoku", 0), "hora": c.get("hora", 0), "ryukyoku": c.get("ryukyoku", 0),
        "reach": c.get("reach", 0), "chi": c.get("chi", 0), "pon": c.get("pon", 0),
        "kan": c.get("daiminkan", 0) + c.get("ankan", 0) + c.get("kakan", 0),
    }


def result_view(rt: Any) -> Dict[str, Any]:
    with rt._lock:
        log = rt.env.export_mjai_log()
        hora = [
            {"actor": ev.get("actor"), "target": ev.get("target"), "deltas": ev.get("deltas")}
            for ev in log if ev.get("type") == "hora"
        ]
        st = rt.session_stats
        return {
            "contract_version": CONTRACT_VERSION,
            "session_id": rt.session_id,
            "done": rt.env.done(),
            "mode": rt.game_mode,
            "seed": rt.seed,
            "focus_seat": rt.focus_seat,
            "scores": rt.env.scores(),
            "ranks": rt.env.ranks(),
            "focus_rank": rt.env.ranks()[rt.focus_seat] if rt.env.done() else None,
            "counts": _mjai_counts(log),
            "hora": hora,
            "steps": rt.env.step_count,
            "focus_actions": dict(st["by_source"]),
            "matched_recommendation": st["matched"],
            "focus_decisions": st["decisions"],
            "replay_file": rt.last_replay_file,
        }


# ----------------------------------------------------------------------------- router
def build_router(rt: Any, push) -> APIRouter:  # push: async (event) -> snapshot
    r = APIRouter(prefix="/api/v1")

    @r.get("/contract")
    async def contract() -> Dict[str, Any]:
        return {
            "contract_version": CONTRACT_VERSION,
            "service": "riichi-consumer-app",
            "profile": rt.profile,
            "modes": list(GAME_MODES),
            "presets": [s["key"] for s in rt.style_catalog()],
            "opponent_engines": ["rule", "mortal"],
            "action_key_format": "<type>:<tile or empty>:<consume tiles sorted, comma separated>",
            "lease_ttl_default_sec": DEFAULT_LEASE_TTL,
            "doc": r"D:\AImajon\SCRIPT_INTERFACE.md",
        }

    @r.get("/control")
    async def control_state() -> Dict[str, Any]:
        return rt.control_view()

    @r.post("/control/acquire")
    async def control_acquire(req: AcquireReq) -> Dict[str, Any]:
        lease = rt.control
        if lease.active() and lease.holder != req.client_id and not req.force:
            raise ApiError(409, "control_conflict", f"control is held by script {lease.holder}", control=rt.control_view())
        if rt.autopilot.config.enabled:
            if not req.force:
                raise ApiError(409, "control_conflict", "the built-in AutoPilot is running; pass force=true to stop it",
                               control=rt.control_view())
            rt.autopilot.stop(f"脚本 {req.client_id} 接管控制权")
        if lease.active() and lease.holder != req.client_id:
            lease.revoke(f"taken over by {req.client_id}")
        lease.grant(req.client_id, req.ttl_sec, req.label)
        await push("control")
        return rt.control_view()

    @r.post("/control/release")
    async def control_release(req: ReleaseReq) -> Dict[str, Any]:
        lease = rt.control
        if lease.holder == req.client_id:
            lease.holder, lease.expires_ms = None, 0
            await push("control")
        return rt.control_view()

    @r.get("/script/observation")
    async def script_observation() -> Dict[str, Any]:
        return observation_view(rt)

    @r.post("/script/reset")
    async def script_reset(req: ScriptResetReq) -> Dict[str, Any]:
        rt.control.check(req.client_id)
        if req.opponents is not None and len(req.opponents) != 3:
            raise ApiError(400, "bad_request", "opponents must have exactly 3 entries (seats seat+1, seat+2, seat+3)")
        for o in req.opponents or []:
            if o.preset not in rt.router.presets:
                raise ApiError(400, "bad_request", f"unknown preset: {o.preset}", presets=sorted(rt.router.presets))
        opps = [o.model_dump() for o in req.opponents] if req.opponents is not None else None
        if req.preset is not None:
            if req.preset not in rt.router.presets:
                raise ApiError(400, "bad_request", f"unknown preset: {req.preset}", presets=sorted(rt.router.presets))
            rt.router.set_preset(req.preset)
        await asyncio.to_thread(rt.reset_game, req.seed, req.mode, req.seat, opps)
        await push("script_reset")
        return observation_view(rt)

    @r.post("/script/step")
    async def script_step(req: ScriptStepReq) -> Dict[str, Any]:
        rt.control.check(req.client_id)
        if req.session_id != rt.session_id:
            raise ApiError(409, "session_mismatch", "the game was reset by someone else",
                           current_session_id=rt.session_id)
        if rt.env.done():
            raise ApiError(409, "game_over", "the game is finished; read /api/v1/script/result or reset")
        if req.action_key is None and req.action_index is None:
            raise ApiError(400, "bad_request", "give action_key or action_index")
        prev_version = observation_view(rt)["state_version"]
        prev_events = len(rt.env.export_mjai_log())
        executed = await asyncio.to_thread(
            rt.step_focus, req.action_index, req.action_key, "script", req.state_version, True
        )
        await push("script_step")
        nxt = observation_view(rt)
        # Taken from the game log rather than the seat's event store: the store restarts every kyoku and
        # gets nothing after the last action, which lost hora / ryukyoku / end_game events.
        events = [focus_view_event(e, rt.focus_seat) for e in rt.env.export_mjai_log()[prev_events:]]
        res = {
            "ok": True,
            "session_id": rt.session_id,
            "executed": executed,
            "previous_state_version": prev_version,
            "state_version": nxt["state_version"],
            "done": nxt["game"]["done"],
            "events": events,
            "next": nxt,
        }
        if nxt["game"]["done"]:
            res["result"] = result_view(rt)
        return res

    @r.get("/script/result")
    async def script_result() -> Dict[str, Any]:
        return result_view(rt)

    return r


def new_session_id(profile: str, game_index: int, seed: int) -> str:
    return f"{profile}-{game_index}-{seed}-{uuid.uuid4().hex[:8]}"
