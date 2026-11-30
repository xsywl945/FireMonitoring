import json
import subprocess
import sys

import cv2
import numpy as np
import pytest

from experiments.localization_attempts import ESTIMATE, read_attempts
from experiments.localization_error import _cameras
from experiments.surveyed_targets import replay
from fire_monitoring_inference.multiview_geometry import project


def _bundle(tmp_path):
    k, poses, distortion = _cameras()
    xyz = np.array([0.21, -0.13, 0.7])
    projected = project(xyz, k, distortion, poses)[0]
    landmarks = [(x, y, 0) for x in (-0.6, 0.0, 0.6) for y in (-0.6, 0.0, 0.6)]
    calibration_paths = {}
    marks = {}
    for i in range(4):
        camera = str(i + 1)
        calibration_paths[camera] = f"cal-{camera}.json"
        marks[camera] = {
            "pixel": projected[i].tolist(), "image": f"frame-{camera}.png",
            "recorded_at": "2026-11-30T10:00:00+08:00",
        }
        # Directly project the synthetic board corners into each saved calibration image.
        corners, _ = cv2.projectPoints(
            np.array(landmarks), poses[i, :3], poses[i, 3:], k[i], distortion[i],
        )
        (tmp_path / calibration_paths[camera]).write_text(json.dumps({
            "coordinate_frame": "research_board", "image_size": [1280, 720],
            "intrinsics": k[i].tolist(), "distortion": distortion[i].tolist(),
            "landmarks": [{"world_m": world, "pixel": uv.tolist()}
                          for world, uv in zip(landmarks, corners[:, 0], strict=True)],
        }))
        assert cv2.imwrite(str(tmp_path / marks[camera]["image"]), np.zeros((720, 1280), np.uint8))
    point = {
        "point_id": "P1", "evidence_id": "obs-A", "truth_m": xyz.tolist(), "marks": marks,
        "trials": [
            {"trial_id": "A-2", "condition": "clear", "cameras": [1, 2]},
            {"trial_id": "A-4", "condition": "clear", "cameras": [1, 2, 3, 4]},
        ],
    }
    return {"setup_id": "test", "landmark_sigma_px": 1, "mark_sigma_px": 1,
            "calibrations": calibration_paths, "targets": [point]}, xyz


def test_replay_reuses_one_target_for_planned_subsets_and_does_not_fit_truth(tmp_path):
    spec, xyz = _bundle(tmp_path)
    spec["targets"][0]["truth_m"] = [9., 8., 7.]  # Must not influence either estimate.
    bundle, output = tmp_path / "survey.json", tmp_path / "attempts.csv"
    bundle.write_text(json.dumps(spec))
    subprocess.run(
        [sys.executable, "-m", "experiments.surveyed_targets", "--bundle", str(bundle),
         "--out", str(output)], check=True,
    )
    rows = read_attempts(output)
    assert [row["status"] for row in rows] == ["ESTIMATED", "ESTIMATED"]
    assert [row["camera_count"] for row in rows] == [2, 4]
    for row in rows:
        assert row["truth_x_m"] == 9.
        assert [row[k] for k in ESTIMATE] == pytest.approx(xyz, abs=1e-4)
        assert row["evidence_id"] == "obs-A"
    with pytest.raises(FileExistsError):
        replay(bundle, output)


def test_replay_keeps_hidden_and_mismatched_camera_attempts(tmp_path, capsys):
    spec, _ = _bundle(tmp_path)
    point = spec["targets"][0]
    point["marks"]["2"]["pixel"] = None
    point["marks"]["4"]["pixel"] = None
    assert cv2.imwrite(str(tmp_path / point["marks"]["3"]["image"]), np.zeros((480, 640), np.uint8))
    bundle, output = tmp_path / "survey.json", tmp_path / "attempts.csv"
    bundle.write_text(json.dumps(spec))
    replay(bundle, output)
    rows = read_attempts(output)
    assert [(row["enabled_count"], row["status"], row["observed_camera_ids"]) for row in rows] == [
        (2, "UNOBSERVABLE", "1"), (4, "ERROR", "1"),
    ]
    assert "dimensions do not match" in capsys.readouterr().err


def test_replay_rejects_a_mixed_coordinate_frame(tmp_path):
    spec, _ = _bundle(tmp_path)
    path = tmp_path / spec["calibrations"]["1"]
    data = json.loads(path.read_text())
    data.pop("coordinate_frame")
    path.write_text(json.dumps(data))
    bundle, output = tmp_path / "survey.json", tmp_path / "attempts.csv"
    bundle.write_text(json.dumps(spec))
    with pytest.raises(ValueError, match="shared research-board"):
        replay(bundle, output)
    assert not output.exists()
