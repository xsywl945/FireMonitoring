from datetime import UTC, datetime, timedelta
from pathlib import Path
import logging
import threading
import time

from fire_monitoring.alerts.pipeline import AlertPipeline, ConfirmedJob
from fire_monitoring.config import load_config
from fire_monitoring.db import Base, make_engine, make_session_factory
from fire_monitoring.detection.ingest import FrameShot
from fire_monitoring.evidence.store import MemoryStore
from fire_monitoring.localization.observe import source_from_box
from fire_monitoring.localization.window import FlameObservationWindow
from fire_monitoring.models import Alert, Room
from fire_monitoring.sms.service import SmsService

EXAMPLE = Path(__file__).resolve().parents[3] / "config.example.json"


def _sample(camera, at, cls="fire"):
    frame = FrameShot(camera_id=camera, jpeg=b"synthetic", captured_at=at, width=100, height=100)
    source = source_from_box(
        camera_id=camera, class_name=cls, bbox_xyxy=(10, 10, 30, 30),
        confidence=0.9, image_width=100, image_height=100, captured_at=at,
    )
    return frame, source


def test_window_rejects_stale_smoke_and_mismatching_frame():
    at = datetime.now(UTC)
    window = FlameObservationWindow({1, 2}, at, 100, 250, time.monotonic())
    first, first_ray = _sample(1, at)
    stale, stale_ray = _sample(2, at - timedelta(milliseconds=101))
    later, smoke = _sample(2, at + timedelta(milliseconds=70), "smoke")
    window.offer([first, stale], [first_ray, stale_ray])
    window.offer([later], [smoke])
    window.offer([later], [stale_ray])
    assert not window.done
    later, ray = _sample(2, at + timedelta(milliseconds=70))
    window.offer([later], [ray])
    assert window.done
    assert window.collect() == ([first, later], [first_ray, ray])


def test_expired_window_cannot_accept_future_detections():
    at = datetime.now(UTC)
    frame, ray = _sample(1, at)
    window = FlameObservationWindow({1, 2}, at, 100, 60, time.monotonic() - 1)
    window.offer([frame], [ray])
    assert window.collect() == ([], [])


def test_popup_precedes_wait_and_second_view_can_localize_same_alert(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="fire_monitoring.alerts")

    config = load_config(EXAMPLE)
    engine = make_engine(f"sqlite:///{tmp_path / 'wait.db'}")
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    at = datetime.now(UTC)
    with factory() as session:
        room = Room(name="live", scene_type="classroom", created_at=at)
        session.add(room)
        session.commit()
        room_id = room.id
    popup = threading.Event()
    kinds = []

    class Events:
        def publish(self, payload):
            kinds.append(payload["kind"])
            if payload["kind"] == "CONFIRMED":
                popup.set()

    def localizer(manifest):
        from fire_monitoring_inference.localization import LocalizationInput

        request = LocalizationInput.model_validate_json(manifest.read_bytes())
        assert set(request.views) == {1, 2}
        assert all(view.source is not None for view in request.views.values())
        return {"status": "ESTIMATED", "xyz": [0.6, 0.8, 0.4], "support_camera_ids": [1, 2]}

    first, first_ray = _sample(1, at)
    second, second_ray = _sample(2, at + timedelta(milliseconds=50))
    started = time.monotonic()
    window = FlameObservationWindow({1, 2}, at, 100, 1000, started)
    window.offer([first], [first_ray])
    calibration = {
        "intrinsics": [[800, 0, 50], [0, 800, 50], [0, 0, 1]],
        "distortion": [0] * 5,
        "landmarks": [{"world_m": [x, y, 0], "pixel": [10 + x, 10 + y]} for x in (0, 1) for y in (0, 1)],
    }
    errors = []
    pipeline = AlertPipeline(config, factory, MemoryStore(), None, SmsService(config, None), None,
                             Events(), localizer=localizer, on_fatal=lambda: errors.append(True))
    pipeline.start()
    try:
        pipeline.submit(ConfirmedJob(
            room_id=room_id, alert_type="FIRE", started_at=at, sources=[first_ray],
            frames=[first], calibrations={1: calibration, 2: calibration}, pump_observations=[],
            confirmed_monotonic=started, localization_window=window,
        ))
        assert popup.wait(0.9)
        assert "LOCALIZED" not in kinds
        window.offer([second], [second_ray])
        pipeline.wait()
    finally:
        pipeline.stop()
    assert errors == []
    assert kinds.index("CONFIRMED") < kinds.index("LOCALIZED")
    import json
    with factory() as session:
        saved = json.loads(session.query(Alert).one().position_json)
    assert saved["support_camera_ids"] == [1, 2]
    assert set(saved["observation_times"]) == {"1", "2"}
    assert "localization ESTIMATED" in caplog.text



def test_window_prefers_coherent_camera_group_to_a_distant_frame():
    at = datetime.now(UTC)
    window = FlameObservationWindow({1, 2, 3}, at, 100, 250, time.monotonic())
    samples = [
        _sample(1, at - timedelta(milliseconds=65)),
        _sample(2, at + timedelta(milliseconds=20)),
        _sample(3, at + timedelta(milliseconds=160)),
    ]
    window.offer([frame for frame, _ in samples], [ray for _, ray in samples])
    assert not window.done
    _, selected = window.collect()
    assert {item.camera_id for item in selected} == {1, 2}


def test_fresher_frame_cannot_discard_a_coherent_three_view_group():
    at = datetime.now(UTC)
    window = FlameObservationWindow({1, 2, 3, 4}, at, 500, 250, time.monotonic())
    samples = [_sample(cid, at + timedelta(milliseconds=ms)) for cid, ms in ((1, 0), (2, -420), (3, -380))]
    window.offer([frame for frame, _ in samples], [source for _, source in samples])
    later, newer = _sample(1, at + timedelta(milliseconds=180))
    window.offer([later], [newer])
    frames, sources = window.collect()
    assert {item.camera_id for item in sources} == {1, 2, 3}
    assert {item.captured_at for item in sources} == {item.captured_at for item in frames}
    assert next(item for item in sources if item.camera_id == 1).captured_at == at


def test_late_fourth_view_can_match_an_earlier_frame_from_first_camera():
    at = datetime.now(UTC)
    window = FlameObservationWindow({1, 2, 3, 4}, at, 500, 250, time.monotonic())
    for sample_batch in [((1, 0), (2, -420), (3, -380)), ((1, 180),), ((4, 50),)]:
        samples = [_sample(cid, at + timedelta(milliseconds=ms)) for cid, ms in sample_batch]
        window.offer([frame for frame, _ in samples], [source for _, source in samples])
    assert window.done
    _, sources = window.collect()
    assert {item.camera_id for item in sources} == {1, 2, 3, 4}
    assert next(item for item in sources if item.camera_id == 1).captured_at == at
