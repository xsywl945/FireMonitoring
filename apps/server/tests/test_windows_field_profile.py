import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from fire_monitoring.config import load_config

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location("field_profile", ROOT / "scripts/windows/field_profile.py")
field = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(field)
PROJECT = "fm-field-0123456789abcdef"
PORTS = field.ports_from(23306)


def rendered():
    def service(ports, volume, target):
        return {
            "ports": [{"target": internal, "published": str(PORTS[name]), "host_ip": "127.0.0.1"}
                      for internal, name in ports.items()],
            "volumes": [{"type": "volume", "source": volume, "target": target}],
        }

    return {
        "name": PROJECT,
        "services": {
            "mysql": service({3306: "mysql"}, "field-mysql", "/var/lib/mysql"),
            "minio": service({9000: "minio", 9001: "console"}, "field-minio", "/data"),
            "minio-init": {},
        },
        "networks": {"fire-net": {"name": f"{PROJECT}-net"}},
        "volumes": {name: {"name": f"{PROJECT}_{name}"} for name in ("field-mysql", "field-minio")},
    }


def prepared(root, monkeypatch):
    monkeypatch.setattr(field, "assert_free", lambda ports: None)
    (root / "config.example.json").write_bytes((ROOT / "config.example.json").read_bytes())
    weights = root / "weights 示例" / "best.pt"
    weights.parent.mkdir()
    weights.touch()
    field.prepare(root, weights, 23306)
    profile_path = root / "runtime/field-profile.json"
    profile = field.read(profile_path)
    profile_path.write_text(json.dumps(profile | {"project": PROJECT}), encoding="utf-8")
    return weights


def test_fresh_field_config_uses_local_model_and_does_not_overwrite(tmp_path, monkeypatch):
    weights = prepared(tmp_path, monkeypatch)
    path = tmp_path / "config.json"
    raw = field.read(path)
    field.checked_config(raw, PORTS)
    config = load_config(path)
    assert Path(config.model.path) == weights
    assert config.mediamtx.webrtc_udp_address == "127.0.0.1:23313"
    assert raw["auth"]["users"][0]["password"] != "123456"
    assert all(raw[section]["enabled"] is False for section in field.OFF)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="fresh checkout"):
        field.prepare(tmp_path, weights, 23316)
    assert path.read_bytes() == before


@pytest.mark.parametrize("broken", ["mount", "volume", "network", "host"])
def test_compose_refuses_unisolated_model(tmp_path, monkeypatch, broken):
    prepared(tmp_path, monkeypatch)
    data = rendered()
    if broken == "mount":
        data["services"]["mysql"]["volumes"][0]["type"] = "bind"
    if broken == "volume":
        data["volumes"]["field-minio"]["name"] = "existing_volume"
    if broken == "network":
        data["networks"]["fire-net"]["name"] = "fire-monitoring-net"
    if broken == "host":
        data["services"]["mysql"]["ports"][0]["host_ip"] = "0.0.0.0"
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(stdout=json.dumps(data))

    monkeypatch.setattr(field.subprocess, "run", run)
    with pytest.raises(ValueError, match="Unexpected|not isolated|not a private"):
        field.compose(tmp_path, "up")
    assert len(calls) == 1
    assert calls[0][-3:] == ["config", "--format", "json"]


def test_start_and_stop_use_same_isolated_compose_and_ignore_old_env(tmp_path, monkeypatch):
    prepared(tmp_path, monkeypatch)
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "fire-monitoring")
    monkeypatch.setenv("FIRE_DATA_ROOT", "D:/FireMonitoringData")
    monkeypatch.setenv("FIRE_NETWORK_NAME", "old-net")
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs["env"]))
        return SimpleNamespace(stdout=json.dumps(rendered()))

    monkeypatch.setattr(field.subprocess, "run", run)
    field.compose(tmp_path, "up")
    field.compose(tmp_path, "down")
    assert [cmd[-1] for cmd, _ in calls] == ["json", "-d", "json", "down"]
    assert all(cmd[:4] == ["docker", "compose", "--project-name", PROJECT] for cmd, _ in calls)
    assert all("FIRE_DATA_ROOT" not in env and env["FIRE_NETWORK_NAME"] == f"{PROJECT}-net" for _, env in calls)
    assert "--volumes" not in calls[-1][0]
