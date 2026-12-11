"""Rutetider for kollektivtrafikk fra Entur (GTFS), morgenrush 07–08.

  python -m data.gtfs

Henter Ruter-, Vy- og Flytoget-data (åpne data fra Entur, NLOD), velger en vanlig
hverdag og lager rutemønstre: én rad per linje og rekke av holdeplasser inne i
modellområdet, med antall avganger 07–08 og kjøretid mellom holdeplassene.

Resultat: cache/transit/patterns.json
Målt: avganger og ruteplanlagte kjøretider. Det er rutetabellen, ikke faktisk punktlighet.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import logging
import zipfile
from collections import Counter, defaultdict

import numpy as np
import pandas as pd
import requests

from . import config

log = logging.getLogger(__name__)
USER_AGENT = "trafikk-flyt-model/0.1"


def _rail(route_type: int) -> bool:
    return route_type in (2, 1) or 100 <= route_type < 200


def _bus(route_type: int) -> bool:
    return route_type == 3 or 700 <= route_type < 800 or 200 <= route_type < 300


def download(force: bool = False) -> dict:
    p = config.transit_params()["gtfs"]
    d = config.cache_dir("gtfs")
    out = {}
    for name in p["feeds"]:
        f = d / f"{name}.zip"
        if force or not f.exists():
            log.info("Laster ned %s ...", name)
            r = requests.get(p["base_url"] + f"{name}-aggregated-gtfs.zip", timeout=300,
                             headers={"User-Agent": USER_AGENT})
            r.raise_for_status()
            f.write_bytes(r.content)
        out[name] = f
    return out


def _csv(zf: zipfile.ZipFile, name: str, **kw) -> pd.DataFrame:
    with zf.open(name) as fh:
        return pd.read_csv(io.TextIOWrapper(fh, "utf-8"), dtype=str, keep_default_na=False, **kw)


def _minutes(s: pd.Series) -> np.ndarray:
    hms = s.str.split(":", expand=True).astype(int)
    return (hms[0] * 60 + hms[1] + hms[2] / 60).to_numpy()


def _read_feed(name: str, path) -> dict:
    """Leser bare det som trengs for holdeplasser inne i modellområdet."""
    w, s, e, n = config.bbox()
    with zipfile.ZipFile(path) as zf:
        stops = _csv(zf, "stops.txt")
        stops["lat"] = stops.stop_lat.astype(float)
        stops["lon"] = stops.stop_lon.astype(float)
        inside = stops[(stops.lat >= s) & (stops.lat <= n) & (stops.lon >= w) & (stops.lon <= e)]
        ids = set(inside.stop_id)
        parts = []
        cols = ["trip_id", "stop_id", "arrival_time", "departure_time", "stop_sequence"]
        with zf.open("stop_times.txt") as fh:
            for ch in pd.read_csv(io.TextIOWrapper(fh, "utf-8"), dtype=str, usecols=cols,
                                  keep_default_na=False, chunksize=1_000_000):
                parts.append(ch[ch.stop_id.isin(ids)])
        st = pd.concat(parts, ignore_index=True)
        # Andre runde: holdeplassen rett før og rett etter området for hver tur, slik at
        # ruter som krysser grensen kan kobles til de eksterne sonene.
        tids = set(st.trip_id)
        parts = []
        with zf.open("stop_times.txt") as fh:
            for ch in pd.read_csv(io.TextIOWrapper(fh, "utf-8"), dtype=str, usecols=cols,
                                  keep_default_na=False, chunksize=1_000_000):
                parts.append(ch[ch.trip_id.isin(tids)])
        full = pd.concat(parts, ignore_index=True)
        full["seq"] = full.stop_sequence.astype(int)
        full["inside"] = full.stop_id.isin(ids)
        full = full.sort_values(["trip_id", "seq"]).reset_index(drop=True)
        first_in = full.index.to_series()[full.inside].groupby(full.trip_id[full.inside]).min()
        last_in = full.index.to_series()[full.inside].groupby(full.trip_id[full.inside]).max()
        same = lambda i, t: i in full.index and full.trip_id.at[i] == t
        nb = {}
        for t in first_in.index:
            a, b = first_in[t] - 1, last_in[t] + 1
            nb[t] = (full.loc[a, ["stop_id", "departure_time"]].tolist() if same(a, t) else None,
                     full.loc[b, ["stop_id", "arrival_time"]].tolist() if same(b, t) else None)
        outside_ids = {x[0] for v in nb.values() for x in v if x}
        outside = stops[stops.stop_id.isin(outside_ids)].set_index("stop_id")
        trips = _csv(zf, "trips.txt", usecols=["route_id", "trip_id", "service_id"])
        trips = trips[trips.trip_id.isin(set(st.trip_id))]
        routes = _csv(zf, "routes.txt")
        cal = _csv(zf, "calendar_dates.txt")
    cal = cal[cal.service_id.isin(set(trips.service_id))]
    # Togturer som stopper på bussholdeplasser er buss for tog (sporarbeid): marker dem
    rtype = dict(zip(routes.route_id, routes.route_type.astype(int)))
    vtype = dict(zip(inside.stop_id, inside.get("vehicle_type", pd.Series("", index=inside.index))))
    bus_stop = st.stop_id.map(lambda x: vtype.get(x, "") == "700")
    replaced = set(st.trip_id[bus_stop])
    trips["rail"] = trips.route_id.map(lambda r: _rail(rtype.get(r, 3)))
    trips["replacement"] = trips.rail & trips.trip_id.isin(replaced)
    log.info("%s: %d holdeplasser i området, %d turer innom", name, len(inside), trips.trip_id.nunique())
    return {"stops": inside, "st": st, "trips": trips, "routes": routes, "cal": cal,
            "nb": nb, "outside": outside}


def _active_services(cal: pd.DataFrame, date: str) -> set:
    c = cal[cal.date == date]
    return set(c.service_id[c.exception_type == "1"]) - set(c.service_id[c.exception_type == "2"])


def choose_date(feeds: dict) -> str:
    p = config.transit_params()["gtfs"]
    today = dt.date.today()
    best, best_n = None, -1
    for k in range(p["date_window_days"][0], p["date_window_days"][1] + 1):
        d = today + dt.timedelta(days=k)
        if d.weekday() not in p["weekdays"]:
            continue
        ds = d.strftime("%Y%m%d")
        # Krev drift i alle feedene. Velg dagen med flest ordinære togturer (ikke buss
        # for tog), deretter flest turer totalt.
        act = [f["trips"][f["trips"].service_id.isin(_active_services(f["cal"], ds))] for f in feeds.values()]
        if min(len(a) for a in act) == 0:
            continue
        n_rail = sum(int((a.rail & ~a.replacement).sum()) for a in act)
        n_repl = sum(int(a.replacement.sum()) for a in act)
        score = (-n_repl, n_rail, sum(len(a) for a in act))
        if best_n == -1 or score > best_n:
            best, best_n = ds, score
    log.info("Valgt dag: %s (buss for tog: %d turer, ordinære togturer: %d, alle turer: %d)",
             best, -best_n[0], best_n[1], best_n[2])
    return best


def build_patterns(force: bool = False) -> dict:
    out_f = config.cache_dir("transit") / f"patterns{config.period_suffix()}.json"
    if out_f.exists() and not force:
        return json.loads(out_f.read_text())
    p = config.transit_params()["gtfs"]
    t0, t1 = p["period_min"]
    feeds = {name: _read_feed(name, f) for name, f in download().items()}
    date = choose_date(feeds)

    patterns = []
    stops_out = {}
    for name, f in feeds.items():
        routes = f["routes"].set_index("route_id")
        active = _active_services(f["cal"], date)
        trips = f["trips"][f["trips"].service_id.isin(active) & ~f["trips"].replacement]
        st = f["st"][f["st"].trip_id.isin(set(trips.trip_id))].copy()
        st["seq"] = st.stop_sequence.astype(int)
        st["arr"] = _minutes(st.arrival_time)
        st["dep"] = _minutes(st.departure_time)
        st = st.sort_values(["trip_id", "seq"])
        route_of = dict(zip(trips.trip_id, trips.route_id))
        sinfo = f["stops"].set_index("stop_id")

        groups = defaultdict(list)  # (rute, holdeplasser, før, etter) -> kjøringer
        for tid, g in st.groupby("trip_id", sort=False):
            prev, nxt = f["nb"].get(tid, (None, None))
            if len(g) < 2 and prev is None and nxt is None:
                continue
            first_dep = g.dep.iloc[0]
            if not (t0 <= first_dep < t1):
                continue
            key = (route_of[tid], tuple(g.stop_id), prev[0] if prev else None, nxt[0] if nxt else None)
            t_in = g.arr.iloc[0] - _minutes(pd.Series([prev[1]]))[0] if prev else np.nan
            t_out = _minutes(pd.Series([nxt[1]]))[0] - g.dep.iloc[-1] if nxt else np.nan
            groups[key].append((g.arr.to_numpy(), g.dep.to_numpy(), t_in, t_out))

        out = f["outside"]

        def ext(sid, times):
            if sid is None:
                return None
            o = out.loc[sid]
            return {"name": o.stop_name, "lat": round(float(o.lat), 5), "lon": round(float(o.lon), 5),
                    "min": round(float(np.nanmedian(times)), 1)}

        for (rid, seq, prev_id, next_id), runs in groups.items():
            r = routes.loc[rid]
            rtype = int(r.route_type)
            mode = "rail" if _rail(rtype) else "bus" if _bus(rtype) else None
            if mode is None:
                continue
            arr = np.array([r_[0] for r_ in runs])
            dep = np.array([r_[1] for r_ in runs])
            run = np.median(arr[:, 1:] - dep[:, :-1], axis=0) if arr.shape[1] > 1 else np.zeros(0)
            dwell = np.median(dep - arr, axis=0)
            for sid in seq:
                if sid not in stops_out:
                    si = sinfo.loc[sid]
                    stops_out[sid] = {"name": si.stop_name, "lat": round(float(si.lat), 6),
                                      "lon": round(float(si.lon), 6),
                                      "place": si.parent_station or sid}
            patterns.append({
                "feed": name, "route_id": rid, "line": r.route_short_name or r.route_long_name,
                "long_name": r.route_long_name, "mode": mode, "trips_h": len(runs),
                "stops": list(seq), "run_min": [round(float(x), 2) for x in np.maximum(run, 0.2)],
                "dwell_min": [round(float(x), 2) for x in dwell],
                "enter": ext(prev_id, [r_[2] for r_ in runs]),   # holdeplass før området
                "exit": ext(next_id, [r_[3] for r_ in runs]),    # holdeplass etter området
            })
    # Slå sammen identiske mønstre (samme linje og holdeplasser), vektet etter avganger
    merged = {}
    for q in patterns:
        k = (q["mode"], q["line"], tuple(stops_out[x]["place"] for x in q["stops"]),
             (q["enter"] or {}).get("name"), (q["exit"] or {}).get("name"))
        if k not in merged:
            merged[k] = q
            continue
        m, n0, n1 = merged[k], merged[k]["trips_h"], q["trips_h"]
        for f in ("run_min", "dwell_min"):
            m[f] = [round((a * n0 + b * n1) / (n0 + n1), 2) for a, b in zip(m[f], q[f])]
        m["trips_h"] = n0 + n1
    patterns = list(merged.values())
    patterns.sort(key=lambda q: (q["mode"], q["line"], -q["trips_h"]))
    for i, q in enumerate(patterns):
        q["id"] = i
    res = {"date": dt.datetime.strptime(date, "%Y%m%d").date().isoformat(), "period_min": [t0, t1], "patterns": patterns, "stops": stops_out,
           "source": "Entur, åpne rutedata (GTFS), " + ", ".join(p["feeds"].values())}
    out_f.write_text(json.dumps(res, ensure_ascii=False))
    n_bus = sum(q["trips_h"] for q in patterns if q["mode"] == "bus")
    n_rail = sum(q["trips_h"] for q in patterns if q["mode"] == "rail")
    log.info("%d mønstre, %d bussavganger og %d togavganger 07–08, %d holdeplasser",
             len(patterns), n_bus, n_rail, len(stops_out))
    return res


# Rushperioder (timer, fra-til) for bussforsinkelse: morgen og ettermiddag
DELAY_PERIODS = {"rush": (7.0, 8.0), "ettermiddag": (14.5, 17.0)}


def rush_delay(period: str = "rush", force: bool = False) -> dict:
    """Planlagt rushforsinkelse for buss: rutetabellens kjøretid mellom to holdeplasser
    i rushet (morgen 07–08 eller ettermiddag 14:30–17) minus samme strekning om kvelden
    (19–24), samme dag som rutemønstrene. Ruter legger inn ekstra tid der bussene pleier
    å bli forsinket. Bare busser i Ruter-feeden, bare holdeplasspar som følger rett etter
    hverandre. Busser per time = antall i perioden / periodens lengde."""
    h0, h1 = DELAY_PERIODS[period]
    out_f = config.cache_dir("transit") / f"delay_plan_{period}.json"
    if out_f.exists() and not force:
        return json.loads(out_f.read_text())
    date = build_patterns()["date"].replace("-", "")
    name = "rb_rut"
    f = _read_feed(name, download()[name])
    rtype = dict(zip(f["routes"].route_id, f["routes"].route_type.astype(int)))
    short = dict(zip(f["routes"].route_id, f["routes"].route_short_name))
    tr = f["trips"][f["trips"].service_id.isin(_active_services(f["cal"], date))]
    tr = tr[tr.route_id.map(lambda r: _bus(rtype.get(r, 3)))]
    st = f["st"][f["st"].trip_id.isin(set(tr.trip_id))].copy()
    st["seq"] = st.stop_sequence.astype(int)
    st = st.sort_values(["trip_id", "seq"])
    st["arr"] = _minutes(st.arrival_time)
    st["dep"] = _minutes(st.departure_time)
    g = st.groupby("trip_id", sort=False)
    st["nstop"], st["narr"], st["nseq"] = g.stop_id.shift(-1), g.arr.shift(-1), g.seq.shift(-1)
    s = st[st.nstop.notna() & (st.nseq == st.seq + 1)].copy()
    s["run"] = s.narr - s.dep
    s["line"] = s.trip_id.map(dict(zip(tr.trip_id, tr.route_id))).map(short)
    h = s.dep / 60
    s["per"] = np.where((h >= h0) & (h < h1), "rush", np.where(h >= 19, "kveld", ""))
    s = s[s.per != ""]
    rows = []
    for (a, b), x in s.groupby(["stop_id", "nstop"]):
        r, k = x[x.per == "rush"], x[x.per == "kveld"]
        if r.empty or k.empty:
            continue
        rows.append({"a": a, "b": b, "rush": round(float(r.run.median()), 2), "ref": round(float(k.run.median()), 2),
                     "buses": round(len(r) / (h1 - h0), 1), "lines": sorted({str(v) for v in r.line})})
    for r in rows:
        r["extra"] = round(r["rush"] - r["ref"], 2)
    res = {"date": date, "period": period, "source": "Entur, åpne rutedata (GTFS), Ruter",
           "method": f"rutetabell {h0:g}–{h1:g} minus 19–24", "pairs": rows}
    out_f.write_text(json.dumps(res, ensure_ascii=False))
    log.info("Planlagt rushforsinkelse %s: %d holdeplasspar, %.0f bussminutter ekstra per time", period, len(rows),
             sum(max(r["extra"], 0) * r["buses"] for r in rows))
    return res


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    res = build_patterns(force=True)
    for per in DELAY_PERIODS:
        rush_delay(per, force=True)
    c = Counter()
    for q in res["patterns"]:
        c[(q["mode"], q["line"])] += q["trips_h"]
    print("Dag:", res["date"])
    for (m, line), n in sorted(c.items(), key=lambda kv: -kv[1])[:40]:
        print(f"{m:5s} {line:>8s} {n:3d} avganger/t")


if __name__ == "__main__":
    main()
