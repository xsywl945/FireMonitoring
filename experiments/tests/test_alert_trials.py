import csv
import json
from pathlib import Path

import pytest

from experiments.alert_trials import COLUMNS, main, read_trials, summarize

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/alert_trials.csv"


def test_example_keeps_miss_and_does_not_require_spray(tmp_path):
    out = tmp_path / "result.json"
    main(["--csv", str(EXAMPLE), "--out", str(out)])
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["sample"] == "示例，非实测"
    report, = payload["by_condition_and_clock"]
    assert report["positive_trials"] == 3
    assert report["positives_without_alert"] == 1
    assert report["negative_trials"] == 1
    assert report["localization_counts"]["ESTIMATED"] == 1
    assert report["matched_positive_intervals_s"]["onset_to_first_alert_s"]["p95"] == pytest.approx(0.88)
    assert report["matched_positive_intervals_s"]["confirm_to_localization_result_s"]["n"] == 1


def write_rows(tmp_path, patches):
    rows = list(csv.DictReader(EXAMPLE.open(encoding="utf-8")))
    path = tmp_path / "trials.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows([row | patch for row, patch in zip(rows, patches)])
    return path


def test_wrong_class_false_alert_and_repeated_source_are_separate(tmp_path):
    path = write_rows(tmp_path, [
        {"label": "SMOKE"},
        {"label": "NEGATIVE", "onset_s": "", "source_trial_id": "synthetic-d"},
        {"clock": "monotonic"},
        {},
    ])
    out = tmp_path / "result.json"
    main(["--csv", str(path), "--out", str(out)])
    monotonic, replay = json.loads(out.read_text(encoding="utf-8"))["by_condition_and_clock"]
    assert monotonic["positives_without_alert"] == 1
    assert monotonic["negative_with_alert_rate"] is None
    assert replay["negative_with_alert"] == 1
    assert replay["positive_wrong_alert_class"] == 1
    assert replay["unique_source_trials"] == 2
    assert replay["matched_positive_intervals_s"]["onset_to_first_alert_s"]["p50"] is None


@pytest.mark.parametrize("patch,problem", [
    ({"localize_s": ""}, "NO_RESULT"),
    ({"end_s": "0.5"}, "时间不得倒退"),
    ({"detect_s": "nan"}, "非负有限值"),
    ({"alert_id": ""}, "alert_s"),
])
def test_malformed_trial_fails_with_line_number(tmp_path, patch, problem):
    path = write_rows(tmp_path, [patch])
    with pytest.raises(ValueError, match=f"trials.csv:2: .*{problem}"):
        read_trials(path)


def test_unobservable_and_missing_result_are_not_success(tmp_path):
    path = write_rows(tmp_path, [{"localization_status": "UNOBSERVABLE"}])
    report = summarize(read_trials(path))
    assert report["localization_counts"] == {"ESTIMATED": 0, "UNOBSERVABLE": 1, "NO_RESULT": 0}
    path = write_rows(tmp_path, [{"localization_status": "NO_RESULT", "localize_s": ""}])
    report = summarize(read_trials(path))
    assert report["localization_counts"]["NO_RESULT"] == 1
    assert report["matched_positive_intervals_s"]["confirm_to_localization_result_s"]["n"] == 0
