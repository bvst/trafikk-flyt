"""Felles: stier, konfigurasjon og SUMO-programmer."""
from __future__ import annotations

import os
import subprocess
from functools import lru_cache
from pathlib import Path

import yaml

from data import config

ROOT = config.ROOT


@lru_cache
def params() -> dict:
    with open(config.CONFIG_DIR / "micro.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def area() -> tuple[float, float, float, float]:
    a = params()["area"]
    return a["west"], a["south"], a["east"], a["north"]


def sumo_home() -> Path:
    if os.environ.get("SUMO_HOME"):
        return Path(os.environ["SUMO_HOME"])
    import sumo
    return Path(sumo.SUMO_HOME)


def tool(name: str) -> Path:
    return sumo_home() / "bin" / name


def run(cmd: list, **kw) -> None:
    env = {**os.environ, "SUMO_HOME": str(sumo_home())}
    r = subprocess.run([str(c) for c in cmd], env=env, **kw)
    if r.returncode:
        err = (r.stderr or b"")[-3000:]
        raise RuntimeError(f"{Path(str(cmd[0])).name} feilet ({r.returncode}):\n"
                           + (err.decode(errors="replace") if isinstance(err, bytes) else err))


def net_dir() -> Path:
    return config.cache_dir("micro")


def out_dir() -> Path:
    d = config.output_dir() / "micro"
    d.mkdir(parents=True, exist_ok=True)
    return d
