from fire_monitoring.config import load_config
from fire_monitoring.models import Camera
from fire_monitoring.streams.mediamtx import render_mediamtx

EXAMPLE = __import__("pathlib").Path(__file__).resolve().parents[3] / "config.example.json"


def test_render_publishes_usb_and_pulls_rtsp() -> None:
    config = load_config(EXAMPLE)
    usb = Camera(
        name="前置",
        source_type="USB",
        source_uri='Integrated Camera',
        stream_key="cam-usb",
        target_fps=15,
    )
    rtsp = Camera(
        name="网络",
        source_type="RTSP",
        source_uri="rtsp://10.0.0.8/live",
        stream_key="cam-rtsp",
        target_fps=15,
    )
    text = render_mediamtx(config, [usb, rtsp])
    assert "cam-usb:" in text
    assert "source: publisher" in text
    assert 'source: "rtsp://10.0.0.8/live"' in text
    assert "rtspTransport: tcp" in text
    assert "all_others:" in text


def _usb(stream_key: str, target_fps: float) -> Camera:
    return Camera(
        name=stream_key, source_type="USB", source_uri=f"{stream_key} device",
        stream_key=stream_key, target_fps=target_fps,
    )


def test_plan_usb_overrides_capture_without_changing_inference() -> None:
    import json

    from fire_monitoring.config.model import AppConfig
    from fire_monitoring.streams.mediamtx import plan_usb_streams

    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    data["cameras"]["usb_capture_modes"] = {
        "cam-a": {"fps": 29.97, "video_size": "1280x720", "codec": "mjpeg"},
        "cam-b": {"fps": 15, "pixel_format": "yuyv422"},
        "network": {"fps": 30},
    }
    config = AppConfig.model_validate(data)
    a, b, old, network = _usb("cam-a", 5), _usb("cam-b", 5), _usb("old", 14.6), _usb("network", 5)
    network.source_type = "RTSP"
    jobs = {job["stream_key"]: job for job in plan_usb_streams(config, [a, b, old, network])}
    assert set(jobs) == {"cam-a", "cam-b", "old"}
    assert jobs["cam-a"]["capture_args"] == [
        "-framerate", "29.97", "-video_size", "1280x720", "-c:v", "mjpeg",
    ]
    assert jobs["cam-a"]["fps"] == 30
    assert a.target_fps == b.target_fps == 5
    assert jobs["cam-b"]["capture_args"] == ["-framerate", "15", "-pixel_format", "yuyv422"]
    assert jobs["old"]["capture_args"] == ["-framerate", "15"]


def test_usb_mode_rejects_conflicting_or_invalid_input_options() -> None:
    import pytest
    from pydantic import ValidationError

    from fire_monitoring.config.model import UsbCaptureMode

    for mode in (
        {"fps": 0},
        {"fps": 30, "video_size": "0x720"},
        {"fps": 30, "codec": "mjpeg", "pixel_format": "nv12"},
        {"fps": 30, "codec": "-loglevel"},
    ):
        with pytest.raises(ValidationError):
            UsbCaptureMode.model_validate(mode)
