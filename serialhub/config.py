"""Config loading. The config file is TOML:

    [daemon]
    host = "127.0.0.1"
    port = 7600
    log_dir = "~/.serialhub/logs"
    scrollback = 65536

    [defaults]
    baudrate = 9600

    [[port]]
    name = "port01"
    label = "Core switch"
    device = "/dev/cu.usbserial-FT1234560"
    baudrate = 115200
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

ENV_VAR = "SERIALHUB_CONFIG"
SEARCH_PATHS = [
    Path("serialhub.toml"),
    Path("~/.config/serialhub/serialhub.toml").expanduser(),
    Path("/etc/serialhub/serialhub.toml"),
]


@dataclass
class PortConfig:
    name: str
    device: str
    label: str = ""
    baudrate: int = 9600
    bytesize: int = 8
    parity: str = "N"  # N, E, O, M, S
    stopbits: float = 1
    rtscts: bool = False
    xonxoff: bool = False


@dataclass
class DaemonConfig:
    host: str = "127.0.0.1"
    port: int = 7600
    log_dir: Path = field(default_factory=lambda: Path("~/.serialhub/logs").expanduser())
    scrollback: int = 64 * 1024
    reconnect_interval: float = 3.0

    @property
    def url(self) -> str:
        host = "127.0.0.1" if self.host in ("0.0.0.0", "::", "") else self.host
        return f"http://{host}:{self.port}"


@dataclass
class Config:
    daemon: DaemonConfig
    ports: list[PortConfig]
    path: Path | None = None


def find_config(explicit: str | None = None) -> Path | None:
    if explicit:
        return Path(explicit).expanduser()
    if os.environ.get(ENV_VAR):
        return Path(os.environ[ENV_VAR]).expanduser()
    for p in SEARCH_PATHS:
        if p.exists():
            return p
    return None


def _pick(cls, data: dict) -> dict:
    names = {f.name for f in fields(cls)}
    unknown = set(data) - names
    if unknown:
        raise ValueError(f"unknown {cls.__name__} keys: {', '.join(sorted(unknown))}")
    return data


def load_config(explicit: str | None = None, required: bool = True) -> Config:
    path = find_config(explicit)
    if path is None or not path.exists():
        if required:
            where = path or " or ".join(str(p) for p in SEARCH_PATHS)
            raise FileNotFoundError(
                f"no config found ({where}). Run `serialhub init-config` to generate one."
            )
        return Config(daemon=DaemonConfig(), ports=[], path=None)

    with open(path, "rb") as f:
        raw = tomllib.load(f)

    d = dict(raw.get("daemon", {}))
    if "log_dir" in d:
        d["log_dir"] = Path(d["log_dir"]).expanduser()
    daemon = DaemonConfig(**_pick(DaemonConfig, d))

    defaults = raw.get("defaults", {})
    ports: list[PortConfig] = []
    seen: set[str] = set()
    for entry in raw.get("port", []):
        merged = {**defaults, **entry}
        pc = PortConfig(**_pick(PortConfig, merged))
        if pc.name in seen:
            raise ValueError(f"duplicate port name: {pc.name}")
        seen.add(pc.name)
        ports.append(pc)

    return Config(daemon=daemon, ports=ports, path=path)
