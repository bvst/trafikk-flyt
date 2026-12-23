"""SUMO mot målte busstider (Entur sanntid) per holdeplasspar.

  python -m micro.validate                       (etter python -m micro.run)
  TRAFIKK_PERIODE=ettermiddag python -m micro.validate

SUMO: avgang fra holdeplass A til ankomst B for bussene som går fra A i timen som måles.
Målt: faktisk avgang A til faktisk ankomst B i samme klokketime (07–08 / 15–16), median per
dag og så median over dagene, uten halvtimer med hendelse. Kveldstiden (19–21:30) er med som
mål på kjøretid uten kø, og SUMO kjørt med bare bussene tilsvarer den. Køtid = rush minus
uten kø, målt og i SUMO; avviket i køtid er det modellen kalibreres mot. Skriver output[/ettermiddag]/micro/buss_validering.csv.
"""
from __future__ import annotations

import json
import logging
import xml.etree.ElementTree as ET

import pandas as pd

from data import config, sanntid
from .common import net_dir, out_dir, params

log = logging.getLogger(__name__)
HOUR = {"": ("rush", 7 * 60, 8 * 60), "_ettermiddag": ("ettermiddag", 15 * 60, 16 * 60)}


def sumo_runs(out=None, win=None, name="stops.xml") -> pd.DataFrame:
    """Kjøretid A->B per buss i SUMO, for påfølgende holdeplasser i mønsteret."""
    sp = params()["simulation"]
    win = win or {"begin": sp["warmup_s"], "end": sp["warmup_s"] + sp["hour_s"]}
    meta = json.loads((net_dir() / f"demand{config.period_suffix()}.json").read_text())
    pats = {"bus" + b["id"]: b for b in meta["busser"]}
    veh: dict[str, list] = {}
    for el in ET.parse((out or out_dir()) / name).getroot():
        veh.setdefault(el.get("id"), []).append((float(el.get("started")), float(el.get("ended")), el.get("lane")))
    rows = []
    for vid, st in veh.items():
        b = pats.get(vid.rsplit(".", 1)[0])
        if not b:
            continue
        seq = b["stopp"]
        st.sort()
        k = 0
        hit = []          # (indeks i mønsteret, started, ended)
        for started, ended, lane in st:
            while k < len(seq) and seq[k][1] != lane:
                k += 1
            if k == len(seq):
                break
            hit.append((k, started, ended))
            k += 1
        for (i, _, e0), (j, s1, _) in zip(hit, hit[1:]):
            if j == i + 1 and win["begin"] <= e0 < win["end"]:
                rows.append({"a": seq[i][0], "b": seq[j][0], "line": str(b["line"]), "sumo": (s1 - e0) / 60})
    return pd.DataFrame(rows)


def measured() -> pd.DataFrame:
    per, lo, hi = HOUR[config.period_suffix()]
    r = sanntid.runs()
    r = r[~r.incident].rename(columns={"quay": "a"})
    h = r[(r.period == per) & (r.actual_dep >= lo) & (r.actual_dep < hi)]
    klo, khi = sanntid.WINDOWS["kveld"]
    k = r[(r.period == "kveld") & (r.actual_dep >= klo) & (r.actual_dep < khi)]
    med = lambda d: d.groupby(["a", "b", "day"]).run.median().groupby(level=[0, 1]).median()
    return pd.DataFrame({"maalt": med(h), "n_maalt": h.groupby(["a", "b"]).size(),
                         "dager": h.groupby(["a", "b"]).day.nunique(), "kveld": med(k)})


def table(out=None) -> pd.DataFrame:
    s = sumo_runs(out)
    if s.empty:
        return s
    g = s.groupby(["a", "b"])
    t = pd.DataFrame({"sumo": g.sumo.median(), "sumo_maks": g.sumo.max(), "n_sumo": g.size(),
                      "linjer": g.line.agg(lambda x: " ".join(sorted(set(x))))}).join(measured(), how="inner")
    if ((out or out_dir()) / "stops_fri.xml").exists():
        t = t.join(sumo_runs(out, name="stops_fri.xml").groupby(["a", "b"]).sumo.median().rename("sumo_fri"))
    else:
        t["sumo_fri"] = float("nan")
    t = t[(t.n_maalt >= 5) & t.kveld.notna()].reset_index()
    names = _names()
    t.insert(0, "fra", t.a.map(names))
    t.insert(1, "til", t.b.map(names))
    t["avvik"] = t.sumo - t.maalt                       # + = SUMO har for lang kjøretid
    t["ko_maalt"] = t.maalt - t.kveld                   # køtid: rush minus uten kø
    t["ko_sumo"] = t.sumo - t.sumo_fri
    t["ko_avvik"] = t.ko_sumo - t.ko_maalt              # + = SUMO har for mye kø
    t["busser_t"] = t.n_maalt / t.dager
    t["ko_avvik_bussmin_t"] = t.ko_avvik * t.busser_t
    return t.sort_values("ko_avvik_bussmin_t", key=abs, ascending=False).round(2)


def _names() -> dict:
    import zipfile
    out = {}
    for f in sorted((config.cache_dir() / "gtfs").glob("*.zip")):
        with zipfile.ZipFile(f) as z:
            s = pd.read_csv(z.open("stops.txt"), dtype=str)
            out.update(zip(s.stop_id, s.stop_name))
    return out


def summary(t: pd.DataFrame) -> dict:
    if t.empty:
        return {}
    w = t.busser_t
    return {"holdeplasspar": len(t),
            "maalt_bussmin_t": round(float((t.maalt * w).sum())), "sumo_bussmin_t": round(float((t.sumo * w).sum())),
            "kveld_bussmin_t": round(float((t.kveld * w).sum())),
            "sumo_fri_bussmin_t": round(float((t.sumo_fri * w).sum())),
            "ko_maalt_bussmin_t": round(float((t.ko_maalt * w).sum())),
            "ko_sumo_bussmin_t": round(float((t.ko_sumo * w).sum())),
            "snitt_abs_avvik_min": round(float((t.avvik.abs() * w).sum() / w.sum()), 2),
            "snitt_abs_ko_avvik_min": round(float((t.ko_avvik.abs() * w).sum() / w.sum()), 2),
            "par_over_2min_for_mye_ko": int((t.ko_avvik > 2).sum()),
            "par_over_2min_for_lite_ko": int((t.ko_avvik < -2).sum())}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    t = table()
    f = out_dir() / "buss_validering.csv"
    t.to_csv(f, index=False)
    print(json.dumps(summary(t), indent=1, ensure_ascii=False))
    print(t.head(25)[["fra", "til", "linjer", "busser_t", "kveld", "maalt", "sumo_fri", "sumo", "ko_maalt", "ko_sumo",
                      "ko_avvik", "ko_avvik_bussmin_t"]].to_string(index=False))


if __name__ == "__main__":
    main()
