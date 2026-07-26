"""Loads ~/.config/bbdash/config.toml (R4.7). CLI-only, not part of the
stdlib-only collector package: needs a tomllib/tomli fallback for Python 3.10,
where tomllib doesn't exist yet."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

DEFAULT_CONFIG_PATH = os.path.expanduser("~/.config/bbdash/config.toml")
DEFAULT_INTERVAL_S = 2.0
DEFAULT_SSH_TIMEOUT_S = 10.0


@dataclass
class HostConfig:
    """One [[hosts]] entry (R6.3): SSH target plus its own build roots."""

    name: str
    host: str
    user: str | None = None
    roots: list[str] = field(default_factory=list)
    ssh_opts: list[str] = field(default_factory=list)


@dataclass
class Config:
    roots: list[str] = field(default_factory=list)
    interval: float = DEFAULT_INTERVAL_S
    hosts: list[HostConfig] = field(default_factory=list)
    ssh_timeout: float = DEFAULT_SSH_TIMEOUT_S


def _parse_host(entry: object) -> HostConfig | None:
    if not isinstance(entry, dict):
        return None
    host = entry.get("host")
    if not isinstance(host, str) or not host:
        return None
    name = entry.get("name", host)
    user = entry.get("user")
    roots = entry.get("roots", [])
    ssh_opts = entry.get("ssh_opts", [])
    return HostConfig(
        name=str(name),
        host=host,
        user=str(user) if isinstance(user, str) else None,
        roots=[str(r) for r in roots] if isinstance(roots, list) else [],
        ssh_opts=[str(o) for o in ssh_opts] if isinstance(ssh_opts, list) else [],
    )


def load_config(path: str = DEFAULT_CONFIG_PATH) -> Config:
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return Config()

    roots = data.get("roots", [])
    if not isinstance(roots, list):
        roots = []
    interval = data.get("interval", DEFAULT_INTERVAL_S)
    if not isinstance(interval, (int, float)):
        interval = DEFAULT_INTERVAL_S
    ssh_timeout = data.get("ssh_timeout", DEFAULT_SSH_TIMEOUT_S)
    if not isinstance(ssh_timeout, (int, float)):
        ssh_timeout = DEFAULT_SSH_TIMEOUT_S

    raw_hosts = data.get("hosts", [])
    hosts = []
    if isinstance(raw_hosts, list):
        for entry in raw_hosts:
            parsed = _parse_host(entry)
            if parsed is not None:
                hosts.append(parsed)

    return Config(
        roots=[str(r) for r in roots],
        interval=float(interval),
        hosts=hosts,
        ssh_timeout=float(ssh_timeout),
    )
