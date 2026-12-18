"""Async EventBus & WebSocket Broadcast Hub for Multi-Window Terminal Sync (Monitor API)."""

from __future__ import annotations

import asyncio
from collections import deque
from typing import Any, Deque, Dict, List, Set

from fastapi import WebSocket


class EventBus:
    """Broadcasts state snapshots, decision traces, and training telemetry to all terminal windows."""

    def __init__(self, max_history: int = 300) -> None:
        self._connections: Set[WebSocket] = set()
        self._sse_subscribers: Set[asyncio.Queue] = set()
        self._trace_history: Deque[Dict[str, Any]] = deque(maxlen=max_history)

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._connections.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._connections.discard(ws)

    def record_trace(self, trace: Dict[str, Any]) -> None:
        self._trace_history.append(trace)

    def recent_traces(self, limit: int = 80) -> List[Dict[str, Any]]:
        items = list(self._trace_history)
        return items[-limit:]

    @property
    def client_count(self) -> int:
        return len(self._connections) + len(self._sse_subscribers)

    def subscribe_sse(self, maxsize: int = 64) -> "asyncio.Queue[Dict[str, Any]]":
        q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self._sse_subscribers.add(q)
        return q

    def unsubscribe_sse(self, q: "asyncio.Queue[Dict[str, Any]]") -> None:
        self._sse_subscribers.discard(q)

    async def broadcast(self, event_type: str, data: Dict[str, Any]) -> None:
        payload = {"event": event_type, "data": data}
        if self._sse_subscribers:
            for q in list(self._sse_subscribers):
                try:
                    if q.full():
                        try:
                            q.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    q.put_nowait(payload)
                except Exception:
                    self._sse_subscribers.discard(q)
        if not self._connections:
            return
        dead: List[WebSocket] = []
        for ws in list(self._connections):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._connections.discard(ws)
