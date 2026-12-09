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
"""
from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from pathlib import Path

import geopandas as gpd
import numpy as np
import yaml

from model.network import Network

ACTIONS = {"close", "capacity", "speed"}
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

    def __post_init__(self):
        if self.action not in ACTIONS:
            raise ValueError(f"Ukjent action '{self.action}', bruk {sorted(ACTIONS)}")
        if self.action == "speed" and not self.speed_kmh:
            raise ValueError("action: speed krever speed_kmh")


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
    touched: dict[str, list[int]] = {"close": [], "capacity": [], "speed": []}
    pos = {int(l): i for i, l in enumerate(net.link_id) if l >= 0}
    ff = (links.free_flow_kmh / links.speed_kmh).to_numpy()
    for ch in scen.changes:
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
    new = net.copy_with(a=net.a[keep], b=net.b[keep], t0=t0[keep], cap=cap[keep], length_m=net.length_m[keep],
                        link_id=net.link_id[keep], is_connector=net.is_connector[keep])
    return new, touched
