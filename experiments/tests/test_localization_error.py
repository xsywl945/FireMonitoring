import csv
import json
from pathlib import Path

import pytest

from experiments.localization_error import COLUMNS, evaluate, main, synthetic_rows


def test_synthetic_rows_have_three_camera_counts():
    rows = synthetic_rows(seed=3, points=4)
    assert len(rows) == 12
    result = evaluate(rows)
    assert result["overall"]["n"] == 12
    assert set(result["by_camera_count"]) == {"2", "3", "4"}
    assert result["by_camera_count"]["4"]["mean_m"] < result["by_camera_count"]["2"]["mean_m"]


def test_missing_csv_exits(tmp_path: Path):
    with pytest.raises(SystemExit, match="缺少输入文件"):
        main(["--csv", str(tmp_path / "missing.csv"), "--out", str(tmp_path / "out")])


def test_script_writes_json_and_figures(tmp_path: Path):
    out = tmp_path / "out"
    main(["--synthetic", "--points", "4", "--seed", "5", "--out", str(out)])
    payload = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert payload["data"] == "合成数据"
    assert (out / "error-by-cameras.png").is_file()
    assert (out / "error-by-cameras.svg").is_file()
    with (out / "input.csv").open(encoding="utf-8") as handle:
        header = next(csv.reader(handle))
    assert tuple(header) == COLUMNS


def _attempts(tmp_path, changes):
    from experiments.localization_attempts import ATTEMPT_COLUMNS
    path = tmp_path / "attempts.csv"
    template = dict.fromkeys(ATTEMPT_COLUMNS, "")
    template.update(
        point_id="p", setup_id="board-a", method="surveyed_geometry",
        condition="occluded", enabled_camera_ids="A;B;C;D", observed_camera_ids="A;B",
        support_camera_ids="A;B", truth_x_m=0, truth_y_m=0, truth_z_m=1,
        status="ESTIMATED", est_x_m=0.03, est_y_m=0.04, est_z_m=1.12, localization_ms=160,
    )
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=ATTEMPT_COLUMNS)
        writer.writeheader()
        for index, override in enumerate(changes):
            writer.writerow(template | {"trial_id": str(index)} | override)
    return path


NO_ANSWER = dict(
    status="NO_ALERT", observed_camera_ids="", support_camera_ids="",
    est_x_m="", est_y_m="", est_z_m="", localization_ms="",
)


def test_field_attempts_group_by_enabled_views_keep_failures_and_export_successes(tmp_path):
    path = _attempts(tmp_path, [{}, NO_ANSWER, {"enabled_camera_ids": "A;B"}])
    out = tmp_path / "out"
    main(["--attempts", str(path), "--out", str(out)])
    report = json.loads((out / "result.json").read_text(encoding="utf-8"))
    two, four = report["by_condition"]
    assert two["enabled_count"] == 2
    assert two["availability"] == 1
    assert four["enabled_count"] == 4
    assert four["availability"] == 0.5
    assert four["status_counts"] == {"NO_ALERT": 1, "ESTIMATED": 1}
    assert four["estimated_by_support_count"] == {"2": 1}
    assert four["horizontal_error"]["mean_m"] == pytest.approx(0.05)
    assert four["vertical_error"]["mean_m"] == pytest.approx(0.12)
    assert four["error_3d"]["mean_m"] == pytest.approx(0.13)
    assert four["successful_localization_latency"]["mean_ms"] == 160
    with (out / "successful-estimates.csv").open(newline="") as f:
        assert [row["camera_count"] for row in csv.DictReader(f)] == ["2", "2"]
    assert (out / "error-by-cameras.png").exists()


def test_all_failed_attempts_report_zero_availability_not_zero_error(tmp_path):
    path = _attempts(tmp_path, [NO_ANSWER])
    out = tmp_path / "out"
    out.mkdir()
    (out / "error-by-cameras.png").touch()
    main(["--attempts", str(path), "--out", str(out)])
    report = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert report["overall"]["availability"] == 0
    assert report["overall"]["error_3d"] is None
    assert report["success_only_by_support"] is None
    assert not (out / "error-by-cameras.png").exists()


@pytest.mark.parametrize("changes,pattern", [
    ([{}, {"trial_id": "0"}], "重复轮次"),
    ([{"support_camera_ids": "A;C"}], "子集"),
    ([{"enabled_camera_ids": "A;A;B"}], "唯一"),
    ([{"truth_z_m": "nan"}], "有限数字"),
    ([NO_ANSWER | {"est_x_m": 0}], "留空"),
    ([NO_ANSWER | {"localization_ms": 26}], "没有定位耗时"),
])
def test_invalid_attempt_is_rejected_with_line_number(tmp_path, changes, pattern):
    path = _attempts(tmp_path, changes)
    with pytest.raises(SystemExit, match=f"attempts.csv:[23]: .*{pattern}"):
        main(["--attempts", str(path), "--out", str(tmp_path / "out")])
