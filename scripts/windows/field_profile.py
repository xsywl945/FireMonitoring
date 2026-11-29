"""Prepare and verify an isolated, loopback-only live field checkout."""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import socket
import subprocess
from pathlib import Path

PORT_NAMES = ("mysql", "minio", "console", "server", "rtsp", "hls", "webrtc", "ice", "api", "playback")
MEDIA_ADDRESSES = {
    "rtsp_address": "rtsp", "hls_address": "hls", "webrtc_address": "webrtc",
    "webrtc_udp_address": "ice", "api_address": "api", "playback_address": "playback",
}
OFF = ("llm", "sms", "pump", "panel", "demo")
HOST = "127.0.0.1"


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def addr(port: int) -> str:
    return f"{HOST}:{port}"


def ports_from(base: int) -> dict:
    if not 1024 <= base <= 65536 - len(PORT_NAMES):
        raise ValueError("Base port does not fit the unprivileged port range.")
    return {name: base + n for n, name in enumerate(PORT_NAMES)}


def make_config(template: dict, model: Path, ports: dict) -> dict:
    template["server"].update(host=HOST, port=ports["server"])
    template["database"].update(host=HOST, port=ports["mysql"], password=secrets.token_hex(24))
    template["minio"].update(endpoint=addr(ports["minio"]), secret_key=secrets.token_hex(24), secure=False)
    media = template["mediamtx"]
    for key, name in MEDIA_ADDRESSES.items():
        media[key] = addr(ports[name])
    media.update(rtsp_base=f"rtsp://{addr(ports['rtsp'])}", whep_base=f"http://{addr(ports['webrtc'])}")
    template["model"]["path"] = str(model)
    for name in OFF:
        template[name]["enabled"] = False
    template["auth"]["jwt_secret"] = secrets.token_hex(32)
    for account in template["auth"]["users"]:
        account["password"] = secrets.token_hex(16)
    return template


def prepare(root: Path, model: Path, base: int) -> None:
    marker = root / "runtime/field-profile.json"
    new_config = root / "config.json"
    if marker.exists() or new_config.exists():
        raise ValueError("Field setup requires a fresh checkout without config.json or field data. Do not delete the old installation.")
    model = model.resolve(strict=True)
    if not model.is_file() or model.suffix.lower() != ".pt":
        raise ValueError("Provide the existing local .pt model file.")
    ports = ports_from(base)
    assert_free(ports)
    config = make_config(read(root / "config.example.json"), model, ports)
    project = f"fm-field-{secrets.token_hex(8)}"
    marker.parent.mkdir(exist_ok=True)
    # A unique named volume belongs to this Compose project; no shared host bind paths.
    with new_config.open("x", encoding="utf-8") as handle:
        json.dump(config, handle, indent=2, ensure_ascii=False)
    with marker.open("x", encoding="utf-8") as handle:
        json.dump({"project": project, "base": base, "root_password": secrets.token_hex(24)}, handle)
    print(f"Prepared {project}. Local URL: http://{addr(ports['server'])}. Login is in config.json.")


def assert_free(ports: dict) -> None:
    for name, port in ports.items():
        with socket.socket(
            socket.AF_INET, socket.SOCK_DGRAM if name == "ice" else socket.SOCK_STREAM
        ) as test:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                test.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                test.bind((HOST, port))
            except OSError as error:
                raise ValueError(f"Local {name} port {port} is unavailable.") from error


def checked_config(config: dict, ports: dict) -> None:
    media = config["mediamtx"]
    if not (
        all(config[name]["enabled"] is False for name in OFF)
        and (config["server"]["host"], config["server"]["port"]) == (HOST, ports["server"])
        and (config["database"]["host"], config["database"]["port"]) == (HOST, ports["mysql"])
        and (config["minio"]["endpoint"], config["minio"]["secure"]) == (addr(ports["minio"]), False)
        and all(media[key] == addr(ports[name]) for key, name in MEDIA_ADDRESSES.items())
        and media["rtsp_base"] == f"rtsp://{addr(ports['rtsp'])}"
        and media["whep_base"] == f"http://{addr(ports['webrtc'])}"
    ):
        raise ValueError("Field config must keep local endpoints and LLM/SMS/physical outputs/replay off.")


def check_rendered(rendered: dict, project: str, ports: dict) -> None:
    services = rendered["services"]
    if set(services) != {"mysql", "minio", "minio-init"}:
        raise ValueError("Unexpected field service set.")
    if rendered["name"] != project or rendered["networks"]["fire-net"]["name"] != f"{project}-net":
        raise ValueError("Compose project/network not isolated.")
    if rendered["networks"]["fire-net"].get("external"):
        raise ValueError("Field network must not be external.")
    for service, expected, volume, target in (
        ("mysql", {3306: ports["mysql"]}, "field-mysql", "/var/lib/mysql"),
        ("minio", {9000: ports["minio"], 9001: ports["console"]}, "field-minio", "/data"),
    ):
        port_entries = services[service]["ports"]
        actual = {int(entry["target"]): int(entry["published"]) for entry in port_entries}
        if actual != expected or len(port_entries) != len(expected) or any(
            entry.get("host_ip") != HOST or entry.get("protocol", "tcp") != "tcp" for entry in port_entries
        ):
            raise ValueError(f"Unexpected {service} published ports.")
        mounts = services[service]["volumes"]
        if len(mounts) != 1 or any(
            mount.get("type") != "volume" or mount.get("source") != volume or mount.get("target") != target
            for mount in mounts
        ):
            raise ValueError(f"Unexpected {service} mount.")
        volume_spec = rendered["volumes"][volume]
        if volume_spec.get("name") != f"{project}_{volume}" or any(
            volume_spec.get(key) for key in ("external", "driver", "driver_opts")
        ):
            raise ValueError(f"Field {volume} is not a private local volume.")


def compose(root: Path, action: str) -> None:
    profile = read(root / "runtime/field-profile.json")
    project = profile["project"]
    if not re.fullmatch(r"fm-field-[0-9a-f]{16}", project):
        raise ValueError("Invalid field project name.")
    ports = ports_from(profile["base"])
    config = read(root / "config.json")
    if action != "down":
        checked_config(config, ports)
    db, obj = config["database"], config["minio"]
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("COMPOSE_", "FIRE_"))}
    env.update(
        COMPOSE_DISABLE_ENV_FILE="1", FIRE_NETWORK_NAME=f"{project}-net",
        FIRE_MYSQL_PORT=str(ports["mysql"]), FIRE_MINIO_PORT=str(ports["minio"]),
        FIRE_MINIO_CONSOLE_PORT=str(ports["console"]),
        MYSQL_DATABASE=db["name"], MYSQL_USER=db["user"], MYSQL_PASSWORD=db["password"],
        MYSQL_ROOT_PASSWORD=profile["root_password"],
        MINIO_ROOT_USER=obj["access_key"], MINIO_ROOT_PASSWORD=obj["secret_key"], MINIO_BUCKET=obj["bucket"],
    )
    command = [
        "docker", "compose", "--project-name", project, "--project-directory", str(root),
        "-f", str(root / "compose.yaml"), "-f", str(root / "compose.field.yaml"),
    ]
    result = subprocess.run(command + ["config", "--format", "json"], cwd=root, env=env,
                            capture_output=True, text=True, encoding="utf-8", check=True)
    check_rendered(json.loads(result.stdout), project, ports)
    if action in {"check", "up"}:
        assert_free(ports)
        print(f"Verified {project}: private volumes/network; local ports {ports['mysql']}–{ports['playback']}.", flush=True)
    if action == "up":
        subprocess.run(command + ["up", "-d"], cwd=root, env=env, check=True)
    elif action == "down":
        subprocess.run(command + ["down"], cwd=root, env=env, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    setup = commands.add_parser("prepare")
    setup.add_argument("--model", required=True, type=Path)
    setup.add_argument("--base-port", type=int, default=23306)
    for action in ("check", "up", "down"):
        commands.add_parser(action)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    try:
        if args.action == "prepare":
            prepare(root, args.model, args.base_port)
        else:
            compose(root, args.action)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        if isinstance(error, subprocess.CalledProcessError):
            # Never print the rendered credential-bearing Compose model.
            raise SystemExit(f"Docker Compose preflight/action failed (code {error.returncode}); check local Compose version and Docker Desktop.") from None
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
