"""Summarize alert-only field trials without requiring suppression stages."""
from __future__ import annotations

import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path

STAMPS = ("onset_s", "detect_s", "confirm_s", "alert_s", "localize_s", "end_s")
COLUMNS = (
    "trial_id", "source_trial_id", "condition", "clock", "label", "alert_class", "alert_id",
    "localization_status", *STAMPS,
)
LABELS = {"FIRE", "SMOKE", "NEGATIVE"}
ALERTS = {"FIRE", "SMOKE", "NONE"}
CLOCKS = {"replay", "monotonic"}
LOCATIONS = {"ESTIMATED", "UNOBSERVABLE", "NO_RESULT", "NOT_APPLICABLE"}
INTERVALS = {
    "onset_to_first_alert_s": ("onset_s", "alert_s"),
    "detect_to_confirm_s": ("detect_s", "confirm_s"),
    "detect_to_first_alert_s": ("detect_s", "alert_s"),
    "confirm_to_first_alert_s": ("confirm_s", "alert_s"),
    "confirm_to_localization_result_s": ("confirm_s", "localize_s"),
}


def read_trials(path: Path) -> list[dict]:
    output = []
    seen = set()
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, strict=True)
        if tuple(reader.fieldnames or ()) != COLUMNS:
            raise ValueError(f"CSV 表头必须是：{','.join(COLUMNS)}")
        try:
            for raw in reader:
                if None in raw or any(value is None for value in raw.values()):
                    raise ValueError("数据列数与表头不符")
                row = {name: value.strip() for name, value in raw.items()}
                for name in ("trial_id", "source_trial_id", "condition"):
                    if not row[name]:
                        raise ValueError(f"{name} 不能为空")
                if row["trial_id"] in seen:
                    raise ValueError(f"重复轮次：{row['trial_id']}")
                seen.add(row["trial_id"])
                if not (
                    row["clock"] in CLOCKS and row["label"] in LABELS and row["alert_class"] in ALERTS
                    and row["localization_status"] in LOCATIONS
                ):
                    raise ValueError("未知 clock、label、alert_class 或 localization_status")
                for name in STAMPS:
                    value = float(row[name]) if row[name] else None
                    if value is not None and (not math.isfinite(value) or value < 0):
                        raise ValueError(f"{name} 必须是非负有限值")
                    row[name] = value
                stamps = [row[name] for name in STAMPS if row[name] is not None]
                if row["end_s"] is None or row["end_s"] <= 0 or stamps != sorted(stamps):
                    raise ValueError("需记录观测结束时间，且时间不得倒退")
                if row["label"] == "NEGATIVE" and row["onset_s"] is not None:
                    raise ValueError("无火无烟样本不能填写火情起始时间")
                notified = row["alert_class"] != "NONE"
                if (row["alert_s"] is not None) != notified or bool(row["alert_id"]) != notified:
                    raise ValueError("仅实际告警填写 alert_s 与 alert_id，且两者都要填写")
                has_result = row["localization_status"] in {"ESTIMATED", "UNOBSERVABLE"}
                if (row["localize_s"] is not None) != has_result or (
                    row["alert_class"] != "FIRE" and row["localization_status"] != "NOT_APPLICABLE"
                ) or (row["alert_class"] == "FIRE" and row["localization_status"] == "NOT_APPLICABLE"):
                    raise ValueError("明火告警应记录定位结果或 NO_RESULT；其余不适用")
                output.append(row)
        except (ValueError, csv.Error) as error:
            raise ValueError(f"{path}:{reader.line_num}: {error}") from error
    if not output:
        raise ValueError(f"{path} 没有轮次记录")
    return output


def _stats(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "p50": None, "p95": None}
    values = sorted(values)

    def quantile(percentile):
        index = (len(values) - 1) * percentile
        left, right = math.floor(index), math.ceil(index)
        return values[left] + (values[right] - values[left]) * (index - left)

    return {"n": len(values), "p50": quantile(0.50), "p95": quantile(0.95)}


def summarize(rows: list[dict]) -> dict:
    positives = [row for row in rows if row["label"] != "NEGATIVE"]
    negatives = [row for row in rows if row["label"] == "NEGATIVE"]
    matched = [row for row in positives if row["alert_class"] == row["label"]]
    misses = sum(row["alert_class"] == "NONE" for row in positives)
    mistaken = len(positives) - len(matched) - misses
    false_alerts = sum(row["alert_class"] != "NONE" for row in negatives)
    fire_alerts = [row for row in rows if row["alert_class"] == "FIRE"]
    return {
        "trials": len(rows),
        "unique_source_trials": len({row["source_trial_id"] for row in rows}),
        "positive_trials": len(positives),
        "negative_trials": len(negatives),
        "positives_without_alert": misses,
        "positive_wrong_alert_class": mistaken,
        "positives_without_alert_rate": misses / len(positives) if positives else None,
        "positive_without_matching_alert_rate": (misses + mistaken) / len(positives) if positives else None,
        "negative_with_alert": false_alerts,
        "negative_with_alert_rate": false_alerts / len(negatives) if negatives else None,
        "fire_alerts": len(fire_alerts),
        "localization_counts": {
            status: sum(row["localization_status"] == status for row in fire_alerts)
            for status in ("ESTIMATED", "UNOBSERVABLE", "NO_RESULT")
        },
        "matched_positive_intervals_s": {
            name: _stats([row[end] - row[start] for row in matched if row[start] is not None and row[end] is not None])
            for name, (start, end) in INTERVALS.items()
        },
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="输出 JSON 文件")
    args = parser.parse_args(argv)
    try:
        if args.out.resolve() == args.csv.resolve():
            raise ValueError("输入和输出不得是同一个文件")
        rows = read_trials(args.csv)
        groups = defaultdict(list)
        for row in rows:
            groups[row["condition"], row["clock"]].append(row)
        report = {
            "source": str(args.csv),
            "sample": "示例，非实测" if args.csv.resolve() == Path(__file__).with_name("examples").joinpath("alert_trials.csv").resolve()
            else "用户提交的轮次数据，来源未自动认证",
            "by_condition_and_clock": [
                {"condition": condition, "clock": clock, **summarize(group)}
                for (condition, clock), group in sorted(groups.items())
            ],
        }
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    main()
