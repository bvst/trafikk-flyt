"""Eksporter modellen til webappen (output/webapp/).

  python -m app.export_web

Lager data.json med nettverk, soner, kalibrert OD-matrise, dagens resultat,
tellinger og ferdige scenarioer, og kopierer index.html/app.js/solver.js fra
app/web/. Webappen kan da kjøre modellen i nettleseren (solver.js), eller via
FastAPI-serveren (python -m app.server) med Python-modellen.
"""
from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

from data import config
from data.osm_network import download_rivers
from data.ssb_grid import CRS
from scenarios.run import load_context, report_zones
from data.gtfs import rush_delay
from data.sanntid import realtime_delay
from model.transit import EPS, LOST_SEGMENT_MIN
from scenarios.scenario import LINK_ACTIONS, Scenario, select_links, zones_in_area
from .maps import pair_links
from .network_map import PLACES

log = logging.getLogger(__name__)
WEB_SRC = Path(__file__).parent / "web"
CLASS_CODES = ["motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link", "secondary",
               "secondary_link", "tertiary", "tertiary_link", "unclassified", "residential", "living_street",
               "service", "road"]


def _enc_line(geom, prec=1e5) -> list[int]:
    """Delta-kodede heltall: [lat0, lon0, dlat1, dlon1, ...]."""
    pts = np.round(np.array(geom.coords)[:, ::-1] * prec).astype(np.int64)
    d = np.vstack([pts[:1], np.diff(pts, axis=0)])
    return d.ravel().tolist()


def _r(a, nd=3):
    return [None if not np.isfinite(x) else round(float(x), nd) for x in a]


def _pair_carriageways(disp: gpd.GeoDataFrame, features: list) -> None:
    """Koble adskilte kjørebaner (to enveislenker med samme navn/vegnr, motsatt
    retning, nær hverandre) slik at et trykk i webappen stenger begge."""
    one = disp[disp.link_id_ba.isna() & ((disp["name"].fillna("") != "") | (disp["ref"].fillna("") != ""))]
    if one.empty:
        return
    u = one.to_crs(CRS)
    mid = u.geometry.interpolate(0.5, normalized=True)
    xy0 = np.array([g.coords[0] for g in u.geometry]); xy1 = np.array([g.coords[-1] for g in u.geometry])
    bear = np.degrees(np.arctan2(xy1[:, 0] - xy0[:, 0], xy1[:, 1] - xy0[:, 1]))
    key = (one["name"].fillna("") + "|" + one["ref"].fillna("")).to_numpy()
    length = u.geometry.length.to_numpy()
    tree = cKDTree(np.c_[mid.x, mid.y])
    pos = one.index.to_numpy()
    best: dict[int, tuple[float, int]] = {}
    for i, j in tree.query_pairs(80):
        if key[i] != key[j]:
            continue
        diff = abs((bear[i] - bear[j] + 180) % 360 - 180)
        if diff < 135 or not (0.4 < length[i] / max(length[j], 1) < 2.5):
            continue
        d = float(np.hypot(mid.x.iloc[i] - mid.x.iloc[j], mid.y.iloc[i] - mid.y.iloc[j]))
        for a, b in ((i, j), (j, i)):
            if a not in best or d < best[a][0]:
                best[a] = (d, b)
    for a, (_, b) in best.items():
        features[pos[a]][3] = int(pos[b])


def build_data(ctx) -> dict:
    net, links, zones = ctx.net, ctx.links, ctx.zones
    L = len(links)
    road = ~net.is_connector
    assert np.array_equal(net.link_id[road], links.link_id.to_numpy())

    # Visningsobjekter: én linje per vei (begge retninger)
    disp = pair_links(links.assign(volume=0.0), ["volume"])
    disp["geometry"] = disp.geometry.simplify(0.00001)
    features = []
    for r in disp.itertuples():
        ab = int(r.link_id_ab)
        ba = int(r.link_id_ba) if pd.notna(r.link_id_ba) else -1
        features.append([ab, ba, _enc_line(r.geometry), -1])
    _pair_carriageways(disp, features)

    con = net.is_connector
    zpos = {z: i for i, z in enumerate(net.zone_ids)}
    i, j = np.nonzero(ctx.od > 0.001)
    od = np.c_[i, j, np.round(ctx.od[i, j], 3)]

    places = report_zones(zones)
    presets = []
    sdir = Path(__file__).parent.parent / "scenarios"
    files = sorted((sdir / "examples").glob("plan_*.yaml")) \
        + sorted((sdir / ("tiltak" + config.period_suffix())).glob("*.yaml")) \
        + sorted(f for f in (sdir / "examples").glob("*.yaml") if not f.name.startswith("plan_"))
    for f in files:
        s = Scenario.load(f)
        presets.append({"name": s.name, "description": s.description,
                        "changes": [_change_out(c, links, zones) for c in s.changes]})

    cdir = config.output_dir() / "base"
    counts = []
    if (cdir / "counts.gpkg").exists():
        cg = gpd.read_file(cdir / "counts.gpkg")
        for r in cg.itertuples():
            counts.append({"name": r.trp_name, "ref": r.road_ref, "lat": r.lat, "lon": r.lon,
                           "count": None if not np.isfinite(r.count_h) else r.count_h,
                           "links": [int(x) for x in str(r.link_idx).split(",") if x not in ("", "nan")],
                           "used_for": r.used_for, "aadt": None if not np.isfinite(r.aadt) else r.aadt,
                           "period": getattr(r, "count_period", None)})
    calib = json.loads((cdir / "calibration.json").read_text()) if (cdir / "calibration.json").exists() else {}

    rivers = download_rivers()
    rc = config.road_classes()["road_classes"]
    mp = config.model_params()
    return {
        "meta": {
            "title": f"Trafikkmodell Lillestrøm – {mp['period']['name'].lower()}",
            "period": config.period(), "period_name": mp["period"]["name"], "period_short": mp["period"]["short"],
            "bbox": config.bbox(),
            "bpr": [mp["assignment"]["bpr_alpha"], mp["assignment"]["bpr_beta"]],
            "colors": mp["loading_colors"],
            "places": PLACES,
            "sources": "Veinett © OpenStreetMap-bidragsytere (ODbL). Bosatte og sysselsatte: SSB, 250 m-rutenett. "
                       "Tellinger: Statens vegvesen, trafikkdata.no.",
        },
        "classes": CLASS_CODES,
        "n_nodes": int(net.n_nodes),
        "links": {
            "a": net.a[road].tolist(), "b": net.b[road].tolist(),
            "t0": _r(net.t0[road], 4), "cap": _r(net.cap[road], 0), "len": _r(net.length_m[road], 0),
            "cls": [CLASS_CODES.index(c) if c in CLASS_CODES else 14 for c in links.road_class],
            "name": links["name"].fillna("").tolist(), "ref": links["ref"].fillna("").tolist(),
            "speed": _r(links.speed_kmh, 0), "lanes": _r(links.lanes, 1),
            "ff": _r((links.free_flow_kmh / links.speed_kmh).to_numpy(), 3),
            "speed_src": links.speed_src.tolist(), "lanes_src": links.lanes_src.tolist(),
            "river": links.river_crossing.fillna("").tolist(),
        },
        "bus_vph": _r(net.bus_vph[road], 2) if net.bus_vph is not None else None,
        "connectors": {"a": net.a[con].tolist(), "b": net.b[con].tolist(), "t0": _r(net.t0[con], 3)},
        "zones": {
            "id": [int(z) for z in net.zone_ids],
            "name": [zones.set_index("zone_id").loc[z, "name"] for z in net.zone_ids],
            "kind": [zones.set_index("zone_id").loc[z, "kind"] for z in net.zone_ids],
            "onode": [int(net.origin_node[z]) for z in net.zone_ids],
            "dnode": [int(net.dest_node[z]) for z in net.zone_ids],
        },
        "od": od.tolist(),
        "report_places": {k: zpos[v] for k, v in places.items()},
        "base": {"volume": _r(ctx.base.volume[road], 1),
                 "od_time": {f"{a}|{b}": round(float(ctx.base.od_time[zpos[za], zpos[zb]]), 2)
                             for a, za in places.items() for b, zb in places.items() if a != b}},
        "features": features,
        "rivers": [{"name": r.name, "line": _enc_line(r.geometry.simplify(0.0002))} for r in rivers.itertuples()
                   if r.geometry.geom_type == "LineString"],
        "presets": presets,
        "counts": counts,
        "calibration": {k: calib.get(k) for k in ("for_kalibrering", "etter_kalibrering")},
        "ranking": _ranking(presets),
        "transit": _transit(ctx) if ctx.tm is not None else None,
    }


def _change_out(c, links, zones) -> dict:
    """Endring i scenario-fil -> format for webappen (lenke-indekser, sone-indekser)."""
    out = {"action": c.action, "factor": c.factor}
    if c.action in LINK_ACTIONS:
        out.update(ids=select_links(links, c), speed_kmh=c.speed_kmh)
        if c.action == "bus_lane":
            out["take_lane"] = bool(c.take_lane)
    elif c.action == "frequency":
        out["lines"] = c.lines
    elif c.action == "parking":
        m = zones_in_area(zones, c.select["area"]) if "area" in (c.select or {}) \
            else (zones.kind == "intern").to_numpy()
        out.update(zones=np.where(m)[0].tolist(), nok=c.nok)
    return out


KIND_CODES = ["board", "alight", "ivt", "walk", "access", "egress"]


def _transit(ctx) -> dict:
    """Kollektivdata til webappen: rutemønstre, kollektivgraf og reisemiddelvalg."""
    tm, mc = ctx.tm, ctx.mc
    P = tm.P
    S = tm.patterns["stops"]
    pats = []
    for q, segs, extra in zip(tm.patterns["patterns"], tm.seg_links, tm.seg_extra):
        pats.append({"line": q["line"], "mode": q["mode"], "name": q["long_name"], "trips_h": q["trips_h"],
                     "segs": segs if q["mode"] == "bus" else None,
                     "extra": _r(extra, 2) if q["mode"] == "bus" and extra.any() else None,
                     "stops": [[round(S[s]["lat"], 5), round(S[s]["lon"], 5)] for s in q["stops"]],
                     "stop_names": [S[s]["name"] for s in q["stops"]],
                     "enter": q["enter"]["name"] if q["enter"] else None,
                     "exit": q["exit"]["name"] if q["exit"] else None})
    Z = len(tm.zone_ids)
    mi, mj = np.nonzero(mc.mask)
    mp = P["mode_choice"]
    centre = Scenario.load(Path(__file__).parent.parent / "scenarios" / "examples" / "kollektiv_parkering_sentrum.yaml")
    sentrum = zones_in_area(ctx.zones, centre.changes[0].select["area"])
    return {
        "date": tm.patterns["date"], "source": tm.patterns["source"], "measured": tm.measured_info,
        "pcu": P["bus"]["pcu"],
        "params": {k: P["pt_network"][k] for k in ("wait_weight", "max_wait_min", "boarding_penalty_min")}
        | {"lost_segment_min": LOST_SEGMENT_MIN, "eps": EPS},
        "patterns": pats,
        "graph": {"n": int(tm.n_nodes), "a": tm.A.tolist(), "b": tm.B.tolist(),
                  "kind": [KIND_CODES.index(k) for k in tm.kind], "pat": tm.pat.tolist(), "pos": tm.pos.tolist(),
                  "cost": _r(tm.base_cost, 3)},
        "mc": {"beta": mc.beta, "vot": mc.vot, "base_fare": mc.base_fare, "Z": Z,
               "max_iterations": mp["max_iterations"], "tolerance": mp["tolerance"],
               "idx": (mi * Z + mj).tolist(), "p0": _r(mc.p0[mi, mj], 5), "car0": _r(mc.car0[mi, mj], 4),
               "info": mc.info},
        "sentrum_zones": np.where(sentrum)[0].tolist(),
        "delay": {f"{src}_{per}": _delay_layer(tm, fn(per)) for per in ("rush", "ettermiddag")
                  for src, fn in (("plan", rush_delay), ("rt", realtime_delay))},
    }


def _delay_layer(tm, d: dict | None) -> dict | None:
    """Bussforsinkelse per holdeplasspar, koblet til veilenkene bussen kjører."""
    if not d or not d.get("pairs"):
        return None
    links_of = {}
    for q, segs in zip(tm.patterns["patterns"], tm.seg_links):
        if q["mode"] != "bus" or not segs:
            continue
        for k, sl in enumerate(segs):
            if sl:
                links_of.setdefault((q["stops"][k], q["stops"][k + 1]), sl)
    S = tm.patterns["stops"]
    out = []
    for r in d["pairs"]:
        a, b = S.get(r["a"]), S.get(r["b"])
        if a is None or b is None:
            continue
        out.append({"links": links_of.get((r["a"], r["b"])), "from": a["name"], "to": b["name"],
                    "line": [[a["lat"], a["lon"]], [b["lat"], b["lon"]]],
                    **{k: r[k] for k in ("rush", "ref", "extra", "buses", "lines") if k in r},
                    **({"days": r["days"]} if "days" in r else {}),
                    **({"late": r["late"]} if "late" in r else {})})
    meta = {k: v for k, v in d.items() if k != "pairs"}
    return {**meta, "segs": out}


def _ranking(presets: list[dict]) -> list[dict]:
    """Rangering fra python -m scenarios.tiltak, koblet til ferdige scenarioer der de finnes."""
    import re
    f = config.output_dir() / "tiltak" / "rangering.json"
    if not f.exists():
        return []
    norm = lambda n: re.sub(r"^Tiltak \d+: ", "Tiltak: ", n)
    idx = {norm(p["name"]): i for i, p in enumerate(presets)}
    return [{"name": r["tiltak"], "type": r["type"], "saved_vh": r["spart_kjt_timer"],
             "netto": r.get("netto_timer"), "users": r.get("spart_reisetid_alle_timer"),
             "dcar": r.get("endring_bilturer"), "dpt": r.get("endring_kollektivreiser"),
             "edge": bool(r.get("naer_modellgrensen") or False), "preset": idx.get(r["tiltak"])}
            for r in json.loads(f.read_text())["rangering"]]


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ctx = load_context()
    data = build_data(ctx)
    out = config.output_dir(any_period=True) / "webapp"
    out.mkdir(exist_ok=True)
    name = f"data{config.period_suffix()}.json"
    (out / name).write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    for f in WEB_SRC.iterdir():
        if f.is_file():
            shutil.copy(f, out / f.name)
    size = (out / name).stat().st_size / 1e6
    print(f"Webapp skrevet til {out} ({name} {size:.1f} MB)")


if __name__ == "__main__":
    main()
