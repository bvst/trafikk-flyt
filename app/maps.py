"""Felles kartfunksjoner (folium) for belastning, tellinger og differanse.

  python -m app.maps   -> output/step2_3_loading.html (belastning + tellepunkter)
"""
from __future__ import annotations

import json

import folium
import geopandas as gpd
import numpy as np
import pandas as pd

from data import config
from .network_map import PLACES

COLORS = {"green": "#1a9850", "yellow": "#f5c400", "red": "#d73027", "none": "#bdbdbd"}


def vc_color(vc: float) -> str:
    c = config.model_params()["loading_colors"]
    if not np.isfinite(vc) or vc <= 0.01:
        return COLORS["none"]
    if vc <= c["green_max"]:
        return COLORS["green"]
    if vc <= c["yellow_max"]:
        return COLORS["yellow"]
    return COLORS["red"]


def pair_links(df: gpd.GeoDataFrame, value_cols: list[str]) -> gpd.GeoDataFrame:
    """Slå sammen to retninger av samme vei til én linje.

    Kolonnene i value_cols får suffiks _ab (første retning) og _ba (motsatt).
    """
    df = df.copy()
    lo = np.minimum(df.u, df.v)
    hi = np.maximum(df.u, df.v)
    df["pkey"] = lo.astype(str) + "_" + hi.astype(str) + "_" + df.length_m.round(0).astype(int).astype(str)
    df["dir"] = df.groupby("pkey").cumcount()
    a = df[df.dir == 0].set_index("pkey")
    b = df[df.dir == 1].set_index("pkey")[value_cols + ["link_id"]]
    out = a.join(b, rsuffix="_ba")
    out = out.rename(columns={c: f"{c}_ab" for c in value_cols + ["link_id"]})
    for c in value_cols + ["link_id"]:
        out[f"{c}_ba"] = out.get(f"{c}_ba")
    return gpd.GeoDataFrame(out.reset_index(), geometry="geometry", crs=df.crs)


def base_map(title: str) -> folium.Map:
    w, s, e, n = config.bbox()
    m = folium.Map(location=[(s + n) / 2, (w + e) / 2], zoom_start=12, tiles="OpenStreetMap",
                   control_scale=True, prefer_canvas=True)
    m.get_root().header.add_child(folium.Element(
        f"<title>{title}</title><style>.leaflet-tile-pane{{filter:grayscale(1) contrast(.8) brightness(1.1)}}"
        "@media(max-width:600px){ #legend{font-size:10px!important;padding:5px 7px!important}}</style>"))
    for name, (lat, lon) in PLACES.items():
        folium.Marker([lat, lon], icon=folium.DivIcon(
            icon_size=(0, 0), html=f'<div style="transform:translate(-50%,-50%);white-space:nowrap;'
            f'font:600 12px sans-serif;text-shadow:0 0 3px #fff,0 0 3px #fff;pointer-events:none">{name}</div>')).add_to(m)
    m.fit_bounds([[s, w], [n, e]])
    return m


def legend(m: folium.Map, title: str, items: list[tuple[str, str]], note: str = "") -> None:
    rows = "".join(f'<div><span style="display:inline-block;width:20px;height:5px;background:{c};'
                   f'margin-right:6px;vertical-align:middle"></span>{t}</div>' for c, t in items)
    m.get_root().html.add_child(folium.Element(
        '<div id="legend" style="position:fixed;bottom:24px;left:12px;z-index:9999;background:#fff;padding:8px 10px;'
        f'border-radius:6px;box-shadow:0 1px 4px rgba(0,0,0,.3);font:12px sans-serif"><b>{title}</b>{rows}'
        f'<div style="color:#666;margin-top:4px;max-width:260px">{note}</div></div>'))


def _fmt(v, nd=0):
    return "–" if v is None or (isinstance(v, float) and not np.isfinite(v)) else f"{v:,.{nd}f}".replace(",", " ")


def loading_map(res: gpd.GeoDataFrame, counts: gpd.GeoDataFrame | None = None,
                title: str | None = None) -> folium.Map:
    c = config.model_params()["loading_colors"]
    m = base_map(title or f"Belastning {config.model_params()['period']['name'].lower()}")
    p = pair_links(res, ["volume", "vc"])
    p["vc_max"] = p[["vc_ab", "vc_ba"]].max(axis=1)
    p["vol_sum"] = p[["volume_ab", "volume_ba"]].sum(axis=1, min_count=1)
    p["popup"] = [
        f"<b>{r.name or r.ref or 'Uten navn'}</b> ({r.road_class})<br>"
        f"Retning 1: {_fmt(r.volume_ab)} kjt/t, v/c {_fmt(r.vc_ab, 2)}<br>"
        + (f"Retning 2: {_fmt(r.volume_ba)} kjt/t, v/c {_fmt(r.vc_ba, 2)}<br>" if pd.notna(r.volume_ba) else "")
        + f"Kapasitet: {_fmt(r.capacity_vph)} kjt/t per retning<br>Lenke-id: {r.link_id_ab}"
        + (f", {int(r.link_id_ba)}" if pd.notna(r.link_id_ba) else "")
        for r in p.itertuples()
    ]
    p = p.sort_values("vol_sum")
    p["geometry"] = p.geometry.simplify(0.00002)
    gj = p[["vc_max", "vol_sum", "popup", "geometry"]].copy()
    folium.GeoJson(
        gj, name="Belastning (v/c)",
        style_function=lambda f: {
            "color": vc_color(f["properties"]["vc_max"]),
            "weight": 1 + min(9, (f["properties"]["vol_sum"] or 0) / 400),
            "opacity": 0.85},
        highlight_function=lambda f: {"color": "#000", "weight": 8},
        popup=folium.GeoJsonPopup(["popup"], labels=False),
    ).add_to(m)

    if counts is not None and len(counts):
        fg = folium.FeatureGroup(name="Tellepunkter (GEH)")
        for r in counts.itertuples():
            if not np.isfinite(r.count_h):
                continue
            g = r.geh
            col = "#1a9850" if g < 5 else "#f5c400" if g < 10 else "#d73027"
            html = (f"<b>{r.trp_name}</b> ({r.road_ref})<br>Telling {config.model_params()['period']['short']}: {_fmt(r.count_h)} kjt/t (to veier, målt)"
                    f"<br>Modell: {_fmt(r.model_h)} kjt/t<br>Avvik: {_fmt(r.diff_pct, 0)} %, GEH {_fmt(g, 1)}"
                    f"<br>Brukt til: {r.used_for}<br>ÅDT {int(r.aadt_year) if np.isfinite(r.aadt_year) else ''}: {_fmt(r.aadt)}")
            folium.CircleMarker([r.lat, r.lon], radius=8, color="#000", weight=2 if r.used_for == "validering" else 1,
                                dash_array="3" if r.used_for == "validering" else None,
                                fill=True, fill_color=col, fill_opacity=0.95,
                                popup=folium.Popup(html, max_width=280), tooltip=r.trp_name).add_to(fg)
        fg.add_to(m)
    legend(m, f"Belastning (v/c), {config.model_params()['period']['name'].lower()}", [
        (COLORS["green"], f"v/c ≤ {c['green_max']}"), (COLORS["yellow"], f"{c['green_max']}–{c['yellow_max']}"),
        (COLORS["red"], f"> {c['yellow_max']}")],
        "Linjebredde = trafikkmengde. Sirkler = tellepunkter, farget etter GEH (&lt;5 grønn, 5–10 gul, &gt;10 rød). "
        "Stiplet kant = valideringspunkt.")
    folium.LayerControl(collapsed=True).add_to(m)
    return m


def diff_map(base: gpd.GeoDataFrame, scen: gpd.GeoDataFrame, closed: list[int], title: str) -> folium.Map:
    m = base_map(title or f"Belastning {config.model_params()['period']['name'].lower()}")
    d = base[["link_id", "u", "v", "length_m", "name", "ref", "road_class", "geometry"]].copy()
    d["diff"] = scen.volume.to_numpy() - base.volume.to_numpy()
    d["base"] = base.volume.to_numpy()
    d["scen"] = scen.volume.to_numpy()
    p = pair_links(d, ["diff", "base", "scen"])
    p["dsum"] = p[["diff_ab", "diff_ba"]].sum(axis=1, min_count=1)
    p["popup"] = [
        f"<b>{r.name or r.ref or 'Uten navn'}</b><br>Endring: {_fmt(r.dsum, 0)} kjt/t<br>"
        f"Retning 1: {_fmt(r.base_ab)} → {_fmt(r.scen_ab)}<br>"
        + (f"Retning 2: {_fmt(r.base_ba)} → {_fmt(r.scen_ba)}" if pd.notna(r.base_ba) else "")
        for r in p.itertuples()
    ]
    p = p[p.dsum.abs() >= 20].sort_values("dsum", key=abs)
    p["geometry"] = p.geometry.simplify(0.00002)
    if len(p):  # tomt hvis ingen lenke endres med minst 20 kjt/t
        folium.GeoJson(
            p[["dsum", "popup", "geometry"]], name="Endring i trafikk",
            style_function=lambda f: {
                "color": "#c51b7d" if f["properties"]["dsum"] > 0 else "#2166ac",
                "weight": 1.5 + min(10, abs(f["properties"]["dsum"]) / 150), "opacity": 0.85},
            popup=folium.GeoJsonPopup(["popup"], labels=False),
        ).add_to(m)
    cl = base[base.link_id.isin(closed)]
    if len(cl):
        folium.GeoJson(cl[["name", "geometry"]], name="Stengt/endret",
                       style_function=lambda f: {"color": "#000", "weight": 6, "dashArray": "6 6"}).add_to(m)
    legend(m, title, [("#c51b7d", "Mer trafikk"), ("#2166ac", "Mindre trafikk"), ("#000", "Stengt / endret vei")],
           "Linjebredde = endring i kjt/t (begge retninger). Endringer under 20 kjt/t vises ikke.")
    folium.LayerControl(collapsed=True).add_to(m)
    return m


def main() -> None:
    outdir = config.output_dir() / "base"
    res = gpd.read_file(outdir / "links.gpkg")
    counts = gpd.read_file(outdir / "counts.gpkg") if (outdir / "counts.gpkg").exists() else None
    out = config.output_dir() / "step2_3_loading.html"
    loading_map(res, counts).save(out)
    print(f"Kart lagret: {out}")


if __name__ == "__main__":
    main()
