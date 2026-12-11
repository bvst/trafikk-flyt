"""Nettverk for trafikkfordeling: veilenker + sonekoblinger (connectors).

Hver sone får to egne noder:
  - en opprinnelsesnode med bare utgående koblinger
  - en destinasjonsnode med bare inngående koblinger
Da kan ingen rute gå gjennom et sonesenter.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import geopandas as gpd
import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

from data import config
from data.ssb_grid import CRS


@dataclass
class Network:
    n_nodes: int
    a: np.ndarray          # fra-node (indeks)
    b: np.ndarray          # til-node (indeks)
    t0: np.ndarray         # fri-flyt-tid (min)
    cap: np.ndarray        # kapasitet (kjt/t); inf for koblinger
    length_m: np.ndarray
    link_id: np.ndarray    # OSM-lenke-ID, -1 for koblinger
    is_connector: np.ndarray
    origin_node: dict      # zone_id -> nodeindeks
    dest_node: dict
    node_ids: np.ndarray   # osmid for nodeindeks < antall veinoder
    zone_ids: list = field(default_factory=list)
    preload: np.ndarray | None = None   # fast last (pcu/t) per lenke, f.eks. busser
    bus_vph: np.ndarray | None = None   # busser per time per lenke (kjøretøy, til tellinger)

    def pre(self) -> np.ndarray | float:
        return 0.0 if self.preload is None else self.preload

    def copy_with(self, **kw) -> "Network":
        d = dict(self.__dict__)
        d.update(kw)
        return Network(**d)


def build_network(links: gpd.GeoDataFrame, nodes: gpd.GeoDataFrame, zones: gpd.GeoDataFrame) -> Network:
    p = config.model_params()["zones"]
    osmids = nodes["osmid"].to_numpy()
    idx = {o: i for i, o in enumerate(osmids)}
    a = links.u.map(idx).to_numpy()
    b = links.v.map(idx).to_numpy()

    # Nodekoordinater i UTM for koblinger
    npts = gpd.GeoSeries(gpd.points_from_xy(nodes.x, nodes.y), crs="EPSG:4326").to_crs(CRS)
    nxy = np.c_[npts.x, npts.y]

    # Noder som kan få sonekobling: ikke motorvei/trunk, og ikke rene ramper
    bad = set(links.loc[links.road_class.isin(p["no_connect_classes"]), "u"]) | set(
        links.loc[links.road_class.isin(p["no_connect_classes"]), "v"])
    ok_nodes = np.array([i for i, o in enumerate(osmids) if o not in bad])
    tree = cKDTree(nxy[ok_nodes])

    n_road = len(osmids)
    nxt = n_road
    ca, cb, ct, cl = [], [], [], []
    onode, dnode = {}, {}
    v = p["connector_speed_kmh"] / 3.6 * 60  # m/min
    for z in zones.itertuples():
        o, d = nxt, nxt + 1
        nxt += 2
        onode[z.zone_id], dnode[z.zone_id] = o, d
        if z.kind == "ekstern":
            targets = [idx[int(s)] for s in str(z.nodes).split(",") if int(s) in idx]
            dist = [0.0] * len(targets)
        else:
            k = min(p["connectors_per_zone"], len(ok_nodes))
            dd, ii = tree.query([z.cx, z.cy], k=k)
            targets = list(ok_nodes[np.atleast_1d(ii)])
            dist = list(np.atleast_1d(dd))
        for tnode, dm in zip(targets, dist):
            dm = max(dm, 50.0)
            ca += [o, tnode]; cb += [tnode, d]
            ct += [dm / v] * 2; cl += [dm] * 2

    nc = len(ca)
    return Network(
        n_nodes=nxt,
        a=np.r_[a, ca].astype(np.int64),
        b=np.r_[b, cb].astype(np.int64),
        t0=np.r_[links.t0_min.to_numpy(), ct],
        cap=np.r_[links.capacity_vph.to_numpy(dtype=float), np.full(nc, np.inf)],
        length_m=np.r_[links.length_m.to_numpy(), cl],
        link_id=np.r_[links.link_id.to_numpy(), np.full(nc, -1)],
        is_connector=np.r_[np.zeros(len(links), bool), np.ones(nc, bool)],
        origin_node=onode, dest_node=dnode,
        node_ids=osmids, zone_ids=list(zones.zone_id),
    )
