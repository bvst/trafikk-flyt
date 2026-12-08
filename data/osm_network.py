"""Nedlasting og bearbeiding av veinettet fra OpenStreetMap.

Kjør:  python -m data.osm_network          (bruker cache)
       python -m data.osm_network --force  (laster ned på nytt)

Resultat (i cache/network/):
  raw_drive.graphml   – rå OSMnx-graf, slik den ble lastet ned
  rivers.gpkg         – elvelinjer (Nitelva, Glomma, ...)
  links.gpkg          – bearbeidede, rettede lenker med kapasitet og fri-flyt-tid
  nodes.gpkg          – noder

Hver lenke har kildekolonner (lanes_src, speed_src) som sier om verdien kommer
fra OSM ("osm") eller er en standardverdi fra config ("default").
"""
from __future__ import annotations

import argparse
import logging
import math
import re

import geopandas as gpd
import networkx as nx
import osmnx as ox
import pandas as pd

from . import config, osm_source

log = logging.getLogger(__name__)

NETWORK_DIR = "network"


# --------------------------------------------------------------------------- #
# Nedlasting (med cache)
# --------------------------------------------------------------------------- #
def _configure_osmnx() -> None:
    s = config.settings()
    ox.settings.log_console = False
    extra = s["osm"].get("extra_way_tags", [])
    ox.settings.useful_tags_way = list(dict.fromkeys(list(ox.settings.useful_tags_way) + extra))


def download_graph(force: bool = False) -> nx.MultiDiGraph:
    path = config.cache_dir(NETWORK_DIR) / "raw_drive.graphml"
    if path.exists() and not force:
        log.info("Leser veinett fra cache: %s", path)
        return ox.load_graphml(path)
    _configure_osmnx()
    xml, _ = osm_source.build_filtered_xml(force=force)
    log.info("Bygger graf fra %s ...", xml)
    G = ox.graph_from_xml(xml, simplify=False, retain_all=True)
    # Samme behandling som graph_from_bbox: kutt mot bbox, største komponent, forenkle.
    G = ox.truncate.truncate_graph_bbox(G, config.bbox(), truncate_by_edge=True)
    G = ox.truncate.largest_component(G, strongly=False)
    G = ox.simplify_graph(G)
    nx.set_node_attributes(G, ox.stats.count_streets_per_node(G), "street_count")
    ox.save_graphml(G, path)
    log.info("Lagret %d noder / %d lenker til %s", len(G.nodes), len(G.edges), path)
    return G


def download_rivers(force: bool = False) -> gpd.GeoDataFrame:
    _, path = osm_source.build_filtered_xml(force=force)
    return gpd.read_file(path)


# --------------------------------------------------------------------------- #
# Parsing av OSM-tagger
# --------------------------------------------------------------------------- #
def _vals(x) -> list[str]:
    """OSMnx kan gi str, liste (etter forenkling) eller NaN."""
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return []
    if isinstance(x, (list, tuple)):
        out = []
        for v in x:
            out += _vals(v)
        return out
    return [p.strip() for p in str(x).split(";") if p.strip()]


_SPEED_ALIASES = {"no:urban": 50.0, "no:rural": 80.0, "no:motorway": 110.0, "walk": 7.0}


def _parse_speed(x) -> float | None:
    speeds = []
    for v in _vals(x):
        lv = v.lower()
        if lv in _SPEED_ALIASES:
            speeds.append(_SPEED_ALIASES[lv])
            continue
        m = re.match(r"^(\d+(?:\.\d+)?)\s*(mph)?$", lv)
        if m:
            s = float(m.group(1))
            speeds.append(s * 1.609 if m.group(2) else s)
    # Sammenslåtte lenker kan ha flere fartsgrenser: bruk snittet.
    return sum(speeds) / len(speeds) if speeds else None


def _parse_number(x, agg=min) -> float | None:
    nums = []
    for v in _vals(x):
        try:
            nums.append(float(v))
        except ValueError:
            pass
    return agg(nums) if nums else None


def _truthy(x) -> bool:
    return any(v.lower() in ("yes", "true", "1", "viaduct") for v in _vals(x))


def _main_class(hw, rc: dict) -> str:
    classes = [c for c in _vals(hw) if c in rc["road_classes"]]
    if not classes:
        return rc["fallback_class"]
    return max(classes, key=lambda c: rc["road_classes"][c]["rank"])


# --------------------------------------------------------------------------- #
# Bearbeiding: klasse, felt, fart, kapasitet
# --------------------------------------------------------------------------- #
def build_links(G: nx.MultiDiGraph, rivers: gpd.GeoDataFrame | None = None) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    rc = config.road_classes()
    nodes, edges = ox.graph_to_gdfs(G)
    edges = edges.reset_index()

    rows = []
    for e in edges.itertuples(index=False):
        d = e._asdict()
        cls = _main_class(d.get("highway"), rc)
        p = rc["road_classes"][cls]
        oneway = bool(d.get("oneway")) if not isinstance(d.get("oneway"), list) else any(d.get("oneway"))
        rev = d.get("reversed")
        rev = any(rev) if isinstance(rev, list) else bool(rev)

        # --- felt per retning ---
        lanes_dir, lanes_src = None, "default"
        directional = d.get("lanes:backward") if rev else d.get("lanes:forward")
        if _parse_number(directional) is not None:
            lanes_dir, lanes_src = _parse_number(directional), "osm"
        elif _parse_number(d.get("lanes")) is not None:
            total = _parse_number(d.get("lanes"))
            lanes_dir = total if oneway else max(1.0, total / 2)
            lanes_src = "osm"
        else:
            lanes_dir = float(p["default_lanes"])
            # Toveis veier med standard 2 felt per retning finnes ikke på lavere
            # klasser; ett felt er riktig default der. For motorvei/trunk er
            # default_lanes allerede per retning.

        # --- fartsgrense ---
        directional_speed = d.get("maxspeed:backward") if rev else d.get("maxspeed:forward")
        speed = _parse_speed(directional_speed) or _parse_speed(d.get("maxspeed"))
        speed_src = "osm" if speed else "default"
        if not speed:
            speed = float(p["default_speed"])

        # --- kapasitet og fri-flyt-tid ---
        cap = p["capacity_per_lane"] * lanes_dir
        if "roundabout" in _vals(d.get("junction")):
            cap *= rc.get("roundabout_capacity_factor", 1.0)
        ff_speed = speed * p["free_flow_factor"]
        length = float(d["length"])
        t0_min = length / 1000.0 / ff_speed * 60.0

        name = _vals(d.get("name"))
        ref = _vals(d.get("ref"))
        rows.append(
            dict(
                u=d["u"], v=d["v"], key=d["key"],
                road_class=cls,
                name=" / ".join(dict.fromkeys(name)) or None,
                ref=" / ".join(dict.fromkeys(ref)) or None,
                oneway=oneway,
                length_m=round(length, 1),
                lanes=lanes_dir, lanes_src=lanes_src,
                speed_kmh=round(speed, 1), speed_src=speed_src,
                free_flow_kmh=round(ff_speed, 1),
                capacity_vph=round(cap),
                t0_min=t0_min,
                bridge=_truthy(d.get("bridge")),
                tunnel=_truthy(d.get("tunnel")),
                geometry=e.geometry,
            )
        )
    links = gpd.GeoDataFrame(rows, geometry="geometry", crs=edges.crs)
    links.insert(0, "link_id", range(len(links)))

    # --- kryssinger av hovedelvene ---
    links["river_crossing"] = None
    if rivers is not None and len(rivers):
        for name, grp in rivers.groupby("name"):
            geom = grp.geometry.union_all()
            hit = links.geometry.intersects(geom) & ~links["tunnel"]
            links.loc[hit & links["river_crossing"].isna(), "river_crossing"] = name

    nodes = nodes.reset_index()[["osmid", "x", "y", "street_count", "geometry"]]
    return links, nodes


def load_network(force: bool = False) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """Returnerer (links, nodes). Leser fra cache hvis mulig."""
    d = config.cache_dir(NETWORK_DIR)
    lp, np_ = d / "links.gpkg", d / "nodes.gpkg"
    if lp.exists() and np_.exists() and not force:
        return gpd.read_file(lp), gpd.read_file(np_)
    G = download_graph(force=force)
    try:
        rivers = download_rivers(force=force)
    except Exception as exc:  # elvene er kun til markering, ikke kritisk
        log.warning("Klarte ikke hente elver: %s", exc)
        rivers = None
    links, nodes = build_links(G, rivers)
    links.to_file(lp, driver="GPKG")
    nodes.to_file(np_, driver="GPKG")
    return links, nodes


def summarize(links: gpd.GeoDataFrame) -> pd.DataFrame:
    g = links.groupby("road_class")
    out = pd.DataFrame(
        {
            "lenker": g.size(),
            "km": (g["length_m"].sum() / 1000).round(1),
            "felt_fra_OSM_%": (g["lanes_src"].apply(lambda s: (s == "osm").mean() * 100)).round(0),
            "fart_fra_OSM_%": (g["speed_src"].apply(lambda s: (s == "osm").mean() * 100)).round(0),
        }
    )
    rank = {k: v["rank"] for k, v in config.road_classes()["road_classes"].items()}
    return out.sort_index(key=lambda i: i.map(rank), ascending=False)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--force", action="store_true", help="last ned og bearbeid på nytt")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    links, nodes = load_network(force=args.force)
    print(f"\n{len(nodes)} noder, {len(links)} rettede lenker, {links.length_m.sum()/1000:.0f} km (sum begge retninger)\n")
    print(summarize(links).to_string())
    cross = links[links.river_crossing.notna()]
    print(f"\nElvekryssinger ({len(cross)} rettede lenker):")
    print(
        cross.groupby(["river_crossing", "name", "ref"], dropna=False)
        .agg(lenker=("link_id", "size"), kapasitet=("capacity_vph", "max"), felt=("lanes", "max"))
        .to_string()
    )


if __name__ == "__main__":
    main()
