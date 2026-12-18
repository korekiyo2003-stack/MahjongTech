"""RiichiEnv local simulator adapter (L0 -> L1 bridge).

Wraps smly/RiichiEnv (Rust-backed) behind RIICHI-LAB's unified MJAI & Observation interfaces,
with strict information boundary enforcement and lossless action translation.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import riichienv

from core.events.mjai import ActionKind, MjaiEvent, UnifiedAction, parse_mjai_event
from core.observation.adapter import ObservationAdapter
from core.observation.models import UnifiedObservation
from core.rules.tiles import tid_to_mjai
from core.state_store.store import GameStateStore

_ACTION_TYPE_MAP: Dict[str, ActionKind] = {
    "ActionType.DISCARD": "discard",
    "ActionType.CHI": "chi",
    "ActionType.PON": "pon",
    "ActionType.ANKAN": "ankan",
    "ActionType.KAKAN": "kakan",
    "ActionType.DAIMINKAN": "daiminkan",
    "ActionType.RIICHI": "riichi",
    "ActionType.PASS": "pass",
    "ActionType.RON": "ron",
    "ActionType.TSUMO": "tsumo",
    "ActionType.KYUSHU_KYUHAI": "kyushu_kyuhai",
}


def riichienv_action_to_unified(raw_action: Any, action_index: int) -> UnifiedAction:
    kind = _ACTION_TYPE_MAP.get(str(raw_action.action_type), "pass")
    tile_mjai = tid_to_mjai(int(raw_action.tile)) if raw_action.tile is not None else None
    consume = [tid_to_mjai(int(t)) for t in (raw_action.consume_tiles or [])]
    encoded_id: Optional[int] = None
    try:
        encoded_id = int(raw_action.encode())
    except Exception:
        encoded_id = None
    return UnifiedAction(
        type=kind,
        tile=tile_mjai,
        consume_tiles=consume,
        actor=int(raw_action.actor) if raw_action.actor is not None else None,
        target=int(raw_action.target) if raw_action.target is not None else None,
        raw_action_id=action_index,
        encoded_action_id=encoded_id,
    )


class RiichiEnvAdapter:
    """Unified simulator wrapper for smly/RiichiEnv."""

    def __init__(
        self,
        game_mode: str = "4p-red-half",
        seed: Optional[int] = 42,
        game_id: Optional[str] = None,
        allow_oracle: bool = False,
    ) -> None:
        self.game_mode = game_mode
        self.seed = seed
        self.game_id = game_id or f"riichienv-seed-{seed}"
        self.allow_oracle = allow_oracle

        self._env = riichienv.RiichiEnv(game_mode=game_mode, seed=seed)
        self._adapter = ObservationAdapter()
        self._stores: Dict[int, GameStateStore] = {
            seat: GameStateStore(game_id=self.game_id, self_seat=seat)
            for seat in range(4)
        }
        self._raw_obs: Dict[int, Any] = {}
        self._raw_legal_maps: Dict[int, List[Any]] = {}
        self._last_unified_obs: Dict[int, UnifiedObservation] = {}
        self._step_count: int = 0

    def reset(self, seed: Optional[int] = None) -> Dict[int, UnifiedObservation]:
        if seed is not None:
            self.seed = seed
            self.game_id = f"riichienv-seed-{seed}"
            self._env = riichienv.RiichiEnv(game_mode=self.game_mode, seed=seed)
        for seat in range(4):
            self._stores[seat].reset(game_id=self.game_id, self_seat=seat)
        self._raw_legal_maps.clear()
        self._last_unified_obs.clear()
        self._step_count = 0

        self._raw_obs = self._env.reset()
        return self._build_observations()

    def _build_observations(self) -> Dict[int, UnifiedObservation]:
        result: Dict[int, UnifiedObservation] = {}
        oracle_hands: Optional[List[List[str]]] = None
        if self.allow_oracle:
            try:
                oracle_hands = [
                    [tid_to_mjai(int(t)) for t in h]
                    for h in self._env.hands
                ]
            except Exception:
                oracle_hands = None

        for seat, raw_obs in self._raw_obs.items():
            store = self._stores[seat]
            for ev_str in raw_obs.new_events():
                store.apply_event(ev_str)

            # Sync exact own hand from simulator to guarantee consistency across calls/kan
            store.hands[seat] = [tid_to_mjai(int(t)) for t in raw_obs.hand]
            if raw_obs.drawn_tile is not None:
                store.drawn_tile = tid_to_mjai(int(raw_obs.drawn_tile))
            elif len(store.hands[seat]) % 3 == 2:
                store.drawn_tile = store.hands[seat][-1]
            else:
                store.drawn_tile = None

            raw_legals = list(raw_obs.legal_actions())
            self._raw_legal_maps[seat] = raw_legals
            unified_legals = [
                riichienv_action_to_unified(act, idx)
                for idx, act in enumerate(raw_legals)
            ]

            u_obs = self._adapter.build_from_store(
                store=store,
                seat=seat,
                legal_actions=unified_legals,
                source_env="riichienv",
                allow_oracle=self.allow_oracle,
                oracle_hands=oracle_hands,
            )
            result[seat] = u_obs
            self._last_unified_obs[seat] = u_obs
        return result

    def _resolve_raw_action(self, seat: int, action: UnifiedAction) -> Any:
        raw_legals = self._raw_legal_maps.get(seat, [])
        if not raw_legals:
            raise RuntimeError(f"No legal actions available for seat {seat}")
        if action.raw_action_id is not None and 0 <= action.raw_action_id < len(raw_legals):
            cand = raw_legals[action.raw_action_id]
            if _ACTION_TYPE_MAP.get(str(cand.action_type)) == action.type:
                return cand
        # Match by key fallback
        target_key = action.key()
        for idx, cand in enumerate(raw_legals):
            if riichienv_action_to_unified(cand, idx).key() == target_key:
                return cand
        # Secondary match by action type + tile
        for cand in raw_legals:
            if _ACTION_TYPE_MAP.get(str(cand.action_type)) == action.type:
                cand_tile = tid_to_mjai(int(cand.tile)) if cand.tile is not None else None
                if action.tile is None or cand_tile == action.tile:
                    return cand
        # Final safe fallback to pass or first legal
        for cand in raw_legals:
            if str(cand.action_type) == "ActionType.PASS":
                return cand
        return raw_legals[0]

    def step(self, actions: Dict[int, UnifiedAction]) -> Dict[int, UnifiedObservation]:
        raw_actions = {
            seat: self._resolve_raw_action(seat, act)
            for seat, act in actions.items()
        }
        self._raw_obs = self._env.step(raw_actions)
        self._step_count += 1
        if self.done():
            return {}
        return self._build_observations()

    def get_feature_tensor(self, seat: int, extended: bool = False) -> Optional[np.ndarray]:
        """Return Rust-encoded float32 feature tensor: (74, 34) or (215, 34)."""
        raw_obs = self._raw_obs.get(seat)
        if raw_obs is None:
            return None
        buf = raw_obs.encode_extended() if extended else raw_obs.encode()
        arr = np.frombuffer(buf, dtype=np.float32)
        channels = 215 if extended else 74
        return arr.reshape(channels, 34).copy()

    def get_action_mask(self, seat: int) -> Optional[np.ndarray]:
        raw_obs = self._raw_obs.get(seat)
        if raw_obs is None:
            return None
        return np.frombuffer(raw_obs.mask(), dtype=np.bool_).copy()

    def get_raw_new_events(self, seat: int) -> List[str]:
        store = self._stores.get(seat)
        if store is None:
            return []
        return [ev.to_jsonl() for ev in store.event_history]

    def get_last_observation(self, seat: int) -> Optional[UnifiedObservation]:
        return self._last_unified_obs.get(seat)

    def get_current_observations(self) -> Dict[int, UnifiedObservation]:
        return dict(self._last_unified_obs)

    def done(self) -> bool:
        return bool(self._env.done())

    def scores(self) -> List[int]:
        return [int(s) for s in self._env.scores()]

    def ranks(self) -> List[int]:
        return [int(r) for r in self._env.ranks()]

    @property
    def step_count(self) -> int:
        return self._step_count

    def export_mjai_log(self) -> List[Dict[str, Any]]:
        return list(self._env.mjai_log)

    def export_mjai_jsonl(self) -> str:
        return "\n".join(json.dumps(ev, ensure_ascii=False) for ev in self._env.mjai_log)
