from __future__ import annotations

import json
import time
from typing import Annotated, Any, Literal

import httpx
import numpy as np
from pydantic import Field, ValidationError

from ..contracts import StrictModel

PROMPT_VERSION = "fire-evidence-v4"
ROLE_LABEL = {
    "keyframe": "关键帧",
    "crop": "火焰框放大",
    "before": "事件前",
    "after": "事件后",
}


class BurningObject(StrictModel):
    frame_index: int = Field(alias="frameIndex", ge=1, le=12)
    name: str = Field(min_length=1, max_length=40)
    evidence: str = Field(min_length=1, max_length=200)


class VlmEvidence(StrictModel):
    schema_version: Literal["4.0"] = Field(alias="schemaVersion")
    burning_objects: list[BurningObject] = Field(alias="burningObjects", max_length=10)
    suspected_cause: Literal[
        "electrical_short",
        "open_flame",
        "lab_reagent",
        "cooking_oil",
        "smoking",
        "unknown",
    ] = Field(alias="suspectedCause")
    energized_equipment: bool = Field(alias="energizedEquipment")
    liquid: bool
    oil_pan: bool = Field(alias="oilPan")
    metal_powder: bool = Field(alias="metalPowder")
    person_count: int = Field(alias="personCount", ge=0, le=50)
    person_location: str = Field(alias="personLocation", max_length=200)
    scene_type: Literal[
        "classroom",
        "laboratory",
        "electrical_room",
        "dormitory",
        "kitchen",
        "warehouse",
        "corridor",
    ] = Field(alias="sceneType")
    smoke_color: Literal["none", "white", "gray", "black", "unknown"] = Field(alias="smokeColor")
    smoke_density: Literal["none", "light", "dense", "unknown"] = Field(alias="smokeDensity")
    uncertainties: list[Annotated[str, Field(max_length=200)]] = Field(max_length=10)


class PromptImage(StrictModel):
    index: int = Field(ge=1, le=12)
    role: Literal["keyframe", "crop", "before", "after"]
    data_url: str


class VlmCall(StrictModel):
    status: Literal["SUCCEEDED", "FAILED"]
    provider: str
    model: str
    prompt_version: str = Field(alias="promptVersion")
    evidence: dict | None = None
    error_code: str | None = Field(default=None, alias="errorCode")
    latency_ms: float | None = Field(default=None, alias="latencyMs", ge=0)


TEXT_FORMAT: dict[str, Any] = {
    "type": "json_schema",
    "name": "fire_evidence_v4",
    "schema": VlmEvidence.model_json_schema(by_alias=True),
}


SYSTEM_PROMPT = """你是校园火情监测的视觉证据记录员。只根据给出的画面描述看得见的事实。
不判断火灾类别，不选择灭火剂，不决定是否喷水、断电或疏散。
屏幕、手机、海报、反光和印刷品里的火焰或烟雾不算现场实火。
把烟和蒸汽、雾、灰尘、眩光、灯光、红色或橙色物体区分开。
证据不足时把疑似原因设为 unknown，燃烧物留空。
烟的颜色和浓度设为 unknown 或 none，并写入 uncertainties。
用户消息里的几何定位只作参照。定位或蔓延为 UNOBSERVABLE 时不要猜测坐标、方向或速度。
不要编造与给定坐标、协方差或蔓延事实矛盾的位置。
uncertainties 只写画面上看不清的地方，不要把坐标写进返回字段。
自由文本用简体中文。枚举值保持英文，不要改写。
只返回一个符合给定结构的 JSON 对象。"""


def _num(value: float) -> str:
    return f"{float(value):.3f}"


def _uncertainty_m(covariance) -> float:
    values = np.linalg.eigvalsh(np.asarray(covariance, dtype=float))
    return float(np.sqrt(max(float(values[-1]), 0.0)))


def _checked_geometry(geometry: dict) -> dict:
    status = geometry["status"]
    if status not in {"ESTIMATED", "UNOBSERVABLE"}:
        raise ValueError(f"unknown geometry status {status}")
    if "support_camera_ids" not in geometry:
        raise ValueError("geometry needs support_camera_ids")
    if status == "ESTIMATED":
        if len(geometry["xyz"]) != 3:
            raise ValueError("estimated geometry needs xyz")
        covariance = geometry.get("covariance")
        if covariance is not None and (
            len(covariance) != 3 or any(len(row) != 3 for row in covariance)
        ):
            raise ValueError("covariance must be 3x3")
    elif geometry.get("xyz") is not None or geometry.get("covariance") is not None:
        raise ValueError("unobservable geometry must not carry coordinates")
    spread = geometry["spread"]
    if spread["status"] not in {"ESTIMATED", "UNOBSERVABLE"}:
        raise ValueError(f"unknown spread status {spread['status']}")
    if "hits" not in spread:
        raise ValueError("spread needs hits")
    if spread["status"] == "ESTIMATED":
        for key in ("left_m", "right_m", "centroid_m", "speed_m_s", "direction_deg"):
            if spread.get(key) is None:
                raise ValueError(f"estimated spread needs {key}")
    for zone in geometry["combustibles"]:
        if not zone["name"] or len(zone["polygon"]) < 3:
            raise ValueError("combustible zone needs a name and three points")
    return geometry


def _hit(item: dict) -> str:
    horizon = item["horizon_s"]
    when = "当前" if horizon == 0 else f"{horizon} 秒"
    return f"{item['name']}（{when}）"


def geometry_text(geometry: dict | None) -> str:
    if geometry is None:
        return "这次没有附带几何定位。不要猜测世界坐标。"
    geometry = _checked_geometry(geometry)
    lines: list[str] = []
    if geometry["status"] == "UNOBSERVABLE":
        lines.append("几何定位结果是 UNOBSERVABLE，没有可靠的世界坐标。")
        lines.append("不要猜测坐标，不要编造火点位置。")
    else:
        x, y, z = geometry["xyz"]
        lines.append("几何定位已经给出，只作参照。不要根据画面另写一个与它矛盾的坐标。")
        lines.append(f"世界坐标 xyz（米）：{_num(x)}, {_num(y)}, {_num(z)}。")
        covariance = geometry.get("covariance")
        if covariance is None:
            lines.append("这次没有给出位置协方差。不要自行估计不确定度。")
        else:
            matrix = [[round(float(item), 6) for item in row] for row in covariance]
            lines.append(f"位置协方差（米²）：{json.dumps(matrix)}。")
            lines.append(f"不确定度：协方差主轴标准差约 {_num(_uncertainty_m(covariance))} 米。")
        cameras = geometry["support_camera_ids"]
        if cameras:
            joined = "、".join(str(item) for item in cameras)
            lines.append(f"支持该定位的摄像头：{joined}。")
        else:
            lines.append("没有列出支持该定位的摄像头。")
    zones = geometry["combustibles"]
    if not zones:
        lines.append("没有登记可燃区。")
    else:
        pieces = [
            f"{zone['name']}，多边形 {json.dumps(zone['polygon'], ensure_ascii=False)}"
            for zone in zones
        ]
        lines.append("登记的可燃区（房间区域，不是火点坐标）：" + "；".join(pieces) + "。")
    spread = geometry["spread"]
    if spread["status"] == "UNOBSERVABLE":
        lines.append("蔓延：UNOBSERVABLE。不要猜测蔓延方向、速度，也不要猜测会进入哪个可燃区。")
    else:
        left = spread["left_m"]
        right = spread["right_m"]
        centroid = spread["centroid_m"]
        lines.append(
            "蔓延：ESTIMATED。"
            f"当前足迹左端 ({_num(left[0])}, {_num(left[1])}) 米，"
            f"右端 ({_num(right[0])}, {_num(right[1])}) 米，"
            f"质心 ({_num(centroid[0])}, {_num(centroid[1])}) 米，"
            f"速度 {_num(spread['speed_m_s'])} 米/秒，"
            f"方向 {_num(spread['direction_deg'])} 度。"
        )
        hits = spread["hits"]
        if hits:
            lines.append("与可燃区相交：" + "、".join(_hit(item) for item in hits) + "。")
        else:
            lines.append("当前足迹和 30 秒、60 秒外推都没有与登记的可燃区相交。")
    lines.append("燃烧物、疑似原因、人员和烟只根据看得见的画面填写。几何不能代替画面证据。")
    return "\n".join(lines)


def _user_prompt(images: list[PromptImage], geometry: dict | None) -> str:
    lines = [
        "下面按画面编号给出关键帧、火焰框放大图，以及事件前后的画面。",
        "燃烧物的 frameIndex 必须引用这些编号。",
        "返回字段：schemaVersion=4.0，burningObjects（frameIndex、name、evidence），",
        "suspectedCause（electrical_short|open_flame|lab_reagent|cooking_oil|smoking|unknown），",
        "energizedEquipment，liquid，oilPan，metalPowder，personCount，personLocation，",
        "sceneType（classroom|laboratory|electrical_room|dormitory|kitchen|warehouse|corridor），",
        "smokeColor（none|white|gray|black|unknown），smokeDensity（none|light|dense|unknown），uncertainties。",
        geometry_text(geometry),
    ]
    lines.extend(f"画面{image.index}：{ROLE_LABEL[image.role]}。" for image in images)
    return "\n".join(lines)


def _output_text(payload: dict) -> str:
    if payload["status"] != "completed":
        raise ValueError("response did not complete")
    texts = [
        part["text"]
        for item in payload["output"]
        if item["type"] == "message"
        for part in item["content"]
        if part["type"] == "output_text"
    ]
    if not texts:
        raise ValueError("response has no output text")
    return "".join(texts)


class DeepSeekVisionReasoner:
    provider = "deepseek"

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str = "https://api.deepseek.com",
        model: str = "deepseek-flash",
        client: httpx.Client | Any | None = None,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._client = client or httpx.Client(timeout=httpx.Timeout(25.0, connect=3.0))

    def analyze(
        self,
        *,
        incident_id: int | None,
        images: list[PromptImage],
        geometry: dict | None = None,
    ) -> VlmCall:
        started = time.perf_counter()
        if geometry is not None:
            _checked_geometry(geometry)
        if not self.api_key:
            return self._failure(incident_id, "VLM_NOT_CONFIGURED", started)
        if not images or len(images) > 12:
            return self._failure(incident_id, "VLM_INVALID_IMAGE_COUNT", started)
        if any(not image.data_url.startswith("data:image/") for image in images):
            return self._failure(incident_id, "VLM_UNSAFE_IMAGE_URL", started)
        content: list[dict[str, Any]] = [
            {"type": "input_text", "text": _user_prompt(images, geometry)}
        ]
        for image in images:
            label = f"画面{image.index}，{ROLE_LABEL[image.role]}。"
            content.append({"type": "input_text", "text": label})
            content.append({"type": "input_image", "image_url": image.data_url})
        request = {
            "model": self.model,
            "temperature": 0,
            "reasoning": {"effort": "none"},
            "instructions": SYSTEM_PROMPT,
            "input": [{"role": "user", "content": content}],
            "text": {"format": TEXT_FORMAT},
        }
        try:
            response = self._client.post(
                f"{self.base_url}/responses",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=request,
            )
            response.raise_for_status()
            evidence = VlmEvidence.model_validate(json.loads(_output_text(response.json())))
        except (httpx.TimeoutException, TimeoutError):
            return self._failure(incident_id, "VLM_TIMEOUT", started)
        except (ValidationError, ValueError, KeyError, IndexError, TypeError, json.JSONDecodeError):
            return self._failure(incident_id, "VLM_INVALID_RESPONSE", started)
        except (httpx.HTTPError, OSError):
            return self._failure(incident_id, "VLM_API_ERROR", started)
        return VlmCall(
            status="SUCCEEDED",
            provider=self.provider,
            model=self.model,
            promptVersion=PROMPT_VERSION,
            evidence=evidence.model_dump(by_alias=False),
            latencyMs=self._latency_ms(started),
        )

    def _failure(self, incident_id: int | None, error_code: str, started: float) -> VlmCall:
        del incident_id
        return VlmCall(
            status="FAILED",
            provider=self.provider,
            model=self.model,
            promptVersion=PROMPT_VERSION,
            errorCode=error_code,
            latencyMs=self._latency_ms(started),
        )

    @staticmethod
    def _latency_ms(started: float) -> float:
        return max(0, (time.perf_counter() - started) * 1000)
