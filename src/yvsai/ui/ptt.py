"""Telling a held space bar from typed spaces, for push-to-talk."""

from __future__ import annotations

import time

REPEAT_GAP = 0.15
RUN = 3
LEAD = 0.7
RELEASE_GAP = 0.25


class Hold:
    def __init__(self, now=time.monotonic, releases: bool = False):
        self.now = now
        self.releases = releases
        self.recording = False
        self.typed_back = 0
        self._last: float | None = None
        self._broken = False
        self._run = 0
        self._lead = False

    def space(self) -> str:
        """A space arrived: "type" it, "start" recording (after taking back
        `typed_back` spaces), or "swallow" a repeat of a hold that is
        recording."""
        t = self.now()
        if self.recording:
            self._last = t
            return "swallow"
        last = self._last
        if last is not None and not self._broken and t - last <= REPEAT_GAP:
            self._run += 1
        else:
            self._lead = (
                last is not None and not self._broken and t - last <= LEAD
            )
            self._run = 1
        self._last = t
        self._broken = False
        if self._run >= RUN:
            self.recording = True
            self.typed_back = (self._run - 1) + (1 if self._lead else 0)
            return "start"
        return "type"

    def other(self) -> None:
        """Any other key: the spaces before it belong to the text."""
        self._broken = True
        self._run = 0

    def check(self) -> bool:
        if not self.recording or self.releases or self._last is None:
            return False
        if self.now() - self._last > RELEASE_GAP:
            self._forget()
            return True
        return False

    def release(self) -> None:
        """The terminal said the key went up."""
        self._forget()

    def reset(self) -> None:
        """Esc, or anything else that ends a hold without a release."""
        self._forget()

    def _forget(self) -> None:
        self.recording = False
        self._last = None
        self._run = 0
        self._lead = False
        self._broken = False
