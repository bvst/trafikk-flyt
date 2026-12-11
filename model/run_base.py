"""Steg 2: soner -> OD-matrise -> trafikkfordeling for dagens situasjon.

Kjør:  python -m model.run_base
Resultater i output/base_uncalibrated/ (steg 3 lager den kalibrerte versjonen i output/base/):
  zones.gpkg        soner med bosatte, sysselsatte, turer
  od.csv            OD-matrise (kjt/t), lang form
  links.gpkg        lenker med volum, v/c og reisetid
  summary.json      nøkkeltall
"""
from __future__ import annotations

import json
import logging

import geopandas as gpd
import numpy as np
import pandas as pd

from data import config
from data.osm_network import load_network
from .assignment import AssignmentResult, assign
from .demand import gravity, trip_ends
from .network import Network, build_network
from .zones import build_zones

log = logging.getLogger(__name__)


def prepare():
    links, nodes = load_network()
    zones = build_zones(links, nodes)
    net = build_network(links, nodes, zones)
    from .transit import attach_buses
    net = attach_buses(net, links, nodes)   # busser som fast last (rutetabell fra Entur)
    return links, nodes, zones, net


def free_flow_skim(net: Network) -> np.ndarray:
    from .assignment import _Loader
    n = len(net.zone_ids)
    _, odt = _Loader(net, np.ones((n, n))).aon(net.t0)
    return odt


def summarize(net: Network, res: AssignmentResult, od: np.ndarray) -> dict:
    road = ~net.is_connector
    vol, t = res.volume[road], res.time[road]
    pre = net.preload[road] if net.preload is not None else 0.0
    vc = (vol + pre) / net.cap[road]
    return {
        "turer_kjt": round(float(od.sum())),
        "kjoretimer_veinett": round(float((vol * t).sum() / 60), 1),
        "kjoretoykm": round(float((vol * net.length_m[road]).sum() / 1000)),
        "kjoretimer_fri_flyt": round(float((vol * net.t0[road]).sum() / 60), 1),
        "lenker_vc_over_0_9": int((vc > 0.9).sum()),
        "lenker_vc_over_1_0": int((vc > 1.0).sum()),
        "fw_iterasjoner": res.iterations,
        "relativ_gap": float(res.gap),
    }


def link_results(links: gpd.GeoDataFrame, net: Network, res: AssignmentResult) -> gpd.GeoDataFrame:
    road = ~net.is_connector
    out = links.copy()
    pre = net.preload[road] if net.preload is not None else np.zeros(road.sum())
    out["volume"] = np.round(res.volume[road], 1)
    out["bus_vph"] = np.round(net.bus_vph[road], 1) if net.bus_vph is not None else 0.0
    out["vc"] = np.round((res.volume[road] + pre) / net.cap[road], 3)
    out["time_min"] = res.time[road]
    out["delay_min"] = res.time[road] - net.t0[road]
    return out


def run_base() -> dict:
    links, nodes, zones, net = prepare()
    log.info("%d soner (%d eksterne), %d lenker + %d koblinger",
             len(zones), (zones.kind == "ekstern").sum(), (~net.is_connector).sum(), net.is_connector.sum())

    o, d = trip_ends(zones)
    skim = free_flow_skim(net)
    od = gravity(o, d, skim)
    res = assign(net, od)

    outdir = config.output_dir() / "base_uncalibrated"
    outdir.mkdir(exist_ok=True)
    zones = zones.assign(origins=od.sum(axis=1).round(1), destinations=od.sum(axis=0).round(1))
    zones.to_file(outdir / "zones.gpkg", driver="GPKG")
    zid = np.array(net.zone_ids)
    i, j = np.nonzero(od > 0.01)
    pd.DataFrame({"from": zid[i], "to": zid[j], "trips": od[i, j].round(2),
                  "time_ff": skim[i, j].round(2), "time_eq": res.od_time[i, j].round(2)}).to_csv(outdir / "od.csv", index=False)
    link_results(links, net, res).to_file(outdir / "links.gpkg", driver="GPKG")
    summ = summarize(net, res, od)
    (outdir / "summary.json").write_text(json.dumps(summ, indent=2, ensure_ascii=False))
    return summ


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    s = run_base()
    print(json.dumps(s, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
