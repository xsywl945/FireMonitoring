"""Shared detector construction for live capture and local preflight."""
from __future__ import annotations

from ..config.model import ModelSettings


def resolve_device(device: str) -> str | int:
    return int(device) if device.isdigit() else device


def build_detector(model: ModelSettings):
    from fire_monitoring_inference.detectors.ultralytics_adapter import UltralyticsDetector

    device = resolve_device(model.device)
    return UltralyticsDetector(
        model.path,
        model_version=model.version,
        imgsz=model.imgsz,
        confidence=min(model.thresholds.fire, model.thresholds.smoke),
        device=device,
        half=device != "cpu",
    )
