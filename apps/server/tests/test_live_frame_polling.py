from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from fire_monitoring.config import load_config
from fire_monitoring.detection.capture import CapturedFrame, FrameBuffer
from fire_monitoring.detection.worker import Assignment, DetectionWorker, LiveHub
from fire_monitoring_inference.contracts import Detection

EXAMPLE = Path(__file__).resolve().parents[3] / "config.example.json"


def test_stale_snapshot_does_not_vote_again_or_hold_up_other_cameras(monkeypatch):
    batches = []
    positive = Detection(className="fire", confidence=0.95, bboxXyxy=(5, 5, 15, 15))

    def detect(images):
        ids = [int(image[0, 0, 0]) for image in images]
        batches.append(ids)
        return [[positive] if tag == 1 else [] for tag in ids]

    config = load_config(EXAMPLE)
    worker = DetectionWorker(
        config, None, None, None, None, None, LiveHub(), None,
        detector=SimpleNamespace(detect=detect),
    )
    alerts, faults = [], []
    monkeypatch.setattr(worker, "_on_alert", lambda draft, _time: alerts.append(draft))
    monkeypatch.setattr(worker, "_record_faults", lambda values: faults.extend(values))
    worker._assignments = [Assignment(1, camera_id, str(camera_id), 2, None, [1, 2])
                           for camera_id in (1, 2)]
    buffers = {i: FrameBuffer() for i in (1, 2)}
    worker._captures = {i: SimpleNamespace(buffer=buf) for i, buf in buffers.items()}
    start = datetime(2026, 11, 30, tzinfo=UTC)

    def push(camera_id, t):
        # Camera 1 sends identical pixels in distinct captures. Camera 2 changes
        # a visible patch to stay healthy, while retaining its identifying pixel.
        image = np.zeros((30, 30, 3), dtype=np.uint8)
        image[::2, ::2] = 255
        image[0, 0] = camera_id
        if camera_id == 2:
            image[2:5, 2:5] = int(t * 10)
        buffers[camera_id].push(
            CapturedFrame(image, b"jpeg", start + timedelta(seconds=t), 30, 30), t,
        )

    push(1, 0)
    for t in (0, 0.5, 1):
        push(2, t)
        assert worker._poll_frames(t)
    assert batches == [[1, 2], [2], [2]]
    assert alerts == []
    assert len(worker.state.samples[1]) == 1
    assert faults == []

    # New captures, even with identical pixels, are distinct evidence.
    for t in (1.5, 2):
        push(1, t)
        push(2, t)
        assert worker._poll_frames(t)
    assert len(alerts) == 1
    assert alerts[0].alert_type == "FIRE"
    assert len(alerts[0].samples) == 3

    for t in (3, 6.5):
        push(2, t)
        worker._poll_frames(t)
    assert worker.live.get(1)["health"] == "frozen"
    assert worker.live.get(2)["health"] == "ok"
    assert {(fault.camera_id, fault.kind) for fault in faults} == {(1, "FROZEN")}

    buffers[1].clear()
    for t in (7, 10):
        push(2, t)
        worker._poll_frames(t)
    assert worker.live.get(1)["online"] is False
    assert (1, "OFFLINE") in {(fault.camera_id, fault.kind) for fault in faults}
    push(1, 10.5)
    push(2, 10.5)
    worker._poll_frames(10.5)
    assert worker.live.get(1)["online"] is True
    assert batches[-1] == [1, 2]
