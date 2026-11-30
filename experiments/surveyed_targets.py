"""Replay independently surveyed, manually marked targets through the geometry solver."""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

import cv2
import numpy as np
from pydantic import AwareDatetime, Field, FiniteFloat, PositiveInt, model_validator

from experiments.localization_attempts import ATTEMPT_COLUMNS, ESTIMATE, TRUTH
from fire_monitoring_inference.contracts import StrictModel
from fire_monitoring_inference.localization import Pixel, Vector3, View, localize

Name = Annotated[str, Field(min_length=1, pattern=r"\S")]
Sigma = Annotated[FiniteFloat, Field(gt=0)]


class Mark(StrictModel):
    image: Path
    pixel: Pixel | None
    recorded_at: AwareDatetime


class Subset(StrictModel):
    trial_id: Name
    condition: Name
    cameras: list[PositiveInt] = Field(min_length=2, max_length=4)


class Target(StrictModel):
    evidence_id: Name
    point_id: Name
    truth_m: Vector3
    marks: dict[PositiveInt, Mark]
    trials: list[Subset] = Field(min_length=1)


class Survey(StrictModel):
    setup_id: Name
    landmark_sigma_px: Sigma
    mark_sigma_px: Sigma
    calibrations: dict[PositiveInt, Path]
    targets: list[Target] = Field(min_length=1)

    @model_validator(mode="after")
    def consistent(self) -> Survey:
        seen = set()
        for target in self.targets:
            if target.marks.keys() - self.calibrations.keys():
                raise ValueError(f"{target.evidence_id}: mark references an unknown camera")
            for trial in target.trials:
                cameras = set(trial.cameras)
                if len(cameras) != len(trial.cameras) or cameras - self.calibrations.keys():
                    raise ValueError(f"{trial.trial_id}: camera IDs must be distinct and calibrated")
                if trial.trial_id in seen:
                    raise ValueError(f"Duplicate trial_id {trial.trial_id}")
                seen.add(trial.trial_id)
        return self


def _make_view(root: Path, calibration: dict, mark: Mark, sigma: float) -> dict:
    image = (root / mark.image).resolve()
    frame = cv2.imdecode(np.frombuffer(image.read_bytes(), dtype=np.uint8),
                         cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    if frame is None:
        raise ValueError("cannot decode source image")
    height, width = frame.shape[:2]
    if calibration.get("image_size") != [width, height]:
        raise ValueError("source image dimensions do not match saved calibration")
    x, y = mark.pixel
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError("mark lies outside the source image")
    view = View.model_validate({
        "image": image,
        **{key: calibration[key] for key in ("intrinsics", "distortion", "landmarks")},
        "source": {
            "pixel": mark.pixel,
            "covariance_px2": [[sigma ** 2, 0], [0, sigma ** 2]],
            "reliability": 0.99,
        },
    })
    return view.model_dump(mode="json")


def replay(bundle: Path, output: Path) -> None:
    root = bundle.resolve().parent
    spec = Survey.model_validate_json(bundle.read_text(encoding="utf-8-sig"))
    calibrations = {
        key: json.loads((root / path).read_text(encoding="utf-8-sig"))
        for key, path in spec.calibrations.items()
    }
    # One bundle is one frozen, shared-board setup. Do not mix a legacy room frame.
    if any(not isinstance(cal, dict) or cal.get("coordinate_frame") != "research_board"
           for cal in calibrations.values()):
        raise ValueError("all calibration documents must be from this shared research-board setup")
    rows = []
    with TemporaryDirectory(prefix="firemonitoring-survey-") as work:
        manifest = Path(work) / "manifest.json"
        for target in spec.targets:
            views = {}
            rejected = set()
            for key, mark in target.marks.items():
                if mark.pixel is None:
                    continue
                try:
                    views[key] = _make_view(root, calibrations[key], mark, spec.mark_sigma_px)
                except (KeyError, OSError, ValueError, cv2.error) as exc:
                    rejected.add(key)
                    print(f"{target.evidence_id}: camera {key}: {exc}", file=sys.stderr)
            for trial in target.trials:
                selected = {key: views[key] for key in trial.cameras if key in views}
                row = dict(
                    trial_id=trial.trial_id, point_id=target.point_id, setup_id=spec.setup_id,
                    condition=trial.condition, method="surveyed_geometry", evidence_id=target.evidence_id,
                    enabled_camera_ids=";".join(map(str, trial.cameras)),
                    observed_camera_ids=";".join(map(str, selected)),
                    status="ERROR" if rejected.intersection(trial.cameras) else "UNOBSERVABLE",
                    **dict(zip(TRUTH, target.truth_m)),
                )
                if len(selected) >= 2:
                    manifest.write_text(json.dumps({
                        "landmark_sigma_px": spec.landmark_sigma_px, "views": selected,
                    }), encoding="utf-8")
                    try:
                        result = localize(manifest)
                        row["status"] = result["status"]
                        if row["status"] == "ESTIMATED":
                            row.update(zip(ESTIMATE, result["xyz"]))
                            row["support_camera_ids"] = ";".join(map(str, result["support_camera_ids"]))
                    except (OSError, ValueError, RuntimeError, cv2.error, np.linalg.LinAlgError) as exc:
                        row["status"] = "ERROR"
                        print(f"{trial.trial_id}: geometry solver: {exc}", file=sys.stderr)
                rows.append(row)
    with output.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=ATTEMPT_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path, help="new attempt CSV, not overwritten")
    args = parser.parse_args()
    try:
        replay(args.bundle, args.out)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()
