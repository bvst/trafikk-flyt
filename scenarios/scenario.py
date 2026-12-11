"""Scenarioer: en liste med endringer i veinettet.

Eksempel (YAML):

    name: Steng Lillestrømbrua
    description: Lillestrømbrua (Rv 159/Fv 120) stengt i begge retninger.
    changes:
      - action: close                 # close | capacity | speed
        select: {name_contains: Lillestrømbrua}
      - action: capacity
        links: [126, 3215]            # lenke-id-er direkte
        factor: 0.5
      - action: speed
        select: {area: [59.950, 59.962, 11.035, 11.062], road_class: [secondary, tertiary, residential]}
        speed_kmh: 30

Utvalg (select), alle kriterier må stemme:
  name_contains   del av veinavn (store/små bokstaver ignoreres)
  ref             vegnummer, f.eks. "159" eller "E 6"
  river_crossing  Nitelva | Glomma | Leira
  road_class      liste med veiklasser
  area            [lat_min, lat_max, lon_min, lon_max] (lenkens midtpunkt)
  direction       east | west | north | south: kjøreretning (fra start- til sluttnode),
                  for å stenge én retning; bruk da both_directions: false
  lanes           antall felt (tall eller liste), f.eks. 1 for å treffe tofeltsstrekninger
both_directions (standard true): ta med lenken i motsatt retning også.

Kollektivtiltak:
  - action: bus_lane        # kollektivfelt: bussen kjører i fri flyt
    select: {...}
    take_lane: true         # true: bilene mister ett felt (ett felt: stengt for bil)
                            # false: nytt felt bygges, bilene beholder kapasiteten
  - action: transit_only    # kollektivgate: stengt for bil, åpen for buss
    links: [1406, 1411]
  - action: frequency       # avganger x factor for linjene
    lines: ["100", "110"]
    factor: 2.0
  - action: fare            # billettpris x factor (alle reiser)
    factor: 0.5
  - action: parking         # parkeringsavgift (kr) for bilturer som ender i området
    select: {area: [59.950, 59.960, 11.040, 11.055]}
    nok: 50
"""
from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from pathlib import Path

import geopandas as gpd
import numpy as np
import yaml

from model.network import Network

ACTIONS = {"close", "capacity", "speed", "bus_lane", "transit_only", "frequency", "fare", "parking"}
LINK_ACTIONS = {"close", "capacity", "speed", "bus_lane", "transit_only"}
# akse (0 = lon/x, 1 = lat/y) og fortegn for hver kjøreretning
DIRECTIONS = {"east": (0, 1), "west": (0, -1), "north": (1, 1), "south": (1, -1)}


@dataclass
class Change:
    action: str
    links: list[int] = field(default_factory=list)
    select: dict = field(default_factory=dict)
    factor: float = 1.0
    speed_kmh: float | None = None
    both_directions: bool = True
    lines: list[str] = field(default_factory=list)
    nok: float = 0.0
    take_lane: bool = True     # bus_lane: true = tar et felt fra bilene, false = nytt felt
    zones: list[int] = field(default_factory=list)   # parking: soneindekser (alternativ til select)

    def __post_init__(self):
        if self.action not in ACTIONS:
            raise ValueError(f"Ukjent action '{self.action}', bruk {sorted(ACTIONS)}")
        if self.action == "speed" and not self.speed_kmh:
            raise ValueError("action: speed krever speed_kmh")
        if self.action == "frequency" and not self.lines:
            raise ValueError("action: frequency krever lines")
        self.lines = [str(x) for x in self.lines]


@dataclass
class Scenario:
    name: str
    description: str = ""
    changes: list[Change] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict) -> "Scenario":
        return cls(name=d["name"], description=d.get("description", ""),
                   changes=[Change(**c) for c in d.get("changes", [])])

    @classmethod
    def load(cls, path: str | Path) -> "Scenario":
        with open(path, encoding="utf-8") as f:
            return cls.from_dict(yaml.safe_load(f))

    @property
    def slug(self) -> str:
        import re
        s = self.name.lower()
        for a, b in (("æ", "ae"), ("ø", "o"), ("å", "a")):
            s = s.replace(a, b)
        return re.sub(r"[^a-z0-9]+", "_", s).strip("_")


def select_links(links: gpd.GeoDataFrame, change: Change) -> list[int]:
    ids = set(int(i) for i in change.links)
    sel = change.select or {}
    if sel:
        m = np.ones(len(links), bool)
        if "name_contains" in sel:
            m &= links["name"].fillna("").str.lower().str.contains(str(sel["name_contains"]).lower(), regex=False).to_numpy()
        if "ref" in sel:
            m &= links["ref"].fillna("").str.split(" / ").map(lambda r: str(sel["ref"]) in r).to_numpy()
        if "river_crossing" in sel:
            m &= (links["river_crossing"] == sel["river_crossing"]).to_numpy()
        if "road_class" in sel:
            rc = sel["road_class"]
            m &= links["road_class"].isin(rc if isinstance(rc, list) else [rc]).to_numpy()
        if "area" in sel:
            la0, la1, lo0, lo1 = sel["area"]
            with warnings.catch_warnings():  # midtpunkt i grader er godt nok her
                warnings.simplefilter("ignore", UserWarning)
                c = links.geometry.interpolate(0.5, normalized=True)
            m &= ((c.y >= la0) & (c.y <= la1) & (c.x >= lo0) & (c.x <= lo1)).to_numpy()
        if "lanes" in sel:
            ln = sel["lanes"]
            m &= links["lanes"].isin(ln if isinstance(ln, list) else [ln]).to_numpy()
        if "direction" in sel:
            d = str(sel["direction"]).lower()
            if d not in DIRECTIONS:
                raise ValueError(f"direction må være en av {sorted(DIRECTIONS)}")
            ax, sign = DIRECTIONS[d]
            start = links.geometry.map(lambda g: g.coords[0][ax])
            end = links.geometry.map(lambda g: g.coords[-1][ax])
            m &= (sign * (end - start) > 0).to_numpy()
        ids |= set(links.link_id[m].astype(int))
    if change.both_directions and ids:
        pairs = {(int(u), int(v)) for u, v in links.loc[links.link_id.isin(ids), ["u", "v"]].to_numpy()}
        rev = links[[(int(v), int(u)) in pairs for u, v in zip(links.u, links.v)]]
        ids |= set(rev.link_id.astype(int))
    return sorted(ids)


def apply(net: Network, links: gpd.GeoDataFrame, scen: Scenario) -> tuple[Network, dict[str, list[int]]]:
    """Returnerer nytt nettverk og hvilke lenker som ble endret per handling."""
    t0, cap = net.t0.copy(), net.cap.copy()
    keep = np.ones(len(net.a), bool)
    touched: dict[str, list[int]] = {k: [] for k in sorted(LINK_ACTIONS)}
    pos = {int(l): i for i, l in enumerate(net.link_id) if l >= 0}
    ff = (links.free_flow_kmh / links.speed_kmh).to_numpy()
    lanes = links.lanes.fillna(1).to_numpy()
    for ch in scen.changes:
        if ch.action not in LINK_ACTIONS:
            continue
        ids = select_links(links, ch)
        if not ids:
            raise ValueError(f"Scenario '{scen.name}': ingen lenker passer til {ch}")
        idx = np.array([pos[i] for i in ids if i in pos])
        touched[ch.action] += ids
        if ch.action == "close":
            keep[idx] = False
        elif ch.action == "capacity":
            cap[idx] *= ch.factor
        elif ch.action == "speed":
            t0[idx] = net.length_m[idx] / 1000 / (ch.speed_kmh * ff[idx]) * 60
        elif ch.action == "bus_lane" and ch.take_lane:
            # Bilene mister ett felt; har lenken bare ett felt, blir den stengt for bil
            ln = lanes[idx]
            one = ln <= 1
            keep[idx[one]] = False
            cap[idx[~one]] *= (ln[~one] - 1) / ln[~one]
        elif ch.action == "transit_only":
            keep[idx] = False
    pre = net.preload[keep] if net.preload is not None else None
    bus = net.bus_vph[keep] if net.bus_vph is not None else None
    new = net.copy_with(a=net.a[keep], b=net.b[keep], t0=t0[keep], cap=cap[keep], length_m=net.length_m[keep],
                        link_id=net.link_id[keep], is_connector=net.is_connector[keep], preload=pre, bus_vph=bus)
    return new, touched


def zones_in_area(zones: gpd.GeoDataFrame, area) -> np.ndarray:
    """Bool per sone (rekkefølge som zones): sonesenter innenfor [lat_min, lat_max, lon_min, lon_max]."""
    from data.ssb_grid import CRS
    la0, la1, lo0, lo1 = area
    p = gpd.GeoSeries(gpd.points_from_xy(zones["cx"], zones["cy"]), crs=CRS).to_crs("EPSG:4326")
    return ((p.y >= la0) & (p.y <= la1) & (p.x >= lo0) & (p.x <= lo1)).to_numpy() & (zones.kind == "intern").to_numpy()


def apply_transit(tm, net_s: Network, links: gpd.GeoDataFrame, zones: gpd.GeoDataFrame, scen: Scenario,
                  touched: dict) -> tuple[Network, "object"]:
    """Kollektivdelen av et scenario. Returnerer nettverk med ny busslast og TransitScenario."""
    from model.transit import _path_links, _road_graph, bus_vph
    from data import config
    ts = tm.base_scenario()
    L = len(links)
    trips = ts.trips_h.copy()
    pats = tm.patterns["patterns"]
    for ch in scen.changes:
        if ch.action == "frequency":
            hit = [i for i, q in enumerate(pats) if q["line"] in ch.lines]
            if not hit:
                raise ValueError(f"Scenario '{scen.name}': fant ingen linjer {ch.lines}")
            trips[hit] *= ch.factor
        elif ch.action == "fare":
            ts.fare_factor *= ch.factor
        elif ch.action == "parking":
            if ts.parking is None:
                ts.parking = np.zeros(len(zones))
            if ch.zones:
                m = np.zeros(len(zones), bool)
                m[np.asarray(ch.zones, int)] = True
            elif "area" in (ch.select or {}):
                m = zones_in_area(zones, ch.select["area"])
            else:
                m = (zones.kind == "intern").to_numpy()
            ts.parking[m] += ch.nok
    ts.trips_h = trips
    free = np.zeros(L, bool)
    free[touched.get("bus_lane", [])] = True
    free[touched.get("transit_only", [])] = True
    ts.free = free

    # Busser som kjører over stengte lenker, legges om (raskeste vei i fri flyt)
    closed = set(touched.get("close", []))
    segs = [list(s) if s else s for s in tm.seg_links]
    if closed:
        alive = np.ones(L, bool)
        alive[list(closed)] = False
        full = tm.road_net
        cost = np.where(alive, full.t0[:L], 1e9)
        g, pair_link, n = _road_graph(full, cost, L)
        from scipy.sparse.csgraph import dijkstra
        for i, ss in enumerate(segs):
            if not ss:
                continue
            for k, s in enumerate(ss):
                if s and closed.intersection(s):
                    a0, b0 = int(full.a[s[0]]), int(full.b[s[-1]])
                    d, pr = dijkstra(g, directed=True, indices=a0, return_predecessors=True)
                    pl = _path_links(pr, a0, b0, pair_link, n) if d[b0] < 1e8 else None
                    ss[k] = pl
                    (ts.rerouted if pl is not None else ts.lost).append((i, k))
    ts.seg_links = segs
    pcu = config.transit_params()["bus"]["pcu"]
    bv = bus_vph(tm.patterns, segs, L, trips)
    bv[free] = 0.0   # bussen har eget felt
    pre = np.zeros(len(net_s.a)); bus = np.zeros(len(net_s.a))
    m = net_s.link_id >= 0
    pre[m] = bv[net_s.link_id[m]] * pcu
    bus[m] = bv[net_s.link_id[m]]
    return net_s.copy_with(preload=pre, bus_vph=bus), ts
