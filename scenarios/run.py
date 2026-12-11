"""Kjør scenarioer mot dagens situasjon (kalibrert OD-matrise, valg bil/kollektiv).

  python -m scenarios.run scenarios/examples/steng_lillestrombrua.yaml
  python -m scenarios.run --all

Resultater i output/scenarios/<navn>/:
  links.gpkg        volum, v/c og endring per lenke
  summary.json      totale kjøretimer/-km, endring, tapte turer
  top10.csv         lenkene med størst økning
  od_times.csv      reisetid mellom utvalgte steder, før og etter
  diff_map.html     differansekart (rødlilla = mer trafikk, blå = mindre)
  linjer.csv        kollektivlinjer: avganger, kjøretid og passasjerer

Forutsetning: python -m model.calibration er kjørt (output/base/).
Folk velger ny rute og kan bytte mellom bil og kollektiv (model/modechoice.py),
men ikke nytt reisemål eller tidspunkt. Med --fast-ettersporsel holdes bilturene faste.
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
from .scenario import Scenario, apply, apply_transit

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
    tm: object = None          # model.transit.TransitModel
    mc: object = None          # model.modechoice.ModeChoice
    pt0: np.ndarray | None = None
    gpt0: np.ndarray | None = None
    cost0: np.ndarray | None = None
    load0: np.ndarray | None = None


def load_context(transit: bool = True) -> Context:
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
    ctx = Context(links, zones, net, od, base, link_results(links, net, base))
    if transit:
        _init_transit(ctx, nodes)
    return ctx


def _init_transit(ctx: Context, nodes) -> None:
    from model.modechoice import calibrate as calibrate_mc
    from model.transit import TransitModel, load_bus_routes
    patterns, segs = load_bus_routes(ctx.net, ctx.links, nodes)
    tm = TransitModel(patterns, segs, ctx.net, ctx.links, ctx.zones, ctx.base.time)
    cost0 = tm.link_costs(tm.base_scenario(), ctx.base.time)
    gpt0, ivt0, _ = tm.skim(cost0)
    mc = calibrate_mc(ctx.od, ctx.base.od_time, gpt0, ivt0, ctx.zones.kind.to_numpy())
    pt0 = mc.pt0()
    _, _, load0 = tm.skim(cost0, od=pt0)
    ctx.tm, ctx.mc, ctx.pt0, ctx.gpt0, ctx.cost0, ctx.load0 = tm, mc, pt0, gpt0, cost0, load0
    d = config.output_dir() / "base"
    (d / "mode_choice.json").write_text(json.dumps(
        {**mc.info, "rutedata_dato": patterns["date"], "kilde": patterns["source"]}, indent=2, ensure_ascii=False))


def line_table(ctx: Context, ts, cost: np.ndarray, load: np.ndarray) -> pd.DataFrame:
    """Per linje: avganger, kjøretid i området (dagens og scenario) og passasjerer."""
    tm = ctx.tm
    rows = []
    ivt = tm.kind == "ivt"
    brd = np.isin(tm.kind, ["board", "access"])
    for i, q in enumerate(tm.patterns["patterns"]):
        m = ivt & (tm.pat == i)
        b = brd & (tm.pat == i)
        rows.append({"linje": q["line"], "type": "buss" if q["mode"] == "bus" else "tog",
                     "avganger_dagens": q["trips_h"], "avganger": ts.trips_h[i],
                     "kjoretid_dagens": ctx.cost0[m].sum(), "kjoretid": cost[m].sum(),
                     "pass_dagens": ctx.load0[b].sum(), "pass": load[b].sum()})
    df = pd.DataFrame(rows)
    w = df.avganger_dagens.clip(lower=0.01)
    g = df.assign(kt0=df.kjoretid_dagens * w, kt1=df.kjoretid * w, w=w).groupby(["linje", "type"])
    out = pd.DataFrame({
        "avganger_dagens": g.avganger_dagens.sum(), "avganger": g.avganger.sum().round(1),
        "kjoretid_dagens_min": (g.kt0.sum() / g.w.sum()).round(1),
        "kjoretid_min": (g.kt1.sum() / g.w.sum()).round(1),
        "passasjerer_dagens": g.pass_dagens.sum().round(0), "passasjerer": g["pass"].sum().round(0),
    }).reset_index()
    out["endring_kjoretid_min"] = (out.kjoretid_min - out.kjoretid_dagens_min).round(1)
    out["endring_passasjerer"] = (out.passasjerer - out.passasjerer_dagens).round(0)
    return out.sort_values("passasjerer_dagens", ascending=False).reset_index(drop=True)


def solve_scenario(scen: Scenario, ctx: Context, mode_choice: bool = True) -> dict:
    """Trafikkfordeling med (eller uten) reisemiddelvalg. Returnerer alt som trengs til rapport."""
    net_s, touched = apply(ctx.net, ctx.links, scen)
    L = len(ctx.links)
    if ctx.tm is None:
        res = assign(net_s, ctx.od)
        return {"net": net_s, "touched": touched, "res": res, "od": ctx.od, "ts": None}
    net_s, ts = apply_transit(ctx.tm, net_s, ctx.links, ctx.zones, scen, touched)
    p = config.transit_params()["mode_choice"]
    od = ctx.od.copy()
    hist = []
    res = assign(net_s, od)
    rt = _full(net_s, res.time, L, fill=np.nan)
    cost = ctx.tm.link_costs(ts, rt)
    if mode_choice:
        # Tilbakekobling: bilturer -> kø -> reisetider -> reisemiddelvalg (MSA-gjennomsnitt)
        for k in range(1, p["max_iterations"] + 1):
            gpt, _, _ = ctx.tm.skim(cost)
            car, _ = ctx.mc.split(res.od_time, gpt, ts.fare_factor, ts.parking)
            change = float(np.abs(car - od).sum() / od.sum())
            hist.append(round(change, 5))
            log.info("Reisemiddelvalg %d: endring i bilturer %.3f %%", k, 100 * change)
            if change < p["tolerance"]:
                break
            od = od + (car - od) / k
            res = assign(net_s, od)
            rt = _full(net_s, res.time, L, fill=np.nan)
            cost = ctx.tm.link_costs(ts, rt)
    gpt, _, _ = ctx.tm.skim(cost)
    mc = ctx.mc
    pt = np.zeros_like(od)
    pt[mc.mask] = np.where(np.isfinite(gpt[mc.mask]), mc.total[mc.mask] - od[mc.mask], 0.0)
    _, _, load = ctx.tm.skim(cost, od=pt)
    return {"net": net_s, "touched": touched, "res": res, "od": od, "ts": ts, "cost": cost, "gpt": gpt,
            "pt": pt, "load": load, "rt": rt, "history": hist}


def benefit_hours(ctx: Context, sol: dict) -> dict:
    """Spart reisetid for alle reisende (timer), målt som endring i logsum (konsumentoverskudd).
    Positivt = bedre. Inkluderer pris/parkering omregnet med tidsverdien."""
    mc, res, ts = ctx.mc, sol["res"], sol["ts"]
    m = mc.mask
    tc1 = np.nan_to_num(res.od_time, nan=1e3)
    dvc = mc.beta * (tc1[m] - mc.tcar0[m])
    if ts.parking is not None:
        dvc += mc.beta * np.broadcast_to(ts.parking[None, :], tc1.shape)[m] / mc.vot
    g1 = sol["gpt"][m]
    dvp = np.where(np.isfinite(g1), mc.beta * ((np.nan_to_num(g1) - mc.gpt0[m])
                                              + (ts.fare_factor - 1) * mc.base_fare / mc.vot), -50)
    p0 = mc.p0[m]
    ok = np.isfinite(res.od_time[m]) | np.isfinite(g1)   # par uten noen mulig reise tas ikke med
    dls = np.log(p0 * np.exp(np.clip(dvp, -50, 50)) + (1 - p0) * np.exp(np.clip(dvc, -50, 50)))
    with_choice = float((mc.total[m] * dls / -mc.beta)[ok].sum() / 60)
    fixed = ~m & np.isfinite(res.od_time)
    od0 = ctx.od
    tc0 = np.nan_to_num(ctx.base.od_time, nan=0)
    without = float((od0[fixed] * (tc0[fixed] - res.od_time[fixed])).sum() / 60)
    # Inntekter (billett og parkering) er en overføring: trafikantene betaler, det offentlige
    # får. Regnet om til timer med tidsverdien, slik at netto kan sammenlignes.
    vot_h = mc.vot * 60
    fare0 = (ctx.pt0 * mc.base_fare).sum()
    fare1 = (sol["pt"] * mc.base_fare * ts.fare_factor).sum()
    park = float((sol["od"] * ts.parking[None, :]).sum()) if ts.parking is not None else 0.0
    rev = (fare1 - fare0 + park) / vot_h
    users = with_choice + without
    return {"spart_reisetid_alle_timer": round(users, 1),
            "herav_med_reisemiddelvalg": round(with_choice, 1), "herav_uten_valg": round(without, 1),
            "endring_inntekter_kr": round(fare1 - fare0 + park),
            "netto_timer_inkl_inntekter": round(users + rev, 1)}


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


def run_scenario(scen: Scenario, ctx: Context, write: bool = True, mode_choice: bool = True) -> dict:
    sol = solve_scenario(scen, ctx, mode_choice)
    net_s, touched, res = sol["net"], sol["touched"], sol["res"]
    L = len(ctx.links)
    vol = _full(net_s, res.volume, L)
    tim = _full(net_s, res.time, L, fill=np.nan)
    cap = _full(net_s, net_s.cap, L, fill=np.nan)

    out = ctx.base_links[["link_id", "u", "v", "name", "ref", "road_class", "length_m", "capacity_vph", "geometry"]].copy()
    out["capacity_vph"] = cap
    out["base_volume"] = ctx.base_links.volume.to_numpy()
    out["volume"] = vol.round(1)
    out["diff"] = (vol - out.base_volume).round(1)
    bus = _full(net_s, net_s.bus_vph, L) if net_s.bus_vph is not None else np.zeros(L)
    pre = _full(net_s, net_s.preload, L) if net_s.preload is not None else np.zeros(L)
    out["bus_vph"] = bus.round(1)
    out["vc"] = np.round((vol + pre) / cap, 3)
    out["base_vc"] = ctx.base_links.vc.to_numpy()
    out["time_min"] = tim
    out["changed"] = out.link_id.isin(sum(touched.values(), [])).to_numpy()

    # Turer som ikke lenger kommer frem (nettet delt i to)
    unreachable = ~np.isfinite(res.od_time)
    lost = float(sol["od"][unreachable].sum())

    s_base = summarize(ctx.net, ctx.base, ctx.od)
    s_scen = summarize(net_s, res, sol["od"])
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
        "bilturer_dagens": round(float(ctx.od.sum())),
        "bilturer_scenario": round(float(sol["od"].sum())),
        "lenker_vc_over_1_dagens": s_base["lenker_vc_over_1_0"],
        "lenker_vc_over_1_scenario": s_scen["lenker_vc_over_1_0"],
        "fw_iterasjoner": res.iterations,
        "relativ_gap": res.gap,
        "advarsel": (f"{lost:.0f} turer (kjt/t) kommer ikke lenger frem fordi veinettet i modellen er delt i to. "
                     "Omkjøringen kan ligge utenfor modellområdet. Kjøretimene for disse turene er ikke med, "
                     "så endringen i kjøretimer er for lav.") if lost > 1 else None,
    }
    lines = None
    if sol.get("ts") is not None:
        lines = line_table(ctx, sol["ts"], sol["cost"], sol["load"])
        summary.update({
            "reisemiddelvalg": mode_choice,
            "kollektivreiser_dagens": round(float(ctx.pt0.sum())),
            "kollektivreiser_scenario": round(float(sol["pt"].sum())),
            "busser_lagt_om": len(sol["ts"].rerouted), "bussegmenter_uten_rute": len(sol["ts"].lost),
            "iterasjoner_reisemiddelvalg": sol["history"],
            **(benefit_hours(ctx, sol) if mode_choice else {}),
        })
    if write:
        d = config.output_dir() / "scenarios" / scen.slug
        d.mkdir(parents=True, exist_ok=True)
        out.to_file(d / "links.gpkg", driver="GPKG")
        top.to_csv(d / "top10.csv", index=False)
        odt.to_csv(d / "od_times.csv", index=False)
        if lines is not None:
            lines.to_csv(d / "linjer.csv", index=False)
        (d / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
        from app.maps import diff_map
        diff_map(ctx.base_links, out, sum(touched.values(), []), scen.name).save(d / "diff_map.html")
    return {"summary": summary, "links": out, "top": top, "od_times": odt, "lines": lines}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", help="scenario-filer (YAML)")
    ap.add_argument("--all", action="store_true", help="kjør alle i scenarios/examples/")
    ap.add_argument("--fast-ettersporsel", action="store_true",
                    help="uten reisemiddelvalg (bilturene holdes faste, som før trinn 2)")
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
        r = run_scenario(scen, ctx, mode_choice=not args.fast_ettersporsel)
        s = r["summary"]
        print(f"\n=== {s['scenario']} ===")
        print(f"Kjøretimer: {s['kjoretimer_dagens']} -> {s['kjoretimer_scenario']} "
              f"({s['endring_kjoretimer']:+} t, {s['endring_kjoretimer_pct']:+} %), tapte turer: {s['tapte_turer_kjt']}")
        if "kollektivreiser_scenario" in s:
            print(f"Bilturer: {s['bilturer_dagens']} -> {s['bilturer_scenario']}, kollektivreiser: "
                  f"{s['kollektivreiser_dagens']} -> {s['kollektivreiser_scenario']}, "
                  f"spart reisetid alle reisende: {s.get('spart_reisetid_alle_timer')} t")
        if s["advarsel"]:
            print("ADVARSEL:", s["advarsel"])
        print("Størst økning:")
        print(r["top"].round(2).to_string(index=False))
        big = r["od_times"].dropna().sort_values("endring_min", ascending=False).head(8)
        print("Største endringer i reisetid:")
        print(big.to_string(index=False))


if __name__ == "__main__":
    main()
