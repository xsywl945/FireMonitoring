import csv
import json
import subprocess
import sys
from pathlib import Path

import pytest

from experiments.alert_trials import read_trials
from experiments.review_trials import join_reviews

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def test_paired_review_cli_retains_misses_and_distinguishes_review_outcomes(tmp_path):
    output = tmp_path / "summary.json"
    subprocess.run([
        sys.executable, "-m", "experiments.review_trials",
        "--alerts", str(EXAMPLES / "review_base_alerts.csv"),
        "--reviews", str(EXAMPLES / "review_trials.csv"), "--out", str(output),
    ], check=True)
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["sample"] == "示例，非实测"
    row = report["by_condition_and_clock"][0]
    assert row["initial_alert"]["trials"] == 8
    assert row["initial_alert"]["positives_without_alert"] == 1
    assert row["initial_alert"]["negative_with_alert"] == 2
    review = row["review_all_alerts"]
    assert review["alerted_trials"] == 6
    assert review["unknown_succeeded_reviews"] == 1
    assert review["review_status_counts"] == {"NOT_RUN": 1, "SUCCEEDED": 4, "TIMEOUT": 1}
    assert review["alerted_positive_trials"] == 4
    assert review["positive_review_undercall_rate"] == 0.25
    assert review["negative_review_as_benign_rate"] == 0.5
    assert review["successful_alert_to_review_s"]["n"] == 4
    assert review["successful_alert_to_review_s"]["p50"] == pytest.approx(1.475)


def _replace_review(tmp_path, transform):
    with (EXAMPLES / "review_trials.csv").open(encoding="utf-8", newline="") as file:
        lines = list(csv.reader(file))
    transform(lines)
    path = tmp_path / "reviews.csv"
    with path.open("w", encoding="utf-8", newline="") as file:
        csv.writer(file).writerows(lines)
    return path


@pytest.mark.parametrize(("transform", "message"), [
    (lambda data: data.pop(), "NOT_RUN"),
    (lambda data: data[1].__setitem__(1, "incorrect"), "ID 一致"),
    (lambda data: data[1].__setitem__(0, "example-3"), "唯一已发告警"),
    (lambda data: data[2].__setitem__(6, "FAILED"), "不要填写结论"),
    (lambda data: data[1].__setitem__(8, "-1"), "非负有限"),
])
def test_invalid_pairs_keep_denominators_auditable(tmp_path, transform, message):
    path = _replace_review(tmp_path, transform)
    with pytest.raises(ValueError, match=message):
        join_reviews(read_trials(EXAMPLES / "review_base_alerts.csv"), path)
