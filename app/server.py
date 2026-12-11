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
from scenarios.run import _full, benefit_hours, line_table, load_context, report_zones, solve_scenario
from scenarios.scenario import Change, Scenario

log = logging.getLogger(__name__)
WEB = config.output_dir(any_period=True) / "webapp"


class ChangeIn(BaseModel):
    action: str
    ids: list[int] = Field(default_factory=list)
    factor: float = 1.0
    speed_kmh: float | None = None
    take_lane: bool = True
    lines: list[str] = Field(default_factory=list)
    zones: list[int] = Field(default_factory=list)
    nok: float = 0.0


class RunIn(BaseModel):
    changes: list[ChangeIn] = Field(default_factory=list)
    mode_choice: bool = True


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
                Change(action=c.action, links=c.ids, factor=c.factor, speed_kmh=c.speed_kmh, both_directions=False,
                       take_lane=c.take_lane, lines=c.lines, zones=c.zones, nok=c.nok)
                for c in body.changes])
            sol = solve_scenario(scen, ctx, body.mode_choice)
        except (ValueError, KeyError) as exc:
            raise HTTPException(400, str(exc))
        net_s, res = sol["net"], sol["res"]
        vol = _full(net_s, res.volume, len(ctx.links))
        lost = float(sol["od"][~np.isfinite(res.od_time)].sum())
        odt = {}
        for a, za in places.items():
            for b, zb in places.items():
                if a != b:
                    t = res.od_time[zpos[za], zpos[zb]]
                    odt[f"{a}|{b}"] = round(float(t), 2) if np.isfinite(t) else None
        out = {"volume": np.round(vol, 1).tolist(), "lost": lost, "od_time": odt,
               "iterations": res.iterations, "gap": res.gap, "car_trips": float(sol["od"].sum())}
        if sol.get("ts") is not None:
            ts = sol["ts"]
            lines = line_table(ctx, ts, sol["cost"], sol["load"])
            out.update({
                "pt_trips": float(sol["pt"].sum()), "rerouted": len(ts.rerouted), "lost_segments": len(ts.lost),
                "benefit": benefit_hours(ctx, sol) if body.mode_choice else None,
                "lines": [{"line": r.linje, "mode": "bus" if r.type == "buss" else "rail",
                           "trips0": r.avganger_dagens, "trips": r.avganger, "run0": r.kjoretid_dagens_min,
                           "run": r.kjoretid_min, "pass0": r.passasjerer_dagens, "pass": r.passasjerer}
                          for r in lines.itertuples()],
            })
        return out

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
