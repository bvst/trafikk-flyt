"""Befolkning og sysselsatte per 250 m-rute fra SSB (målte, registerbaserte data).

  - Bosatte 2021 (foreløpige tall), fil NOR0250M_POP_2021.csv, kolonne pop_tot
  - Sysselsatte etter arbeidssted 2022, fil NOR250M_EST_2022.xlsx, kolonne emp_tot

SSB runder/skjuler små tall av personvernhensyn (bosatte rundes til nærmeste 5).
Rute-ID (SSBID) koder nedre venstre hjørne i UTM 33:
  x = int(id[:7]) - 2 000 000,  y = int(id[7:])

Kjør:  python -m data.ssb_grid
"""
from __future__ import annotations

import io
import logging
import zipfile

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
from shapely.geometry import box

from . import config

log = logging.getLogger(__name__)
CRS = "EPSG:25833"
CELL = 250


def _fetch_zip(url: str, name: str) -> zipfile.ZipFile:
    path = config.cache_dir("ssb") / f"{name}.zip"
    if not path.exists():
        log.info("Laster ned %s", url)
        r = requests.get(url, timeout=300)
        r.raise_for_status()
        if not r.content.startswith(b"PK"):
            raise RuntimeError(f"SSB returnerte ikke en zip-fil for {url}")
        path.write_bytes(r.content)
    return zipfile.ZipFile(path)


def _xy(ids: pd.Series) -> tuple[np.ndarray, np.ndarray]:
    s = ids.astype("int64").astype(str).str.zfill(14)
    return s.str[:7].astype(int).to_numpy() - 2_000_000, s.str[7:].astype(int).to_numpy()


def _bbox_utm(buffer_m: float = 0) -> tuple[float, float, float, float]:
    w, s, e, n = config.bbox()
    b = gpd.GeoSeries([box(w, s, e, n)], crs="EPSG:4326").to_crs(CRS).total_bounds
    return b[0] - buffer_m, b[1] - buffer_m, b[2] + buffer_m, b[3] + buffer_m


def load_grid(force: bool = False) -> gpd.GeoDataFrame:
    """250 m-ruter innenfor bbox med kolonnene pop, emp (målte verdier)."""
    out = config.cache_dir("ssb") / "grid250_area.gpkg"
    if out.exists() and not force:
        return gpd.read_file(out)
    p = config.model_params()["ssb"]

    zp = _fetch_zip(p["population_url"], "pop250")
    with zp.open([n for n in zp.namelist() if n.endswith(".csv")][0]) as f:
        pop = pd.read_csv(f, sep=";")
    pop = pop.rename(columns={pop.columns[0]: "ssbid", "pop_tot": "pop"})[["ssbid", "pop"]]

    ze = _fetch_zip(p["employment_url"], "est250")
    with ze.open([n for n in ze.namelist() if n.endswith(".xlsx")][0]) as f:
        emp = pd.read_excel(io.BytesIO(f.read()))
    emp = emp.rename(columns={emp.columns[0]: "ssbid", "emp_tot": "emp"})[["ssbid", "emp"]]

    df = pop.merge(emp, on="ssbid", how="outer").fillna(0)
    df["x"], df["y"] = _xy(df["ssbid"])
    x0, y0, x1, y1 = _bbox_utm()
    df = df[(df.x + CELL > x0) & (df.x < x1) & (df.y + CELL > y0) & (df.y < y1)].copy()
    df[["pop", "emp"]] = df[["pop", "emp"]].astype(float)
    g = gpd.GeoDataFrame(df, geometry=[box(x, y, x + CELL, y + CELL) for x, y in zip(df.x, df.y)], crs=CRS)
    g.to_file(out, driver="GPKG")
    return g


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    g = load_grid()
    print(f"{len(g)} ruter i området: {g['pop'].sum():,.0f} bosatte (2021), {g['emp'].sum():,.0f} sysselsatte (2022)")


if __name__ == "__main__":
    main()
