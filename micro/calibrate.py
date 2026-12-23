"""Kalibrer fart på strekningene der bussene i virkeligheten har mer kø enn SUMO gir.

  python -m micro.calibrate            (etter python -m micro.run; 4 runder, ca. 5 min)
  TRAFIKK_PERIODE=ettermiddag python -m micro.calibrate
  python -m micro.run                  (nytt rutevalg med friksjonen)

SUMO-modellen mangler fotgjengere i gangfelt, virkelige lysprogram, varelevering og parkering,
og etterspørselen i sentrumsgatene er usikker (ingen tellepunkter der). Derfor har bussene i
virkeligheten mer kø i sentrum enn i SUMO, særlig om ettermiddagen. Her legges en målt
«friksjon» på kantene: farten settes ned (variabelt fartsskilt i SUMO, gjelder alle kjøretøy)
til bussenes kjøretid mellom holdeplassene blir som målt.

Mål per holdeplasspar: SUMO-tid uten kø + målt køtid (rush minus kveld). Bare par der
SUMO har minst MIN_DEFICIT min for lite kø får friksjon. Friksjonen sier at det går sakte
der, ikke hvorfor. Tiltak som fjerner årsaken (f.eks. nytt lysprogram) fanges ikke opp.
Faktorene lagres i config/micro_friksjon.json (per periode: kant -> andel av fartsgrensen).
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import xml.etree.ElementTree as ET

from data import config
from .common import net_dir, params

log = logging.getLogger(__name__)
FILE = config.CONFIG_DIR / "micro_friksjon.json"
MIN_DEFICIT = 0.5     # min: så mye må målt køtid overstige SUMO før strekningen får friksjon
MIN_FACTOR = 0.05     # laveste andel av fartsgrensen


def load() -> dict:
    """Kant -> fartsfaktor for perioden som kjøres."""
    if not FILE.exists():
        return {}
    return json.loads(FILE.read_text()).get(config.period(), {})


def save(f: dict) -> None:
    allp = json.loads(FILE.read_text()) if FILE.exists() else {}
    allp[config.period()] = {k: round(v, 3) for k, v in sorted(f.items()) if v < 0.999}
    FILE.write_text(json.dumps(allp, indent=1, ensure_ascii=False) + "\n")


def write_additional(sumo_net=None):
    """Variable fartsskilt for kantene med friksjon. Returnerer filen, eller None uten friksjon."""
    f = load()
    if not f:
        return None
    if sumo_net is None:
        import sumolib
        sumo_net = sumolib.net.readNet(str(net_dir() / "lillestrom.net.xml"))
    out = net_dir() / f"friksjon{config.period_suffix()}.add.xml"
    rows = ["<additional>"]
    for e, k in f.items():
        if not sumo_net.hasEdge(e):
            continue
        ed = sumo_net.getEdge(e)
        lanes = " ".join(ln.getID() for ln in ed.getLanes())
        rows.append(f'  <variableSpeedSign id="friksjon_{e}" lanes="{lanes}">'
                    f'<step time="0" speed="{ed.getSpeed() * k:.2f}"/></variableSpeedSign>')
    out.write_text("\n".join(rows) + "\n</additional>\n")
    return out


def pair_edges() -> dict:
    """(holdeplass a, holdeplass b) -> kantene bussene kjører mellom dem."""
    suf = config.period_suffix()
    meta = json.loads((net_dir() / f"demand{suf}.json").read_text())
    pats = {"bus" + b["id"]: b["stopp"] for b in meta["busser"]}
    out: dict = {}
    seen = set()
    for el in ET.parse(net_dir() / f"buses{suf}_routed.rou.xml").getroot():
        pid = (el.get("id") or "").rsplit(".", 1)[0]
        if pid not in pats or pid in seen or el.find("route") is None:
            continue
        seen.add(pid)
        edges = el.find("route").get("edges").split()
        k, pos = 0, []
        for sid, lane in pats[pid]:
            e = lane.rsplit("_", 1)[0]
            try:
                k = edges.index(e, k)
            except ValueError:
                pos.append(None)
                continue
            pos.append(k)
        for (a, _), (b, _), i, j in zip(pats[pid], pats[pid][1:], pos, pos[1:]):
            if i is not None and j is not None and j >= i:
                out.setdefault((a, b), set()).update(edges[i:j + 1])
    return out


def step(t, f: dict, pe: dict) -> tuple[dict, list]:
    """En runde: nye faktorer ut fra sammenligningen t (micro.validate.table)."""
    ratios: dict = {}
    rows = []
    for r in t.itertuples():
        edges = pe.get((r.a, r.b))
        if not edges or math.isnan(r.sumo_fri) or r.n_sumo < 2:
            continue
        target = r.sumo_fri + max(r.ko_maalt, 0.0)
        active = any(f.get(e, 1.0) < 0.999 for e in edges)
        if not active and r.ko_maalt - r.ko_sumo < MIN_DEFICIT:
            continue
        rows.append((r.fra, r.til, round(target, 2), round(r.sumo, 2)))
        for e in edges:
            ratios.setdefault(e, []).append(math.log(r.sumo / target))
    new = dict(f)
    for e, lr in ratios.items():
        new[e] = min(1.0, max(MIN_FACTOR, f.get(e, 1.0) * math.exp(sum(lr) / len(lr))))
    return new, rows


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--iter", type=int, default=4)
    ap.add_argument("--reset", action="store_true", help="start uten friksjon")
    a = ap.parse_args()
    from . import run as R, validate as V
    p = R._paths()
    routes = R.last_routes(p)
    p["out"] = net_dir() / f"kalibrering{config.period_suffix()}"
    p["out"].mkdir(exist_ok=True)
    pe = pair_edges()
    f = {} if a.reset else load()
    if a.reset:
        save(f)
    for it in range(a.iter + 1):
        R.simulate(p, routes)
        t = V.table(p["out"])
        s = V.summary(t)
        log.info("Runde %d: køtid SUMO %s / målt %s bussmin/t, snitt avvik %.2f min, %d kanter med friksjon",
                 it, s["ko_sumo_bussmin_t"], s["ko_maalt_bussmin_t"], s["snitt_abs_ko_avvik_min"], len(load()))
        if it == a.iter:
            break
        f, rows = step(t, f, pe)
        save(f)
    print(json.dumps(s, indent=1, ensure_ascii=False))
    print(t.head(12)[["fra", "til", "linjer", "maalt", "sumo", "ko_maalt", "ko_sumo", "ko_avvik"]].to_string(index=False))


if __name__ == "__main__":
    main()
