from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta

from .observe import SourceObservation


class FlameObservationWindow:
    """Bounded handoff from live detection to the localization worker."""

    def __init__(
        self, expected: set[int], at: datetime, previous_ms: int, wait_ms: int, started: float
    ) -> None:
        self.expected = frozenset(expected)
        self.confirmed_at = at
        self.max_skew = timedelta(milliseconds=previous_ms)
        self.earliest = at - timedelta(milliseconds=previous_ms)
        self.latest = at + timedelta(milliseconds=wait_ms)
        self.deadline = started + wait_ms / 1000
        self._frames: dict[int, object] = {}
        self._sources: dict[int, SourceObservation] = {}
        self._lock = threading.Lock()
        self._ready = threading.Event()

    @property
    def done(self) -> bool:
        return self._ready.is_set() or time.monotonic() >= self.deadline

    def offer(self, frames, sources: list[SourceObservation]) -> None:
        with self._lock:
            if self.done:
                return
            by_id = {frame.camera_id: frame for frame in frames}
            for source in sources:
                cid = source.camera_id
                frame = by_id.get(cid)
                if (
                    cid not in self.expected
                    or source.class_name != "fire"
                    or not self.earliest <= source.captured_at <= self.latest
                    or frame is None
                    or frame.captured_at != source.captured_at
                    or (frame.width, frame.height) != (source.image_width, source.image_height)
                ):
                    continue
                prior = self._sources.get(cid)
                if prior is None or source.captured_at >= prior.captured_at:
                    self._frames[cid] = frame
                    self._sources[cid] = source
            if len(self._coherent_sources()) == len(self.expected):
                self._ready.set()

    def _coherent_sources(self) -> list[SourceObservation]:
        ordered = sorted(self._sources.values(), key=lambda item: item.captured_at)
        groups = [
            [item for item in ordered[index:] if item.captured_at - first.captured_at <= self.max_skew]
            for index, first in enumerate(ordered)
        ]
        return max(
            groups,
            key=lambda group: (len(group), -sum(abs((item.captured_at - self.confirmed_at).total_seconds())
                                                 for item in group)),
            default=[],
        )

    def collect(self):
        self._ready.wait(timeout=max(0.0, self.deadline - time.monotonic()))
        with self._lock:
            self._ready.set()
            sources = self._coherent_sources()
            return [self._frames[item.camera_id] for item in sources], sources
