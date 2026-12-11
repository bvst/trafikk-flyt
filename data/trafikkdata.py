"""Trafikktellinger fra trafikkdata.no (Statens vegvesen, GraphQL-API). MÅLTE data.

For hvert tellepunkt i området hentes:
  - ÅDT per år (averageDailyVolumes)
  - timetrafikk 07–08 på typiske hverdager (se config/model.yaml -> counts),
    totalt og per retning. Vi bruker medianen av gyldige dager.

Kjør:  python -m data.trafikkdata
Cache: cache/trafikkdata/*.json
"""
from __future__ import annotations

import datetime as dt
import json
import logging
from zoneinfo import ZoneInfo

import geopandas as gpd
import numpy as np
import pandas as pd
import requests

from . import config

log = logging.getLogger(__name__)
TZ = ZoneInfo("Europe/Oslo")
HEADERS = {"Content-Type": "application/json", "User-Agent": "trafikk-flyt-model/0.1"}


def _gql(query: str) -> dict:
    url = config.model_params()["counts"]["api_url"]
    r = requests.post(url, data=json.dumps({"query": query}), headers=HEADERS, timeout=120)
    r.raise_for_status()
    d = r.json()
    if d.get("errors"):
        raise RuntimeError(d["errors"][0]["message"])
    return d["data"]


def _cached(name: str, fn, force=False):
    path = config.cache_dir("trafikkdata") / f"{name}.json"
    if path.exists() and not force:
        return json.loads(path.read_text())
    data = fn()
    path.write_text(json.dumps(data, ensure_ascii=False))
    return data


def fetch_points(force=False) -> pd.DataFrame:
    c = config.model_params()["counts"]
    q = """{ trafficRegistrationPoints(searchQuery:{countyNumbers:%s, trafficType: VEHICLE, isOperational: true}) {
        id name trafficRegistrationType
        location { coordinates { latLon { lat lon } } roadReference { shortForm }
                   municipality { name } } } }""" % json.dumps(c["county_numbers"])
    data = _cached("points", lambda: _gql(q), force)
    w, s, e, n = config.bbox()
    rows = []
    for p in data["trafficRegistrationPoints"]:
        ll = p["location"]["coordinates"]["latLon"]
        if s <= ll["lat"] <= n and w <= ll["lon"] <= e:
            rows.append({"trp_id": p["id"], "trp_name": p["name"], "lat": ll["lat"], "lon": ll["lon"],
                         "road_ref": p["location"]["roadReference"]["shortForm"],
                         "municipality": p["location"]["municipality"]["name"]})
    return pd.DataFrame(rows).sort_values("trp_id").reset_index(drop=True)


def _days(year: int | None = None) -> list[dt.date]:
    c = config.model_params()["counts"]
    return [dt.date.fromisocalendar(year or y, w, d) for y, w in c["weeks"] for d in c["weekdays"]]


def fetch_point_volumes(trp_id: str, force=False, year: int | None = None) -> dict:
    hour = config.model_params()["counts"]["hour"]
    parts = []
    for i, day in enumerate(_days(year)):
        f = dt.datetime.combine(day, dt.time(hour), TZ)
        t = f + dt.timedelta(hours=1)
        parts.append(
            f'd{i}: byHour(from: "{f.isoformat()}", to: "{t.isoformat()}") {{ edges {{ node {{ from '
            "total { volumeNumbers { volume } coverage { percentage } } "
            "byDirection { heading total { volumeNumbers { volume } } } } } }"
        )
    q = ('{ trafficData(trafficRegistrationPointId: "%s") { volume { %s '
         "average { daily { byYear { year total { volume { average } coverage { percentage } } } } } } } }"
         % (trp_id, " ".join(parts)))
    suffix = (f"_{year}" if year else "") + (f"_h{hour}" if hour != 7 else "")
    return _cached(f"vol_{trp_id}{suffix}", lambda: _gql(q), force)


def _summarize(trp_id: str, raw: dict) -> dict:
    c = config.model_params()["counts"]
    vol = raw["trafficData"]["volume"]
    tot, dirs = [], {}
    for k, v in vol.items():
        if not k.startswith("d") or not v or not v["edges"]:
            continue
        node = v["edges"][0]["node"]
        t = node["total"]
        if t["volumeNumbers"] is None or (t["coverage"] or {}).get("percentage", 0) < c["min_coverage"]:
            continue
        tot.append(t["volumeNumbers"]["volume"])
        for d in node["byDirection"] or []:
            if d["total"]["volumeNumbers"]:
                dirs.setdefault(d["heading"], []).append(d["total"]["volumeNumbers"]["volume"])
    years = [y for y in (vol["average"]["daily"]["byYear"] or [])
             if y["total"] and y["total"]["volume"] and (y["total"]["coverage"] or {}).get("percentage", 0) >= 50]
    last = years[-1] if years else None
    return {
        "trp_id": trp_id,
        "count_h": float(np.median(tot)) if len(tot) >= c["min_days"] else np.nan,
        "count_days": len(tot),
        "count_by_dir": json.dumps({h: float(np.median(v)) for h, v in dirs.items()}, ensure_ascii=False),
        "aadt": last["total"]["volume"]["average"] if last else np.nan,
        "aadt_year": last["year"] if last else np.nan,
    }


def _point_summary(trp_id: str, force=False) -> dict:
    c = config.model_params()["counts"]
    s = _summarize(trp_id, fetch_point_volumes(trp_id, force))
    s["count_period"] = "høst " + str(c["weeks"][0][0])
    for y in c.get("fallback_years", []):
        if np.isfinite(s["count_h"]):
            break
        alt = _summarize(trp_id, fetch_point_volumes(trp_id, force, year=y))
        if np.isfinite(alt["count_h"]):
            alt["aadt"], alt["aadt_year"] = s["aadt"], s["aadt_year"]
            s = alt
            s["count_period"] = f"høst {y}"
    return s


def load_counts(force=False) -> gpd.GeoDataFrame:
    pts = fetch_points(force)
    rows = []
    for tid in pts.trp_id:
        try:
            rows.append(_point_summary(tid, force))
        except Exception as exc:
            log.warning("Tellepunkt %s feilet: %s", tid, exc)
    df = pts.merge(pd.DataFrame(rows), on="trp_id", how="left")
    return gpd.GeoDataFrame(df, geometry=gpd.points_from_xy(df.lon, df.lat), crs="EPSG:4326")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    c = load_counts()
    pd.set_option("display.width", 200)
    print(c[["trp_id", "trp_name", "road_ref", "count_h", "count_days", "count_period", "aadt", "aadt_year"]].to_string())
    print(f"\n{c.count_h.notna().sum()} av {len(c)} punkter har gyldig timetrafikk {config.model_params()['period']['short']}")


if __name__ == "__main__":
    main()
