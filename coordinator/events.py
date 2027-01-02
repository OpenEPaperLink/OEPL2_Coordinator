# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""Event bus between the coordinator engine (threads) and the web side (asyncio): server-sent events.

publish() may be called from any thread; every subscriber gets its own bounded asyncio.Queue. A subscriber that
falls too far behind is dropped (its stream ends, the client reconnects and re-reads the state)."""
import asyncio
import threading

QUEUE_MAX = 1000


class Subscriber:
    def __init__(self, loop, kinds=None):
        self.loop, self.kinds = loop, kinds
        self.q = asyncio.Queue(QUEUE_MAX)
        self.overflow = False

    def _put(self, item):
        if self.overflow:
            return
        try:
            self.q.put_nowait(item)
        except asyncio.QueueFull:
            self.overflow = True  # the stream ends once the queue is drained; the client reconnects


class EventBus:
    def __init__(self):
        self._subs = set()
        self._lock = threading.Lock()
        self.seq = 0

    def subscribe(self, loop=None, kinds=None):
        s = Subscriber(loop or asyncio.get_running_loop(), kinds)
        with self._lock:
            self._subs.add(s)
        return s

    def unsubscribe(self, s):
        with self._lock:
            self._subs.discard(s)

    def publish(self, kind, data):
        with self._lock:
            self.seq += 1
            item = (self.seq, kind, data)
            subs = list(self._subs)
        for s in subs:
            if s.kinds is not None and kind not in s.kinds:  # (an empty set: nothing)
                continue
            try:
                s.loop.call_soon_threadsafe(s._put, item)
            except RuntimeError:  # loop closed
                self.unsubscribe(s)

    def __len__(self):
        return len(self._subs)
