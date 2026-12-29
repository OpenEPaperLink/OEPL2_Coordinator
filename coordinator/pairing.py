# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Jelmer Bruijn (jjwbruijn) and the OEPL2 contributors
"""The pairing window: new tags may only join while it is open (5 minutes, then it closes by itself)."""
import time

DEFAULT_SECONDS = 300


class PairingWindow:
    def __init__(self, seconds=DEFAULT_SECONDS, clock=time.time):
        self.seconds, self.clock = seconds, clock
        self.until = 0.0
        self.opened_at = None

    def open(self, seconds=None):
        now = self.clock()
        if not self.is_open():
            self.opened_at = now
        self.until = now + (seconds or self.seconds)

    def close(self):
        self.until = 0.0

    def is_open(self):
        return self.clock() < self.until

    def remaining(self):
        return max(0, int(round(self.until - self.clock()))) if self.is_open() else 0

    def view(self):
        o = self.is_open()
        return {"open": o, "until": self.until if o else None, "remaining": self.remaining(),
                "opened_at": self.opened_at if o else None, "duration": self.seconds}
