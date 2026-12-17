"""Config loading: merges config.yaml with .env, with sensible fallbacks."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


class Config:
    """Dotted-access wrapper around the parsed YAML config."""

    def __init__(self, data: dict):
        self._data = data

    def get(self, path: str, default: Any = None) -> Any:
        node: Any = self._data
        for part in path.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def __getitem__(self, path: str) -> Any:
        return self.get(path)

    @property
    def raw(self) -> dict:
        return self._data


def load_config(path: str | None = None) -> Config:
    """Load config.yaml (falling back to config.example.yaml) and the .env file."""
    load_dotenv(ROOT / ".env")

    cfg_path = Path(path) if path else ROOT / "config.yaml"
    if not cfg_path.exists():
        example = ROOT / "config.example.yaml"
        if example.exists():
            cfg_path = example
        else:
            raise FileNotFoundError(
                "No config.yaml found. Copy config.example.yaml to config.yaml first."
            )

    with open(cfg_path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    return Config(data)


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)
