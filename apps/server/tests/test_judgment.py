from datetime import UTC, datetime
from pathlib import Path

from fire_monitoring.analysis.compose import compose, judgment_geometry
from fire_monitoring.config import load_config
from fire_monitoring.detection.ingest import FireSample, FrameShot
from fire_monitoring_inference.vision.deepseek import geometry_text

EXAMPLE = Path(__file__).resolve().parents[3] / "config.example.json"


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


def _localizer(_manifest) -> dict:
    return {
        "status": "ESTIMATED",
        "xyz": [4.0, 2.7, 0.2],
        "covariance": [[0.01, 0, 0], [0, 0.01, 0], [0, 0, 0.01]],
        "support_camera_ids": [1, 2],
    }


def test_judgment_geometry_matches_compose_spread() -> None:
    config = load_config(EXAMPLE)
    now = datetime(2026, 11, 10, tzinfo=UTC)
    frames = [
        FrameShot(camera_id=camera_id, jpeg=b"jpg", captured_at=now, width=100, height=100)
        for camera_id in (1, 2)
    ]
    samples = [
        FireSample(
            captured_at=now,
            camera_id=camera_id,
            bbox=(10, 10, 40, 40),
            width=100,
            height=100,
        )
        for camera_id in (1, 2)
    ]
    combustibles = [
        {"name": "前排课桌", "polygon": [[3.5, 2.2], [4.5, 2.2], [4.5, 3.2], [3.5, 3.2]]}
    ]
    position = {
        "status": "ESTIMATED",
        "xyz": [4.0, 2.7, 0.2],
        "covariance": [[0.01, 0, 0], [0, 0.04, 0], [0, 0, 0.01]],
        "support_camera_ids": [1, 2],
    }
    facts = judgment_geometry(
        config,
        position=position,
        samples=samples,
        frames=frames,
        calibrations={1: _calibration(), 2: _calibration()},
        combustibles=combustibles,
        localizer=_localizer,
    )
    document = compose(
        config,
        call=None,
        room_name="101",
        configured_scene="classroom",
        position=position,
        samples=samples,
        frames=frames,
        calibrations={1: _calibration(), 2: _calibration()},
        combustibles=combustibles,
        localizer=_localizer,
    )
    assert facts["status"] == "ESTIMATED"
    assert facts["xyz"] == [4.0, 2.7, 0.2]
    assert facts["support_camera_ids"] == [1, 2]
    assert facts["spread"]["status"] == "ESTIMATED"
    assert facts["spread"]["hits"] == document["spread"]["hits"]
    assert {item["name"] for item in facts["spread"]["hits"]} == {"前排课桌"}
    text = geometry_text(facts)
    assert "世界坐标 xyz（米）：4.000, 2.700, 0.200" in text
    assert "协方差主轴标准差约 0.200 米" in text
    assert "支持该定位的摄像头：1、2" in text
    assert "前排课桌" in text
    assert "蔓延：ESTIMATED" in text


def test_unobservable_position_is_passed_without_coordinates() -> None:
    config = load_config(EXAMPLE)
    facts = judgment_geometry(
        config,
        position={"status": "UNOBSERVABLE", "support_camera_ids": []},
        samples=[],
        frames=[],
        calibrations={},
        combustibles=[],
    )
    assert facts["status"] == "UNOBSERVABLE"
    assert facts["xyz"] is None
    assert facts["covariance"] is None
    assert facts["spread"] == {"status": "UNOBSERVABLE", "hits": []}
    text = geometry_text(facts)
    assert "UNOBSERVABLE" in text
    assert "不要猜测坐标" in text
    assert "世界坐标 xyz" not in text
