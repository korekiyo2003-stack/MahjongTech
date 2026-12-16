"""Read-only Majsoul WS telemetry forwarder to RIICHI-CONSUMER-APP (:8780).

Attaches as a non-blocking mhm Hook so live match messages (.lq.FastTest.* and
.lq.ActionPrototype) flow into Consumer's MonitorController even when 1728729701
runs with `--no-exec-bridge` (skins_only). Never queries Mortal or injects input
from inside 1728729701 when `--no-exec-bridge` is active.
"""

from __future__ import annotations

from collections import deque
import copy
import os
import queue
import time
import threading
from typing import Any, Deque, Dict, List, Optional

import requests

from mhm.hook import Hook
from mhm.proto import MsgManager

_FORWARD_METHODS = (
    ".lq.ActionPrototype",
    ".lq.FastTest.authGame",
    ".lq.FastTest.enterGame",
    ".lq.FastTest.syncGame",
    ".lq.FastTest.fetchGamePlayerState",
    ".lq.FastTest.inputOperation",
    ".lq.FastTest.inputChiPengGang",
    ".lq.FastTest.clearLeaving",
    ".lq.PlayerLeaving",
    ".lq.NotifyAFKResult",
    ".lq.NotifyPlayerConnectionState",
    ".lq.NotifyGameEndResult",
    ".lq.NotifyGameTerminate",
    ".lq.Lobby.login",
    ".lq.Lobby.emailLogin",
    ".lq.Lobby.oauth2Login",
    ".lq.Lobby.fetchAccountInfo",
    ".lq.Lobby.fetchCurrentMatchInfo",
    ".lq.Lobby.matchGame",
    ".lq.Lobby.startUnifiedMatch",
    ".lq.Lobby.cancelMatch",
    ".lq.Lobby.cancelUnifiedMatch",
    ".lq.NotifyMatchGameStart",
    ".lq.NotifyAccountUpdate",
)

_EPHEMERAL_METHODS = {
    ".lq.FastTest.inputOperation",
    ".lq.FastTest.inputChiPengGang",
    ".lq.FastTest.clearLeaving",
    ".lq.PlayerLeaving",
    ".lq.NotifyAFKResult",
    ".lq.NotifyPlayerConnectionState",
    ".lq.Lobby.login",
    ".lq.Lobby.emailLogin",
    ".lq.Lobby.oauth2Login",
    ".lq.Lobby.fetchAccountInfo",
    ".lq.Lobby.fetchCurrentMatchInfo",
    ".lq.Lobby.matchGame",
    ".lq.Lobby.startUnifiedMatch",
    ".lq.Lobby.cancelMatch",
    ".lq.Lobby.cancelUnifiedMatch",
    ".lq.NotifyMatchGameStart",
    ".lq.NotifyAccountUpdate",
}


class ConsumerTelemetryHook(Hook):
    """Non-blocking background forwarder for parsed match protocol messages."""

    def __init__(self, ingest_url: str | None = None, timeout_sec: float = 2.5) -> None:
        super().__init__()
        self.ingest_url = (
            ingest_url
            or os.environ.get("CONSUMER_MONITOR_INGEST_URL", "").strip()
            or "http://127.0.0.1:8780/api/monitor/ingest"
        )
        self.resync_url = (
            self.ingest_url.rsplit("/ingest", 1)[0] + "/resync"
            if "/ingest" in self.ingest_url
            else self.ingest_url
        )
        self.timeout_sec = timeout_sec
        self._queue: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=256)
        self._hist_lock = threading.RLock()
        self._auth_msgs: List[Dict[str, Any]] = []
        self._kyoku_msgs: Deque[Dict[str, Any]] = deque(maxlen=500)
        self._consumer_was_down = False
        self._next_ping=0.
        self._stop = threading.Event()
        self._worker = threading.Thread(
            target=self._run_sender,
            name="consumer-telemetry-forwarder",
            daemon=True,
        )
        self._worker.start()

    def _record_match_msg(self, payload: Dict[str, Any]) -> None:
        method = str(payload.get("method") or "")
        if method in _EPHEMERAL_METHODS:
            return
        msg_type = int(payload.get("type") or 0)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        with self._hist_lock:
            if method == ".lq.FastTest.authGame":
                if msg_type == 2:  # MsgType.Req
                    self._auth_msgs = [payload]
                    self._kyoku_msgs.clear()
                else:
                    self._auth_msgs = [
                        m for m in self._auth_msgs if int(m.get("type") or 0) != msg_type
                    ] + [payload]
                return
            if method == ".lq.ActionPrototype" and data.get("name") == "ActionNewRound":
                self._kyoku_msgs.clear()
                self._kyoku_msgs.append(payload)
                return
            if method in (".lq.NotifyGameEndResult", ".lq.NotifyGameTerminate"):
                self._kyoku_msgs.clear()
                return
            self._kyoku_msgs.append(payload)

    def _match_history_snapshot(self) -> List[Dict[str, Any]]:
        with self._hist_lock:
            return list(self._auth_msgs) + list(self._kyoku_msgs)

    def _send_resync(self, session: requests.Session) -> None:
        hist = self._match_history_snapshot()
        if not any(x.get("method")==".lq.ActionPrototype" and (x.get("data") or {}).get("name")=="ActionNewRound" for x in hist):
            self._consumer_was_down=False
            return
        try:
            response = session.post(
                self.resync_url,
                json={"messages": hist,"force_queue":True,"state_only":True},
                timeout=max(2.0, self.timeout_sec * 4),
            )
            self._consumer_was_down = not (response.ok and response.json().get("ok"))
        except Exception:
            self._consumer_was_down = True

    def _run_sender(self) -> None:
        session = requests.Session()
        try:
            while not self._stop.is_set():
                try:
                    payload = self._queue.get(timeout=0.3)
                except queue.Empty:
                    if time.monotonic()>=self._next_ping:
                        self._next_ping=time.monotonic()+2
                        try:
                            with self._hist_lock:
                                active=any(x.get("method")==".lq.ActionPrototype" and
                                    (x.get("data") or {}).get("name")=="ActionNewRound" for x in self._kyoku_msgs)
                            resp=session.post(self.ingest_url.rsplit("/",1)[0]+"/heartbeat",
                                              json={"active":active,"pid":os.getpid()},timeout=.8)
                            resp.raise_for_status()
                            if active and (self._consumer_was_down or resp.json().get("need_resync")) and self._queue.empty():
                                self._send_resync(session)
                        except requests.RequestException:
                            session.close()
                            session=requests.Session()
                    continue
                try:
                    resp = session.post(self.ingest_url, json=payload, timeout=self.timeout_sec)
                    resp.raise_for_status()
                    reconnected = self._consumer_was_down
                    self._consumer_was_down = False
                    need_resync = False
                    if resp.ok:
                        try:
                            need_resync = bool(resp.json().get("need_resync"))
                        except Exception:
                            need_resync = False
                    if reconnected or need_resync:
                        self._consumer_was_down=True
                        if self._queue.empty():
                            self._send_resync(session)
                except Exception:
                    session.close()
                    session=requests.Session()
                    self._consumer_was_down = True
        finally:
            session.close()

    def apply(self, mger: MsgManager) -> None:
        method = str(getattr(mger.m, "method", "") or "")
        if method not in _FORWARD_METHODS:
            return
        msg_data = mger.data if isinstance(mger.data, dict) else {}
        if msg_data.get("_schema_missing") and method not in _EPHEMERAL_METHODS:
            return
        raw_type = getattr(mger.m, "type", 0)
        msg_type_val = int(raw_type.value if hasattr(raw_type, "value") else raw_type)
        payload: Dict[str, Any] = {
            "id": int(getattr(mger.m, "id", 0) or 0),
            "type": msg_type_val,
            "method": method,
            "member": int(getattr(mger, "member", 0) or 0),
            "data": copy.deepcopy(msg_data),
        }
        self._record_match_msg(payload)
        try:
            if self._queue.full():
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    pass
            self._queue.put_nowait(payload)
        except Exception:
            pass
