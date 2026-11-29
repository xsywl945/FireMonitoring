import json
from datetime import UTC, datetime, timedelta

import pytest
from fire_monitoring.config import load_config
from fire_monitoring.detection.ingest import DetectionHit, DetectionState, FrameShot, consume_frame
from fire_monitoring.localization.observe import latest_in_window, source_from_box, write_manifest

EXAMPLE = __import__("pathlib").Path(__file__).resolve().parents[3] / "config.example.json"


def _calibration() -> dict:
    return {
        "intrinsics": [[800, 0, 320], [0, 800, 240], [0, 0, 1]],
        "distortion": [0, 0, 0, 0, 0],
        "landmarks": [
            {"world_m": [0, 0, 0], "pixel": [10, 10]},
            {"world_m": [1, 0, 0], "pixel": [100, 10]},
            {"world_m": [1, 1, 0], "pixel": [100, 100]},
            {"world_m": [0, 1, 0], "pixel": [10, 100]},
        ],
    }


def test_source_pixel_covariance_and_reliability() -> None:
    now = datetime(2026, 11, 10, tzinfo=UTC)
    fire = source_from_box(
        camera_id=1,
        class_name="fire",
        bbox_xyxy=(10, 20, 50, 80),
        confidence=0.8,
        image_width=100,
        image_height=100,
        captured_at=now,
    )
    smoke = source_from_box(
        camera_id=1,
        class_name="smoke",
        bbox_xyxy=(0, 0, 40, 20),
        confidence=1,
        image_width=100,
        image_height=100,
        captured_at=now,
    )
    assert fire.pixel == (30, 80)
    assert fire.pixel != (30, 50)
    assert fire.covariance_px2 == ((100, 0), (0, 25))
    assert fire.reliability == 0.8
    assert smoke.pixel == (20, 10)
    assert smoke.reliability == 1 - 1e-3


def test_window_keeps_latest_observation_per_camera() -> None:
    now = datetime(2026, 11, 10, 8, 0, tzinfo=UTC)
    old = source_from_box(
        camera_id=1,
        class_name="fire",
        bbox_xyxy=(0, 0, 8, 8),
        confidence=0.4,
        image_width=100,
        image_height=100,
        captured_at=now - timedelta(seconds=2),
    )
    first = source_from_box(
        camera_id=1,
        class_name="fire",
        bbox_xyxy=(10, 10, 20, 20),
        confidence=0.5,
        image_width=100,
        image_height=100,
        captured_at=now - timedelta(milliseconds=200),
    )
    second = source_from_box(
        camera_id=1,
        class_name="fire",
        bbox_xyxy=(12, 12, 22, 22),
        confidence=0.9,
        image_width=100,
        image_height=100,
        captured_at=now,
    )
    other = source_from_box(
        camera_id=2,
        class_name="fire",
        bbox_xyxy=(30, 30, 40, 40),
        confidence=0.6,
        image_width=100,
        image_height=100,
        captured_at=now - timedelta(milliseconds=100),
    )
    selected = latest_in_window([old, first, other, second], now, 500)
    by_camera = {item.camera_id: item for item in selected}
    assert set(by_camera) == {1, 2}
    assert by_camera[1].reliability == 0.9


def test_manifest_matches_localize_frames_input(tmp_path) -> None:
    from fire_monitoring_inference.localization import LocalizationInput

    now = datetime(2026, 11, 10, tzinfo=UTC)
    fire = source_from_box(
        camera_id=1,
        class_name="fire",
        bbox_xyxy=(10, 20, 50, 80),
        confidence=0.8,
        image_width=100,
        image_height=100,
        captured_at=now,
    )
    frames = [
        FrameShot(camera_id=camera_id, jpeg=b"jpg", captured_at=now, width=100, height=100)
        for camera_id in (1, 2, 3, 4)
    ]
    path = write_manifest(
        tmp_path,
        2.0,
        frames,
        {camera_id: _calibration() for camera_id in (1, 2, 3, 4)},
        [fire],
    )
    request = LocalizationInput.model_validate_json(path.read_bytes())
    assert request.landmark_sigma_px == 2.0
    assert set(request.views) == {1, 2, 3, 4}
    assert request.views[1].source.pixel == fire.pixel
    assert request.views[1].source.reliability == fire.reliability
    assert len(request.views[1].landmarks) == 4
    assert request.views[2].source is None


def test_confirmed_detection_collects_window_and_fire_pixel() -> None:
    config = load_config(EXAMPLE)
    config.temporal.n = 2
    config.temporal.m = 3
    config.temporal.candidate_n = 1
    config.localization.window_ms = 500
    state = DetectionState()
    drafts = []
    start = datetime(2026, 11, 10, 8, 0, tzinfo=UTC)
    fire = DetectionHit("fire", 0.82, (10, 20, 50, 80))
    weak_smoke = DetectionHit("smoke", 0.31, (0, 0, 40, 40))

    def alert(draft) -> None:
        drafts.append(draft)

    consume_frame(
        room_id=7,
        camera_id=2,
        bound_camera_ids=[1, 2],
        detections=[fire],
        jpeg=b"cam2",
        width=100,
        height=100,
        timestamp=start,
        state=state,
        config=config,
        on_alert=alert,
    )
    consume_frame(
        room_id=7,
        camera_id=1,
        bound_camera_ids=[1, 2],
        detections=[fire, weak_smoke],
        jpeg=b"cam1-a",
        width=100,
        height=100,
        timestamp=start,
        state=state,
        config=config,
        on_alert=alert,
    )
    snapshot = consume_frame(
        room_id=7,
        camera_id=1,
        bound_camera_ids=[1, 2],
        detections=[fire, weak_smoke],
        jpeg=b"cam1-b",
        width=100,
        height=100,
        timestamp=start + timedelta(milliseconds=100),
        state=state,
        config=config,
        on_alert=alert,
    )
    assert snapshot["states"]["fire"] == "CONFIRMED"
    assert snapshot["states"]["smoke"] == "NORMAL"
    assert len(drafts) == 1
    draft = drafts[0]
    assert draft.alert_type == "FIRE"
    assert {item.camera_id for item in draft.sources} == {1, 2}
    own = next(item for item in draft.sources if item.camera_id == 1)
    assert own.pixel == (30, 80)
    assert own.reliability == 0.82
    assert {frame.jpeg for frame in draft.frames} == {b"cam2", b"cam1-b"}
    assert draft.pump_observations[0]["class_name"] == "fire"


def test_localization_accepts_two_to_four_views() -> None:
    import json
    from pydantic import ValidationError
    from fire_monitoring_inference.localization import LocalizationInput

    def view(name: str) -> dict:
        return {
            "image": name,
            "intrinsics": [[800, 0, 10], [0, 800, 10], [0, 0, 1]],
            "distortion": [0, 0, 0, 0, 0],
            "landmarks": [
                {"world_m": [0, 0, 0], "pixel": [1, 1]},
                {"world_m": [1, 0, 0], "pixel": [2, 1]},
                {"world_m": [1, 1, 0], "pixel": [2, 2]},
                {"world_m": [0, 1, 0], "pixel": [1, 2]},
            ],
        }

    def payload(count: int) -> str:
        return json.dumps(
            {
                "landmark_sigma_px": 2,
                "views": {str(index): view(f"{index}.jpg") for index in range(1, count + 1)},
            }
        )

    assert set(LocalizationInput.model_validate_json(payload(2)).views) == {1, 2}
    assert set(LocalizationInput.model_validate_json(payload(4)).views) == {1, 2, 3, 4}
    with pytest.raises(ValidationError):
        LocalizationInput.model_validate_json(payload(1))
    with pytest.raises(ValidationError):
        LocalizationInput.model_validate_json(payload(5))


def test_fewer_than_two_observations_stay_unobservable() -> None:
    from fire_monitoring.localization.observe import locate_position

    config = load_config(EXAMPLE)
    now = datetime(2026, 11, 10, tzinfo=UTC)
    frames = [
        FrameShot(camera_id=camera_id, jpeg=b"jpg", captured_at=now, width=100, height=100)
        for camera_id in (1, 2)
    ]
    source = source_from_box(
        camera_id=1,
        class_name="fire",
        bbox_xyxy=(10, 10, 20, 20),
        confidence=0.8,
        image_width=100,
        image_height=100,
        captured_at=now,
    )
    called = []
    position = locate_position(
        config,
        frames,
        {1: _calibration()},
        [source],
        localizer=lambda manifest: called.append(manifest),
    )
    assert called == []
    assert position == {"status": "UNOBSERVABLE", "support_camera_ids": []}


def test_three_calibrated_views_are_sent_to_the_localizer(tmp_path) -> None:
    from fire_monitoring_inference.localization import LocalizationInput
    from fire_monitoring.localization.observe import locate_position

    config = load_config(EXAMPLE)
    now = datetime(2026, 11, 10, tzinfo=UTC)
    frames = [
        FrameShot(camera_id=camera_id, jpeg=b"jpg", captured_at=now, width=100, height=100)
        for camera_id in (1, 2, 3, 4)
    ]
    sources = [
        source_from_box(
            camera_id=camera_id,
            class_name="fire",
            bbox_xyxy=(10, 10, 20, 30),
            confidence=0.8,
            image_width=100,
            image_height=100,
            captured_at=now,
        )
        for camera_id in (1, 2, 3, 4)
    ]
    seen = []

    def localizer(manifest) -> dict:
        request = LocalizationInput.model_validate_json(manifest.read_bytes())
        seen.append(set(request.views))
        return {"status": "ESTIMATED", "xyz": [1, 2, 3], "support_camera_ids": [1, 2, 3]}

    position = locate_position(
        config,
        frames,
        {camera_id: _calibration() for camera_id in (1, 2, 3)},
        sources,
        localizer=localizer,
    )
    assert seen == [{1, 2, 3}]
    assert position["status"] == "ESTIMATED"
    assert position["xyz"] == [1, 2, 3]


@pytest.mark.parametrize("target_height,missing", [(0.22, 0), (1.08, 0), (1.08, 1), (1.08, 3)])
def test_saved_shared_board_calibration_localizes_without_board_in_frames(target_height, missing, caplog):
    import cv2
    import numpy as np

    from fire_monitoring.localization.observe import SourceObservation, locate_position

    cameras = [(-2, -2, 1.1), (2.7, -2.1, 1.6), (2.6, 2.8, 2.1), (-2.4, 2.1, 1.35)]
    target = np.array([0.52, 0.38, target_height])
    board = np.array([[x, y, 0.0] for x in (0.0, 0.12, 0.24, 0.36) for y in (0.0, 0.10, 0.20)])
    intrinsics = np.array([[800.0, 0, 640], [0, 800.0, 360], [0, 0, 1]])
    distortion = np.zeros(5)
    ok, encoded = cv2.imencode(".jpg", np.zeros((720, 1280, 3), np.uint8))
    assert ok
    frames, observations, calibrations = [], [], {}
    now = datetime.now(UTC)

    for cid, eye in enumerate(cameras, 1):
        eye = np.array(eye)
        forward = np.array([0.35, 0.30, 0.30]) - eye
        forward = forward / np.linalg.norm(forward)
        right = np.cross(forward, [0, 0, 1])
        right = right / np.linalg.norm(right)
        down = np.cross(forward, right)
        rotation = np.array([right, down, forward])
        rvec = cv2.Rodrigues(rotation)[0]
        tvec = -rotation @ eye
        pixels = cv2.projectPoints(board, rvec, tvec, intrinsics, distortion)[0].reshape(-1, 2)
        sighting = cv2.projectPoints(target.reshape(1, 3), rvec, tvec, intrinsics, distortion)[0].reshape(2)
        calibrations[cid] = {
            "intrinsics": intrinsics.tolist(),
            "distortion": distortion.tolist(),
            "landmarks": [
                {"world_m": point.tolist(), "pixel": pixel.tolist()}
                for point, pixel in zip(board, pixels, strict=True)
            ],
            "coordinate_frame": "research_board",
            "image_size": [640, 480] if cid <= missing else [1280, 720],
        }
        frames.append(FrameShot(camera_id=cid, jpeg=encoded.tobytes(), captured_at=now, width=1280, height=720))
        observations.append(SourceObservation(
            camera_id=cid, class_name="fire", pixel=tuple(sighting), covariance_px2=((4.0, 0.0), (0.0, 4.0)),
            reliability=0.9, captured_at=now, image_width=1280, image_height=720,
        ))
    saved = {cid: json.loads(json.dumps(calibration)) for cid, calibration in calibrations.items()}
    result = locate_position(load_config(EXAMPLE), frames, saved, observations)
    assert ("recalibrate" in caplog.text) == bool(missing)
    if missing == 3:
        assert result == {"status": "UNOBSERVABLE", "support_camera_ids": [], "coordinate_frame": "research_board"}
        return
    assert result["status"] == "ESTIMATED"
    assert result["coordinate_frame"] == "research_board"
    assert result["support_camera_ids"] == list(range(missing + 1, 5))
    assert result["xyz"] == pytest.approx(target, abs=0.02)



def test_smoke_does_not_localize_or_hide_later_fire_in_same_episode() -> None:
    config = load_config(EXAMPLE)
    config.temporal.n = 2
    config.temporal.m = 3
    config.temporal.candidate_n = 1
    config.localization.window_ms = 1000
    state = DetectionState()
    start = datetime(2026, 11, 10, tzinfo=UTC)
    smoke = DetectionHit("smoke", 0.95, (10, 10, 30, 50))
    fire = DetectionHit("fire", 0.90, (20, 25, 60, 80))
    drafts = []

    def push(camera: int, at_ms: int, detections: list[DetectionHit]):
        return consume_frame(
            room_id=7, camera_id=camera, bound_camera_ids=[1, 2],
            detections=detections, jpeg=b"fixture", width=100, height=100,
            timestamp=start + timedelta(milliseconds=at_ms), state=state,
            config=config, on_alert=drafts.append,
        )

    push(1, 0, [smoke])
    live = push(1, 100, [smoke])
    assert live["states"]["smoke"] == "CONFIRMED"
    assert len(drafts) == 1 and drafts[0].alert_type == "SMOKE"
    assert drafts[0].sources == drafts[0].pump_observations == drafts[0].samples == []

    push(1, 200, [smoke, fire])
    push(2, 210, [fire])
    push(1, 300, [smoke, fire])
    push(2, 310, [fire])
    assert [draft.alert_type for draft in drafts] == ["SMOKE", "FIRE_AND_SMOKE"]
    assert {source.camera_id for source in drafts[1].sources} == {1, 2}
    assert {source.class_name for source in drafts[1].sources} == {"fire"}


def test_geometry_does_not_accept_smoke_rays() -> None:
    from fire_monitoring.localization.observe import locate_position

    now = datetime(2026, 11, 10, tzinfo=UTC)
    frames = [FrameShot(camera_id=cid, jpeg=b"unused", captured_at=now, width=100, height=100)
              for cid in (1, 2)]
    sources = [
        source_from_box(camera_id=cid, class_name=cls, bbox_xyxy=(20, 5, 40, 40), confidence=0.9,
                        image_width=100, image_height=100, captured_at=now)
        for cid, cls in ((1, "fire"), (2, "smoke"))
    ]

    def unexpected(_manifest):
        pytest.fail("one flame ray plus one smoke ray must never be triangulated")

    result = locate_position(load_config(EXAMPLE), frames, {1: _calibration(), 2: _calibration()},
                             sources, localizer=unexpected)
    assert result == {"status": "UNOBSERVABLE", "support_camera_ids": []}
