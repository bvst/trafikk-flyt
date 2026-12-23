"""Kjør SUMO for Lillestrøm by og oppsummer kryss, kø, reisetider og busser.

  python -m micro.run                 (bygger nett og etterspørsel hvis de mangler)
  python -m micro.run --iter 12       (flere iterasjoner i rutevalget)
  python -m micro.run --rebuild-demand (ny etterspørsel etter ny kalibrering av makromodellen)
  TRAFIKK_PERIODE=ettermiddag python -m micro.run

1. Bussene rutes via holdeplassene (duarouter).
2. Rutevalg for bilene: dynamisk brukerlikevekt (SUMOs duaIterate, Gawron). Hver
   iterasjon simulerer hele perioden og lar en andel av bilene bytte til raskere rute.
3. Siste simulering med målinger i timen som telles (etter oppvarming):
   per kant: kjøretøy inn, fart, tidstap og ventetid; per felt: kølengde;
   per tur: reisetid og tidstap; per buss og holdeplass: ankomst og avgang.
4. Oppsummering i output[/ettermiddag]/micro/:
   kryss.csv       tidstap per kryss (sum over tilfarter), topp først
   tilfarter.csv   per tilfart (kant inn i et kryss): biler, tidstap per bil, kø
   tellinger.csv   SUMO mot tellepunktene i området (og makromodellen)
   busser.csv      kjøretid og tidstap per linje i området
   buss_validering.csv  SUMO mot målte busstider per holdeplasspar (se micro/validate.py)
   kanter.geojson  kantene med volum, fart og tidstap (til kart)
   kart.html       kart med tidstap per kant og de 15 verste kryssene
   summary.json    nøkkeltall
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import shutil
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict

import numpy as np
import pandas as pd

from data import config
from .common import net_dir, out_dir, params, run, sumo_home, tool

log = logging.getLogger(__name__)


def _paths():
    suf = config.period_suffix()
    d = net_dir()
    return {"net": d / "lillestrom.net.xml", "trips": d / f"trips{suf}.rou.xml",
            "buses": d / f"buses{suf}.rou.xml", "buses_r": d / f"buses{suf}_routed.rou.xml",
            "dua": d / f"dua{suf}", "out": out_dir()}


def ensure_inputs(rebuild: bool = False, rebuild_demand: bool = False) -> dict:
    p = _paths()
    if rebuild or not p["net"].exists():
        from .build_net import build
        build()
    if rebuild or rebuild_demand or not p["trips"].exists():
        from . import demand
        import sumolib
        sn = sumolib.net.readNet(str(p["net"]))
        flows, links, nodes, net, _ = demand.car_demand(sn)
        demand.write(flows, demand.bus_demand(sn, links, nodes, net))
    return p


def route_buses(p) -> None:
    run([tool("duarouter"), "-n", p["net"], "-r", p["buses"], "-o", p["buses_r"],
         "--ignore-errors", "--no-step-log", "--no-warnings"], capture_output=True)


def dua(p, iterations: int) -> str:
    sp = params()["simulation"]
    T = sp["warmup_s"] + sp["hour_s"] + sp["cooldown_s"]
    if p["dua"].exists():
        shutil.rmtree(p["dua"])
    p["dua"].mkdir()
    script = sumo_home() / "tools" / "assign" / "duaIterate.py"
    log.info("Rutevalg: %d iterasjoner med full simulering (tar noen minutter) ...", iterations)
    run([sys.executable, script, "-n", p["net"], "-t", p["trips"], "-+", _additionals(p, p["buses_r"]),
         "-b", 0, "-e", T, "-l", iterations, "--time-to-teleport", sp["time_to_teleport_s"],
         "-E", "-w", "--router-verbose",
         "sumo--seed", sp["seed"], "sumo--step-length", sp["step_length_s"],
         "sumo--ignore-route-errors", "true"],
        cwd=p["dua"], capture_output=True)
    return last_routes(p)


def last_routes(p):
    """Rutene fra siste runde i rutevalget."""
    d = sorted(x for x in p["dua"].iterdir() if x.is_dir() and x.name.isdigit())[-1]
    base = d / f"{p['trips'].name.replace('.rou.xml', '')}_{d.name}.rou.xml"
    return base if base.exists() else base.with_name(base.name + ".gz")


def _additionals(p, *extra) -> str:
    """Tilleggsfiler: målt friksjon (micro.calibrate) hvis den finnes."""
    from .calibrate import write_additional
    fr = write_additional()
    return ",".join(str(x) for x in (*extra, fr) if x)


def simulate(p, routes, extra=()) -> dict:
    sp = params()["simulation"]
    b, e = sp["warmup_s"], sp["warmup_s"] + sp["hour_s"]
    T = e + sp["cooldown_s"]
    o = p["out"]
    add = o / "measure.add.xml"
    add.write_text(
        f'<additional>\n'
        f'  <edgeData id="time" file="edgedata.xml" begin="{b}" end="{e}" excludeEmpty="true"/>\n'
        f'  <laneData id="lane" file="lanedata.xml" begin="{b}" end="{e}" excludeEmpty="true"/>\n'
        f'</additional>\n')
    run([tool("sumo"), "-n", p["net"], "-r", f"{routes},{p['buses_r']}", "-a", _additionals(p, add),
         "--begin", 0, "--end", T, "--seed", sp["seed"], "--step-length", sp["step_length_s"],
         "--time-to-teleport", sp["time_to_teleport_s"], "--ignore-route-errors",
         "--tripinfo-output", o / "tripinfo.xml", "--stop-output", o / "stops.xml",
         "--queue-output", o / "queue.xml", "--queue-output.aggregation", 300,
         "--queue-output.skip-empty", "--queue-output.percentile", 95,
         "--statistic-output", o / "statistics.xml", "--summary-output", o / "summary_steps.xml",
         "--no-step-log", "--no-warnings", "--duration-log.statistics", *extra], cwd=o, capture_output=True)
    free_buses(p)
    return {"begin": b, "end": e}


def free_buses(p) -> None:
    """Bare bussene, uten biler: bussenes kjøretid uten kø (til sammenligning med målt kveldstid)."""
    sp = params()["simulation"]
    o = p["out"]
    run([tool("sumo"), "-n", p["net"], "-r", p["buses_r"], "--begin", 0,
         "--end", sp["warmup_s"] + sp["hour_s"] + sp["cooldown_s"], "--seed", sp["seed"],
         "--step-length", sp["step_length_s"], "--stop-output", o / "stops_fri.xml",
         "--no-step-log", "--no-warnings"], cwd=o, capture_output=True)


# --------------------------------------------------------------------- analyse
def _xml_rows(f, tag):
    for _, el in ET.iterparse(f):
        if el.tag == tag:
            yield el
            el.clear()


def edge_table(p, win, sn) -> pd.DataFrame:
    o = p["out"]
    hour = (win["end"] - win["begin"]) / 3600
    rows = []
    for el in _xml_rows(o / "edgedata.xml", "edge"):
        a = el.attrib
        rows.append({"edge": a["id"], "entered": (float(a.get("entered", 0)) + float(a.get("departed", 0))) / hour,
                     "speed": float(a.get("speed", "nan")),
                     "timeloss_s": float(a.get("timeLoss", 0)), "waiting_s": float(a.get("waitingTime", 0)),
                     "sampled_s": float(a.get("sampledSeconds", 0))})
    df = pd.DataFrame(rows)
    # Kø: 95-persentil per 5 min, største verdi i timen og største felt per kant (meter)
    q = defaultdict(float)
    for _, iv in ET.iterparse(o / "queue.xml"):
        if iv.tag != "interval":
            continue
        if win["begin"] <= float(iv.attrib["begin"]) < win["end"]:
            for el in iv:
                lane = el.attrib["id"]
                if not lane.startswith(":"):
                    edge = lane.rsplit("_", 1)[0]
                    q[edge] = max(q[edge], float(el.attrib.get("percentileQueueLengthInMeters", 0)))
        iv.clear()
    df["queue_m"] = df.edge.map(q).fillna(0.0)
    info = []
    for eid in df.edge:
        ed = sn.getEdge(eid)
        info.append((ed.getName() or "", ed.getToNode().getID(), ed.getLength(), ed.getSpeed(),
                     ed.getToNode().getType()))
    df[["name", "junction", "length_m", "vmax", "jtype"]] = pd.DataFrame(info, index=df.index)
    df["delay_per_veh_s"] = np.where(df.entered > 0, df.timeloss_s / hour / df.entered.clip(lower=1e-9), 0)
    df["timeloss_h"] = df.timeloss_s / 3600 / hour
    return df


def _real_nodes(sn) -> tuple[dict, dict]:
    """Kryssgrupper: alle nodene i en rundkjøring er ett kryss. Noder som bare deler en vei
    i to (én vei inn, én ut) er ikke kryss: tidstapet der er kø fra krysset lenger frem."""
    group = {}
    for i, rb in enumerate(sn.getRoundabouts()):
        for nid in rb.getNodes():
            group[nid] = f"rundkjoring_{i}"
    return group, {}


def _target_node(edge, group) -> str:
    e = edge
    for _ in range(30):
        nd = e.getToNode()
        if nd.getID() in group:
            return group[nd.getID()]
        ins = [i for i in nd.getIncoming() if i.getFromNode() != e.getToNode()]
        outs = [o for o in nd.getOutgoing() if o.getToNode() != e.getFromNode()]
        if len(ins) == 1 and len(outs) == 1 and nd.getType() != "traffic_light":
            e = outs[0]
            continue
        return nd.getID()
    return e.getToNode().getID()


def junction_table(df, sn) -> pd.DataFrame:
    group, _ = _real_nodes(sn)
    df = df.copy()
    df["kryss_id"] = [_target_node(sn.getEdge(e), group) for e in df.edge]
    rb_nodes = defaultdict(list)
    for nid, gid in group.items():
        rb_nodes[gid].append(sn.getNode(nid))
    rows = []
    for j, g in df.groupby("kryss_id"):
        nodes = rb_nodes.get(j) or [sn.getNode(j)]
        names = sorted({n for nd in nodes for n in _node_names(nd)})
        xy = np.mean([nd.getCoord() for nd in nodes], axis=0)
        lon, lat = sn.convertXY2LonLat(*xy)
        typ = "rundkjøring" if j in rb_nodes else {"traffic_light": "lyskryss"}.get(nodes[0].getType(), "vikeplikt")
        # Biler inn i krysset: bare kantene som ender i selve krysset (ikke køkantene bak)
        last = g[g.junction.isin([nd.getID() for nd in nodes])]
        if typ == "rundkjøring":
            ring = {e.getID() for nd in nodes for e in nd.getIncoming() if e.getFromNode() in nodes}
            last = last[~last.edge.isin(ring)]
        main = g.sort_values("timeloss_s", ascending=False).iloc[0]
        rows.append({"kryss": " / ".join(names[:3]) or j, "type": typ, "id": j,
                     "biler_inn": round(last.entered.sum()), "tidstap_t": round(g.timeloss_h.sum(), 2),
                     "verste_tilfart": main["name"] or main["edge"],
                     "maks_ko_m": round(g.queue_m.max()), "lat": round(lat, 6), "lon": round(lon, 6)})
    out = pd.DataFrame(rows)
    out["tidstap_per_bil_s"] = (out.tidstap_t * 3600 / out.biler_inn.clip(lower=1)).round(1)
    return out.sort_values("tidstap_t", ascending=False).reset_index(drop=True)


def _node_names(node, depth: int = 6) -> list[str]:
    """Gatenavn ved krysset; for kryss på ramper uten navn: nærmeste navngitte gater."""
    seen, front = {node}, [node]
    for _ in range(depth):
        names = sorted({e.getName() for nd in front for e in nd.getIncoming() + nd.getOutgoing()
                        if e.getName()})
        if names:
            return names
        nxt = []
        for nd in front:
            for e in nd.getIncoming() + nd.getOutgoing():
                for m in (e.getFromNode(), e.getToNode()):
                    if m not in seen:
                        seen.add(m)
                        nxt.append(m)
        front = nxt
    return []


def count_table(df, sn) -> pd.DataFrame:
    """Tellepunktene i området. Makromodellen har knyttet hvert punkt til én lenke per
    retning (link_idx); her finnes SUMO-kanten som ligger nær og går samme vei."""
    import geopandas as gpd
    from shapely.geometry import Point
    from .common import area
    from .demand import EdgeMapper
    w, s, e, n = area()
    c = gpd.read_file(config.output_dir() / "base" / "counts.gpkg")
    c = c[(c.lon >= w) & (c.lon <= e) & (c.lat >= s) & (c.lat <= n)]
    links = gpd.read_file(config.cache_dir("network") / "links.gpkg")
    m = EdgeMapper(sn, links)
    vol = dict(zip(df.edge, df.entered))
    rows = []
    for r in c.itertuples():
        chosen = []
        for li in [int(x) for x in str(r.link_idx).split(",") if x.strip()]:
            g = links.geometry.iloc[li]
            f = min(max(g.project(Point(r.lon, r.lat), normalized=True), 0.25), 0.75)  # ikke i selve krysset
            pt = g.interpolate(f, normalized=True)
            h_link = m._link_heading_at(li, pt)
            x, y = sn.convertLonLat2XY(pt.x, pt.y)
            best = None
            for ed, _ in sn.getNeighboringEdges(x, y, 50):
                if not ed.allows("passenger"):
                    continue
                dist, h = m._edge_heading_at(ed, (x, y))
                if math.cos(h - h_link) > 0.7 and (best is None or dist < best[0]):
                    best = (dist, ed.getID())
            if best and best[1] not in chosen:
                chosen.append(best[1])
        if not chosen:
            continue
        sim = sum(vol.get(ed, 0.0) for ed in chosen)
        obs = r.count_h
        geh = math.sqrt(2 * (sim - obs) ** 2 / (sim + obs)) if sim + obs > 0 else 0
        rows.append({"tellepunkt": r.trp_name, "retninger": r.n_dirs, "telling": round(obs),
                     "makro": round(r.model_h), "sumo": round(sim), "geh_sumo": round(geh, 2),
                     "geh_makro": round(r.geh, 2), "brukt_til": r.used_for, "kanter": ",".join(chosen)})
    return pd.DataFrame(rows)


def _heading(ed):
    s = ed.getShape()
    return math.atan2(s[-1][1] - s[0][1], s[-1][0] - s[0][0])


def bus_table(p, win) -> pd.DataFrame:
    rows = []
    for el in _xml_rows(p["out"] / "tripinfo.xml", "tripinfo"):
        a = el.attrib
        if a.get("vType") != "bus":
            continue
        dep = float(a["depart"])
        if not (win["begin"] <= dep < win["end"]):
            continue
        pat = a["id"].rsplit(".", 1)[0][3:]
        rows.append({"linje": pat.rsplit("_", 1)[0], "monster": pat, "kjoretid_s": float(a["duration"]),
                     "tidstap_s": float(a["timeLoss"]), "venting_s": float(a["waitingTime"]),
                     "stopptid_s": float(a.get("stopTime", 0))})
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    g = df.groupby("linje")
    return pd.DataFrame({"busser": g.size(), "kjoretid_min": (g.kjoretid_s.mean() / 60).round(1),
                         "tidstap_min": (g.tidstap_s.mean() / 60).round(1),
                         "herav_stillestaende_min": (g.venting_s.mean() / 60).round(1)}
                        ).sort_values("tidstap_min", ascending=False).reset_index()


def trip_summary(p, win) -> dict:
    tl, du, n = [], [], 0
    for el in _xml_rows(p["out"] / "tripinfo.xml", "tripinfo"):
        a = el.attrib
        if a.get("vType") == "bus" or not (win["begin"] <= float(a["depart"]) < win["end"]):
            continue
        tl.append(float(a["timeLoss"]))
        du.append(float(a["duration"]))
    stat = ET.parse(p["out"] / "statistics.xml").getroot()
    tele = stat.find("teleports").attrib
    veh = stat.find("vehicles").attrib
    return {"bilturer_i_timen": len(tl), "reisetid_snitt_min": round(np.mean(du) / 60, 2),
            "tidstap_snitt_min": round(np.mean(tl) / 60, 2), "tidstap_sum_t": round(sum(tl) / 3600, 1),
            "teleporteringer": int(tele.get("total", 0)), "ikke_sluppet_inn_ved_slutt": int(veh.get("waiting", 0)),
            "kjorer_ved_slutt": int(veh.get("running", 0))}


def geojson(df, sn, f) -> None:
    feats = []
    for r in df.itertuples():
        ed = sn.getEdge(r.edge)
        coords = [list(map(lambda v: round(v, 6), sn.convertXY2LonLat(x, y))) for x, y in ed.getShape()]
        feats.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": coords},
                      "properties": {"id": r.edge, "navn": r.name, "biler_t": round(r.entered),
                                     "fart_kmh": None if math.isnan(r.speed) else round(r.speed * 3.6, 1),
                                     "fartsgrense_kmh": round(r.vmax * 3.6),
                                     "tidstap_per_bil_s": round(r.delay_per_veh_s, 1),
                                     "ko_m": round(r.queue_m)}})
    f.write_text(json.dumps({"type": "FeatureCollection", "features": feats}))


def analyse(p, win) -> dict:
    import sumolib
    sn = sumolib.net.readNet(str(p["net"]))
    o = p["out"]
    df = edge_table(p, win, sn)
    j = junction_table(df, sn)
    j.to_csv(o / "kryss.csv", index=False)
    app = df[df.entered > 0].sort_values("timeloss_s", ascending=False)
    app[["edge", "name", "junction", "entered", "delay_per_veh_s", "timeloss_h", "queue_m", "speed", "vmax"]] \
        .round(2).to_csv(o / "tilfarter.csv", index=False)
    c = count_table(df, sn)
    c.to_csv(o / "tellinger.csv", index=False)
    b = bus_table(p, win)
    b.to_csv(o / "busser.csv", index=False)
    geojson(df, sn, o / "kanter.geojson")
    s = {"periode": config.model_params()["period"]["name"], **trip_summary(p, win),
         "kryss_topp10": j.head(10)[["kryss", "type", "biler_inn", "tidstap_t", "tidstap_per_bil_s",
                                     "maks_ko_m", "verste_tilfart"]].to_dict("records"),
         "tellinger_median_geh_sumo": round(float(c.geh_sumo.median()), 2) if len(c) else None,
         "tellinger_median_geh_makro": round(float(c.geh_makro.median()), 2) if len(c) else None}
    try:        # SUMO mot målte busstider (Entur sanntid), hvis det er samlet inn data
        from . import validate
        v = validate.table(o)
        v.to_csv(o / "buss_validering.csv", index=False)
        s["buss_validering"] = validate.summary(v)
    except Exception as ex:  # noqa: BLE001
        log.warning("Ingen sammenligning med målte busstider: %s", ex)
    (o / "summary.json").write_text(json.dumps(s, indent=1, ensure_ascii=False))
    from .maps import make_map
    make_map()
    return s


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--iter", type=int, default=params()["simulation"]["dua_iterations"])
    ap.add_argument("--rebuild", action="store_true", help="bygg nett og etterspørsel på nytt")
    ap.add_argument("--rebuild-demand", action="store_true", help="lag etterspørselen på nytt")
    ap.add_argument("--analyse", action="store_true", help="bare oppsummer forrige kjøring")
    a = ap.parse_args()
    p = ensure_inputs(a.rebuild, a.rebuild_demand)
    sp = params()["simulation"]
    win = {"begin": sp["warmup_s"], "end": sp["warmup_s"] + sp["hour_s"]}
    if not a.analyse:
        route_buses(p)
        routes = dua(p, a.iter)
        log.info("Siste simulering med målinger ...")
        win = simulate(p, routes)
    s = analyse(p, win)
    print(json.dumps({k: v for k, v in s.items() if k != "kryss_topp10"}, indent=1, ensure_ascii=False))
    print(pd.DataFrame(s["kryss_topp10"]).to_string())


if __name__ == "__main__":
    main()
