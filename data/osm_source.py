"""Henter rå OSM-data for modellområdet uten Overpass.

Kilder (se config/settings.yaml -> osm.sources):
  1. BBBike-utdrag for Oslo (.osm.pbf, ferdig fil, dekker lon 10.40–11.10).
  2. Det offisielle OSM-API-et (api.openstreetmap.org) for den delen av
     området som ligger utenfor BBBike-utdraget (Fetsund-stripen). Hentes i små
     fliser, kun én gang, og caches.

Fra disse lages én filtrert OSM-XML-fil (kun kjørbare veier + navngitte elver
innenfor bbox) som OSMnx leser med graph_from_xml.

Alle filer lagres i cache/osm_raw/ og hentes ikke på nytt hvis de finnes.
"""
from __future__ import annotations

import logging
import re
import time
import xml.sax.saxutils as su
from pathlib import Path

import geopandas as gpd
import osmium
import requests
from osmnx import _overpass
from shapely.geometry import LineString

from . import config

log = logging.getLogger(__name__)

USER_AGENT = "trafikk-flyt-model/0.1 (research traffic model)"
RAW_DIR = "osm_raw"


# --------------------------------------------------------------------------- #
# Nedlasting
# --------------------------------------------------------------------------- #
def _download(url: str, path: Path, retries: int = 5) -> Path:
    if path.exists() and path.stat().st_size > 0:
        log.info("Bruker cache: %s", path.name)
        return path
    log.info("Laster ned %s", url)
    tmp = path.with_suffix(path.suffix + ".part")
    for attempt in range(retries):
        with requests.get(url, stream=True, timeout=300, headers={"User-Agent": USER_AGENT}) as r:
            if r.status_code in (429, 509, 503) and attempt < retries - 1:
                wait = int(r.headers.get("Retry-After", 0) or 0) or 60 * (attempt + 1)
                log.warning("HTTP %s – venter %d s før nytt forsøk", r.status_code, wait)
                time.sleep(wait)
                continue
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
        tmp.rename(path)
        return path
    raise RuntimeError(f"Klarte ikke laste ned {url}")


def _api_tiles(west, south, east, north, nx_=2, ny=2):
    dx, dy = (east - west) / nx_, (north - south) / ny
    for i in range(nx_):
        for j in range(ny):
            yield (west + i * dx, south + j * dy, west + (i + 1) * dx, south + (j + 1) * dy)


def fetch_sources(force: bool = False) -> list[Path]:
    """Last ned alle kildefiler. Returnerer listen over lokale filer."""
    s = config.settings()["osm"]["sources"]
    raw = config.cache_dir(RAW_DIR)
    files = []

    b = s["bbbike"]
    p = raw / Path(b["url"]).name
    if force and p.exists():
        p.unlink()
    files.append(_download(b["url"], p))

    # Område utenfor BBBike-utdraget hentes fra OSM-API-et.
    w, so, e, n = config.bbox()
    api = s["osm_api"]
    if e > b["east"]:
        for k, (tw, ts, te, tn) in enumerate(_api_tiles(b["east"], so, e, n, *api["tiles"])):
            tp = raw / f"osmapi_{tw:.4f}_{ts:.4f}_{te:.4f}_{tn:.4f}.osm"
            if force and tp.exists():
                tp.unlink()
            if not tp.exists():
                time.sleep(api.get("pause_s", 2))  # vær snill mot API-et
            files.append(_download(f"{api['url']}/map?bbox={tw},{ts},{te},{tn}", tp))
    return files


# --------------------------------------------------------------------------- #
# Filtrering til kjørbart veinett (samme filter som OSMnx network_type="drive")
# --------------------------------------------------------------------------- #
def _drive_rules(network_type: str) -> list[tuple[str, str, re.Pattern | None]]:
    """Gjør OSMnx' Overpass-filter om til regler: (tag, op, regex)."""
    qf = _overpass._get_network_filter(network_type)
    rules = []
    for tag, op, val in re.findall(r'\["([^"]+)"(?:(!~|~|=)"([^"]*)")?\]', qf):
        rules.append((tag, op, re.compile(val) if op else None))
    return rules


def _passes(tags, rules) -> bool:
    for tag, op, rx in rules:
        v = tags.get(tag)
        if op == "":
            if v is None:
                return False
        elif op == "!~":
            if v is not None and rx.search(v):
                return False
        elif op in ("~", "="):
            if v is None or not rx.search(v):
                return False
    return True


def _river_name(name: str | None, rivers) -> str | None:
    """Returner konfigurert elvenavn hvis OSM-navnet inneholder det."""
    for r in rivers:
        if name and r.lower() in name.lower():
            return r
    return None


class _RiverRelations(osmium.SimpleHandler):
    """Elver er ofte lagret som waterway-relasjoner (f.eks. 'Hakadalselva/Nitelva')."""

    def __init__(self, rivers):
        super().__init__()
        self.rivers = rivers
        self.members: dict[int, str] = {}

    def relation(self, r):
        tags = {t.k: t.v for t in r.tags}
        if tags.get("type") != "waterway":
            return
        rn = _river_name(tags.get("name"), self.rivers)
        if rn:
            for m in r.members:
                if m.type == "w":
                    self.members.setdefault(m.ref, rn)


class _Collector(osmium.SimpleHandler):
    def __init__(self, rules, rivers, river_members):
        super().__init__()
        self.rules, self.rivers, self.river_members = rules, rivers, river_members
        self.ways: dict[int, tuple[list[int], dict]] = {}

    def way(self, w):
        tags = {t.k: t.v for t in w.tags}
        keep = "highway" in tags and _passes(tags, self.rules)
        if not keep and tags.get("waterway") in ("river", "stream", "canal"):
            rn = self.river_members.get(w.id) or _river_name(tags.get("name"), self.rivers)
            if rn:
                tags = {"waterway": "river", "name": rn}
                keep = True
        if not keep:
            return
        refs = [n.ref for n in w.nodes]
        # Samme vei kan finnes i flere kilder; behold den mest komplette.
        if w.id not in self.ways or len(refs) > len(self.ways[w.id][0]):
            self.ways[w.id] = (refs, tags)


class _NodeCollector(osmium.SimpleHandler):
    def __init__(self, wanted: set[int]):
        super().__init__()
        self.wanted = wanted
        self.nodes: dict[int, tuple[float, float]] = {}

    def node(self, n):
        if n.id in self.wanted and n.location.valid():
            self.nodes[n.id] = (n.location.lat, n.location.lon)


def build_filtered_xml(force: bool = False) -> tuple[Path, Path]:
    """Lag cache/osm_raw/filtered_drive.osm (veier) og rivers.gpkg (elver)."""
    out = config.cache_dir(RAW_DIR) / "filtered_drive.osm"
    rivers_path = config.cache_dir(RAW_DIR) / "rivers.gpkg"
    if out.exists() and rivers_path.exists() and not force:
        return out, rivers_path
    files = fetch_sources(force=force)
    s = config.settings()
    rules = _drive_rules(s["osm"]["network_type"])

    rr = _RiverRelations(s["osm"]["rivers"])
    for f in files:
        rr.apply_file(str(f))
    wc = _Collector(rules, s["osm"]["rivers"], rr.members)
    for f in files:
        wc.apply_file(str(f))
    wanted = {n for refs, _ in wc.ways.values() for n in refs}
    nc = _NodeCollector(wanted)
    for f in files:
        nc.apply_file(str(f))

    # Behold veier som har minst én node innenfor bbox (OSMnx trunkerer etterpå).
    w, so, e, n = config.bbox()

    def inside(nid):
        lat, lon = nc.nodes.get(nid, (None, None))
        return lat is not None and so <= lat <= n and w <= lon <= e

    ways = {wid: v for wid, v in wc.ways.items() if any(inside(r) for r in v[0])}
    roads = {k: v for k, v in ways.items() if "highway" in v[1]}
    rivers = {k: v for k, v in ways.items() if "highway" not in v[1]}

    # Elver -> GeoPackage (kun til markering av bruer)
    rows = []
    for wid, (refs, tags) in rivers.items():
        pts = [(nc.nodes[r][1], nc.nodes[r][0]) for r in refs if r in nc.nodes]
        if len(pts) >= 2:
            rows.append({"osmid": wid, "name": tags.get("name"), "geometry": LineString(pts)})
    gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326").to_file(rivers_path, driver="GPKG")

    used = {r for refs, _ in roads.values() for r in refs if r in nc.nodes}
    with open(out, "w", encoding="utf-8") as fh:
        fh.write('<?xml version="1.0" encoding="UTF-8"?>\n<osm version="0.6" generator="trafikk-flyt">\n')
        for nid in sorted(used):
            lat, lon = nc.nodes[nid]
            fh.write(f'<node id="{nid}" lat="{lat:.7f}" lon="{lon:.7f}"/>\n')
        for wid, (refs, tags) in roads.items():
            refs = [r for r in refs if r in nc.nodes]
            if len(refs) < 2:
                continue
            fh.write(f'<way id="{wid}">\n')
            fh.writelines(f'<nd ref="{r}"/>\n' for r in refs)
            fh.writelines(f"<tag k={su.quoteattr(k)} v={su.quoteattr(v)}/>\n" for k, v in tags.items())
            fh.write("</way>\n")
        fh.write("</osm>\n")
    log.info("Filtrert OSM: %d veier, %d elvestykker, %d noder -> %s", len(roads), len(rows), len(used), out)
    return out, rivers_path
