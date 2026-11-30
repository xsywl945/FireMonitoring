from __future__ import annotations

import json
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ServerSettings(_Strict):
    host: str
    port: int = Field(ge=1, le=65535)
    cors_origins: list[str]


class DatabaseSettings(_Strict):
    host: str
    port: int = Field(ge=1, le=65535)
    name: str
    user: str
    password: str


class MinioSettings(_Strict):
    endpoint: str
    access_key: str
    secret_key: str
    bucket: str
    secure: bool


class MediaSettings(_Strict):
    rtsp_base: str
    whep_base: str
    rtsp_address: str
    hls_address: str
    webrtc_address: str
    webrtc_udp_address: str
    api_address: str
    playback_address: str
    config_path: str
    ffmpeg_path: str
    mediamtx_path: str


class LlmSettings(_Strict):
    enabled: bool
    base_url: str
    model: str
    api_key: str


class SmsSettings(_Strict):
    enabled: bool
    access_key_id: str
    access_key_secret: str
    sign_name: str
    template_code: str
    recipients: list[str]
    cooldown_seconds: int = Field(ge=0)


class Thresholds(_Strict):
    fire: float = Field(ge=0, le=1)
    smoke: float = Field(ge=0, le=1)


class ModelSettings(_Strict):
    path: str
    version: str
    imgsz: int = Field(ge=32, le=4096)
    device: str
    thresholds: Thresholds


class TemporalSettings(_Strict):
    n: int = Field(ge=1)
    m: int = Field(ge=1)
    candidate_n: int = Field(ge=1)
    clear_frames: int = Field(ge=1)
    cooldown_ms: int = Field(ge=0)

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if not self.candidate_n <= self.n <= self.m:
            raise ValueError("temporal thresholds must satisfy candidate_n <= n <= m")
        return self


class LocalizationSettings(_Strict):
    landmark_sigma_px: float = Field(gt=0)
    window_ms: int = Field(ge=0)
    live_wait_ms: int = Field(default=250, ge=0, le=1000)


class PanelSettings(_Strict):
    enabled: bool
    serial_port: str

    @model_validator(mode="after")
    def ready(self) -> Self:
        if self.enabled and not self.serial_port.strip():
            raise ValueError("panel.enabled requires serial_port")
        return self


class PumpSettings(_Strict):
    enabled: bool
    serial_port: str
    zone_id: int | None = Field(default=None, gt=0)
    duration_ms: int = Field(ge=100, le=30_000)
    cooldown_seconds: int = Field(ge=0, le=3600)
    min_confidence: float = Field(ge=0, le=1)
    max_evidence_age_seconds: int = Field(ge=1, le=60)
    require_vlm: bool
    local_min_confidence: float = Field(ge=0, le=1)
    local_min_frames: int = Field(ge=1, le=100)
    journal_path: str

    @model_validator(mode="after")
    def ready(self) -> Self:
        if self.enabled and (not self.serial_port.strip() or self.zone_id is None):
            raise ValueError("pump.enabled requires serial_port and zone_id")
        return self


class AuthUser(_Strict):
    username: str = Field(min_length=1, max_length=50)
    password: str = Field(min_length=1)
    display_name: str = Field(min_length=1, max_length=100)
    role: Literal["admin", "operator"]


class AuthSettings(_Strict):
    jwt_secret: str = Field(min_length=16)
    jwt_expiration_seconds: int = Field(ge=60)
    users: list[AuthUser] = Field(min_length=1)


class UsbCaptureMode(_Strict):
    fps: float = Field(ge=1, le=120)
    video_size: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,3}x[1-9][0-9]{0,3}$")
    codec: Literal["mjpeg"] | None = None
    pixel_format: Literal["yuyv422", "uyvy422", "nv12"] | None = None

    @model_validator(mode="after")
    def distinct_input_modes(self) -> Self:
        if self.codec and self.pixel_format:
            raise ValueError("usb capture codec and raw pixel_format are mutually exclusive")
        return self


class CameraDefaults(_Strict):
    default_fps: float = Field(gt=0, le=60)
    usb_capture_modes: dict[str, UsbCaptureMode] = Field(default_factory=dict)


class HealthSettings(_Strict):
    freeze_seconds: float = Field(gt=0, le=3600)
    offline_seconds: float = Field(ge=0, le=3600)


class SuppressionSettings(_Strict):
    pending_seconds: float = 3
    review_seconds: float = 5
    clear_seconds: float = 3
    max_corrections: int = 2
    max_std_m: float = 0.5
    cover_radius_m: float = 1
    cover_threshold: float = 0.5
    max_water_s: float = 15
    person_distance_m: float = 1.5
    speed: float = 10
    drag: float = 0.05
    room_width_m: float = 9
    room_depth_m: float = 12
    gimbal_x: float = 0
    gimbal_y: float = 0
    gimbal_z: float = 2.2
    gimbal_yaw_deg: float = 0
    gimbal_tilt_zero: float = 4000
    gimbal_path: str = "runtime/gimbal.json"
    person_weights: str = ""


class DemoSettings(_Strict):
    enabled: bool = False
    pack: str = "data/demo/synthetic-classroom"
    hardware: Literal["sim", "serial"] = "sim"
    pump_run: bool = True
    detector: Literal["replay", "model"] = "replay"


class AppConfig(_Strict):
    server: ServerSettings
    database: DatabaseSettings
    minio: MinioSettings
    mediamtx: MediaSettings
    llm: LlmSettings
    sms: SmsSettings
    model: ModelSettings
    temporal: TemporalSettings
    localization: LocalizationSettings
    panel: PanelSettings
    pump: PumpSettings
    auth: AuthSettings
    cameras: CameraDefaults
    health: HealthSettings
    suppression: SuppressionSettings = Field(default_factory=SuppressionSettings)
    demo: DemoSettings = Field(default_factory=DemoSettings)
    timezone: str


def load_config(path: Path | None = None) -> AppConfig:
    file = path or Path("config.json")
    return AppConfig.model_validate_json(file.read_text(encoding="utf-8"))


_HIDDEN = {
    "database": ("password",),
    "minio": ("access_key", "secret_key"),
    "llm": ("api_key",),
    "sms": ("access_key_id", "access_key_secret"),
    "auth": ("jwt_secret", "users"),
}


def public_config(config: AppConfig) -> dict:
    data = config.model_dump(mode="json")
    for section, keys in _HIDDEN.items():
        for key in keys:
            del data[section][key]
    return data


def _require_public(patch: dict, allowed: dict, prefix: str) -> None:
    for key, value in patch.items():
        path = f"{prefix}{key}"
        if key not in allowed:
            raise ValueError(f"不能修改 {path}")
        child = allowed[key]
        if isinstance(child, dict):
            if not isinstance(value, dict):
                raise ValueError(f"{path} 必须是对象")
            _require_public(value, child, f"{path}.")
        elif isinstance(value, dict):
            raise ValueError(f"不能修改 {path}")


def _overlay(target: dict, patch: dict) -> None:
    for key, value in patch.items():
        current = target.get(key)
        if isinstance(value, dict) and isinstance(current, dict):
            _overlay(current, value)
        else:
            target[key] = value


def apply_public_update(current: dict, patch: dict) -> dict:
    if not isinstance(patch, dict):
        raise ValueError("配置必须是对象")
    allowed = public_config(AppConfig.model_validate(current))
    _require_public(patch, allowed, "")
    merged = json.loads(json.dumps(current))
    _overlay(merged, patch)
    return AppConfig.model_validate(merged).model_dump(mode="json")
