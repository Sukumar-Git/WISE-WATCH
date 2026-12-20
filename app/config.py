"""Loads settings from config.yaml and secrets from .env.

Everything you might want to change lives in config.yaml.
Your phone number and API keys live in .env (never in code).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.environ.get("WISEWATCH_CONFIG", ROOT / "config.yaml"))
ENV_PATH = Path(os.environ.get("WISEWATCH_ENV", ROOT / ".env"))


def load_env_file(path: Path) -> dict[str, str]:
    """Reads KEY=VALUE lines from a .env file. Lines starting with # are ignored."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        values[key.strip()] = value
    return values


@dataclass
class Zone:
    name: str
    polygon: list[tuple[float, float]]  # points as fractions (0..1) of frame width/height


@dataclass
class Camera:
    id: str
    name: str
    source: str
    loop: bool = True
    zones: list[Zone] = field(default_factory=list)
    neighbours: list[str] = field(default_factory=list)

    def resolved_source(self) -> str | int:
        s = str(self.source)
        if s.isdigit():
            return int(s)  # a webcam index such as 0
        if "://" in s:
            return s  # rtsp:// or http:// stream
        p = Path(s)
        return str(p if p.is_absolute() else ROOT / p)

    @property
    def is_file(self) -> bool:
        s = str(self.source)
        return not s.isdigit() and "://" not in s


@dataclass
class Settings:
    raw: dict
    env: dict[str, str]
    cameras: list[Camera]

    # --- shortcuts -------------------------------------------------------
    def get(self, *keys, default=None):
        node = self.raw
        for k in keys:
            if not isinstance(node, dict) or k not in node:
                return default
            node = node[k]
        return node

    @property
    def db_path(self) -> Path:
        return _resolve(self.get("storage", "database", default="data/wisewatch.db"))

    @property
    def snapshot_dir(self) -> Path:
        return _resolve(self.get("storage", "snapshots", default="data/snapshots"))

    @property
    def weights(self) -> Path:
        w = str(self.get("model", "weights", default="auto"))
        return w if w.lower() in ("auto", "small", "medium", "large") else _resolve(w)

    def secret(self, name: str) -> str:
        return (os.environ.get(name) or self.env.get(name) or "").strip()

    @property
    def host(self) -> str:
        return self.secret("WISEWATCH_HOST") or str(self.get("app", "host", default="127.0.0.1"))

    @property
    def port(self) -> int:
        """WISEWATCH_PORT wins over config.yaml, so Docker and the tests need no edited settings file."""
        return int(self.secret("WISEWATCH_PORT") or self.get("app", "port", default=8000))

    def camera(self, cam_id: str) -> Camera | None:
        return next((c for c in self.cameras if c.id == cam_id), None)


def _resolve(p: str | Path) -> Path:
    p = Path(p)
    return p if p.is_absolute() else ROOT / p


def load_settings(config_path: Path | None = None, env_path: Path | None = None) -> Settings:
    path = Path(config_path or CONFIG_PATH)
    if not path.exists():
        raise FileNotFoundError(f"Could not find the settings file: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cams = []
    for c in raw.get("cameras", []) or []:
        zones = [
            Zone(name=str(z["name"]).strip().lower(), polygon=[(float(x), float(y)) for x, y in z["polygon"]])
            for z in (c.get("zones") or [])
        ]
        cams.append(
            Camera(
                id=str(c["id"]),
                name=str(c.get("name", c["id"])),
                source=str(c["source"]),
                loop=bool(c.get("loop", True)),
                zones=zones,
                neighbours=[str(n) for n in (c.get("neighbours") or [])],
            )
        )
    return Settings(raw=raw, env=load_env_file(Path(env_path or ENV_PATH)), cameras=cams)
