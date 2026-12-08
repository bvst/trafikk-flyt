"""Soner: interne soner fra SSB-ruter og eksterne soner der hovedveier krysser grensen.

Interne soner
  - 1 km-ruter (SSB-rutenett), delt i 500 m-ruter der bosatte+sysselsatte > terskel.
  - Ruter med lite aktivitet slås sammen med nærmeste sone.
  - Sonesenteret er det aktivitetsvektede tyngdepunktet av 250 m-rutene.

Eksterne soner
  - Noder utenfor bbox på lenker av klassene i config (motorvei ... sekundærvei).
  - Noder nær hverandre på samme vei (f.eks. to kjørebaner) slås sammen.
"""
from __future__ import annotations

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.geometry import Point, box

from data import config
from data.ssb_grid import CRS, load_grid


def internal_zones() -> gpd.GeoDataFrame:
    p = config.model_params()["zones"]
    g = load_grid().copy()
    g["act"] = g["pop"] + g["emp"]
    big, small = p["size_m"], p["split_size_m"]

    g["kx"], g["ky"] = (g.x // big) * big, (g.y // big) * big
    act_km = g.groupby(["kx", "ky"])["act"].transform("sum")
    split = act_km > p["split_threshold"]
    size = np.where(split, small, big)
    g["zx"], g["zy"], g["zsize"] = (g.x // size) * size, (g.y // size) * size, size

    def agg(df):
        w = df["act"].to_numpy()
        cx, cy = df.x.to_numpy() + 125, df.y.to_numpy() + 125
        if w.sum() > 0:
            cx, cy = np.average(cx, weights=w), np.average(cy, weights=w)
        else:
            cx, cy = cx.mean(), cy.mean()
        return pd.Series({"pop": df["pop"].sum(), "emp": df["emp"].sum(), "cx": cx, "cy": cy})

    z = g.groupby(["zx", "zy", "zsize"]).apply(agg, include_groups=False).reset_index()
    z["act"] = z["pop"] + z["emp"]

    # Slå små soner sammen med nærmeste store
    keep = z[z.act >= p["min_activity"]].reset_index(drop=True)
    drop = z[z.act < p["min_activity"]]
    for r in drop.itertuples():
        j = ((keep.cx - r.cx) ** 2 + (keep.cy - r.cy) ** 2).idxmin()
        keep.loc[j, ["pop", "emp"]] += [r.pop, r.emp]
    keep["act"] = keep["pop"] + keep["emp"]

    keep = gpd.GeoDataFrame(
        keep, geometry=[box(x, y, x + s, y + s) for x, y, s in zip(keep.zx, keep.zy, keep.zsize)], crs=CRS
    )
    keep["zone_id"] = np.arange(1, len(keep) + 1)
    keep["kind"] = "intern"
    keep["name"] = keep["zone_id"].map(lambda i: f"Sone {i}")
    return keep[["zone_id", "kind", "name", "pop", "emp", "cx", "cy", "zsize", "geometry"]]


def _side(lon, lat, bbox) -> str:
    w, s, e, n = bbox
    d = {"V": abs(lon - w) / (e - w), "Ø": abs(lon - e) / (e - w), "S": abs(lat - s) / (n - s), "N": abs(lat - n) / (n - s)}
    return min(d, key=d.get)


def external_zones(links: gpd.GeoDataFrame, nodes: gpd.GeoDataFrame, first_id: int) -> gpd.GeoDataFrame:
    p = config.model_params()["external_zones"]
    rc = config.road_classes()["road_classes"]
    w, s, e, n = config.bbox()
    inside = (nodes.x >= w) & (nodes.x <= e) & (nodes.y >= s) & (nodes.y <= n)
    out_nodes = set(nodes.loc[~inside, "osmid"])

    cand = links[links.road_class.isin(p["classes"]) & (links.u.isin(out_nodes) | links.v.isin(out_nodes))]
    rows = []
    for l in cand.itertuples():
        for nd in (l.u, l.v):
            if nd in out_nodes:
                rows.append({"node": nd, "road_class": l.road_class, "ref": l.ref, "name": l.name})
    c = pd.DataFrame(rows)
    if c.empty:
        return gpd.GeoDataFrame(columns=["zone_id", "kind", "name", "geometry"], crs=CRS)
    # Viktigste klasse per node
    c["rank"] = c.road_class.map(lambda k: rc[k]["rank"])
    c = c.sort_values("rank", ascending=False).drop_duplicates("node")
    c = c.merge(nodes[["osmid", "x", "y"]], left_on="node", right_on="osmid")
    pts = gpd.GeoSeries([Point(x, y) for x, y in zip(c.x, c.y)], crs="EPSG:4326").to_crs(CRS)
    c["px"], c["py"] = pts.x.to_numpy(), pts.y.to_numpy()
    c["label"] = c.ref.fillna(c.name).fillna("ukjent vei")

    # Klyngedeling: samme vei-label og innenfor cluster_distance_m
    c["cluster"] = -1
    k = 0
    for i in c.index:
        if c.at[i, "cluster"] >= 0:
            continue
        same = (c.label == c.at[i, "label"]) & (c.cluster < 0)
        near = np.hypot(c.px - c.at[i, "px"], c.py - c.at[i, "py"]) < p["cluster_distance_m"]
        c.loc[same & near, "cluster"] = k
        k += 1

    out = []
    for cid, grp in c.groupby("cluster"):
        top = grp.iloc[0]
        lon, lat = grp.x.mean(), grp.y.mean()
        label = str(top.label).split(" / ")[0]
        out.append(
            {
                "kind": "ekstern",
                "name": f"{label} ({_side(lon, lat, (w, s, e, n))})",
                "road_class": top.road_class,
                "volume_vph": p["volume_vph"].get(top.road_class, 0),
                "nodes": ",".join(str(int(v)) for v in grp.node),
                "cx": grp.px.mean(), "cy": grp.py.mean(),
                "pop": 0.0, "emp": 0.0,
                "geometry": Point(grp.px.mean(), grp.py.mean()),
            }
        )
    ext = gpd.GeoDataFrame(out, geometry="geometry", crs=CRS)
    ext.insert(0, "zone_id", np.arange(first_id, first_id + len(ext)))
    return ext


def build_zones(links, nodes) -> gpd.GeoDataFrame:
    zi = internal_zones()
    ze = external_zones(links, nodes, first_id=int(zi.zone_id.max()) + 1)
    z = pd.concat([zi, ze], ignore_index=True)
    return gpd.GeoDataFrame(z, geometry="geometry", crs=CRS)
