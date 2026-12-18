"""Mortal v3 Konten-Grade Baseline Model Adapter (L2 Intelligence, M00).

Integrates authentic Tenhou Houou Mortal v3 (ResNet-40x192, avg_rank 2.416) via:
  1. Isolated Localhost HTTP Sidecar (http://127.0.0.1:8790 — WSL2 official libriichi +
     frozen mortal.onnx + tenpai.onnx, 0 argmax mismatches, strict AGPL-3.0 process isolation).
  2. External MJAI JSONL Subprocess (Akagi-style IPC).
  3. Honest RuleEngine Fallback when sidecar is offline (never fabricates Mortal Q-values).
"""

from __future__ import annotations

import json
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx
import numpy as np

from core.events.mjai import UnifiedAction
from core.observation.models import UnifiedObservation
from core.rules.tiles import mjai_to_tile34
from intelligence.base import BaseIntelligenceModel, ModelEvaluationOutput, RawActionEstimate
from intelligence.rule_agent.agent import RuleEngineModel


@dataclass
class MortalStatus:
    available: bool
    mode: str  # "mortal_v3_sidecar" | "subprocess_mjai" | "fallback_rule"
    sidecar_url: str = "http://127.0.0.1:8790"
    strength_tier: str = "Mortal v3 b40c192 (Tenhou Houou records; training-eval avg_rank 2.416)"
    checkpoint_path: Optional[str] = None
    note: str = ""


def _map_unified_action_to_mortal_keys(act: UnifiedAction) -> List[str]:
    """Map RIICHI-LAB UnifiedAction to candidate Mortal 46-action keys."""
    if act.type == "discard" and act.tile:
        keys = [f"discard:{act.tile}"]
        if act.tile.endswith("r"):
            keys.append(f"discard:{act.tile[:-1]}")
        return keys
    if act.type == "riichi":
        return ["riichi"]
    if act.type == "pon":
        return ["pon"]
    if act.type in ("ankan", "kakan", "daiminkan"):
        return ["kan"]
    if act.type in ("tsumo", "ron"):
        return ["hora"]
    if act.type == "kyushu_kyuhai":
        return ["ryukyoku"]
    if act.type == "pass":
        return ["pass"]
    if act.type == "chi" and act.tile and len(act.consume_tiles) == 2:
        t_called = mjai_to_tile34(act.tile) % 9
        c_ranks = sorted(mjai_to_tile34(c) % 9 for c in act.consume_tiles)
        if t_called < c_ranks[0]:
            return ["chi_low", "chi_mid", "chi_high"]
        if t_called > c_ranks[1]:
            return ["chi_high", "chi_mid", "chi_low"]
        return ["chi_mid", "chi_low", "chi_high"]
    return ["pass"]


class _SingleWriteJsonClient:
    """Keep-alive HTTP/1.1 JSON POST client that sends each request in ONE socket write.

    The sidecar listens inside WSL2; Windows reaches it through wslrelay.exe. When a request
    arrives as two writes (httpx sends headers, then body) the relay holds the body for the
    40 ms delayed-ACK of the first segment: measured 57 ms per call vs 11 ms with one write
    (TCP_NODELAY on the client does not help). /evaluate is called on every decision, so this matters.
    """

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.host, self.port, self.timeout = host, port, timeout
        self._sock: Optional[socket.socket] = None

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _connect(self, timeout: float) -> socket.socket:
        s = socket.create_connection((self.host, self.port), timeout=timeout)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return s

    def post_json(self, path: str, payload: Dict[str, Any], timeout: Optional[float] = None) -> Tuple[int, Any]:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        head = (
            f"POST {path} HTTP/1.1\r\nHost: {self.host}:{self.port}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\nConnection: keep-alive\r\n\r\n"
        ).encode("ascii")
        to = timeout or self.timeout
        for attempt in (0, 1):  # one silent reconnect if the kept-alive socket was closed by the server
            try:
                if self._sock is None:
                    self._sock = self._connect(to)
                self._sock.settimeout(to)
                self._sock.sendall(head + body)
                return self._read_response(self._sock)
            except (OSError, ValueError):
                self.close()
                if attempt == 1:
                    raise
        raise OSError("unreachable")

    @staticmethod
    def _read_response(sock: socket.socket) -> Tuple[int, Any]:
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                raise ValueError("connection closed")
            buf += chunk
        head, _, rest = buf.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        status = int(lines[0].split()[1])
        length = 0
        for line in lines[1:]:
            k, _, v = line.partition(":")
            if k.strip().lower() == "content-length":
                length = int(v.strip())
        while len(rest) < length:
            chunk = sock.recv(65536)
            if not chunk:
                raise ValueError("connection closed")
            rest += chunk
        return status, json.loads(rest[:length].decode("utf-8")) if length else None


class MortalModelAdapter(BaseIntelligenceModel):
    """Unified adapter for Konten-grade Mortal v3 decisions + tenpai.onnx risk signals (M00)."""

    model_id = "M00_mortal_v3"
    backend = "mortal_v3_konten"
    includes_risk_and_rank = True

    def __init__(
        self,
        checkpoint_path: Optional[str | Path] = None,
        subprocess_cmd: Optional[List[str]] = None,
        sidecar_url: str = "http://127.0.0.1:8790",
        timeout_sec: float = 1.5,
    ) -> None:
        self.checkpoint_path = Path(checkpoint_path) if checkpoint_path else None
        self.subprocess_cmd = list(subprocess_cmd) if subprocess_cmd else None
        self.sidecar_url = sidecar_url.rstrip("/")
        self.timeout_sec = timeout_sec

        self._http = httpx.Client(base_url=self.sidecar_url, timeout=timeout_sec)
        _u = urlparse(self.sidecar_url)
        self._fast = _SingleWriteJsonClient(_u.hostname or "127.0.0.1", _u.port or 8790, timeout_sec)
        self._fallback = RuleEngineModel()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._sidecar_online: bool = False
        self._last_probe_ts: float = 0.0
        self._mode: str = "fallback_rule"
        self._note: str = "等待连接 Mortal v3 ONNX 魂天引擎 (127.0.0.1:8790)"
        self.probe_sidecar(force=True)

    def probe_sidecar(self, force: bool = False) -> bool:
        now = time.time()
        if not force and (now - self._last_probe_ts) < 5.0:
            return self._sidecar_online
        self._last_probe_ts = now
        try:
            r = self._http.get("/health", timeout=0.6)
            if r.status_code == 200 and r.json().get("status") == "ok":
                self._sidecar_online = True
                self._mode = "mortal_v3_sidecar"
                self._note = f"已连接 Mortal v3 魂天引擎 ({r.json().get('engine')})"
                return True
        except Exception:
            pass
        self._sidecar_online = False
        if self._mode == "mortal_v3_sidecar":
            self._mode = "fallback_rule"
        self._note = "Mortal v3 Sidecar (127.0.0.1:8790) 未运行，自动回退至内置融合引擎"
        return False

    def status(self) -> MortalStatus:
        self.probe_sidecar(force=False)
        return MortalStatus(
            available=self._sidecar_online,
            mode=self._mode,
            sidecar_url=self.sidecar_url,
            checkpoint_path=str(self.checkpoint_path) if self.checkpoint_path else "checkpoints/mortal/mortal.onnx",
            note=self._note,
        )

    def close(self) -> None:
        try:
            self._http.close()
            self._fast.close()
        except Exception:
            pass
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.0)
            except Exception:
                pass
            self._proc = None

    def evaluate(
        self,
        obs: UnifiedObservation,
        feature_tensor: Optional[np.ndarray] = None,
        action_mask: Optional[np.ndarray] = None,
        event_history: Optional[List[str]] = None,
    ) -> ModelEvaluationOutput:
        # Path 1: Real Konten-grade Mortal v3 Sidecar (exact libriichi v3 + mortal.onnx + tenpai.onnx)
        if event_history and self.probe_sidecar(force=False):
            try:
                # Slice to last start_kyoku (plus start_game) for ultra-fast stateless exact replay
                kyoku_events = self._slice_current_kyoku(event_history)
                status_code, data = self._fast.post_json("/evaluate", {"seat": obs.seat, "events": kyoku_events})
                if status_code == 200 and isinstance(data, dict):
                    act_scores = data.get("actions") or {}
                    tenpai_data = data.get("tenpai") or {}
                    rule_meta = self._fallback.evaluate(obs)

                    estimates: Dict[str, RawActionEstimate] = {}
                    for act in obs.legal_actions:
                        cand_keys = _map_unified_action_to_mortal_keys(act)
                        hit = None
                        for k in cand_keys:
                            if k in act_scores:
                                hit = act_scores[k]
                                break
                        base = rule_meta.estimates.get(act.key())
                        if hit is not None:
                            q_norm = float(hit["q_norm"])
                            prob = float(hit["prob"])
                            q_raw = float(hit["q_raw"])
                            note = f"Mortal v3 魂天策略 {prob:.1%} (Q={q_raw:+.2f})"
                            if base and base.note:
                                note = f"{note} · {base.note}"
                            estimates[act.key()] = RawActionEstimate(
                                action=act,
                                q_value=round(q_norm, 4),
                                win_prob=base.win_prob if base else round(min(0.85, prob), 4),
                                expected_points=base.expected_points if base else float(obs.own_hand.expected_win_points or 3900),
                                uncertainty=round(max(0.02, 0.18 * (1.0 - prob)), 4),
                                source="mortal_v3_konten",
                                note=note,
                                q_raw=round(q_raw, 5),
                                policy_prob=round(prob, 5),
                            )
                        elif base is not None:
                            estimates[act.key()] = base

                    return ModelEvaluationOutput(
                        model_id="M00_mortal_v3",
                        backend="mortal_v3_konten_onnx",
                        estimates=estimates,
                        includes_risk_and_rank=True,
                        raw_metadata={
                            "mode": "mortal_v3_sidecar",
                            "sidecar_latency_ms": data.get("latency_ms", 0.0),
                            "engine": data.get("engine"),
                            "best_action": data.get("best_action"),
                            "tenpai_onnx": tenpai_data,
                        },
                    )
            except Exception:
                self._sidecar_online = False
                # label the fallback honestly: this decision did NOT come from the sidecar
                self._mode = "fallback_rule"
                self._note = "Mortal v3 Sidecar 请求失败（进程已退出或超时），本次回退至内置融合引擎"

        # Path 2: Honest fallback to RuleEngine when sidecar is offline
        fb = self._fallback.evaluate(obs)
        return ModelEvaluationOutput(
            model_id=self.model_id,
            backend="mortal_fallback_rule",
            estimates=fb.estimates,
            includes_risk_and_rank=False,
            # Path 2 never carries the sidecar label, whatever the probe state was (e.g. non-200 reply)
            raw_metadata={"mode": "fallback_rule" if self._mode == "mortal_v3_sidecar" else self._mode, "note": self._note},
        )

    @staticmethod
    def _slice_current_kyoku(events: List[str]) -> List[str]:
        """Keep start_game + everything from the most recent start_kyoku onward."""
        last_start = 0
        for i in range(len(events) - 1, -1, -1):
            if '"start_kyoku"' in events[i]:
                last_start = i
                break
        sliced = events[last_start:]
        if not sliced or '"start_game"' not in sliced[0]:
            sliced = ['{"type":"start_game"}'] + sliced
        return sliced
