"""Steg 1: vis veinettet på et kart.

Kjør:  python -m app.network_map
Lager output/step1_network.html (åpnes i nettleser).

Veiene farges etter veiklasse, bruer over Nitelva/Glomma/Leira er uthevet,
og tooltip viser fartsgrense, felt og kapasitet samt om verdiene kommer fra
OSM eller er standardverdier fra config/road_classes.yaml.
"""
from __future__ import annotations

import logging

import folium
import geopandas as gpd

from data import config
from data.osm_network import load_network, download_rivers

CLASS_STYLE = {
    "motorway": ("#8e0152", 5),
    "motorway_link": ("#8e0152", 3),
    "trunk": ("#d6604d", 4.5),
    "trunk_link": ("#d6604d", 2.5),
    "primary": ("#f4a582", 4),
    "primary_link": ("#f4a582", 2.5),
    "secondary": ("#4393c3", 3),
    "secondary_link": ("#4393c3", 2),
    "tertiary": ("#2166ac", 2.5),
    "tertiary_link": ("#2166ac", 2),
    "unclassified": ("#525252", 1.5),
    "residential": ("#8c8c8c", 1),
    "living_street": ("#a6a6a6", 1),
}
CLASS_NO = {
    "motorway": "Motorvei", "trunk": "Hovedvei (trunk)", "primary": "Primærvei",
    "secondary": "Sekundærvei", "tertiary": "Tertiærvei", "unclassified": "Uklassifisert",
    "residential": "Boligvei", "living_street": "Gatetun",
}
TOOLTIP_FIELDS = ["link_id", "name", "ref", "road_class", "speed_kmh", "speed_src",
                  "lanes", "lanes_src", "capacity_vph", "length_m", "river_crossing"]
TOOLTIP_ALIASES = ["Lenke", "Navn", "Vegnr", "Klasse", "Fart (km/t)", "Fart-kilde",
                   "Felt/retning", "Felt-kilde", "Kapasitet (kjt/t)", "Lengde (m)", "Krysser elv"]


def _dedupe_directions(links: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Vis én linje per vei (begge retninger tegnes ellers oppå hverandre)."""
    key = links.apply(lambda r: (min(r.u, r.v), max(r.u, r.v), round(r.length_m)), axis=1)
    return links.loc[~key.duplicated()]


# Stedsnavn for orientering (brukes særlig når bakgrunnskartet er slått av).
PLACES = {
    "Lillestrøm": (59.9560, 11.0490), "Strømmen": (59.9465, 11.0000), "Kjeller": (59.9745, 11.0390),
    "Skedsmokorset": (60.0010, 11.0350), "Fetsund": (59.9300, 11.1600), "Lørenskog": (59.9270, 10.9560),
    "Fjerdingby": (59.9230, 11.0670), "Leirsund": (59.9890, 11.1010), "Øyeren": (59.9300, 11.1050),
}


def make_map(links: gpd.GeoDataFrame, rivers: gpd.GeoDataFrame | None = None,
             basemap: bool = True) -> folium.Map:
    """basemap=False: uten kartfliser (for sider som ikke kan hente bilder utenfra)."""
    w, s, e, n = config.bbox()
    m = folium.Map(location=[(s + n) / 2, (w + e) / 2], zoom_start=12,
                   tiles="OpenStreetMap" if basemap else None, control_scale=True)
    m.get_root().header.add_child(folium.Element(
        "<title>Veinett Lillestrøm</title>"
        '<meta name="claude:search" content="Interaktivt kart over veinettet rundt Lillestrøm, farget etter '
        'veiklasse fra motorvei til boligvei. Trykk på en vei for å se fartsgrense, felt og kapasitet. '
        'Bruer over elvene er markert med punkter. Et trafikkmodell-kart.">'
        # Mobil: mindre tegnforklaring og lagvelger
        "<style>@media(max-width:600px){ #legend{font-size:10px!important;padding:5px 7px!important;bottom:8px!important}"
        "#legend span{width:14px!important}.leaflet-control-layers{font-size:11px}"
        ".leaflet-popup-content{font-size:12px;margin:8px}}</style>"))
    if not basemap:
        m.get_root().header.add_child(folium.Element(
            "<style>.leaflet-container{background:#f4f1ea}</style>"))
    for name, (lat, lon) in PLACES.items():
        folium.Marker([lat, lon], icon=folium.DivIcon(
            icon_size=(0, 0), icon_anchor=(0, 0),
            html=f'<div style="transform:translate(-50%,-50%);white-space:nowrap;font:600 13px sans-serif;'
                 f'color:#222;text-shadow:0 0 3px #fff,0 0 3px #fff,0 0 3px #fff;pointer-events:none">{name}</div>',
        )).add_to(m)
    folium.Rectangle([[s, w], [n, e]], color="#444", weight=1, fill=False, dash_array="6",
                     tooltip="Modellområde (bbox)").add_to(m)

    if rivers is not None and len(rivers):
        folium.GeoJson(rivers[["name", "geometry"]], name="Elver",
                       style_function=lambda f: {"color": "#6baed6", "weight": 3, "opacity": 0.6},
                       tooltip=folium.GeoJsonTooltip(["name"], aliases=["Elv"])).add_to(m)

    show = _dedupe_directions(links).copy()
    show["geometry"] = show.geometry.simplify(0.00002)
    show["river_crossing"] = show["river_crossing"].fillna("")
    for col in ("name", "ref"):
        show[col] = show[col].fillna("")
    show = show[TOOLTIP_FIELDS + ["geometry"]]

    # Lavere klasser først, så hovedveiene tegnes øverst.
    rank = {k: v["rank"] for k, v in config.road_classes()["road_classes"].items()}
    groups = [("Lokalveier", ["residential", "living_street", "unclassified", "service", "road"]),
              ("Samleveier (tertiær/sekundær)", ["tertiary", "tertiary_link", "secondary", "secondary_link"]),
              ("Hovedveier (primær/trunk/motorvei)", ["primary", "primary_link", "trunk", "trunk_link",
                                                       "motorway", "motorway_link"])]
    for label, classes in groups:
        sub = show[show.road_class.isin(classes)].sort_values("road_class", key=lambda c: c.map(rank))
        if sub.empty:
            continue
        folium.GeoJson(
            sub, name=label,
            style_function=lambda f: {
                "color": CLASS_STYLE.get(f["properties"]["road_class"], ("#999", 1))[0],
                "weight": CLASS_STYLE.get(f["properties"]["road_class"], ("#999", 1))[1],
                "opacity": 0.9,
            },
            highlight_function=lambda f: {"weight": 8, "color": "#000"},
            tooltip=folium.GeoJsonTooltip(TOOLTIP_FIELDS, aliases=TOOLTIP_ALIASES, sticky=True),
            popup=folium.GeoJsonPopup(TOOLTIP_FIELDS, aliases=TOOLTIP_ALIASES),  # trykk på mobil
        ).add_to(m)

    # Bruer: markér selve krysningspunktet (lenkene kan være lange etter forenkling).
    bridges = show[show.river_crossing != ""]
    if rivers is not None and len(rivers) and len(bridges):
        fg = folium.FeatureGroup(name="Bruer over Nitelva/Glomma/Leira")
        river_geom = {n: g.geometry.union_all() for n, g in rivers.groupby("name")}
        for r in bridges.itertuples():
            pt = r.geometry.intersection(river_geom[r.river_crossing])
            if pt.is_empty:
                continue
            pt = pt.representative_point() if pt.geom_type != "Point" else pt
            label = f"{r.name or r.ref or 'Uten navn'} over {r.river_crossing}" + (
                f" (vegnr {r.ref})" if r.ref else "") + f" – {r.capacity_vph} kjt/t per retning"
            folium.CircleMarker([pt.y, pt.x], radius=7, color="#000", weight=1.5, fill=True,
                                fill_color="#00e5ff", fill_opacity=0.9, tooltip=label,
                                popup=label).add_to(fg)
        fg.add_to(m)

    legend = "".join(
        f'<div><span style="display:inline-block;width:22px;height:{max(2, CLASS_STYLE[c][1])}px;'
        f'background:{CLASS_STYLE[c][0]};margin-right:6px;vertical-align:middle"></span>{lbl}</div>'
        for c, lbl in CLASS_NO.items()
    )
    legend += ('<div><span style="display:inline-block;width:10px;height:10px;border-radius:50%;'
               'background:#00e5ff;border:1px solid #000;margin:0 12px 0 5px;vertical-align:middle">'
               '</span>Bru over Nitelva/Glomma/Leira</div>')
    # Gråtone bakgrunnskart så veiklassene synes.
    m.get_root().header.add_child(folium.Element(
        "<style>.leaflet-tile-pane{filter:grayscale(1) contrast(.8) brightness(1.1)}</style>"))
    m.get_root().html.add_child(folium.Element(
        '<div id="legend" style="position:fixed;bottom:24px;left:12px;z-index:9999;background:white;padding:8px 10px;'
        'border-radius:6px;box-shadow:0 1px 4px rgba(0,0,0,.3);font:12px sans-serif">'
        f'<b>Veinett Lillestrøm – veiklasse</b>{legend}'
        '<div style="color:#666;margin-top:4px">Kilde: © OpenStreetMap-bidragsytere (ODbL)</div></div>'
    ))
    folium.LayerControl(collapsed=True).add_to(m)
    m.fit_bounds([[s, w], [n, e]])
    return m


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    links, _ = load_network()
    rivers = download_rivers()
    out = config.output_dir() / "step1_network.html"
    make_map(links, rivers).save(out)
    print(f"Kart lagret: {out}")
    out2 = config.output_dir() / "step1_network_nobasemap.html"
    make_map(links, rivers, basemap=False).save(out2)
    print(f"Kart uten bakgrunnskart lagret: {out2}")


if __name__ == "__main__":
    main()
