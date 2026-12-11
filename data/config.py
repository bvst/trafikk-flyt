"""Innlesing av konfigurasjon og stier til cache/output."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"


@lru_cache
def settings() -> dict:
    with open(CONFIG_DIR / "settings.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


@lru_cache
def road_classes() -> dict:
    with open(CONFIG_DIR / "road_classes.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


@lru_cache
def model_params() -> dict:
    with open(CONFIG_DIR / "model.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def cache_dir(*parts: str) -> Path:
    p = ROOT / settings()["cache_dir"].strip("/")
    p = p.joinpath(*parts)
    p.mkdir(parents=True, exist_ok=True)
    return p


def output_dir() -> Path:
    p = ROOT / settings()["output_dir"]
    p.mkdir(parents=True, exist_ok=True)
    return p


def bbox() -> tuple[float, float, float, float]:
    """(west, south, east, north) – rekkefølgen OSMnx 2.x bruker."""
    a = settings()["study_area"]
    return (a["west"], a["south"], a["east"], a["north"])


@lru_cache
def transit_params() -> dict:
    with open(CONFIG_DIR / "transit.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)
