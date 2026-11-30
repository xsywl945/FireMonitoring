from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select

from ..alerts.pipeline import AlertPipeline, ConfirmedJob
from ..calibration.health import assess_frame
from ..detection.capture import CameraCapture, CapturedFrame
from ..detection.clips import ClipRecorder
from ..detection.health import FaultTracker
from ..detection.ingest import DetectionHit, DetectionState, consume_frame
from ..detection.model import build_detector
from ..localization.window import FlameObservationWindow
from ..models import Camera, DeviceEvent, Room, RoomCamera

logger = logging.getLogger("fire_monitoring.detection")


@dataclass
class Assignment:
    room_id: int
    camera_id: int
    stream_key: str
    target_fps: float
    calibration_json: str | None
    bound_camera_ids: list[int]


class LiveHub:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[int, dict] = {}

    def update(self, camera_id: int, payload: dict) -> None:
        with self._lock:
            self._items[camera_id] = payload

    def get(self, camera_id: int) -> dict:
        with self._lock:
            current = self._items.get(camera_id)
            if current is None:
                return {
                    "online": False,
                    "width": 0,
                    "height": 0,
                    "states": {"fire": "NORMAL", "smoke": "NORMAL"},
                    "detections": [],
                    "health": "offline",
                }
            return dict(current)


def due_cameras(assignments: list[Assignment], now: float, next_due: dict[int, float]) -> list[Assignment]:
    return [item for item in assignments if now >= next_due.get(item.camera_id, 0)]


class DetectionWorker:
    def __init__(
        self,
        config,
        session_factory,
        evidence,
        analyzer,
        sms,
        pump,
        live: LiveHub,
        events,
        *,
        detector=None,
        open_capture=None,
        localizer=None,
        on_fatal=None,
        panel=None,
        suppression=None,
    ) -> None:
        self.config = config
        self.session_factory = session_factory
        self.live = live
        self.detector = detector
        self._open_capture = open_capture or self._open_rtsp
        self.on_fatal = on_fatal or _exit_process
        self.failed = False
        self.state = DetectionState()
        self.faults = FaultTracker(config.health.freeze_seconds, config.health.offline_seconds)
        self.clips = ClipRecorder(evidence, session_factory, events, self._fatal)
        self.pipeline = AlertPipeline(
            config,
            session_factory,
            evidence,
            analyzer,
            sms,
            pump,
            events,
            localizer=localizer,
            on_fatal=self._fatal,
            panel=panel,
            suppression=suppression,
        )
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._assignments: list[Assignment] = []
        self._captures: dict[int, CameraCapture] = {}
        self._previous_gray: dict[int, object] = {}
        self._last_processed: dict[int, CapturedFrame] = {}
        self._next_due: dict[int, float] = {}
        self._loaded_at = 0.0
        self._localization_pending: dict[int, list[FlameObservationWindow]] = {}

    def start(self) -> None:
        if self.detector is None:
            self.detector = build_detector(self.config.model)
        self.pipeline.start()
        self._thread = threading.Thread(target=self._guard, name="detection", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            if self._thread.is_alive():
                raise RuntimeError("detection thread did not stop")
        for capture in self._captures.values():
            capture.stop()
        self._captures.clear()
        self._last_processed.clear()
        self.clips.stop()
        self.pipeline.stop()

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self.failed

    def _fatal(self) -> None:
        self.failed = True
        self.on_fatal()

    def _guard(self) -> None:
        try:
            self._loop()
        except Exception:
            logger.exception("detection thread failed")
            self._fatal()

    def _loop(self) -> None:
        while not self._stop.is_set():
            now = time.monotonic()
            if now - self._loaded_at >= 2:
                self._reload()
                self._loaded_at = now
            if not self._poll_frames(now):
                self._stop.wait(0.01)
            self._refresh_localization_windows()

    def _poll_frames(self, now: float) -> bool:
        due = []
        for assignment in due_cameras(self._assignments, now, self._next_due):
            camera_id = assignment.camera_id
            capture = self._captures.get(camera_id)
            frame = None if capture is None else capture.buffer.snapshot()
            if frame is None:
                self._mark_offline(camera_id)
                self._record_faults(self.faults.update(camera_id, "offline", now))
                self._next_due[camera_id] = now + min(0.2, 1 / assignment.target_fps)
                continue
            self._next_due[camera_id] = now + 1 / assignment.target_fps
            if frame is self._last_processed.get(camera_id):
                # A polling tick is not a new detection; still track a stalled stream.
                faults = self.faults.update(camera_id, "frozen", now)
                if faults:
                    snapshot = self.live.get(camera_id)
                    snapshot["health"] = "frozen"
                    self.live.update(camera_id, snapshot)
                    self._record_faults(faults)
                continue
            self._last_processed[camera_id] = frame
            due.append((assignment, frame))
        if not due:
            return False
        batches = self.detector.detect([frame.image for _assignment, frame in due])
        for (assignment, frame), detections in zip(due, batches, strict=True):
            hits = [
                DetectionHit(item.class_name, item.confidence, tuple(item.bbox_xyxy))
                for item in detections
            ]
            snapshot = consume_frame(
                room_id=assignment.room_id,
                camera_id=assignment.camera_id,
                bound_camera_ids=assignment.bound_camera_ids,
                detections=hits,
                jpeg=frame.jpeg,
                width=frame.width,
                height=frame.height,
                timestamp=frame.captured_at,
                state=self.state,
                config=self.config,
                on_alert=lambda draft: self._on_alert(draft, frame.captured_at),
            )
            status, gray = assess_frame(self._previous_gray.get(assignment.camera_id), frame.image)
            self._previous_gray[assignment.camera_id] = gray
            snapshot["health"] = status
            self.live.update(assignment.camera_id, snapshot)
            self._record_faults(self.faults.update(assignment.camera_id, status, now))
        return True

    def _refresh_localization_windows(self) -> None:
        for room_id, pending in list(self._localization_pending.items()):
            sources = self.state.observations.get((room_id, "fire"), [])
            frames = self.state.frames.values()
            for window in pending:
                window.offer(frames, sources)
            active = [window for window in pending if not window.done]
            if active:
                self._localization_pending[room_id] = active
            else:
                del self._localization_pending[room_id]

    def _reload(self) -> None:
        session = self.session_factory()
        rooms = {room.id: room for room in session.scalars(select(Room))}
        cameras = {camera.id: camera for camera in session.scalars(select(Camera))}
        bindings = list(session.scalars(select(RoomCamera)))
        session.close()
        by_room: dict[int, list[RoomCamera]] = {}
        for binding in bindings:
            by_room.setdefault(binding.room_id, []).append(binding)
        assignments: list[Assignment] = []
        for room_id, room_bindings in by_room.items():
            if room_id not in rooms:
                continue
            ordered = sorted(room_bindings, key=lambda item: item.slot)
            bound_ids = [item.camera_id for item in ordered]
            for binding in ordered:
                camera = cameras.get(binding.camera_id)
                if camera is None:
                    continue
                assignments.append(
                    Assignment(
                        room_id=room_id,
                        camera_id=camera.id,
                        stream_key=camera.stream_key,
                        target_fps=camera.target_fps,
                        calibration_json=camera.calibration_json,
                        bound_camera_ids=bound_ids,
                    )
                )
        self._assignments = assignments
        wanted = {item.camera_id: item for item in assignments}
        for camera_id in list(self._captures):
            if camera_id not in wanted:
                self._captures.pop(camera_id).stop()
                self._previous_gray.pop(camera_id, None)
                self._last_processed.pop(camera_id, None)
                self._next_due.pop(camera_id, None)
        for camera_id, assignment in wanted.items():
            if camera_id not in self._captures:
                capture = CameraCapture(assignment, self._open_capture, self._fatal)
                capture.start()
                self._captures[camera_id] = capture

    def _on_alert(self, draft, confirmed_at: datetime) -> None:
        calibrations = {
            assignment.camera_id: json.loads(assignment.calibration_json)
            for assignment in self._assignments
            if assignment.room_id == draft.room_id and assignment.calibration_json
        }
        job = ConfirmedJob(
            room_id=draft.room_id,
            alert_type=draft.alert_type,
            started_at=draft.started_at,
            sources=draft.sources,
            calibrations=calibrations,
            frames=draft.frames,
            pump_observations=draft.pump_observations,
            confirmed_monotonic=time.perf_counter(),
            before_jpeg=draft.before_jpeg,
            after_jpeg=draft.after_jpeg,
            samples=draft.samples,
        )
        expected = {cid for cid, calibration in calibrations.items() if len(calibration.get("landmarks", [])) >= 4}
        wait_ms = self.config.localization.live_wait_ms
        if draft.alert_type != "SMOKE" and wait_ms > 0 and len(expected) >= 2:
            window = FlameObservationWindow(
                expected, confirmed_at, self.config.localization.window_ms, wait_ms, job.confirmed_monotonic
            )
            window.offer(draft.frames, draft.sources)
            job.localization_window = window
            if not window.done:
                self._localization_pending.setdefault(draft.room_id, []).append(window)
        captures = {
            item.camera_id: self._captures[item.camera_id]
            for item in self._assignments
            if item.room_id == draft.room_id and item.camera_id in self._captures
        }
        self.pipeline.submit(job)
        self.clips.schedule(job, captures)

    def latest_png(self, camera_id: int, *, max_age_seconds: float | None = None) -> bytes:
        import cv2

        capture = self._captures.get(camera_id)
        if capture is None:
            raise RuntimeError("摄像头未在采集")
        frame = capture.buffer.snapshot()
        if frame is None:
            raise RuntimeError("没有画面")
        if max_age_seconds is not None and (datetime.now(UTC) - frame.captured_at).total_seconds() > max_age_seconds:
            raise RuntimeError("画面已过期")
        ok, encoded = cv2.imencode(".png", frame.image)
        if not ok:
            raise RuntimeError("png encode failed")
        return encoded.tobytes()

    def _mark_offline(self, camera_id: int) -> None:
        current = self.live.get(camera_id)
        current["online"] = False
        current["health"] = "offline"
        self.live.update(camera_id, current)

    def _record_faults(self, faults) -> None:
        if not faults:
            return
        occurred_at = datetime.now(UTC)
        session = self.session_factory()
        try:
            for fault in faults:
                session.add(
                    DeviceEvent(camera_id=fault.camera_id, kind=fault.kind, occurred_at=occurred_at)
                )
            session.commit()
        finally:
            session.close()

    def _open_rtsp(self, assignment: Assignment):
        import cv2

        url = f"{self.config.mediamtx.rtsp_base}/{assignment.stream_key}"
        return cv2.VideoCapture(url, cv2.CAP_FFMPEG)


def _exit_process() -> None:
    import os

    os._exit(1)
