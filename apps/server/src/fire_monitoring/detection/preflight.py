"""Verify local field model and configured inference device without opening cameras."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from ..config import load_config
from ..config.model import ModelSettings
from .model import build_detector, resolve_device


def _cuda_index(device: str | int) -> int | None:
    if device == "cpu":
        return None
    if isinstance(device, int):
        return device
    if device == "cuda":
        return 0
    if (match := re.fullmatch(r"cuda:(\d+)", device)) is not None:
        return int(match[1])
    raise ValueError("联调预检只支持 CPU 或单块 CUDA 显卡；请填写 cpu、0 或 cuda:0。")


def _cuda_probe(torch, index: int) -> dict:
    if not torch.cuda.is_available() or index >= torch.cuda.device_count():
        raise RuntimeError(
            f"CUDA 设备 {index} 不可用（PyTorch CUDA={torch.version.cuda}）。"
            "检查 nvidia-smi、驱动及新虚拟环境里的 CUDA 版 torch/torchvision。"
        )
    device = f"cuda:{index}"
    val = torch.ones(4, device=device, dtype=torch.float16) * 2
    torch.cuda.synchronize(index)
    if val.sum().item() != 8:
        raise RuntimeError(f"{device} 的 FP16 张量运算校验未通过。")
    return {
        "gpu": torch.cuda.get_device_name(index),
        "compute_capability": list(torch.cuda.get_device_capability(index)),
    }


def check_model(model: ModelSettings, *, batch_size: int) -> dict:
    path = Path(model.path)
    if path.suffix.lower() != ".pt" or not path.is_file():
        raise ValueError("找不到配置所指定的本地 .pt 权重。预检不自动下载模型。")
    index = _cuda_index(resolve_device(model.device))
    import numpy as np
    import torch

    gpu = _cuda_probe(torch, index) if index is not None else {}
    import torchvision

    detector = build_detector(model)
    # The live worker passes decoded HWC BGR frames to this same adapter.
    result = detector.detect([np.full((720, 1280, 3), 127, dtype=np.uint8) for _ in range(batch_size)])
    if index is not None:
        torch.cuda.synchronize(index)
    if not isinstance(result, list) or len(result) != batch_size or any(
        not isinstance(boxes, list) for boxes in result
    ):
        raise RuntimeError("模型输出批次数与输入不一致。")
    return {
        "status": "inference_ok", "python": sys.version.split()[0],
        "torch": str(torch.__version__), "torchvision": str(torchvision.__version__),
        "pytorch_cuda": torch.version.cuda,
        "configured_device": model.device, "model_version": model.version,
        "imgsz": model.imgsz, "batch_size": batch_size, **gpu,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.json"))
    parser.add_argument("--batch-size", type=int, choices=(1, 4), default=1)
    parser.add_argument("--cpu-only", action="store_true", help="仅临时排查，不写回配置")
    args = parser.parse_args(argv)
    try:
        model = load_config(args.config).model
        if args.cpu_only:
            model = model.model_copy(update={"device": "cpu"})
        result = check_model(model, batch_size=args.batch_size)
    except Exception as error:
        print(f"模型预检未通过（{type(error).__name__}）：{error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    os.environ["YOLO_OFFLINE"] = "true"
    os.environ["YOLO_AUTOINSTALL"] = "false"
    raise SystemExit(main())
