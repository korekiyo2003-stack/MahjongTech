"""Deliver sanitized game events only to the HUD verified by our desktop process."""

from __future__ import annotations

from collections import deque
import copy
import os
import queue
import time
import threading
from typing import Any, Deque, Dict, List, Optional

import json
import hmac
import http.client
import secrets
import sys

_ACCOUNT_METHODS = {
    ".lq.Lobby.login",
    ".lq.Lobby.emailLogin",
    ".lq.Lobby.oauth2Login",
    ".lq.Lobby.fastLogin",
    ".lq.Lobby.fetchAccountInfo",
    ".lq.NotifyAccountUpdate",
}


def _number(value):
    # Protobuf JSON renders int64 values as decimal strings.
    if type(value) is int:
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 20:
        return int(value)
    return None


def _telemetry_data(method, data):
    """Do not queue authentication messages, cookies, or login tokens in match history."""
    if method == ".lq.FastTest.authGame":
        return {k: copy.deepcopy(data[k]) for k in ("account_id", "seat_list") if k in data}
    if method.startswith(".lq.Lobby.") or method == ".lq.NotifyAccountUpdate":
        out = {}
        if method == ".lq.Lobby.fetchCurrentMatchInfo":
            # Only the queue state is needed. Never forward match IDs or player details.
            # Lobby population and profile metadata are not queue acknowledgements.
            def active(item):
                return isinstance(item, dict) and any(
                    isinstance(item.get(k), (str, int)) and not isinstance(item[k], bool)
                    and str(item[k]).strip() not in ("", "0")
                    for k in ("uuid", "game_uuid", "match_sid"))
            entries = data.get("matches")
            out["in_match"] = not data.get("error") and (
                data.get("in_match") is True or ("in_match" not in data and (
                    active(data.get("match_info")) or
                    (isinstance(entries, list) and any(active(m) for m in entries)))))
        acc = data.get("account", data)
        if isinstance(acc, dict):
            acc = acc.get("update", acc)
        if method in _ACCOUNT_METHODS and isinstance(acc, dict):
            for key in ("level", "level3"):
                if isinstance(acc.get(key), dict) and (rank := _number(acc[key].get("id"))) is not None:
                    out[key] = {"id": rank}
            if (gold := _number(acc.get("gold"))) is not None:
                out["gold"] = gold
            numerical = acc.get("numerical")
            for item in numerical if isinstance(numerical, list) else ():
                if isinstance(item, dict) and item.get("id") in (100002, "100002"):
                    if (gold := _number(item.get("final"))) is not None:
                        out["gold"] = gold
        if error := data.get("error"):
            code = _number(error.get("code")) if isinstance(error, dict) else _number(error)
            out["error"] = {"code": code if code is not None else -1}
        return out
    return copy.deepcopy(data)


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
    *_ACCOUNT_METHODS,
    ".lq.Lobby.fetchCurrentMatchInfo",
    ".lq.Lobby.matchGame",
    ".lq.Lobby.startUnifiedMatch",
    ".lq.Lobby.cancelMatch",
    ".lq.Lobby.cancelUnifiedMatch",
    ".lq.NotifyMatchGameStart",
)

_EPHEMERAL_METHODS = {
    ".lq.FastTest.inputOperation",
    ".lq.FastTest.inputChiPengGang",
    ".lq.FastTest.clearLeaving",
    ".lq.PlayerLeaving",
    ".lq.NotifyAFKResult",
    ".lq.NotifyPlayerConnectionState",
    *_ACCOUNT_METHODS,
    ".lq.Lobby.fetchCurrentMatchInfo",
    ".lq.Lobby.matchGame",
    ".lq.Lobby.startUnifiedMatch",
    ".lq.Lobby.cancelMatch",
    ".lq.Lobby.cancelUnifiedMatch",
    ".lq.NotifyMatchGameStart",
}


class ConsumerTelemetryHook(Hook):
    """Non-blocking background forwarder for parsed match protocol messages."""

    def __init__(self, timeout_sec: float = 2.5, *, control=None, session_key=None) -> None:
        super().__init__()
        self._key = (session_key or os.environ.pop("MT_HUD_SESSION", "")).encode("ascii")
        self._port = 0
        self._control = control if control is not None else sys.stdin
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
        if self._key and self._control is not None:
            threading.Thread(target=self._watch_port, name="hud-control", daemon=True).start()
            self._worker.start()

    def _watch_port(self):
        # Only the parent writes to this pipe. Never guess an address on disconnect.
        try:
            while not self._stop.is_set():
                raw = self._control.readline()
                if not raw:
                    return
                port = int(raw)
                self._port = port if 1024 <= port <= 65535 else 0
                self._consumer_was_down = True
        except (OSError, ValueError):
            return
        finally:
            self._port = 0
            self._stop.set()

    def _post(self, route, body, timeout):
        port = self._port
        if not port or not self._key:
            raise ConnectionError("HUD not ready")
        # Verify on the same TCP connection. No redirects, environment proxies,
        # or transparent reconnects after the identity check.
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            challenge = secrets.token_hex(16)
            conn.request("GET", "/api/monitor/identity?challenge=" + challenge)
            response = conn.getresponse()
            proof = response.read(1025)
            expected = hmac.digest(self._key, challenge.encode("ascii"), "sha256").hex()
            if (response.status != 200 or len(proof) > 1024 or response.will_close
                    or not hmac.compare_digest(proof, expected.encode("ascii"))
                    or conn.sock is None or self._port != port or self._stop.is_set()):
                raise ConnectionError("HUD identity was not confirmed")
            conn.auto_open = False
            conn.request("POST", "/api/monitor/" + route, json.dumps(body).encode("utf-8"),
                         {"Content-Type": "application/json", "Connection": "close"})
            response = conn.getresponse()
            if response.status != 200:
                raise ConnectionError("HUD rejected telemetry")
            result = json.loads(response.read(4 << 20))
            if not isinstance(result, dict):
                raise ValueError("Invalid HUD response")
            return result
        finally:
            conn.close()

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

    def _send_resync(self) -> None:
        hist = self._match_history_snapshot()
        if not any(x.get("method") == ".lq.ActionPrototype" and
                   (x.get("data") or {}).get("name") == "ActionNewRound" for x in hist):
            self._consumer_was_down = False
            return
        response = self._post("resync", {"messages": hist, "force_queue": True, "state_only": True},
                              max(2.0, self.timeout_sec * 4))
        self._consumer_was_down = not response.get("ok")

    def _run_sender(self) -> None:
        while not self._stop.is_set():
            try:
                try:
                    payload = self._queue.get(timeout=0.3)
                except queue.Empty:
                    if time.monotonic() < self._next_ping:
                        continue
                    self._next_ping = time.monotonic() + 2
                    with self._hist_lock:
                        active = any(x.get("method") == ".lq.ActionPrototype" and
                                     (x.get("data") or {}).get("name") == "ActionNewRound"
                                     for x in self._kyoku_msgs)
                    resp = self._post("heartbeat", {"active": active, "pid": os.getpid()}, .8)
                else:
                    resp = self._post("ingest", payload, self.timeout_sec)
                if self._consumer_was_down or resp.get("need_resync"):
                    self._consumer_was_down = True
                    if self._queue.empty():
                        self._send_resync()
            except (OSError, ValueError, http.client.HTTPException):
                self._consumer_was_down = True

    def apply(self, mger: MsgManager) -> None:
        if not self._key or self._stop.is_set():
            return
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
            "data": _telemetry_data(method, msg_data),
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
