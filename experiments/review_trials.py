"""Score optional post-alert visual review against the same independently labeled replay."""
from __future__ import annotations

import argparse
import csv
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

from experiments.alert_trials import _stats, read_trials, summarize

COLUMNS = (
    "trial_id", "alert_id", "evidence_id", "provider", "model", "prompt_version",
    "review_status", "review_label", "alert_to_review_s",
)
STATUSES = {"SUCCEEDED", "FAILED", "TIMEOUT", "NOT_RUN"}
LABELS = {"FIRE", "SMOKE", "EXPLICIT_BENIGN", "UNKNOWN"}
PROVENANCE = ("evidence_id", "provider", "model", "prompt_version")


def join_reviews(base: list[dict], path: Path) -> list[dict]:
    alerted = {row["trial_id"]: row for row in base if row["alert_class"] != "NONE"}
    seen: set[str] = set()
    output = []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, strict=True)
        if tuple(reader.fieldnames or ()) != COLUMNS:
            raise ValueError(f"研判 CSV 表头必须是：{','.join(COLUMNS)}")
        try:
            for raw in reader:
                if None in raw or any(value is None for value in raw.values()):
                    raise ValueError("数据列数与表头不符")
                review = {name: value.strip() for name, value in raw.items()}
                key = review["trial_id"]
                if key in seen or key not in alerted or review["alert_id"] != alerted[key]["alert_id"]:
                    raise ValueError(f"研判必须关联唯一已发告警轮次且告警 ID 一致：{key}")
                seen.add(key)
                status, label = review["review_status"], review["review_label"]
                if status not in STATUSES or (status == "SUCCEEDED" and label not in LABELS):
                    raise ValueError("未知研判状态或结果")
                if status != "SUCCEEDED" and label:
                    raise ValueError("没有成功研判时不要填写结论")
                if status != "NOT_RUN" and not all(review[name] for name in PROVENANCE):
                    raise ValueError("发起的研判需要证据 ID、服务商、模型和提示词版本")
                raw_time = review["alert_to_review_s"]
                elapsed = float(raw_time) if raw_time else None
                if elapsed is not None and (elapsed < 0 or not math.isfinite(elapsed) or status == "NOT_RUN"):
                    raise ValueError("只给已发起研判填写非负有限耗时")
                output.append({**alerted[key], **review, "alert_to_review_s": elapsed})
        except (ValueError, csv.Error) as exc:
            raise ValueError(f"{path}:{reader.line_num}: {exc}") from exc
    if missing := alerted.keys() - seen:
        raise ValueError(f"缺少已告警轮次 {', '.join(sorted(missing))}；未运行用 NOT_RUN 明确记录")
    return output


def summarize_reviews(rows: list[dict]) -> dict:
    positive = [row for row in rows if row["label"] != "NEGATIVE"]
    negative = [row for row in rows if row["label"] == "NEGATIVE"]
    succeeded = [row for row in rows if row["review_status"] == "SUCCEEDED"]
    benign = sum(row["review_label"] == "EXPLICIT_BENIGN" for row in negative)
    wrong_benign = sum(row["review_label"] == "EXPLICIT_BENIGN" for row in positive)
    fire_as_smoke = sum(row["label"] == "FIRE" and row["review_label"] == "SMOKE" for row in positive)
    negative_as_hazard = sum(row["review_label"] in {"FIRE", "SMOKE"} for row in negative)
    return {
        "alerted_trials": len(rows),
        "unique_source_trials": len({row["source_trial_id"] for row in rows}),
        "alerted_positive_trials": len(positive),
        "alerted_negative_trials": len(negative),
        "review_status_counts": dict(sorted(Counter(row["review_status"] for row in rows).items())),
        "unknown_succeeded_reviews": sum(row["review_label"] == "UNKNOWN" for row in succeeded),
        "matching_positive_reviews": sum(row["review_label"] == row["label"] for row in positive),
        "positive_review_as_benign": wrong_benign,
        "fire_review_as_smoke": fire_as_smoke,
        "positive_review_undercall_rate": (wrong_benign + fire_as_smoke) / len(positive) if positive else None,
        "negative_review_as_benign": benign,
        "negative_review_as_benign_rate": benign / len(negative) if negative else None,
        "negative_review_as_hazard": negative_as_hazard,
        "successful_alert_to_review_s": _stats([
            row["alert_to_review_s"] for row in succeeded if row["alert_to_review_s"] is not None
        ]),
    }


def report(base: list[dict], annotated: list[dict]) -> dict:
    base_groups, review_groups = defaultdict(list), defaultdict(list)
    for row in base:
        base_groups[row["condition"], row["clock"]].append(row)
    for row in annotated:
        review_groups[row["condition"], row["clock"]].append(row)
    groups = []
    for (condition, clock), rows in sorted(base_groups.items()):
        reviews = review_groups[condition, clock]
        variants = defaultdict(list)
        for row in reviews:
            variants[tuple(row[key] for key in ("provider", "model", "prompt_version"))].append(row)
        groups.append({
            "condition": condition, "base_clock": clock, "initial_alert": summarize(rows),
            "review_all_alerts": summarize_reviews(reviews),
            "by_review_variant": [
                {"provider": provider, "model": model, "prompt_version": prompt,
                 **summarize_reviews(entries)}
                for (provider, model, prompt), entries in sorted(variants.items())
            ],
        })
    return {"review_latency_clock": "elapsed real time measured on one clock",
            "by_condition_and_clock": groups}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--alerts", type=Path, required=True)
    parser.add_argument("--reviews", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="新 JSON 文件，不覆盖已有文件")
    args = parser.parse_args()
    try:
        base = read_trials(args.alerts)
        result = report(base, join_reviews(base, args.reviews))
        example = Path(__file__).with_name("examples") / "review_trials.csv"
        result["sample"] = ("示例，非实测" if args.reviews.resolve() == example.resolve()
                            else "用户提交的轮次数据，来源未自动认证")
        with args.out.open("x", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    except (OSError, ValueError) as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()
