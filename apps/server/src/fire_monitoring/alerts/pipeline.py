from __future__ import annotations

import logging
import math
import queue
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime

from ..analysis.compose import compose, judgment_geometry
from ..analysis.deepseek import disabled_call
from ..localization.observe import locate_position
from ..models import Room
from ..suppression.service import SuppressionService
from .service import notify_room, record_alert, record_event, write_analysis, write_position

logger = logging.getLogger("fire_monitoring.alerts")


@dataclass
class ConfirmedJob:
    room_id: int
    alert_type: str
    started_at: datetime
    sources: list
    calibrations: dict
    frames: list
    pump_observations: list[dict]
    confirmed_monotonic: float
    alert_id: int | None = None
    room_name: str = ""
    analysis: dict | None = None
    analysis_ready: threading.Event = field(default_factory=threading.Event)
    before_jpeg: bytes | None = None
    after_jpeg: bytes | None = None
    samples: list = field(default_factory=list)
    position: dict | None = None
    position_ready: threading.Event = field(default_factory=threading.Event)


class AlertPipeline:
    def __init__(
        self,
        config,
        session_factory,
        evidence,
        analyzer,
        sms,
        pump,
        events,
        *,
        localizer=None,
        on_fatal=None,
        panel=None,
        suppression=None,
    ) -> None:
        self.config = config
        self.session_factory = session_factory
        self.evidence = evidence
        self.analyzer = analyzer
        self.sms = sms
        self.pump = pump
        self.events = events
        self.suppression = suppression or SuppressionService(
            config, session_factory, pump, events, panel=panel
        )
        self.localizer = localizer
        self.on_fatal = on_fatal or _exit_process
        self.failed = False
        self.error: Exception | None = None
        self._inbox: queue.Queue = queue.Queue(maxsize=32)
        self._localize: queue.Queue = queue.Queue()
        self._vision: queue.Queue = queue.Queue()
        self._sms: queue.Queue = queue.Queue()
        self._pump: queue.Queue = queue.Queue()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        specs = [
            ("alert-coordinator", self._inbox, self._coordinate),
            ("alert-localize", self._localize, self._localize_job),
            ("alert-vision", self._vision, self._analyze_job),
            ("alert-sms", self._sms, self._sms_job),
            ("alert-pump", self._pump, self._pump_job),
        ]
        for name, work, handler in specs:
            thread = threading.Thread(
                target=self._run,
                args=(work, handler),
                name=name,
                daemon=True,
            )
            thread.start()
            self._threads.append(thread)

    def submit(self, job: ConfirmedJob) -> None:
        self._inbox.put_nowait(job)

    def wait(self, timeout: float = 5) -> None:
        deadline = time.monotonic() + timeout
        queues = [self._inbox, self._localize, self._vision, self._sms, self._pump]
        while time.monotonic() < deadline:
            if all(item.unfinished_tasks == 0 for item in queues):
                return
            time.sleep(0.01)
        raise TimeoutError("alert pipeline did not finish")

    def stop(self) -> None:
        self._inbox.put(None)
        for work in (self._localize, self._vision, self._sms, self._pump):
            work.put(None)
        for thread in self._threads:
            thread.join(timeout=5)
            if thread.is_alive():
                raise RuntimeError(f"{thread.name} did not stop")

    def _run(self, work: queue.Queue, handler) -> None:
        while True:
            job = work.get()
            try:
                if job is None:
                    return
                handler(job)
            except Exception as exc:
                logger.exception("%s failed", threading.current_thread().name)
                self.failed = True
                self.error = exc
                self.on_fatal()
                return
            finally:
                work.task_done()

    def _coordinate(self, job: ConfirmedJob) -> None:
        session = self.session_factory()
        try:
            alert, payload = record_alert(
                session,
                room_id=job.room_id,
                alert_type=job.alert_type,
                started_at=job.started_at,
                sources=job.sources,
                frames=job.frames,
                evidence=self.evidence,
            )
        finally:
            session.close()
        job.alert_id = alert.id
        job.room_name = payload["room_name"]
        self.events.publish(payload)
        latency_ms = (time.perf_counter() - job.confirmed_monotonic) * 1000
        logger.info("alert %s popup %.1f ms after confirmation", alert.id, latency_ms)
        self._localize.put(job)
        self._vision.put(job)
        self._sms.put(job)
        self._pump.put(job)

    def _localize_job(self, job: ConfirmedJob) -> None:
        try:
            position = locate_position(
                self.config,
                job.frames,
                job.calibrations,
                job.sources,
                localizer=self.localizer,
            )
            job.position = position
            session = self.session_factory()
            try:
                payload = write_position(session, job.alert_id, position)
            finally:
                session.close()
            self.events.publish(payload)
        finally:
            job.position_ready.set()

    def _analyze_job(self, job: ConfirmedJob) -> None:
        try:
            if not job.position_ready.wait(30):
                logger.warning("alert %s analysis skipped: localization timeout", job.alert_id)
                return
            session = self.session_factory()
            try:
                room = session.get(Room, job.room_id)
                if room is None:
                    raise RuntimeError(f"room {job.room_id} does not exist")
                room_name = room.name
                configured_scene = room.scene_type
                combustibles = _combustibles(room)
            finally:
                session.close()
            facts = judgment_geometry(
                self.config,
                position=job.position,
                samples=job.samples,
                frames=job.frames,
                calibrations=job.calibrations,
                combustibles=combustibles,
                localizer=self.localizer,
            )
            offline = self.analyzer is not None and getattr(self.analyzer, "serves_offline", False)
            if self.analyzer is not None and job.frames and (self.config.llm.enabled or offline):
                try:
                    call = self.analyzer.analyze(
                        job.alert_id,
                        job.frames,
                        job.before_jpeg,
                        job.after_jpeg,
                        geometry=facts,
                    )
                except Exception:
                    logger.exception("alert %s provider failed; continuing without visual analysis", job.alert_id)
                    call = {**disabled_call(self.config.llm.model), "error_code": "VLM_PROVIDER_ERROR"}
            else:
                call = disabled_call(self.config.llm.model)
            session = self.session_factory()
            try:
                job.analysis = compose(
                    self.config,
                    call=call,
                    room_name=room_name,
                    configured_scene=configured_scene,
                    position=job.position,
                    samples=job.samples,
                    frames=job.frames,
                    calibrations=job.calibrations,
                    combustibles=combustibles,
                    spread=facts["spread"],
                    localizer=self.localizer,
                )
                if job.before_jpeg is not None:
                    before_key = f"alerts/{job.alert_id}/before.jpg"
                    self.evidence.put(before_key, job.before_jpeg, "image/jpeg")
                    job.analysis["inputs"]["before_key"] = before_key
                if job.after_jpeg is not None:
                    after_key = f"alerts/{job.alert_id}/after.jpg"
                    self.evidence.put(after_key, job.after_jpeg, "image/jpeg")
                    job.analysis["inputs"]["after_key"] = after_key
                if call.get("cached"):
                    job.analysis["cached"] = True
                    job.analysis["cache_note"] = call["cache_note"]
                    job.analysis["synthetic_response"] = bool(call.get("synthetic"))
                payload = write_analysis(session, job.alert_id, job.analysis)
                simulated = self._record_research_simulation(session, job)
                if simulated:
                    session.commit()
            finally:
                session.close()
            self.events.publish(payload)
            if simulated:
                self.events.publish(simulated)
        finally:
            job.analysis_ready.set()

    def _record_research_simulation(self, session, job: ConfirmedJob) -> dict | None:
        position = job.position or {}
        if not self.config.research.simulate_response or position.get("coordinate_frame") != "research_board":
            return None
        xyz = position.get("xyz") or []
        valid_point = (
            position.get("status") == "ESTIMATED" and len(xyz) == 3
            and all(math.isfinite(item) for item in xyz)
            and all(0 <= item <= 2.5 for item in xyz[:2])
        )
        valid_review = self.config.llm.enabled and (job.analysis or {}).get("status") == "SUCCEEDED"
        proposed = valid_point and valid_review and job.alert_type == "FIRE"
        return record_event(
            session, room_id=job.room_id, alert_id=job.alert_id, kind="RESEARCH_SIMULATION",
            detail={
                "phase": "仅软件模拟",
                "message": "已演示研判后的联动请求；未连接执行器" if proposed
                           else "未演示联动：需要场内有效明火定位和成功研判",
                "proposed": proposed,
            },
        )

    def _sms_job(self, job: ConfirmedJob) -> None:
        # An initial notice must not wait for optional analysis or prescribe a response.
        level = "明火告警" if job.alert_type == "FIRE" else "烟雾告警"
        session = self.session_factory()
        try:
            payload = notify_room(
                session,
                self.sms,
                alert_id=job.alert_id,
                room_id=job.room_id,
                room_name=job.room_name,
                level=level,
                method="请按预案核实并处置",
                when=job.started_at,
            )
        finally:
            session.close()
        if payload is not None:
            self.events.publish(payload)

    def _pump_job(self, job: ConfirmedJob) -> None:
        if self.pump is None or not job.pump_observations:
            return
        if any(item.get("coordinate_frame") == "research_board" for item in job.calibrations.values()):
            # Never send a research-board observation to an actuator, even when localization fails.
            return
        if not job.position_ready.wait(30):
            logger.warning("alert %s suppression skipped: localization timeout", job.alert_id)
            return
        analysis = None
        require_vlm = self.pump.config.require_vlm
        if require_vlm:
            if not job.analysis_ready.wait(30):
                logger.warning("alert %s suppression skipped: analysis timeout", job.alert_id)
                return
            analysis = job.analysis
            if not analysis or analysis.get("status") != "SUCCEEDED":
                return
        elif job.analysis_ready.is_set():
            analysis = job.analysis
        self.suppression.handle(job, analysis)


def _combustibles(room: Room) -> list:
    if not room.floor_plan_json:
        return []
    import json

    return json.loads(room.floor_plan_json).get("combustibles", [])


def _exit_process() -> None:
    import os

    os._exit(1)
