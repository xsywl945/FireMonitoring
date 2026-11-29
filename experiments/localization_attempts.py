"""Validate field attempts, including trials that never returned a location."""
from __future__ import annotations

import csv
import math
from collections import Counter, defaultdict
from pathlib import Path

from experiments.plotting import require_file

TRUTH = ("truth_x_m", "truth_y_m", "truth_z_m")
ESTIMATE = ("est_x_m", "est_y_m", "est_z_m")
ATTEMPT_COLUMNS = (
    "trial_id", "point_id", "setup_id", "method", "condition",
    "enabled_camera_ids", "observed_camera_ids", "support_camera_ids",
    *TRUTH, "status", *ESTIMATE, "localization_ms", "evidence_id",
)
STATUSES = {"ESTIMATED", "UNOBSERVABLE", "NO_ALERT", "TIMEOUT", "ERROR"}
METHODS = {"surveyed_geometry", "live_detector", "recorded_detector"}


def _ids(raw: str) -> set[str]:
    if not raw:
        return set()
    parts = [part.strip() for part in raw.split(";")]
    if not all(parts) or len(set(parts)) != len(parts):
        raise ValueError("相机 ID 必须非空且唯一，以分号分隔")
    return set(parts)


def _finite(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("坐标和耗时必须为有限数字")
    return value


def read_attempts(path: Path) -> list[dict]:
    require_file(path)
    attempts = []
    seen = set()
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, strict=True)
        if tuple(reader.fieldnames or ()) != ATTEMPT_COLUMNS:
            raise SystemExit(f"轮次 CSV 表头必须是：{','.join(ATTEMPT_COLUMNS)}")
        try:
            for raw in reader:
                if None in raw or any(value is None for value in raw.values()):
                    raise ValueError("列数与表头不符")
                row = {name: value.strip() for name, value in raw.items()}
                for key in ("trial_id", "point_id", "setup_id", "condition"):
                    if not row[key]:
                        raise ValueError(f"{key} 不能为空")
                if row["trial_id"] in seen:
                    raise ValueError(f"重复轮次 {row['trial_id']}")
                seen.add(row["trial_id"])
                if row["method"] not in METHODS or row["status"] not in STATUSES:
                    raise ValueError("未知 method 或 status")
                enabled, observed, support = (
                    _ids(row[name]) for name in (
                        "enabled_camera_ids", "observed_camera_ids", "support_camera_ids"
                    )
                )
                if not 2 <= len(enabled) <= 4 or not support <= observed <= enabled:
                    raise ValueError("需要启用 2–4 台，支持相机须是观测相机的子集，观测相机须已启用")
                for key in TRUTH:
                    row[key] = _finite(row[key])
                if row["status"] == "ESTIMATED":
                    if len(support) < 2:
                        raise ValueError("成功定位必须有两台以上支持相机")
                    for key in ESTIMATE:
                        row[key] = _finite(row[key])
                elif any(row[key] for key in ESTIMATE) or support:
                    raise ValueError("无有效坐标时估计坐标及支持相机应留空")
                latency = _finite(row["localization_ms"]) if row["localization_ms"] else None
                if latency is not None and latency < 0:
                    raise ValueError("定位耗时不能是负数")
                if row["status"] == "NO_ALERT" and latency is not None:
                    raise ValueError("未告警时没有定位耗时")
                row.update(enabled_count=len(enabled), camera_count=len(support), localization_ms=latency)
                attempts.append(row)
        except (ValueError, csv.Error) as exc:
            raise SystemExit(f"{path}:{reader.line_num}: {exc}") from exc
    if not attempts:
        raise SystemExit(f"{path} 没有轮次记录")
    return attempts


def summarize_attempts(attempts: list[dict], stats) -> dict:
    groups = defaultdict(list)
    landed = []
    for row in attempts:
        groups[row["setup_id"], row["method"], row["condition"], row["enabled_count"]].append(row)
        if row["status"] == "ESTIMATED":
            landed.append(row)

    def summary(rows: list[dict]) -> dict:
        valid = [row for row in rows if row["status"] == "ESTIMATED"]
        delta = [[row[est] - row[truth] for truth, est in zip(TRUTH, ESTIMATE)] for row in valid]
        times = [row["localization_ms"] for row in valid if row["localization_ms"] is not None]
        return {
            "attempts": len(rows),
            "estimated": len(valid),
            "availability": len(valid) / len(rows),
            "status_counts": dict(sorted(Counter(row["status"] for row in rows).items())),
            "estimated_by_support_count": dict(sorted(Counter(str(row["camera_count"]) for row in valid).items())),
            "horizontal_error": stats([math.hypot(dx, dy) for dx, dy, _ in delta]) if delta else None,
            "vertical_error": stats([abs(dz) for _, _, dz in delta]) if delta else None,
            "error_3d": stats([math.hypot(*d) for d in delta]) if delta else None,
            "successful_localization_latency": stats(times, unit="ms") if times else None,
        }

    return {
        "overall": summary(attempts),
        "by_condition": [
            {"setup_id": setup, "method": method, "condition": condition,
             "enabled_count": count, **summary(rows)}
            for (setup, method, condition, count), rows in sorted(groups.items())
        ],
        "successes": landed,
    }
