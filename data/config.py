"""Innlesing av konfigurasjon og stier til cache/output."""
from __future__ import annotations

import copy
import os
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


PERIODS = ("morgen", "ettermiddag")


def period() -> str:
    """Rushperioden modellen kjøres for: morgen (07–08, standard) eller ettermiddag (15–16).
    Velges med miljøvariabelen TRAFIKK_PERIODE."""
    p = os.environ.get("TRAFIKK_PERIODE", "morgen").strip().lower()
    if p not in PERIODS:
        raise SystemExit(f"TRAFIKK_PERIODE må være en av {PERIODS}, ikke '{p}'")
    return p


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _with_period(d: dict) -> dict:
    """Bruk overstyringene under periods.<periode> i en konfigurasjonsfil."""
    over = (d.pop("periods", None) or {}).get(period(), {})
    return _merge(d, over)


@lru_cache
def model_params() -> dict:
    with open(CONFIG_DIR / "model.yaml", encoding="utf-8") as f:
        return _with_period(yaml.safe_load(f))


def cache_dir(*parts: str) -> Path:
    p = ROOT / settings()["cache_dir"].strip("/")
    p = p.joinpath(*parts)
    p.mkdir(parents=True, exist_ok=True)
    return p


def output_dir(any_period: bool = False) -> Path:
    """output/ for morgenrushet, output/ettermiddag/ for ettermiddagen.
    any_period=True gir alltid output/ (felles, f.eks. webappen)."""
    p = ROOT / settings()["output_dir"]
    if not any_period and period() != "morgen":
        p = p / period()
    p.mkdir(parents=True, exist_ok=True)
    return p


def bbox() -> tuple[float, float, float, float]:
    """(west, south, east, north) – rekkefølgen OSMnx 2.x bruker."""
    a = settings()["study_area"]
    return (a["west"], a["south"], a["east"], a["north"])


@lru_cache
def transit_params() -> dict:
    with open(CONFIG_DIR / "transit.yaml", encoding="utf-8") as f:
        return _with_period(yaml.safe_load(f))


def period_suffix() -> str:
    """'' for morgen, '_ettermiddag' osv. – brukes i navn på cache-filer."""
    return "" if period() == "morgen" else f"_{period()}"
