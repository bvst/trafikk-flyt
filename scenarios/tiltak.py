"""Tiltakssøk: hvilke grep i dagens veinett gir mest flyt?

  python -m scenarios.tiltak            # de 20 største flaskehalsene
  python -m scenarios.tiltak --n 30 --factor 1.5

Fremgangsmåte (alt med fast etterspørsel, morgenrush 07-08):
1. Finn flaskehalser: lenker med v/c >= --vc (standard 0,85) i dagens situasjon.
2. Slå sammen lenker som henger sammen til én flaskehals (samme kryss/strekning).
3. Ranger dem etter forsinkelse i dag: sum(volum x (t - t0)).
4. Test hver av de --n største for seg: kapasitet x --factor (1,5 tilsvarer omtrent
   ett ekstra felt eller et kryss som slipper gjennom 50 % mer). Kjør ny likevekt.
5. Ranger etter sparte kjøretimer i hele veinettet.

Plan-scenarioene i scenarios/examples/plan_*.yaml tas med i samme tabell.
De fem beste tiltakene lagres som scenario-filer i scenarios/tiltak/, slik at de
kommer med som ferdige valg i webappen.

Resultat: output/tiltak/rangering.csv og rangering.json.

NB: Modellen har ingen kryssmodell. En flaskehals her er en lenke der volumet nærmer
seg antatt kapasitet; i virkeligheten sitter kapasiteten ofte i krysset ved enden.
Tiltaket «+50 % kapasitet» er derfor et sted å se nærmere på, ikke et ferdig prosjekt.
Med fast etterspørsel blir gevinsten et øvre anslag: mer kapasitet lokker over tid
mer biltrafikk (indusert trafikk), som ikke er med.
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
from model.assignment import assign
from model.run_base import summarize
from .run import EXAMPLES, load_context
from .scenario import Change, Scenario, apply

log = logging.getLogger(__name__)
TILTAK_DIR = Path(__file__).parent / "tiltak"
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
    ap.add_argument("--n", type=int, default=20, help="antall flaskehalser som testes")
    ap.add_argument("--vc", type=float, default=0.85, help="v/c-grense for flaskehals")
    ap.add_argument("--factor", type=float, default=1.5, help="kapasitetsfaktor i tiltaket")
    ap.add_argument("--save-top", type=int, default=5, help="lagre så mange som scenario-filer")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    ctx = load_context()
    base_vh = summarize(ctx.net, ctx.base, ctx.od)["kjoretimer_veinett"]
    bn = bottlenecks(ctx.base_links, args.vc)
    log.info("%d flaskehalser med v/c >= %.2f, tester de %d største", len(bn), args.vc, min(args.n, len(bn)))

    rows = []

    def run(scen: Scenario, kind: str, extra: dict) -> None:
        net_s, _ = apply(ctx.net, ctx.links, scen)
        res = assign(net_s, ctx.od)
        lost = float(ctx.od[~np.isfinite(res.od_time)].sum())
        vh = summarize(net_s, res, ctx.od)["kjoretimer_veinett"]
        rows.append({"type": kind, "tiltak": scen.name, **extra,
                     "kjoretimer": vh, "spart_kjt_timer": round(base_vh - vh, 1),
                     "spart_pct": round(100 * (base_vh - vh) / base_vh, 2),
                     "tapte_turer": round(lost, 1)})
        log.info("%-60s %+7.1f kjt-timer", scen.name, vh - base_vh)

    for r in bn.head(args.n).itertuples():
        scen = Scenario(name=f"Tiltak: +{round(100 * (args.factor - 1))} % kapasitet {r.flaskehals}",
                        description=(f"Flaskehals (v/c {r.maks_vc}, {r.antall_lenker} lenker, {r.lengde_m} m). "
                                     f"Kapasiteten økes med {round(100 * (args.factor - 1))} %, "
                                     "f.eks. ett ekstra felt eller et bedre kryss."),
                        changes=[Change(action="capacity", links=list(r.lenker), factor=args.factor,
                                        both_directions=False)])
        run(scen, "flaskehals", {"naer_modellgrensen": r.naer_modellgrensen, "maks_vc": r.maks_vc, "forsinkelse_i_dag": r.forsinkelse_kjt_timer,
                                 "lenker": r.lenker, "lat": r.lat, "lon": r.lon, "scen": scen})

    for f in sorted(EXAMPLES.glob("plan_*.yaml")):
        run(Scenario.load(f), "plan", {"scen": None})

    df = pd.DataFrame(rows).sort_values("spart_kjt_timer", ascending=False).reset_index(drop=True)
    out = config.output_dir() / "tiltak"
    out.mkdir(parents=True, exist_ok=True)
    pub = df.drop(columns=["scen"])
    pub.to_csv(out / "rangering.csv", index=False)
    (out / "rangering.json").write_text(json.dumps(
        {"kjoretimer_dagens": base_vh, "kapasitetsfaktor": args.factor, "vc_grense": args.vc,
         "flaskehalser": bn.drop(columns=["lenker"]).to_dict("records"),
         "rangering": json.loads(pub.to_json(orient="records"))}, indent=2, ensure_ascii=False))

    TILTAK_DIR.mkdir(exist_ok=True)
    for f in TILTAK_DIR.glob("*.yaml"):
        f.unlink()
    best = df[(df.type == "flaskehals") & (df.spart_kjt_timer > 0.5)].head(args.save_top)
    for k, r in enumerate(best.itertuples(), 1):
        s: Scenario = r.scen
        d = {"name": f"Tiltak {k}: {s.name.removeprefix('Tiltak: ')}",
             "description": s.description + f" Modellen gir {r.spart_kjt_timer} sparte kjøretimer i morgenrushet."
             + (" NB: nær modellgrensen, usikkert resultat." if r.naer_modellgrensen else ""),
             "changes": [{"action": "capacity", "links": [int(i) for i in s.changes[0].links],
                          "factor": args.factor, "both_directions": False}]}
        (TILTAK_DIR / f"tiltak_{k}.yaml").write_text(yaml.safe_dump(d, allow_unicode=True, sort_keys=False))

    pd.set_option("display.width", 220)
    print(f"\nDagens kjøretimer: {base_vh}")
    print(pub[["type", "tiltak", "naer_modellgrensen", "spart_kjt_timer", "spart_pct", "tapte_turer"]].to_string(index=False))


if __name__ == "__main__":
    main()
