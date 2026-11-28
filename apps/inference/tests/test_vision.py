import json

import pytest
from pydantic import ValidationError

from fire_monitoring_inference.vision.deepseek import (
    PROMPT_VERSION,
    DeepSeekVisionReasoner,
    VlmEvidence,
    geometry_text,
)


def _evidence(**overrides) -> dict:
    body = {
        "schemaVersion": "4.0",
        "burningObjects": [{"frameIndex": 1, "name": "纸", "evidence": "画面1桌面起火"}],
        "suspectedCause": "open_flame",
        "energizedEquipment": False,
        "liquid": False,
        "oilPan": False,
        "metalPowder": False,
        "personCount": 0,
        "personLocation": "",
        "sceneType": "classroom",
        "smokeColor": "none",
        "smokeDensity": "none",
        "uncertainties": [],
    }
    body.update(overrides)
    return body


class FakeResponse:
    def __init__(self, content: str, *, status: str = "completed") -> None:
        self._content = content
        self._status = status

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {
            "status": self._status,
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": self._content}],
                }
            ],
        }


class FakeClient:
    def __init__(self, content: str, *, status: str = "completed") -> None:
        self.content = content
        self.status = status
        self.request: dict | None = None

    def post(self, url: str, *, headers: dict, json: dict) -> FakeResponse:
        self.request = {"url": url, "headers": headers, "json": json}
        return FakeResponse(self.content, status=self.status)


def _image():
    from fire_monitoring_inference.vision.deepseek import PromptImage

    return [PromptImage(index=1, role="keyframe", data_url="data:image/jpeg;base64,AA==")]


def _estimated_geometry() -> dict:
    return {
        "status": "ESTIMATED",
        "xyz": [1.5, 2.5, 0.2],
        "covariance": [[0.01, 0, 0], [0, 0.04, 0], [0, 0, 0.01]],
        "support_camera_ids": [1, 2],
        "combustibles": [
            {"name": "前排课桌", "polygon": [[3.5, 2.2], [4.5, 2.2], [4.5, 3.2], [3.5, 3.2]]}
        ],
        "spread": {
            "status": "ESTIMATED",
            "left_m": [3.9, 2.6],
            "right_m": [4.2, 2.8],
            "centroid_m": [4.05, 2.7],
            "speed_m_s": 0.1,
            "direction_deg": 90,
            "hits": [{"name": "前排课桌", "horizon_s": 0}],
        },
    }


def test_deepseek_adapter_fails_without_secret() -> None:
    reasoner = DeepSeekVisionReasoner(api_key=None)
    result = reasoner.analyze(incident_id=1, images=_image())
    assert result.status == "FAILED"
    assert result.error_code == "VLM_NOT_CONFIGURED"
    assert result.provider == "deepseek"
    assert result.evidence is None


def test_deepseek_adapter_rejects_remote_urls_before_network_call() -> None:
    from fire_monitoring_inference.vision.deepseek import PromptImage

    client = FakeClient("{}")
    reasoner = DeepSeekVisionReasoner(api_key="local-test-key", client=client)
    images = [PromptImage(index=1, role="before", data_url="https://example.invalid/frame.jpg")]
    result = reasoner.analyze(incident_id=1, images=images)
    assert result.status == "FAILED"
    assert result.error_code == "VLM_UNSAFE_IMAGE_URL"
    assert client.request is None


def test_deepseek_adapter_posts_responses_schema_and_image() -> None:
    client = FakeClient(json.dumps(_evidence(), ensure_ascii=False))
    reasoner = DeepSeekVisionReasoner(api_key="local-test-key", client=client)
    result = reasoner.analyze(incident_id=None, images=_image())
    assert result.status == "SUCCEEDED"
    assert result.prompt_version == PROMPT_VERSION
    assert result.provider == "deepseek"
    assert result.model == "deepseek-flash"
    assert result.evidence["burning_objects"][0]["name"] == "纸"
    assert result.evidence["suspected_cause"] == "open_flame"
    assert client.request is not None
    assert client.request["url"] == "https://api.deepseek.com/responses"
    assert "local-test-key" not in client.request["url"]
    assert client.request["headers"]["Authorization"] == "Bearer local-test-key"
    body = client.request["json"]
    assert "local-test-key" not in json.dumps(body)
    assert body["model"] == "deepseek-flash"
    assert body["temperature"] == 0
    assert body["reasoning"] == {"effort": "none"}
    assert "response_format" not in body
    assert "enable_thinking" not in body
    assert "不选择灭火剂" in body["instructions"]
    text_format = body["text"]["format"]
    assert text_format["type"] == "json_schema"
    assert text_format["name"] == "fire_evidence_v4"
    schema = text_format["schema"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["energizedEquipment"]["type"] == "boolean"
    assert set(schema["required"]) == set(schema["properties"])
    content = body["input"][0]["content"]
    assert content[0]["type"] == "input_text"
    assert "这次没有附带几何定位" in content[0]["text"]
    assert content[1] == {"type": "input_text", "text": "画面1，关键帧。"}
    assert content[2] == {"type": "input_image", "image_url": "data:image/jpeg;base64,AA=="}


def test_deepseek_invalid_enum_fails_fast() -> None:
    client = FakeClient(json.dumps(_evidence(suspectedCause="chemical")))
    reasoner = DeepSeekVisionReasoner(api_key="local-test-key", client=client)
    result = reasoner.analyze(incident_id=1, images=_image())
    assert result.status == "FAILED"
    assert result.error_code == "VLM_INVALID_RESPONSE"


def test_deepseek_incomplete_response_fails_fast() -> None:
    client = FakeClient(json.dumps(_evidence(), ensure_ascii=False), status="incomplete")
    reasoner = DeepSeekVisionReasoner(api_key="local-test-key", client=client)
    result = reasoner.analyze(incident_id=1, images=_image())
    assert result.status == "FAILED"
    assert result.error_code == "VLM_INVALID_RESPONSE"


def test_estimated_geometry_is_fused_into_the_prompt() -> None:
    client = FakeClient(json.dumps(_evidence(), ensure_ascii=False))
    reasoner = DeepSeekVisionReasoner(api_key="local-test-key", client=client)
    geometry = _estimated_geometry()
    result = reasoner.analyze(incident_id=1, images=_image(), geometry=geometry)
    assert result.status == "SUCCEEDED"
    text = client.request["json"]["input"][0]["content"][0]["text"]
    assert "世界坐标 xyz（米）：1.500, 2.500, 0.200" in text
    assert "[[0.01, 0.0, 0.0], [0.0, 0.04, 0.0], [0.0, 0.0, 0.01]]" in text
    assert "协方差主轴标准差约 0.200 米" in text
    assert "支持该定位的摄像头：1、2" in text
    assert "前排课桌" in text
    assert "蔓延：ESTIMATED" in text
    assert "前排课桌（当前）" in text
    assert "不要根据画面另写一个与它矛盾的坐标" in text
    assert "几何不能代替画面证据" in text
    assert "UNOBSERVABLE" not in text


def test_unobservable_geometry_forbids_guessing_coordinates() -> None:
    geometry = {
        "status": "UNOBSERVABLE",
        "xyz": None,
        "covariance": None,
        "support_camera_ids": [],
        "combustibles": [
            {"name": "配电箱", "polygon": [[6.2, 2.4], [6.8, 2.4], [6.8, 3.6], [6.2, 3.6]]}
        ],
        "spread": {"status": "UNOBSERVABLE", "hits": []},
    }
    text = geometry_text(geometry)
    assert "UNOBSERVABLE" in text
    assert "不要猜测坐标" in text
    assert "世界坐标 xyz" not in text
    assert "配电箱" in text
    assert "不要猜测蔓延方向" in text
    client = FakeClient(json.dumps(_evidence(), ensure_ascii=False))
    reasoner = DeepSeekVisionReasoner(api_key="local-test-key", client=client)
    result = reasoner.analyze(incident_id=1, images=_image(), geometry=geometry)
    assert result.status == "SUCCEEDED"
    prompt = client.request["json"]["input"][0]["content"][0]["text"]
    assert "1.500" not in prompt
    assert "世界坐标 xyz" not in prompt


def test_unobservable_geometry_rejects_coordinates_before_the_request() -> None:
    client = FakeClient(json.dumps(_evidence(), ensure_ascii=False))
    reasoner = DeepSeekVisionReasoner(api_key="local-test-key", client=client)
    geometry = {
        "status": "UNOBSERVABLE",
        "xyz": [1, 2, 3],
        "covariance": None,
        "support_camera_ids": [],
        "combustibles": [],
        "spread": {"status": "UNOBSERVABLE", "hits": []},
    }
    with pytest.raises(ValueError, match="must not carry coordinates"):
        reasoner.analyze(incident_id=1, images=_image(), geometry=geometry)
    assert client.request is None


def test_evidence_model_rejects_unknown_fields() -> None:
    body = _evidence()
    body["riskLevel"] = "HIGH"
    with pytest.raises(ValidationError):
        VlmEvidence.model_validate(body)
