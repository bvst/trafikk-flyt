"""Kart over SUMO-resultatet: tidstap per kant og de verste kryssene.

  python -m micro.maps        (etter python -m micro.run)
Resultat: output[/ettermiddag]/micro/kart.html
"""
from __future__ import annotations

import json

import folium
import pandas as pd

from data import config
from .common import out_dir

COLORS = [(5, "#2b83ba"), (15, "#abdda4"), (30, "#fdae61"), (60, "#f46d43"), (1e9, "#d7191c")]


def _color(s: float) -> str:
    return next(c for lim, c in COLORS if s < lim)


def make_map() -> str:
    o = out_dir()
    gj = json.loads((o / "kanter.geojson").read_text())
    kryss = pd.read_csv(o / "kryss.csv")
    name = config.model_params()["period"]["name"]
    lats = [c[1] for f in gj["features"] for c in f["geometry"]["coordinates"]]
    lons = [c[0] for f in gj["features"] for c in f["geometry"]["coordinates"]]
    m = folium.Map(location=[sum(lats) / len(lats), sum(lons) / len(lons)], zoom_start=14,
                   tiles="cartodbpositron")
    for f in gj["features"]:
        p = f["properties"]
        if p["biler_t"] < 20:
            continue
        coords = [(lat, lon) for lon, lat in f["geometry"]["coordinates"]]
        folium.PolyLine(
            coords, color=_color(p["tidstap_per_bil_s"]), weight=2 + min(p["biler_t"] / 250, 6), opacity=0.85,
            tooltip=(f"{p['navn'] or p['id']}: {p['biler_t']} biler/t, tidstap {p['tidstap_per_bil_s']} s/bil, "
                     f"fart {p['fart_kmh']} km/t (grense {p['fartsgrense_kmh']}), kø {p['ko_m']} m")).add_to(m)
    for i, r in kryss.head(15).iterrows():
        folium.CircleMarker(
            (r.lat, r.lon), radius=6 + min(r.tidstap_t / 5, 14), color="#000", weight=1, fill=True,
            fill_color="#d7191c", fill_opacity=0.6,
            tooltip=(f"{i + 1}. {r.kryss} ({r.type}): {r.tidstap_t} kjøretøytimer tidstap, "
                     f"{r.biler_inn} biler/t, {r.tidstap_per_bil_s} s per bil, største kø {r.maks_ko_m} m, "
                     f"verste tilfart: {r.verste_tilfart}")).add_to(m)
    legend = "".join(f'<span style="background:{c};padding:0 8px">&nbsp;</span> '
                     f'{"< " + str(lim) if lim < 1e9 else "≥ 60"} ' for lim, c in COLORS)
    m.get_root().html.add_child(folium.Element(
        f'<div style="position:fixed;bottom:20px;left:20px;z-index:999;background:white;padding:8px;'
        f'font:13px sans-serif;border:1px solid #999">'
        f'<b>SUMO Lillestrøm by – {name}</b><br>Tidstap per bil (s) på kanten: {legend}<br>'
        f'Sirkler: de 15 kryssene med mest tidstap (størrelse = kjøretøytimer)</div>'))
    f = o / "kart.html"
    m.save(str(f))
    return str(f)


if __name__ == "__main__":
    print(make_map())
