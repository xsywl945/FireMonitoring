import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from fire_monitoring.config import load_config
from fire_monitoring.detection import model, preflight
from fire_monitoring_inference.detectors import ultralytics_adapter

EXAMPLE = Path(__file__).resolve().parents[3] / "config.example.json"


def fake_torch(monkeypatch, available=True):
    calls = []
    value = SimpleNamespace(sum=lambda: SimpleNamespace(item=lambda: 8))
    fake = SimpleNamespace(
        __version__="2.8.0+cu128", version=SimpleNamespace(cuda="12.8"),
        cuda=SimpleNamespace(
            is_available=lambda: available, device_count=lambda: 1,
            synchronize=lambda index: calls.append(("sync", index)),
            get_device_name=lambda index: "Test GPU",
            get_device_capability=lambda index: (12, 0),
        ),
        float16=object(),
    )

    class Tensor:
        def __mul__(self, other):
            return value

    def ones(size, *, device, dtype):
        calls.append(("tensor", size, device, dtype is fake.float16))
        return Tensor()
    fake.ones = ones
    monkeypatch.setitem(sys.modules, "torch", fake)
    monkeypatch.setitem(sys.modules, "torchvision", SimpleNamespace(__version__="0.23.0+cu128"))
    return calls


def local_config(tmp_path):
    path = tmp_path / "best.pt"
    path.touch()
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    data["model"]["path"] = str(path)
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(data), encoding="utf-8")
    return cfg


def test_actual_adapter_arguments_and_cuda_order(monkeypatch, tmp_path, capsys):
    calls = fake_torch(monkeypatch)
    cfg = local_config(tmp_path)

    class Detector:
        def __init__(self, path, **kwargs):
            calls.append(("model", Path(path).name, kwargs))

        def detect(self, images):
            calls.append(("detect", len(images)))
            assert images[0].shape == (720, 1280, 3)
            assert images[0].dtype.name == "uint8"
            return [[] for _ in images]

    monkeypatch.setattr(ultralytics_adapter, "UltralyticsDetector", Detector)
    assert preflight.main(["--config", str(cfg), "--batch-size", "4"]) == 0
    assert calls == [
        ("tensor", 4, "cuda:0", True), ("sync", 0),
        ("model", "best.pt", {"model_version": "yolo26s-ft-2026-11-04", "imgsz": 640,
                              "confidence": 0.3, "device": 0, "half": True}),
        ("detect", 4), ("sync", 0),
    ]
    report = json.loads(capsys.readouterr().out)
    assert report["batch_size"] == 4
    assert report["compute_capability"] == [12, 0]


def test_gpu_unavailable_stops_and_cpu_only_does_not_edit_config(monkeypatch, tmp_path, capsys):
    calls = fake_torch(monkeypatch, available=False)
    cfg = local_config(tmp_path)

    class Detector:
        def __init__(self, path, **kwargs):
            assert kwargs["device"] == "cpu"
            assert kwargs["half"] is False

        def detect(self, images):
            return [[]]

    monkeypatch.setattr(ultralytics_adapter, "UltralyticsDetector", Detector)
    assert preflight.main(["--config", str(cfg)]) == 1
    assert "CUDA" in capsys.readouterr().err
    assert preflight.main(["--config", str(cfg), "--cpu-only"]) == 0
    assert json.loads(capsys.readouterr().out)["configured_device"] == "cpu"
    assert calls == []
    assert load_config(cfg).model.device == "0"


def test_missing_file_fails_before_adapter_and_bad_batch_is_rejected(monkeypatch, tmp_path):
    settings = load_config(local_config(tmp_path)).model
    settings.device = "cpu"
    path = Path(settings.path)
    path.unlink()
    with pytest.raises(ValueError, match="不自动下载"):
        preflight.check_model(settings, batch_size=1)
    path.touch()
    fake_torch(monkeypatch)
    monkeypatch.setattr(model, "resolve_device", lambda device: device)
    monkeypatch.setattr(preflight, "build_detector", lambda settings: SimpleNamespace(detect=lambda images: []))
    with pytest.raises(RuntimeError, match="批次"):
        preflight.check_model(settings, batch_size=1)
