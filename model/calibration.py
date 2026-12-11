"""Steg 3: sammenlign modellen med tellinger, og kalibrer OD-matrisen.

1. Tellepunktene kobles til nærmeste lenke (helst med samme vegnummer) og
   lenken i motsatt retning. Vi sammenligner to-veis timetrafikk 07–08.
2. GEH = sqrt(2 (M - C)^2 / (M + C)). Tommelfingerregel: GEH < 5 er godt.
3. OD-justering: OD-celler hvis vei passerer tellepunkter skaleres med det
   geometriske snittet av (telling / modell) for disse punktene, dempet.
   Gjentas med ny trafikkfordeling hver gang.
4. Noen tellepunkter holdes utenfor kalibreringen og brukes kun til
   uavhengig validering.

Kjør:  python -m model.calibration
Resultater i output/base/ (od_calibrated.npy, links.gpkg, counts.gpkg, ...).
"""
from __future__ import annotations

import json
import logging
import re

import geopandas as gpd
import numpy as np
import pandas as pd

from data import config
from data.ssb_grid import CRS
from data.trafikkdata import load_counts
from .assignment import assign, path_groups
from .demand import gravity, trip_ends
from .run_base import free_flow_skim, link_results, prepare, summarize

log = logging.getLogger(__name__)


def geh(m, c):
    m, c = np.asarray(m, float), np.asarray(c, float)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.sqrt(2 * (m - c) ** 2 / (m + c))


def _ref_token(road_ref: str) -> tuple[str | None, bool]:
    """'EV6 S18D1 m3180' -> ('E 6', False); 'RV159 S3D1 m2625 KD1 m30' -> ('159', True)."""
    m = re.match(r"^(EV|RV|FV|KV)(\d+)", road_ref or "")
    if not m:
        return None, False
    ref = f"E {m.group(2)}" if m.group(1) == "EV" else m.group(2)
    return ref, " KD" in road_ref


def _bearing(geom) -> float:
    (x0, y0), (x1, y1) = geom.coords[0], geom.coords[-1]
    return np.degrees(np.arctan2(x1 - x0, y1 - y0)) % 360


def match_counts(links: gpd.GeoDataFrame, counts: gpd.GeoDataFrame) -> pd.DataFrame:
    """Finn lenke(r) for hvert tellepunkt. Returnerer counts med kolonnen link_idx (liste)."""
    snap = config.model_params()["counts"]["snap_distance_m"]
    L = links.to_crs(CRS)
    C = counts.to_crs(CRS)
    sidx = L.sindex
    refs = L["ref"].fillna("").str.split(" / ")
    is_link = L.road_class.str.endswith("_link")
    main_nodes = set(L.loc[L.road_class.isin(["motorway", "trunk"]), "u"]) | set(
        L.loc[L.road_class.isin(["motorway", "trunk"]), "v"])
    out = []
    for c in C.itertuples():
        ref, ramp = _ref_token(c.road_ref)
        cand = sidx.query(c.geometry.buffer(snap), predicate="intersects")
        if len(cand) == 0:
            out.append(([], False)); continue
        cand = pd.Index(cand)
        dist = L.geometry.iloc[cand].distance(c.geometry).to_numpy()
        ref_ok = np.array([ref in refs.iloc[i] for i in cand]) if ref else np.zeros(len(cand), bool)
        type_ok = is_link.iloc[cand].to_numpy() == ramp
        score = dist + np.where(ref_ok, 0, 200) + np.where(type_ok, 0, 1000)
        nm = (c.trp_name or "").lower()
        if ramp and ("avrampe" in nm or "pårampe" in nm):
            # Avrampe starter på hovedveien, pårampe slutter på hovedveien.
            end = L.u if "avrampe" in nm else L.v
            dir_ok = np.array([end.iloc[i] in main_nodes for i in cand])
            score = score + np.where(dir_ok, 0, 300)
        best = cand[int(np.argmin(score))]
        chosen = [int(best)]
        if not ramp:
            # Motsatt retning: samme vei, motsatt kurs, nærmest
            b0 = _bearing(L.geometry.iloc[best])
            opp = []
            for i, dd in zip(cand, dist):
                if i == best:
                    continue
                same = (L.u.iloc[i] == L.v.iloc[best] and L.v.iloc[i] == L.u.iloc[best]) or (
                    ref and ref in refs.iloc[i])
                diff = abs((_bearing(L.geometry.iloc[i]) - b0 + 180) % 360 - 180)
                if same and diff > 120 and is_link.iloc[i] == is_link.iloc[best]:
                    opp.append((dd, int(i)))
            if opp:
                chosen.append(min(opp)[1])
        out.append((chosen, bool(ref_ok[int(np.argmin(score))])))
    res = counts.copy()
    res["link_idx"] = [o[0] for o in out]
    res["ref_match"] = [o[1] for o in out]
    res["n_dirs"] = res.link_idx.map(len)
    return res


def _validation_mask(counts: pd.DataFrame) -> np.ndarray:
    v = config.model_params()["calibration"]["validation_points"]
    if v:
        return counts.trp_id.isin(v).to_numpy()
    ids = sorted(counts.trp_id)
    hold = set(ids[3::4])
    return counts.trp_id.isin(hold).to_numpy()


def compare(counts: pd.DataFrame, volume: np.ndarray) -> pd.DataFrame:
    df = counts.copy()
    df["model_h"] = [float(volume[idx].sum()) if idx else np.nan for idx in df.link_idx]
    df["diff"] = df.model_h - df.count_h
    df["diff_pct"] = 100 * df["diff"] / df.count_h
    df["geh"] = geh(df.model_h, df.count_h)
    return df


def stats(df: pd.DataFrame) -> dict:
    d = df[df.count_h.notna() & df.model_h.notna()]
    if d.empty:
        return {}
    r = np.corrcoef(d.model_h, d.count_h)[0, 1] if len(d) > 2 else np.nan
    return {"punkter": len(d), "andel_GEH_under_5": round(float((d.geh < 5).mean()), 2),
            "median_GEH": round(float(d.geh.median()), 2),
            "snitt_avvik_pct": round(float(d.diff_pct.mean()), 1),
            "snitt_abs_avvik_pct": round(float(d.diff_pct.abs().mean()), 1),
            "R2": round(float(r**2), 3) if np.isfinite(r) else None}


def p_all() -> dict:
    return config.model_params()


def _morning_transposed(net, counts) -> np.ndarray:
    """Startmatrise for ettermiddagen: morgenens kalibrerte OD speilet (j -> i),
    skalert med forholdet mellom tellingene i denne perioden og om morgenen."""
    base = config.output_dir(any_period=True) / "base"
    f = base / "od_calibrated.npy"
    if not f.exists():
        raise SystemExit("Kalibrer morgenrushet først: python -m model.calibration")
    if not np.array_equal(np.load(base / "zone_ids.npy"), np.array(net.zone_ids)):
        raise SystemExit("Sonene i morgenmodellen er ikke de samme – kalibrer morgenen på nytt")
    od = np.load(f).T.copy()
    am = gpd.read_file(base / "counts.gpkg")[["trp_id", "count_h"]].rename(columns={"count_h": "am"})
    m = counts[["trp_id", "count_h"]].merge(am, on="trp_id").dropna()
    scale = float(m.count_h.sum() / m.am.sum())
    log.info("Startmatrise: morgenens OD speilet, skalert med %.3f (tellinger %d punkter)", scale, len(m))
    return od * scale


def calibrate() -> dict:
    p = config.model_params()["calibration"]
    links, nodes, zones, net = prepare()
    counts = match_counts(links, load_counts())
    if p_all().get("prior") == "morning_transposed":
        od0 = _morning_transposed(net, counts)
    else:
        o, d = trip_ends(zones)
        skim = free_flow_skim(net)
        od0 = gravity(o, d, skim)

    counts["used_for"] = np.where(_validation_mask(counts), "validering", "kalibrering")
    usable = counts.count_h.notna() & (counts.n_dirs > 0)
    calib = counts[usable & (counts.used_for == "kalibrering")].reset_index(drop=True)
    log.info("Tellepunkter: %d brukbare, %d til kalibrering, %d til validering",
             usable.sum(), len(calib), (usable & (counts.used_for == "validering")).sum())

    link_group = {li: g for g, idx in enumerate(calib.link_idx) for li in idx}
    # Tellingene teller alle kjøretøy, også busser. Bussene ligger fast i modellen
    # (rutetabellen), så OD-matrisen for bil kalibreres mot tellingen minus bussene.
    bus = net.bus_vph if net.bus_vph is not None else np.zeros(len(net.a))
    bus_at = np.array([bus[idx].sum() for idx in calib.link_idx])
    target = np.maximum(calib.count_h.to_numpy() - bus_at, 1.0)
    log.info("Busser ved tellepunktene: %.0f kjt/t av %.0f talt", bus_at.sum(), calib.count_h.sum())

    res0 = assign(net, od0)
    before = compare(counts, res0.volume + bus)

    od, res = od0.copy(), res0
    lo, hi = p["step_limits"]
    tlo, thi = p["total_limits"]
    history = []
    for it in range(p["iterations"]):
        model = np.array([res.volume[idx].sum() for idx in calib.link_idx])
        ratio = np.where(model > 1, target / np.maximum(model, 1), 1.0)
        pg = path_groups(net, res.time, link_group, len(calib))
        logr = np.log(ratio)[:, None, None]
        n_pass = pg.sum(axis=0)
        mean_log = np.divide((pg * logr).sum(axis=0), n_pass, out=np.zeros(od.shape), where=n_pass > 0)
        f = np.clip(np.exp(p["damping"] * mean_log), lo, hi)
        od = np.clip(od * f, od0 * tlo, od0 * thi)
        res = assign(net, od)  # ikke varmstart: ny OD gjør gamle volumer ugyldige
        g = geh(np.array([res.volume[idx].sum() for idx in calib.link_idx]), target)
        history.append({"iterasjon": it + 1, "median_GEH_kalibrering": round(float(np.median(g)), 2),
                        "turer": round(float(od.sum()))})
        log.info("Kalibrering %d: median GEH %.2f, %0.f turer", it + 1, np.median(g), od.sum())

    after = compare(counts, res.volume + bus)
    outdir = config.output_dir() / "base"
    outdir.mkdir(exist_ok=True)
    np.save(outdir / "od_uncalibrated.npy", od0)
    np.save(outdir / "od_calibrated.npy", od)
    np.save(outdir / "zone_ids.npy", np.array(net.zone_ids))
    link_results(links, net, res0).to_file(outdir / "links_uncalibrated.gpkg", driver="GPKG")
    link_results(links, net, res).to_file(outdir / "links.gpkg", driver="GPKG")

    cmp = after.rename(columns={"model_h": "model_h", "geh": "geh"}).copy()
    cmp["model_h_before"] = before.model_h
    cmp["geh_before"] = before.geh
    cmp["link_idx"] = cmp.link_idx.map(lambda x: ",".join(map(str, x)))
    cmp.to_file(outdir / "counts.gpkg", driver="GPKG")
    cmp.drop(columns="geometry").to_csv(outdir / "counts_comparison.csv", index=False)

    zones = zones.assign(origins=od.sum(axis=1).round(1), destinations=od.sum(axis=0).round(1),
                         origins_before=od0.sum(axis=1).round(1))
    zones.to_file(outdir / "zones.gpkg", driver="GPKG")

    summary = {
        "for_kalibrering": {k: stats(before[before.used_for == k]) for k in ("kalibrering", "validering")},
        "etter_kalibrering": {k: stats(after[after.used_for == k]) for k in ("kalibrering", "validering")},
        "historikk": history,
        "nettverk_for": summarize(net, res0, od0),
        "nettverk_etter": summarize(net, res, od),
    }
    (outdir / "calibration.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    (outdir / "summary.json").write_text(json.dumps(summarize(net, res, od), indent=2, ensure_ascii=False))
    return summary, cmp


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    summary, cmp = calibrate()
    pd.set_option("display.width", 220)
    cols = ["trp_name", "road_ref", "used_for", "count_h", "model_h_before", "geh_before", "model_h", "geh", "diff_pct"]
    print(cmp[cols].round(1).to_string())
    print(json.dumps({k: summary[k] for k in ("for_kalibrering", "etter_kalibrering")}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
