from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from .observe import SourceObservation

if TYPE_CHECKING:
    from ..detection.ingest import FrameShot

Matched = tuple["FrameShot", SourceObservation]
MAX_MATCHES_PER_CAMERA = 16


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
        self._history: dict[int, dict[datetime, Matched]] = {}
        self._best: list[Matched] = []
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
            changed = False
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
                camera = self._history.setdefault(cid, {})
                if source.captured_at in camera:
                    continue
                camera[source.captured_at] = (frame, source)
                if len(camera) > MAX_MATCHES_PER_CAMERA:
                    del camera[min(camera)]
                changed = True
            if not changed:
                return
            best_now = self._coherent_matches()
            if self._rank(best_now) > self._rank(self._best):
                self._best = best_now
            if len(self._best) == len(self.expected):
                self._ready.set()

    def _distance(self, match: Matched) -> float:
        return abs((match[1].captured_at - self.confirmed_at).total_seconds())

    def _rank(self, group: list[Matched]) -> tuple[int, float]:
        return len(group), -sum(self._distance(match) for match in group)

    def _coherent_matches(self) -> list[Matched]:
        ordered = sorted(
            (pair for camera in self._history.values() for pair in camera.values()),
            key=lambda match: (match[1].captured_at, match[1].camera_id),
        )
        best: list[Matched] = []
        for index, first in enumerate(ordered):
            upper = first[1].captured_at + self.max_skew
            by_id: dict[int, Matched] = {}
            for match in ordered[index:]:
                source = match[1]
                if source.captured_at > upper:
                    break
                prior = by_id.get(source.camera_id)
                if prior is None or self._distance(match) < self._distance(prior):
                    by_id[source.camera_id] = match
            group = list(by_id.values())
            if self._rank(group) > self._rank(best):
                best = group
        return best

    def collect(self):
        self._ready.wait(timeout=max(0.0, self.deadline - time.monotonic()))
        with self._lock:
            self._ready.set()
            return [frame for frame, _ in self._best], [source for _, source in self._best]
