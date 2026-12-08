"""Kjør scenarioer mot dagens situasjon (kalibrert OD-matrise, fast etterspørsel).

  python -m scenarios.run scenarios/examples/steng_lillestrombrua.yaml
  python -m scenarios.run --all

Resultater i output/scenarios/<navn>/:
  links.gpkg        volum, v/c og endring per lenke
  summary.json      totale kjøretimer/-km, endring, tapte turer
  top10.csv         lenkene med størst økning
  od_times.csv      reisetid mellom utvalgte steder, før og etter
  diff_map.html     differansekart (rødlilla = mer trafikk, blå = mindre)

Forutsetning: python -m model.calibration er kjørt (output/base/).
Etterspørselen holdes fast: folk velger ny rute, men ikke nytt reisemål,
reisemiddel eller tidspunkt. Det gir typisk et øvre anslag på forsinkelsen.
"""
from __future__ import annotations

import argparse
import json
import logging
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd

from data import config
from data.ssb_grid import CRS
from model.assignment import AssignmentResult, assign
from model.network import Network
from model.run_base import link_results, prepare, summarize
from .scenario import Scenario, apply

log = logging.getLogger(__name__)
EXAMPLES = Path(__file__).parent / "examples"


@dataclass
class Context:
    links: gpd.GeoDataFrame
    zones: gpd.GeoDataFrame
    net: Network
    od: np.ndarray
    base: AssignmentResult
    base_links: gpd.GeoDataFrame


def load_context() -> Context:
    links, nodes, zones, net = prepare()
    bdir = config.output_dir() / "base"
    f = bdir / "od_calibrated.npy"
    if not f.exists():
        raise SystemExit("Fant ikke output/base/od_calibrated.npy – kjør først: python -m model.calibration")
    if not np.array_equal(np.load(bdir / "zone_ids.npy"), np.array(net.zone_ids)):
        raise SystemExit("Sonene har endret seg siden kalibreringen – kjør python -m model.calibration på nytt")
    od = np.load(f)
    log.info("Beregner dagens situasjon ...")
    base = assign(net, od)
    return Context(links, zones, net, od, base, link_results(links, net, base))


def _full(net_s: Network, values: np.ndarray, n_links: int, fill=0.0) -> np.ndarray:
    out = np.full(n_links, fill)
    m = net_s.link_id >= 0
    out[net_s.link_id[m]] = values[m]
    return out


def report_zones(zones: gpd.GeoDataFrame) -> dict[str, int]:
    r = config.model_params()["reporting"]
    out = {}
    zi = zones[zones.kind == "intern"]
    pts = gpd.GeoSeries(gpd.points_from_xy([v[1] for v in r["places"].values()],
                                           [v[0] for v in r["places"].values()]), crs="EPSG:4326").to_crs(CRS)
    for name, p in zip(r["places"], pts):
        j = np.hypot(zi["cx"] - p.x, zi["cy"] - p.y).idxmin()
        out[name] = int(zi.loc[j, "zone_id"])
    for label, zname in r["external"].items():
        m = zones[zones.name == zname]
        if len(m):
            out[label] = int(m.zone_id.iloc[0])
    return out


def od_time_table(ctx: Context, scen_odt: np.ndarray) -> pd.DataFrame:
    zpos = {z: i for i, z in enumerate(ctx.net.zone_ids)}
    places = report_zones(ctx.zones)
    rows = []
    for a, za in places.items():
        for b, zb in places.items():
            if a == b:
                continue
            i, j = zpos[za], zpos[zb]
            t0, t1 = ctx.base.od_time[i, j], scen_odt[i, j]
            rows.append({"fra": a, "til": b, "dagens_min": round(float(t0), 1),
                         "scenario_min": round(float(t1), 1) if np.isfinite(t1) else None,
                         "endring_min": round(float(t1 - t0), 1) if np.isfinite(t1) else None})
    return pd.DataFrame(rows)


def top_increases(out: gpd.GeoDataFrame, n: int) -> pd.DataFrame:
    """De n lenkene med størst økning. Lenker på samme vei med samme endring
    (én strøm delt på flere lenker) vises som én rad med antall lenker."""
    t = out[~out.changed & (out["diff"] > 0)].copy()
    t["key"] = t["name"].fillna("") + "|" + t["ref"].fillna("") + "|" + t["diff"].round(0).astype(str)
    g = t.sort_values("diff", ascending=False).groupby("key", sort=False)
    top = g.first()
    top["antall_lenker"] = g.size()
    top["lenke_ider"] = g["link_id"].apply(lambda s: ",".join(map(str, s)))
    top = top.sort_values("diff", ascending=False).head(n).reset_index(drop=True)
    return top[["lenke_ider", "antall_lenker", "name", "ref", "road_class", "base_volume", "volume",
                "diff", "base_vc", "vc"]]


def run_scenario(scen: Scenario, ctx: Context, write: bool = True) -> dict:
    net_s, touched = apply(ctx.net, ctx.links, scen)
    res = assign(net_s, ctx.od, warm_start=None)
    L = len(ctx.links)
    vol = _full(net_s, res.volume, L)
    tim = _full(net_s, res.time, L, fill=np.nan)
    cap = _full(net_s, net_s.cap, L, fill=np.nan)

    out = ctx.base_links[["link_id", "u", "v", "name", "ref", "road_class", "length_m", "capacity_vph", "geometry"]].copy()
    out["capacity_vph"] = cap
    out["base_volume"] = ctx.base_links.volume.to_numpy()
    out["volume"] = vol.round(1)
    out["diff"] = (vol - out.base_volume).round(1)
    out["vc"] = np.round(vol / cap, 3)
    out["base_vc"] = ctx.base_links.vc.to_numpy()
    out["time_min"] = tim
    out["changed"] = out.link_id.isin(sum(touched.values(), [])).to_numpy()

    # Turer som ikke lenger kommer frem (nettet delt i to)
    unreachable = ~np.isfinite(res.od_time)
    lost = float(ctx.od[unreachable].sum())

    s_base = summarize(ctx.net, ctx.base, ctx.od)
    s_scen = summarize(net_s, res, ctx.od)
    top_n = config.model_params()["reporting"]["top_n"]
    top = top_increases(out, top_n)
    odt = od_time_table(ctx, res.od_time)
    summary = {
        "scenario": scen.name,
        "beskrivelse": scen.description,
        "endrede_lenker": {k: v for k, v in touched.items() if v},
        "kjoretimer_dagens": s_base["kjoretimer_veinett"],
        "kjoretimer_scenario": s_scen["kjoretimer_veinett"],
        "endring_kjoretimer": round(s_scen["kjoretimer_veinett"] - s_base["kjoretimer_veinett"], 1),
        "endring_kjoretimer_pct": round(100 * (s_scen["kjoretimer_veinett"] / s_base["kjoretimer_veinett"] - 1), 1),
        "kjoretoykm_dagens": s_base["kjoretoykm"],
        "kjoretoykm_scenario": s_scen["kjoretoykm"],
        "tapte_turer_kjt": round(lost, 1),
        "lenker_vc_over_1_dagens": s_base["lenker_vc_over_1_0"],
        "lenker_vc_over_1_scenario": s_scen["lenker_vc_over_1_0"],
        "fw_iterasjoner": res.iterations,
        "relativ_gap": res.gap,
        "advarsel": (f"{lost:.0f} turer (kjt/t) kommer ikke lenger frem fordi veinettet i modellen er delt i to. "
                     "Omkjøringen kan ligge utenfor modellområdet. Kjøretimene for disse turene er ikke med, "
                     "så endringen i kjøretimer er for lav.") if lost > 1 else None,
    }
    if write:
        d = config.output_dir() / "scenarios" / scen.slug
        d.mkdir(parents=True, exist_ok=True)
        out.to_file(d / "links.gpkg", driver="GPKG")
        top.to_csv(d / "top10.csv", index=False)
        odt.to_csv(d / "od_times.csv", index=False)
        (d / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
        from app.maps import diff_map
        diff_map(ctx.base_links, out, sum(touched.values(), []), scen.name).save(d / "diff_map.html")
    return {"summary": summary, "links": out, "top": top, "od_times": odt}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", help="scenario-filer (YAML)")
    ap.add_argument("--all", action="store_true", help="kjør alle i scenarios/examples/")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    files = sorted(EXAMPLES.glob("*.yaml")) if args.all else [Path(f) for f in args.files]
    if not files:
        ap.error("oppgi scenario-fil(er) eller --all")
    ctx = load_context()
    pd.set_option("display.width", 200)
    for f in files:
        scen = Scenario.load(f)
        log.info("Scenario: %s", scen.name)
        r = run_scenario(scen, ctx)
        s = r["summary"]
        print(f"\n=== {s['scenario']} ===")
        print(f"Kjøretimer: {s['kjoretimer_dagens']} -> {s['kjoretimer_scenario']} "
              f"({s['endring_kjoretimer']:+} t, {s['endring_kjoretimer_pct']:+} %), tapte turer: {s['tapte_turer_kjt']}")
        if s["advarsel"]:
            print("ADVARSEL:", s["advarsel"])
        print("Størst økning:")
        print(r["top"].round(2).to_string(index=False))
        big = r["od_times"].dropna().sort_values("endring_min", ascending=False).head(8)
        print("Største endringer i reisetid:")
        print(big.to_string(index=False))


if __name__ == "__main__":
    main()
