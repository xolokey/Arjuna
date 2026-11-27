"""In-process pub/sub for real-time updates (SSE / WebSocket fan-out)."""
from __future__ import annotations

import asyncio
import logging
from collections import deque
from typing import Any

from .domain import utcnow

log = logging.getLogger("bus")


class EventBus:
    def __init__(self, history: int = 1000, queue_size: int = 1000) -> None:
        self._subs: set[asyncio.Queue] = set()
        self._history: deque[dict] = deque(maxlen=history)
        self._seq = 0
        self._queue_size = queue_size

    def publish(self, type_: str, data: Any) -> dict:
        self._seq += 1
        msg = {"seq": self._seq, "at": utcnow().isoformat(), "type": type_, "data": data}
        self._history.append(msg)
        for q in list(self._subs):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                # A slow consumer must never block operations: drop it; it can reconnect with Last-Event-ID.
                self._subs.discard(q)
                log.warning("dropping slow subscriber")
        return msg

    def subscribe(self, last_seq: int | None = None) -> asyncio.Queue:
        """last_seq=None: live only. Otherwise replay retained history after last_seq first."""
        q: asyncio.Queue = asyncio.Queue(maxsize=self._queue_size)
        if last_seq is not None:
            for msg in self._history:
                if msg["seq"] > last_seq:
                    q.put_nowait(msg)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    def recent(self, limit: int = 100) -> list[dict]:
        return list(self._history)[-limit:]

    @property
    def subscriber_count(self) -> int:
        return len(self._subs)
