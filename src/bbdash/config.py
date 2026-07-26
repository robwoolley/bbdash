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


@dataclass
class Config:
    roots: list[str] = field(default_factory=list)
    interval: float = DEFAULT_INTERVAL_S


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
    return Config(roots=[str(r) for r in roots], interval=float(interval))
