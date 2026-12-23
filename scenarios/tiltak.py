"""Tiltakssøk: hvilke grep gir mest flyt og minst reisetid?

  python -m scenarios.tiltak
  python -m scenarios.tiltak --n 30 --factor 1.5 --n-lines 10 --n-buslanes 8

Tre typer tiltak testes, hver for seg, med reisemiddelvalg (bil/kollektiv) på:
1. Veinett: lenker med v/c >= --vc i dag slås sammen til flaskehalser og rangeres
   etter forsinkelse. De --n største får +50 % kapasitet (et ekstra felt / bedre kryss).
2. Kollektiv, frekvens: de --n-lines mest brukte linjene får dobbelt så mange avganger.
3. Kollektiv, framkommelighet: nytt kollektivfelt (bilene beholder sine felt) i de
   --n-buslanes gatene der bussene har mest forsinkelse i dag.
I tillegg tas plan- og kollektiveksemplene i scenarios/examples/ med.

Rangering: netto sparte reisetimer for alle reisende (bil og kollektiv, logsum),
inkludert endring i billett- og parkeringsinntekter regnet om med tidsverdien.
Bygge- og driftskostnader er IKKE med. De beste lagres i scenarios/tiltak/ og
vises i webappen.

Resultat: output/tiltak/rangering.csv og rangering.json.

NB: Modellen har ingen kryssmodell. En flaskehals er en lenke der volumet nærmer seg
antatt kapasitet; i virkeligheten sitter kapasiteten ofte i krysset. Bussenes
forsinkelse i kryss kommer fra målte busstider (model/transit.py, «umodellert kø»). Mer veikapasitet gir over tid mer biltrafikk utover det modellen fanger.
"""
from __future__ import annotations

import argparse
import json
import logging
from collections import Counter
from pathlib import Path

import networkx as nx
import numpy as np
import pandas as pd
import yaml

from data import config
from model.run_base import summarize
from .run import EXAMPLES, line_table, load_context, run_scenario
from .scenario import Change, Scenario

log = logging.getLogger(__name__)
TILTAK_DIR = Path(__file__).parent / ("tiltak" + config.period_suffix())
# Ekstra stedsnavn bare for å navngi flaskehalser (omtrentlige koordinater)
LANDMARKS = {"Hvam": [59.9700, 10.9890], "Karihaugen": [59.9400, 10.9340], "Sagdalen": [59.9640, 10.9970],
             "Leirsund": [59.9890, 11.0920], "Nitelva bru/Kjeller": [59.9600, 11.0300],
             "Rælingen": [59.9380, 11.0700], "Hovinbakken": [59.9377, 11.1342]}


def _label(g: pd.DataFrame) -> str:
    names = Counter(n for n in g["name"].fillna("") if n)
    refs = Counter(r for r in g["ref"].fillna("") if r)
    parts = []
    if names:
        parts.append(" / ".join(n for n, _ in names.most_common(2)))
    if refs:
        r = refs.most_common(1)[0][0]
        parts.append(r if r.startswith("E") else f"vei {r}")
    return ", ".join(parts) or "uten navn"


def _where(lat: float, lon: float) -> str:
    places = {**config.model_params()["reporting"]["places"], **LANDMARKS}
    d = {n: np.hypot((lat - p[0]) * 111, (lon - p[1]) * 55.6) for n, p in places.items()}
    n = min(d, key=d.get)
    return f"ved {n}" if d[n] < 1.5 else f"{d[n]:.0f} km fra {n}"


def _near_edge(lat: float, lon: float, km: float = 1.5) -> bool:
    """Flaskehalser nær modellgrensen er usikre: trafikken kommer inn fra en
    antatt ekstern sone, og alternative ruter utenfor området mangler."""
    w, s_, e, n = config.bbox()
    return bool(min((lat - s_) * 111, (n - lat) * 111, (lon - w) * 55.6, (e - lon) * 55.6) < km)


def bottlenecks(base_links, vc_min: float) -> pd.DataFrame:
    bl = base_links
    hot = bl[bl.vc >= vc_min].copy()
    hot["delay_h"] = hot.volume * (hot.time_min - hot.t0_min) / 60 if "t0_min" in hot else hot.volume * hot.delay_min / 60
    G = nx.Graph()
    for r in hot.itertuples():
        G.add_edge(("n", r.u), ("l", r.link_id))
        G.add_edge(("n", r.v), ("l", r.link_id))
    rows = []
    for comp in nx.connected_components(G):
        ids = sorted(i for k, i in comp if k == "l")
        g = hot[hot.link_id.isin(ids)]
        c = g.geometry.union_all().centroid
        rows.append({"flaskehals": f"{_label(g)} ({_where(c.y, c.x)})", "naer_modellgrensen": _near_edge(c.y, c.x), "lenker": ids, "antall_lenker": len(ids),
                     "lengde_m": round(float(g.length_m.sum())), "maks_vc": round(float(g.vc.max()), 2),
                     "volum_maks": round(float(g.volume.max())),
                     "forsinkelse_kjt_timer": round(float(g.delay_h.sum()), 1),
                     "lat": round(c.y, 5), "lon": round(c.x, 5)})
    return pd.DataFrame(rows).sort_values("forsinkelse_kjt_timer", ascending=False).reset_index(drop=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--n", type=int, default=15, help="antall flaskehalser som testes")
    ap.add_argument("--n-lines", type=int, default=8, help="antall linjer som testes med dobbel frekvens")
    ap.add_argument("--n-buslanes", type=int, default=5, help="antall gater som testes med kollektivfelt")
    ap.add_argument("--vc", type=float, default=0.85, help="v/c-grense for flaskehals")
    ap.add_argument("--factor", type=float, default=1.5, help="kapasitetsfaktor i tiltaket")
    ap.add_argument("--save-top", type=int, default=3, help="lagre så mange av hver type som scenario-filer")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    ctx = load_context()
    base_vh = summarize(ctx.net, ctx.base, ctx.od)["kjoretimer_veinett"]
    bn = bottlenecks(ctx.base_links, args.vc)
    log.info("%d flaskehalser med v/c >= %.2f, tester de %d største", len(bn), args.vc, min(args.n, len(bn)))

    rows = []

    def run(scen: Scenario, kind: str, extra: dict) -> None:
        s = run_scenario(scen, ctx, write=False)["summary"]
        rows.append({"type": kind, "tiltak": scen.name, **extra,
                     "kjoretimer": s["kjoretimer_scenario"], "spart_kjt_timer": round(-s["endring_kjoretimer"], 1),
                     "spart_pct": round(-s["endring_kjoretimer_pct"], 2),
                     "endring_bilturer": s["bilturer_scenario"] - s["bilturer_dagens"],
                     "endring_kollektivreiser": s.get("kollektivreiser_scenario", 0) - s.get("kollektivreiser_dagens", 0),
                     "spart_reisetid_alle_timer": s.get("spart_reisetid_alle_timer"),
                     "endring_inntekter_kr": s.get("endring_inntekter_kr"),
                     "netto_timer": s.get("netto_timer_inkl_inntekter"),
                     "tapte_turer": s["tapte_turer_kjt"]})
        log.info("%-60s %+7.1f kjt-timer, netto %+7.1f t", scen.name, s["endring_kjoretimer"],
                 s.get("netto_timer_inkl_inntekter") or 0)

    pct = round(100 * (args.factor - 1))
    for r in bn.head(args.n).itertuples():
        scen = Scenario(name=f"Tiltak: +{pct} % kapasitet {r.flaskehals}",
                        description=(f"Flaskehals (v/c {r.maks_vc}, {r.antall_lenker} lenker, {r.lengde_m} m). "
                                     f"Kapasiteten økes med {pct} %, f.eks. ett ekstra felt eller et bedre kryss."),
                        changes=[Change(action="capacity", links=list(r.lenker), factor=args.factor,
                                        both_directions=False)])
        run(scen, "flaskehals", {"naer_modellgrensen": r.naer_modellgrensen, "maks_vc": r.maks_vc,
                                 "forsinkelse_i_dag": r.forsinkelse_kjt_timer, "scen": scen})

    # Kollektiv: dobbel frekvens på de mest brukte linjene
    if ctx.tm is not None:
        lines = line_table(ctx, ctx.tm.base_scenario(), ctx.cost0, ctx.load0)
        for r in lines.head(args.n_lines).itertuples():
            scen = Scenario(name=f"Tiltak: dobbel frekvens linje {r.linje}",
                            description=(f"{r.type.capitalize()} {r.linje}: {r.avganger_dagens:g} -> "
                                         f"{2 * r.avganger_dagens:g} avganger i timen i området. "
                                         "Driftskostnaden er ikke regnet med."),
                            changes=[Change(action="frequency", lines=[str(r.linje)], factor=2.0)])
            run(scen, "kollektiv", {"scen": scen})
        # Kollektiv: nytt kollektivfelt der bussene har mest forsinkelse i dag
        bl = ctx.base_links
        bl = bl[bl.bus_vph > 0].copy()
        bl["bus_delay"] = ctx.tm.bus_delay_links()[bl.link_id.astype(int)]   # målt der det finnes
        bl = bl[bl.bus_delay > 0.01]
        bl["gate"] = bl.name.fillna(bl.ref.fillna(""))
        for gate, g in bl[bl.gate != ""].groupby("gate").bus_delay.sum().sort_values(ascending=False) \
                .head(args.n_buslanes).items():
            ids = bl.link_id[(bl.gate == gate)].astype(int).tolist()
            name = gate if not gate[0].isdigit() else f"vei {gate}"
            scen = Scenario(name=f"Tiltak: nytt kollektivfelt {name}",
                            description=(f"Bussene får eget felt der de står i kø i dag ({len(ids)} lenker, "
                                         f"{g:.1f} bussminutter forsinkelse i timen). Bilene beholder sine felt."),
                            changes=[Change(action="bus_lane", links=ids, take_lane=False, both_directions=False)])
            run(scen, "kollektiv", {"scen": scen})

    for f in sorted(EXAMPLES.glob("plan_*.yaml")) + sorted(EXAMPLES.glob("kollektiv_*.yaml")):
        run(Scenario.load(f), "plan" if f.name.startswith("plan_") else "kollektiv (eksempel)", {"scen": None})

    key = "netto_timer" if ctx.tm is not None else "spart_kjt_timer"
    df = pd.DataFrame(rows).sort_values(key, ascending=False).reset_index(drop=True)
    out = config.output_dir() / "tiltak"
    out.mkdir(parents=True, exist_ok=True)
    pub = df.drop(columns=["scen"])
    pub.to_csv(out / "rangering.csv", index=False)
    (out / "rangering.json").write_text(json.dumps(
        {"kjoretimer_dagens": base_vh, "kapasitetsfaktor": args.factor, "vc_grense": args.vc, "sortert_etter": key,
         "flaskehalser": bn.drop(columns=["lenker"]).to_dict("records"),
         "rangering": json.loads(pub.to_json(orient="records"))}, indent=2, ensure_ascii=False))

    TILTAK_DIR.mkdir(exist_ok=True)
    for f in TILTAK_DIR.glob("*.yaml"):
        f.unlink()
    # De beste av hver type (veinett og kollektiv), slik at begge vises i webappen
    best = pd.concat([df[df.scen.notna() & (df[key] > 0.5) & (df.type == t)].head(args.save_top)
                      for t in ("kollektiv", "flaskehals")]).sort_values(key, ascending=False)
    for k, r in enumerate(best.itertuples(), 1):
        s: Scenario = r.scen
        ch = []
        for c in s.changes:
            d = {"action": c.action}
            if c.links:
                d["links"] = [int(i) for i in c.links]
            if c.lines:
                d["lines"] = c.lines
            if c.action in ("capacity", "frequency", "fare"):
                d["factor"] = c.factor
            if c.action == "bus_lane":
                d["take_lane"] = c.take_lane
            d["both_directions"] = c.both_directions
            ch.append(d)
        edge = getattr(r, "naer_modellgrensen", False) is True
        d = {"name": f"Tiltak {k}: {s.name.removeprefix('Tiltak: ')}",
             "description": s.description + f" Modellen gir {r.spart_kjt_timer} sparte kjøretimer og netto "
             f"{r.netto_timer} sparte reisetimer for alle reisende i {config.model_params()['period']['name'].lower()}."
             + (" NB: nær modellgrensen, usikkert resultat." if edge else ""),
             "changes": ch}
        (TILTAK_DIR / f"tiltak_{k}.yaml").write_text(yaml.safe_dump(d, allow_unicode=True, sort_keys=False))

    pd.set_option("display.width", 220)
    print(f"\nDagens kjøretimer: {base_vh}")
    print(pub[["type", "tiltak", "naer_modellgrensen", "spart_kjt_timer", "endring_bilturer",
               "endring_kollektivreiser", "spart_reisetid_alle_timer", "netto_timer"]].to_string(index=False))


if __name__ == "__main__":
    main()
