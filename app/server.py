"""Steg 5: webapp med FastAPI + Leaflet.

  python -m app.export_web     # én gang (og etter ny kalibrering)
  python -m app.server         # åpne http://localhost:8000

Serveren viser webappen fra output/webapp/ og regner scenarioer med
Python-modellen (POST /api/run). Uten server (f.eks. når siden er publisert
som statisk side) regner webappen selv i nettleseren med solver.js.
"""
from __future__ import annotations

import argparse
import logging

import numpy as np
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from data import config
from model.assignment import assign
from scenarios.run import _full, load_context, report_zones
from scenarios.scenario import Change, Scenario, apply

log = logging.getLogger(__name__)
WEB = config.output_dir() / "webapp"


class ChangeIn(BaseModel):
    action: str
    ids: list[int] = Field(default_factory=list)
    factor: float = 1.0
    speed_kmh: float | None = None


class RunIn(BaseModel):
    changes: list[ChangeIn] = Field(default_factory=list)


def create_app() -> FastAPI:
    if not (WEB / "data.json").exists():
        raise SystemExit("Fant ikke output/webapp/data.json – kjør først: python -m app.export_web")
    ctx = load_context()
    places = report_zones(ctx.zones)
    zpos = {z: i for i, z in enumerate(ctx.net.zone_ids)}
    app = FastAPI(title="Trafikkmodell Lillestrøm")

    @app.get("/api/health")
    def health():
        return {"ok": True}

    @app.post("/api/run")
    def run(body: RunIn):
        try:
            scen = Scenario(name="webapp", changes=[
                Change(action=c.action, links=c.ids, factor=c.factor, speed_kmh=c.speed_kmh, both_directions=False)
                for c in body.changes])
            net_s, _ = apply(ctx.net, ctx.links, scen)
        except (ValueError, KeyError) as exc:
            raise HTTPException(400, str(exc))
        res = assign(net_s, ctx.od)
        vol = _full(net_s, res.volume, len(ctx.links))
        lost = float(ctx.od[~np.isfinite(res.od_time)].sum())
        odt = {}
        for a, za in places.items():
            for b, zb in places.items():
                if a != b:
                    t = res.od_time[zpos[za], zpos[zb]]
                    odt[f"{a}|{b}"] = round(float(t), 2) if np.isfinite(t) else None
        return {"volume": np.round(vol, 1).tolist(), "lost": lost, "od_time": odt,
                "iterations": res.iterations, "gap": res.gap}

    app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
    return app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    uvicorn.run(create_app(), host=a.host, port=a.port)


if __name__ == "__main__":
    main()
