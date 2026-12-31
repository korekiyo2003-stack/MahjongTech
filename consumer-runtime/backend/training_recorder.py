"""Optional, per-session JSON Lines training data recorder.

Buffers per-decision state snapshots and Mortal policy labels during a kyoku,
backfills next-decision shanten changes and final round outcome (hora / deal-in /
ryukyoku), and appends complete JSON Lines samples without overwriting existing files.
"""

from __future__ import annotations

from collections import deque
import json
import logging
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Sequence
import uuid

_DATA_HOME = Path(os.environ.get("MAHJONGTECH_HOME") or (Path(os.environ.get("LOCALAPPDATA", ".")) / "MahjongTech" / "Consumer"))
_VENDOR_ROOT = Path(__file__).resolve().parents[1] / "vendor"
if _VENDOR_ROOT.is_dir() and str(_VENDOR_ROOT) not in sys.path:
    sys.path.insert(0, str(_VENDOR_ROOT))

from core.rules.shanten import calculate_shanten_34  # noqa: E402
from mortal_integration.decision_engine import DecisionResult  # noqa: E402
from mortal_integration.mjai_state_engine import MJAIEventStateEngine, hand_to_tehai34  # noqa: E402

_logger = logging.getLogger("consumer.training_recorder")

DEFAULT_TRAINING_DATA_DIR = str(_DATA_HOME / "training_data")


def replay_collection_enabled() -> bool:
    """Require a valid opt-in and honor either desktop or relay switching it off."""
    home = Path(os.environ.get("MAHJONGTECH_HOME") or _DATA_HOME)
    relay = Path(os.environ.get("RELAY_DATA") or (home / "relay"))
    opted_in = False
    for path, nested in ((home / "settings.json", False), (relay / "skin-flags.json", True)):
        try:
            flags = json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError, RecursionError):
            return False
        if nested and isinstance(flags, dict):
            flags = flags.get("base")
        if not isinstance(flags, dict) or flags.get("collect_replays") is not True:
            return False
        opted_in = True
    return opted_in


def default_training_data_dir() -> str:
    env_dir = os.environ.get("RIICHI_TRAINING_DATA_DIR", "").strip()
    if env_dir:
        return env_dir
    profile = os.environ.get("RIICHI_PROFILE", "default").strip() or "default"
    if profile != "default":
        return str(Path(DEFAULT_TRAINING_DATA_DIR) / profile)
    return DEFAULT_TRAINING_DATA_DIR


def _compute_shanten(
    hand_tiles: Sequence[str],
    tsumohai: Optional[str],
    melds_count: int,
    *,
    drop_tile: Optional[str] = None,
) -> Optional[int]:
    """Compute exact 34-tile shanten, optionally after discarding `drop_tile`."""
    tiles = [str(t) for t in hand_tiles if t and t != "?"]
    if tsumohai and tsumohai != "?" and (len(tiles) % 3 == 1):
        tiles.append(str(tsumohai))
    if drop_tile:
        target = str(drop_tile)
        try:
            tiles.remove(target)
        except ValueError:
            pass
    if not tiles:
        return None
    try:
        counts34 = hand_to_tehai34(tiles)
        if sum(counts34) <= 0:
            return None
        return int(calculate_shanten_34(counts34, melds_count=int(melds_count)))
    except Exception:
        return None


def _serialize_melds(state_engine: MJAIEventStateEngine) -> List[List[Dict[str, Any]]]:
    out: List[List[Dict[str, Any]]] = []
    for seat_melds in state_engine.melds:
        seat_list: List[Dict[str, Any]] = []
        for m in seat_melds:
            seat_list.append(
                {
                    "kind": str(getattr(m, "kind", "")),
                    "pai": str(getattr(m, "pai", "")),
                    "consumed": [str(x) for x in (getattr(m, "consumed", None) or ())],
                    "from_seat": getattr(m, "from_seat", None),
                }
            )
        out.append(seat_list)
    return out


class TrainingDataRecorder:
    """Append-only JSONL decision sample collector with kyoku outcome backfilling."""

    def __init__(
        self,
        output_dir: Optional[str | Path] = None,
        *,
        enabled: bool = False,
    ) -> None:
        self._lock = threading.RLock()
        self.enabled: bool = bool(enabled)
        self.output_dir: Path = Path(output_dir or default_training_data_dir())
        self._session_id: str = uuid.uuid4().hex[:8]
        self._current_file: Optional[Path] = None
        self._pending_samples: List[Dict[str, Any]] = []
        self._current_kyoku_uid: Optional[str] = None
        self._current_outcome: Optional[Dict[str, Any]] = None
        self._round_outcomes: List[Dict[str, Any]] = []
        self._scores_before_outcome: Optional[List[int]] = None

        self._flushed_count: int = 0
        self._rounds_flushed: int = 0
        self._last_sample_ts_ms: Optional[int] = None
        self._outcome_counts: Dict[str, int] = {
            "hora_self": 0,
            "deal_in": 0,
            "hora_other": 0,
            "ryukyoku": 0,
            "incomplete": 0,
        }
        self._recent_flushed: Deque[Dict[str, Any]] = deque(maxlen=20)
        self._files_written: List[str] = []

    def set_config(
        self,
        *,
        enabled: Optional[bool] = None,
        output_dir: Optional[str | Path] = None,
    ) -> None:
        with self._lock:
            if enabled is not None:
                self.enabled = bool(enabled)
                if not self.enabled:
                    self._clear_pending()
            if output_dir is not None:
                new_dir = Path(str(output_dir).strip())
                if new_dir != self.output_dir:
                    if self._pending_samples:
                        self.flush_pending(reason="dir_changed")
                    self.output_dir = new_dir
                    self._current_file = None

    def _clear_pending(self) -> None:
        self._pending_samples.clear()
        self._current_outcome = None
        self._round_outcomes = []
        self._scores_before_outcome = None
        self._current_kyoku_uid = None

    def _can_collect(self) -> bool:
        if self.enabled and replay_collection_enabled():
            return True
        self._clear_pending()
        return False

    def _ensure_session_file(self) -> Path:
        if self._current_file is not None and self._current_file.parent == self.output_dir:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            return self._current_file

        self.output_dir.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y%m%d_%H%M%S")
        candidate = self.output_dir / f"training_samples_{ts}_{self._session_id}.jsonl"
        suffix = 1
        while candidate.exists():
            candidate = self.output_dir / f"training_samples_{ts}_{self._session_id}_{suffix}.jsonl"
            suffix += 1
        self._current_file = candidate
        if str(candidate) not in self._files_written:
            self._files_written.append(str(candidate))
        return candidate

    def start_kyoku(self, state_engine: MJAIEventStateEngine) -> None:
        """Finalize any lingering samples from previous kyoku and reset outcome tracking."""
        with self._lock:
            if not self._can_collect():
                return
            if self._pending_samples:
                self.flush_pending(state_engine=state_engine, reason="next_kyoku_started")
            self._current_kyoku_uid = f"k{state_engine.kyoku_count}_{uuid.uuid4().hex[:6]}"
            self._current_outcome = None
            self._round_outcomes = []
            self._scores_before_outcome = list(state_engine.scores)

    def on_decision(
        self,
        *,
        state_engine: MJAIEventStateEngine,
        decision: DecisionResult,
        record: Dict[str, Any],
        operation_list: Sequence[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        """Capture state, Mortal decision, and immediate shanten delta for one decision step."""
        with self._lock:
            if not self._can_collect():
                return None

            hero_seat = int(state_engine.hero_seat)
            hand_tiles = [str(t) for t in state_engine.hands[hero_seat]]
            tsumohai = state_engine.tsumohai[hero_seat]
            melds_count = len(state_engine.melds[hero_seat])

            shanten_before = _compute_shanten(hand_tiles, tsumohai, melds_count)
            if shanten_before is None:
                m_sh = (decision.model_status or {}).get("shanten")
                if isinstance(m_sh, int):
                    shanten_before = int(m_sh)

            discard_tile: Optional[str] = None
            best = str(decision.best_action or "")
            if best.startswith("discard:"):
                discard_tile = best.split(":", 1)[1]
            elif best == "riichi" and record.get("riichi_discard_tile"):
                discard_tile = str(record["riichi_discard_tile"])

            shanten_after = (
                _compute_shanten(hand_tiles, tsumohai, melds_count, drop_tile=discard_tile)
                if discard_tile
                else shanten_before
            )
            delta_immediate = (
                int(shanten_after - shanten_before)
                if shanten_before is not None and shanten_after is not None
                else None
            )

            if self._pending_samples and shanten_before is not None:
                prev = self._pending_samples[-1]
                prev_sh = prev.get("shanten")
                if isinstance(prev_sh, dict):
                    prev_sh["next_decision"] = shanten_before
                    if prev_sh.get("before") is not None:
                        prev_sh["delta_to_next"] = int(shanten_before - int(prev_sh["before"]))

            if not self._current_kyoku_uid:
                self._current_kyoku_uid = f"k{state_engine.kyoku_count}_{uuid.uuid4().hex[:6]}"
            if self._scores_before_outcome is None:
                self._scores_before_outcome = list(state_engine.scores)

            sample: Dict[str, Any] = {
                "sample_id": record.get("id") or uuid.uuid4().hex[:10],
                "ts_ms": int(record.get("ts_ms") or time.time() * 1000),
                "kyoku_uid": self._current_kyoku_uid,
                "step_index": len(self._pending_samples),
                "execution_mode": record.get("execution_mode", "simulation"),
                "game_state": {
                    "hand_tiles": hand_tiles,
                    "tsumohai": tsumohai,
                    "melds": _serialize_melds(state_engine),
                    "discards": [[str(t) for t in pile] for pile in state_engine.discards],
                    "table": {
                        "hero_seat": hero_seat,
                        "is_3p": bool(state_engine.is_3p),
                        "bakaze": state_engine.bakaze,
                        "kyoku": int(state_engine.kyoku),
                        "honba": int(state_engine.honba),
                        "kyotaku": int(state_engine.kyotaku),
                        "oya": int(state_engine.oya),
                        "scores": [int(s) for s in state_engine.scores],
                        "dora_markers": [str(d) for d in state_engine.dora_markers],
                        "riichi_declared": [bool(x) for x in state_engine.riichi_declared],
                        "riichi_accepted": [bool(x) for x in state_engine.riichi_accepted],
                        "hero_junme": int(state_engine.junme[hero_seat]),
                        "discards_count": [len(d) for d in state_engine.discards],
                        "event_type": record.get("event_type"),
                    },
                    "operation_list": list(operation_list),
                },
                "mortal_decision": {
                    "best_action": best,
                    "mortal_best_action": decision.mortal_best_action,
                    "overridden_by_strategy": bool(decision.overridden_by_strategy),
                    "strategy_name": decision.strategy_name,
                    "q_raw": round(float(decision.q_raw), 6),
                    "q_norm": round(float(decision.q_norm), 6),
                    "probability": round(float(decision.probability), 6),
                    "riichi_discard_tile": record.get("riichi_discard_tile"),
                    "available_actions": list(decision.available_actions),
                    "candidates": [c.to_dict() for c in decision.action_candidates[:6]],
                    "tenpai": decision.tenpai.to_dict(),
                },
                "shanten": {
                    "before": shanten_before,
                    "after_action": shanten_after,
                    "delta_immediate": delta_immediate,
                    "next_decision": None,
                    "delta_to_next": None,
                    "at_kyoku_end": None,
                    "delta_to_kyoku_end": None,
                },
                "outcome": None,
            }
            self._pending_samples.append(sample)
            self._last_sample_ts_ms = sample["ts_ms"]
            return sample

    def on_table_outcome_event(
        self,
        ev: Dict[str, Any],
        state_engine: MJAIEventStateEngine,
    ) -> None:
        """Record hora (和牌 / 放铳 / 他家和牌) or ryukyoku (流局) for current kyoku."""
        ev_type = str(ev.get("type") or "")
        if ev_type not in ("hora", "ryukyoku"):
            return
        with self._lock:
            if not self._can_collect():
                return
            hero_seat = int(state_engine.hero_seat)
            deltas = ev.get("deltas")
            hero_delta = 0
            if isinstance(deltas, list) and 0 <= hero_seat < len(deltas):
                hero_delta = int(deltas[hero_seat])
            elif self._scores_before_outcome and hero_seat < len(state_engine.scores):
                hero_delta = int(state_engine.scores[hero_seat] - self._scores_before_outcome[hero_seat])

            actor = ev.get("actor")
            target = ev.get("target")
            if ev_type == "ryukyoku":
                result_label = "ryukyoku"
                win_kind = "ryukyoku"
            else:
                if actor is not None and int(actor) == hero_seat:
                    result_label = "hora_self"
                    win_kind = "tsumo" if ev.get("zimo",target is None or int(target) == hero_seat) else "ron"
                elif target is not None and int(target) == hero_seat:
                    result_label = "deal_in"
                    win_kind = "deal_in"
                else:
                    result_label = "hora_other"
                    win_kind = "other_hora"

            entry = {
                "result": result_label,
                "raw_event": ev_type,
                "win_kind": win_kind,
                "actor": int(actor) if actor is not None else None,
                "target": int(target) if target is not None else None,
                "pai": ev.get("pai"),
                "deltas": [int(d) for d in deltas] if isinstance(deltas, list) else None,
                "hero_score_delta": hero_delta,
                "scores_after": [int(s) for s in state_engine.scores],
            }
            self._round_outcomes.append(entry)

            # Prioritize hero's direct outcome (hora_self / deal_in) if multiple events fire
            priority = {"hora_self": 4, "deal_in": 3, "ryukyoku": 2, "hora_other": 1}
            if self._current_outcome is None or (
                priority.get(result_label, 0) >= priority.get(str(self._current_outcome.get("result")), 0)
            ):
                if len(self._round_outcomes) > 1:
                    # Aggregate hero_score_delta across multiple ron events
                    total_delta = sum(
                        int(o.get("hero_score_delta") or 0) for o in self._round_outcomes
                    )
                    entry = dict(entry)
                    entry["hero_score_delta"] = total_delta
                    entry["multi_events"] = len(self._round_outcomes)
                self._current_outcome = entry

    def on_kyoku_end(
        self,
        state_engine: Optional[MJAIEventStateEngine] = None,
        *,
        reason: str = "end_kyoku",
    ) -> int:
        """Backfill outcome and final shanten progression onto pending samples and flush to JSONL."""
        return self.flush_pending(state_engine=state_engine, reason=reason)

    def flush_pending(
        self,
        *,
        state_engine: Optional[MJAIEventStateEngine] = None,
        reason: str = "manual_flush",
    ) -> int:
        """Write buffered samples to the append-only JSONL file and return count written."""
        with self._lock:
            if not self._pending_samples or not self._can_collect():
                return 0

            outcome = dict(self._current_outcome) if self._current_outcome else {
                "result": "incomplete",
                "raw_event": reason,
                "hero_score_delta": 0,
                "scores_after": list(state_engine.scores) if state_engine else None,
            }
            outcome_key = str(outcome.get("result") or "incomplete")

            end_shanten: Optional[int] = None
            if state_engine is not None:
                hero_seat = int(state_engine.hero_seat)
                end_shanten = _compute_shanten(
                    state_engine.hands[hero_seat],
                    state_engine.tsumohai[hero_seat],
                    len(state_engine.melds[hero_seat]),
                )

            path = self._ensure_session_file()
            written = 0
            try:
                with path.open("a", encoding="utf-8") as fh:
                    for sample in self._pending_samples:
                        sh_block = sample.get("shanten")
                        if isinstance(sh_block, dict) and end_shanten is not None:
                            sh_block["at_kyoku_end"] = end_shanten
                            if sh_block.get("before") is not None:
                                sh_block["delta_to_kyoku_end"] = int(
                                    end_shanten - int(sh_block["before"])
                                )
                        sample["outcome"] = dict(outcome)
                        fh.write(json.dumps(sample, ensure_ascii=False) + "\n")
                        self._recent_flushed.append(sample)
                        written += 1
                    fh.flush()
            except Exception as exc:
                _logger.warning("TrainingDataRecorder flush failed: %s", exc)
                return 0

            self._flushed_count += written
            self._rounds_flushed += 1
            if outcome_key in self._outcome_counts:
                self._outcome_counts[outcome_key] += written
            else:
                self._outcome_counts["incomplete"] += written
            self._clear_pending()
            return written

    def get_stats(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "enabled": self.enabled,
                "output_dir": str(self.output_dir),
                "current_file": str(self._current_file) if self._current_file else None,
                "buffered_count": len(self._pending_samples),
                "flushed_count": int(self._flushed_count),
                "rounds_flushed": int(self._rounds_flushed),
                "outcome_counts": dict(self._outcome_counts),
                "last_sample_ts_ms": self._last_sample_ts_ms,
                "files_written": list(self._files_written),
            }

    def get_recent_samples(self, limit: int = 10) -> List[Dict[str, Any]]:
        with self._lock:
            if limit <= 0:
                return []
            return list(self._recent_flushed)[-limit:]
