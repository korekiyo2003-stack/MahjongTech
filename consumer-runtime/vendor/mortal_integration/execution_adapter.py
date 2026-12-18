"""Phase F: Decoupled Action Execution Abstraction Layer.

Provides:
  - ExecutionStatus
  - ExecutionResult
  - DryRunExecutor
  - SimulatorExecutor
  - ActionDispatcher (with duplicate-action guard, legality check, and failure recovery)
"""

from __future__ import annotations

import sys
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence

from .decision_engine import DecisionResult, build_call_tile_info
from .mjai_state_engine import MJAIEventStateEngine


class ExecutionStatus(str, Enum):
    PENDING = "PENDING"
    DRY_RUN = "DRY_RUN"
    EXECUTED = "EXECUTED"
    CONFIRMED = "CONFIRMED"
    REJECTED_DUPLICATE = "REJECTED_DUPLICATE"
    REJECTED_ILLEGAL = "REJECTED_ILLEGAL"
    FAILED = "FAILED"
    RECOVERED = "RECOVERED"


@dataclass
class ExecutionResult:
    action_id: str
    action: str
    status: ExecutionStatus
    executor_name: str
    latency_ms: float
    confirmed: bool = False
    retry_count: int = 0
    state_synced: bool = True
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action_id": self.action_id,
            "action": self.action,
            "status": self.status.value,
            "executor_name": self.executor_name,
            "latency_ms": round(self.latency_ms, 2),
            "confirmed": self.confirmed,
            "retry_count": self.retry_count,
            "state_synced": self.state_synced,
            "error": self.error,
            "metadata": dict(self.metadata),
            "timestamp": self.timestamp,
        }


class BaseExecutor:
    name: str = "base"

    def execute(
        self,
        decision: DecisionResult,
        state_engine: Optional[MJAIEventStateEngine] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> ExecutionResult:
        raise NotImplementedError


class DryRunExecutor(BaseExecutor):
    """Validates and records decisions without mutating external UI or game state."""

    name = "dry_run"

    def execute(
        self,
        decision: DecisionResult,
        state_engine: Optional[MJAIEventStateEngine] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> ExecutionResult:
        t0 = time.perf_counter()
        act = decision.best_action
        aid = str(uuid.uuid4())[:12]

        if decision.available_actions and act not in decision.available_actions:
            return ExecutionResult(
                action_id=aid,
                action=act,
                status=ExecutionStatus.REJECTED_ILLEGAL,
                executor_name=self.name,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                confirmed=False,
                state_synced=True,
                error=f"Action '{act}' not in legal actions {decision.available_actions[:5]}",
            )

        return ExecutionResult(
            action_id=aid,
            action=act,
            status=ExecutionStatus.DRY_RUN,
            executor_name=self.name,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            confirmed=True,
            state_synced=True,
            metadata={
                "strategy": decision.strategy_name,
                "q_raw": decision.q_raw,
                "prob": decision.probability,
                "context": context or {},
            },
        )


class SimulatorExecutor(BaseExecutor):
    """Executes decisions against the local MJAI simulator / state engine with confirmation."""

    name = "simulator"

    def __init__(
        self,
        on_action: Optional[Callable[[str, Dict[str, Any]], bool]] = None,
    ) -> None:
        self._on_action = on_action

    @staticmethod
    def map_mortal_action_to_mjai(
        action: str,
        seat: int,
        tsumohai: Optional[str] = None,
        state_engine: Optional[MJAIEventStateEngine] = None,
        last_event: Optional[Dict[str, Any]] = None,
        hand_tiles: Optional[Sequence[str]] = None,
        operation_list: Optional[Sequence[Dict[str, Any]]] = None,
        call_tile: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Map Mortal 46-action key to rich MJAI command with full call/kan semantics."""
        last_ev = last_event if last_event is not None else (state_engine.last_event if state_engine else None)
        eff_hand = list(hand_tiles) if hand_tiles is not None else (list(state_engine.hands[seat]) if state_engine else [])
        if action.startswith("discard:"):
            tile = action.split(":", 1)[1]
            return {
                "type": "dahai",
                "actor": seat,
                "pai": tile,
                "tsumogiri": (tsumohai == tile),
            }
        if action == "riichi":
            return {"type": "reach", "actor": seat}
        if action == "pass":
            return {"type": "none", "actor": seat}
        if action == "hora":
            is_tsumo = tsumohai is not None and tsumohai != "?"
            target = seat if is_tsumo else (last_ev.get("actor", seat) if last_ev else seat)
            pai = tsumohai if is_tsumo else (last_ev.get("pai") if last_ev else None)
            return {
                "type": "hora",
                "actor": seat,
                "target": target,
                "pai": pai,
                "hora_kind": "tsumo" if is_tsumo else "ron",
            }
        if action == "ryukyoku":
            return {"type": "ryukyoku", "actor": seat}
        if action in ("chi", "chi_low", "chi_mid", "chi_high"):
            ct = call_tile or build_call_tile_info(
                action=action,
                hand_tiles=eff_hand,
                last_event=last_ev,
                operation_list=operation_list,
                seat=seat,
            ) or {}
            consumed = list(ct.get("hand_tiles") or [])
            return {
                "type": "chi",
                "actor": seat,
                "target": ct.get("target_seat") if ct.get("target_seat") is not None else (last_ev.get("actor") if last_ev else (seat - 1) % 4),
                "pai": ct.get("table_tile") or (last_ev.get("pai") if last_ev else None),
                "variant": ct.get("variant") or action,
                "consumed": consumed,
                "call_tile": ct,
            }
        if action == "pon":
            ct = call_tile or build_call_tile_info(
                action=action,
                hand_tiles=eff_hand,
                last_event=last_ev,
                operation_list=operation_list,
                seat=seat,
            ) or {}
            return {
                "type": "pon",
                "actor": seat,
                "target": last_ev.get("actor") if last_ev else None,
                "pai": last_ev.get("pai") if last_ev else None,
                "consumed": list(ct.get("hand_tiles") or []),
                "call_tile": ct,
            }
        if action == "kan":
            ct = call_tile if isinstance(call_tile, dict) and call_tile.get("type") in ("daiminkan", "kakan", "ankan") else None
            if ct is None and operation_list:
                ct = build_call_tile_info(
                    action="kan",
                    hand_tiles=eff_hand,
                    last_event=last_ev,
                    operation_list=operation_list,
                    seat=seat,
                )
            ct_type = ct.get("type") if ct else None
            ct_tiles = list(ct.get("hand_tiles") or []) if ct else []
            # Distinguish daiminkan (on opponent dahai), kakan (adding to own pon), and ankan (4-of-a-kind in hand)
            if ct_type == "daiminkan" or (last_ev and last_ev.get("type") == "dahai" and last_ev.get("actor") != seat):
                return {
                    "type": "daiminkan",
                    "actor": seat,
                    "target": ct.get("target_seat") if ct else last_ev.get("actor"),
                    "pai": (ct.get("table_tile") if ct else None) or (last_ev.get("pai") if last_ev else None),
                    "consumed": ct_tiles,
                    "call_tile": ct,
                }
            if ct_type == "kakan":
                return {
                    "type": "kakan",
                    "actor": seat,
                    "pai": ct_tiles[0] if ct_tiles else tsumohai,
                    "consumed": ct_tiles,
                    "call_tile": ct,
                }
            if state_engine:
                hand = state_engine.hands[seat]
                pon_tiles = {m.pai for m in state_engine.melds[seat] if m.kind == "pon" and m.pai}
                for t in hand:
                    if t in pon_tiles:
                        return {"type": "kakan", "actor": seat, "pai": t}
            if operation_list:
                op_types = {int(op.get("type") or 0) for op in operation_list if isinstance(op, dict)}
                if 5 in op_types:
                    return {
                        "type": "daiminkan",
                        "actor": seat,
                        "target": last_ev.get("actor") if last_ev else None,
                        "pai": last_ev.get("pai") if last_ev else None,
                    }
                if 6 in op_types and 4 not in op_types:
                    return {
                        "type": "kakan",
                        "actor": seat,
                        "pai": ct_tiles[0] if ct_tiles else tsumohai,
                        "consumed": ct_tiles,
                        "call_tile": ct,
                    }
            return {
                "type": "ankan",
                "actor": seat,
                "pai": ct_tiles[0] if ct_tiles else tsumohai,
                "consumed": ct_tiles,
                "call_tile": ct,
            }
        if action in ("ankan", "kakan", "daiminkan"):
            return {"type": action, "actor": seat, "pai": tsumohai}
        return {"type": "none", "actor": seat, "raw_action": action}

    def execute(
        self,
        decision: DecisionResult,
        state_engine: Optional[MJAIEventStateEngine] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> ExecutionResult:
        t0 = time.perf_counter()
        act = decision.best_action
        aid = str(uuid.uuid4())[:12]

        if decision.available_actions and act not in decision.available_actions:
            return ExecutionResult(
                action_id=aid,
                action=act,
                status=ExecutionStatus.REJECTED_ILLEGAL,
                executor_name=self.name,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                confirmed=False,
                state_synced=False,
                error=f"Illegal action '{act}'",
            )

        ctx = dict(context or {})
        snap = ctx.get("decision_state_snapshot")
        if isinstance(snap, dict) and snap.get("hero_hand") is not None:
            seat = int(snap.get("hero_seat", state_engine.hero_seat if state_engine else 0))
            tsumohai = snap.get("hero_tsumohai")
            hand = list(snap.get("hero_hand") or [])
            eff_state_engine = None
            last_ev = snap.get("last_event")
        else:
            seat = state_engine.hero_seat if state_engine else int(decision.model_status.get("seat", 0))
            tsumohai = state_engine.tsumohai[seat] if state_engine else None
            hand = list(state_engine.hands[seat]) if state_engine else []
            eff_state_engine = state_engine
            last_ev = None

        mjai_cmd = self.map_mortal_action_to_mjai(
            act,
            seat=seat,
            tsumohai=tsumohai,
            state_engine=eff_state_engine,
            last_event=last_ev,
            hand_tiles=hand,
            operation_list=ctx.get("operation_list"),
            call_tile=ctx.get("call_tile") or getattr(decision, "call_tile", None),
        )

        # Verify tile exists in hero hand if discard & hand snapshot/state_engine provided
        state_synced = True
        if act.startswith("discard:") and hand:
            tile = act.split(":", 1)[1]
            if "?" not in hand and tile not in hand and tile != tsumohai:
                return ExecutionResult(
                    action_id=aid,
                    action=act,
                    status=ExecutionStatus.REJECTED_ILLEGAL,
                    executor_name=self.name,
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    confirmed=False,
                    state_synced=False,
                    error=f"Discard tile '{tile}' not present in hero hand {hand}",
                )

        confirmed = True
        if self._on_action is not None:
            confirmed = bool(self._on_action(act, mjai_cmd))

        return ExecutionResult(
            action_id=aid,
            action=act,
            status=ExecutionStatus.CONFIRMED if confirmed else ExecutionStatus.FAILED,
            executor_name=self.name,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            confirmed=confirmed,
            state_synced=state_synced,
            error=None if confirmed else "Simulator callback rejected action",
            metadata={
                "mjai_command": mjai_cmd,
                "strategy": decision.strategy_name,
                "context": context or {},
            },
        )


class ActionDispatcher:
    """Routes DecisionResults to the active executor with duplicate protection and retry."""

    def __init__(
        self,
        executor: Optional[BaseExecutor] = None,
        max_retries: int = 1,
        history_size: int = 200,
    ) -> None:
        self._executor: BaseExecutor = executor or DryRunExecutor()
        self.max_retries = max_retries
        self._lock = threading.Lock()
        self._seen_keys_order: Deque[str] = deque(maxlen=2048)
        self._seen_keys: set[str] = set()
        self._history: Deque[ExecutionResult] = deque(maxlen=history_size)
        self._stats = {
            "dispatched": 0,
            "confirmed": 0,
            "dry_run": 0,
            "duplicates_blocked": 0,
            "illegal_blocked": 0,
            "failed": 0,
            "recovered": 0,
        }

    @property
    def executor_name(self) -> str:
        return self._executor.name

    def set_executor(self, executor: BaseExecutor) -> None:
        with self._lock:
            self._executor = executor

    def reset_dedup(self) -> None:
        with self._lock:
            self._seen_keys.clear()
            self._seen_keys_order.clear()

    def dispatch(
        self,
        decision: DecisionResult,
        dedup_key: Optional[str] = None,
        state_engine: Optional[MJAIEventStateEngine] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> ExecutionResult:
        with self._lock:
            if dedup_key is not None and dedup_key in self._seen_keys:
                res = ExecutionResult(
                    action_id=str(uuid.uuid4())[:12],
                    action=decision.best_action,
                    status=ExecutionStatus.REJECTED_DUPLICATE,
                    executor_name=self._executor.name,
                    latency_ms=0.0,
                    confirmed=False,
                    state_synced=True,
                    error=f"Duplicate action blocked for key '{dedup_key}'",
                )
                self._stats["duplicates_blocked"] += 1
                self._history.append(res)
                return res
            if dedup_key is not None:
                if len(self._seen_keys_order) == self._seen_keys_order.maxlen:
                    evicted = self._seen_keys_order.popleft()
                    self._seen_keys.discard(evicted)
                self._seen_keys_order.append(dedup_key)
                self._seen_keys.add(dedup_key)
            executor = self._executor

        attempt = 0
        last_res: Optional[ExecutionResult] = None
        while attempt <= self.max_retries:
            try:
                res = executor.execute(decision, state_engine=state_engine, context=context)
                res.retry_count = attempt
                if res.status == ExecutionStatus.FAILED and attempt < self.max_retries:
                    attempt += 1
                    last_res = res
                    continue
                if attempt > 0 and res.confirmed:
                    res.status = ExecutionStatus.RECOVERED
                last_res = res
                break
            except Exception as exc:
                last_res = ExecutionResult(
                    action_id=str(uuid.uuid4())[:12],
                    action=decision.best_action,
                    status=ExecutionStatus.FAILED,
                    executor_name=executor.name,
                    latency_ms=0.0,
                    confirmed=False,
                    retry_count=attempt,
                    state_synced=False,
                    error=str(exc),
                )
                attempt += 1

        assert last_res is not None
        with self._lock:
            self._stats["dispatched"] += 1
            if last_res.status == ExecutionStatus.DRY_RUN:
                self._stats["dry_run"] += 1
            elif last_res.status == ExecutionStatus.CONFIRMED:
                self._stats["confirmed"] += 1
            elif last_res.status == ExecutionStatus.RECOVERED:
                self._stats["recovered"] += 1
                self._stats["confirmed"] += 1
            elif last_res.status == ExecutionStatus.REJECTED_ILLEGAL:
                self._stats["illegal_blocked"] += 1
            elif last_res.status == ExecutionStatus.FAILED:
                self._stats["failed"] += 1
            self._history.append(last_res)
        return last_res

    def get_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._history)[-limit:]
        return [r.to_dict() for r in items]

    def get_stats(self) -> Dict[str, Any]:
        with self._lock:
            return {"executor": self._executor.name, **dict(self._stats)}


def create_majsoul_executor(**kwargs: Any) -> BaseExecutor:
    """Load and instantiate MajsoulExecutor from bundled consumer-runtime."""
    consumer_root = Path(__file__).resolve().parents[2]
    if str(consumer_root) not in sys.path:
        sys.path.insert(0, str(consumer_root))
    from backend.majsoul_adapter import MajsoulExecutor

    return MajsoulExecutor(**kwargs)
