# trafikk-flyt – trafikkmodell for Lillestrøm

Statisk trafikkmodell (brukerlikevekt / Frank-Wolfe, BPR-funksjon) for Lillestrøm
sentrum og omland: Strømmen, Kjeller, Skedsmokorset, Fetsund og E6-koblingen.
Målet er å se hvordan trafikken flyter i dag, og hva som skjer når en vei eller
bru stenges.

## Status

| Steg | Innhold | Status |
|---|---|---|
| 1 | Last ned veinettet og vis det på kart | **ferdig** |
| 2 | Soner, OD-matrise (gravitasjonsmodell), trafikkfordeling | ikke startet |
| 3 | Tellinger fra trafikkdata.no, GEH/avvik | ikke startet |
| 4 | Scenarioer og differansekart | ikke startet |
| 5 | Webapp med klikk-for-å-stenge | ikke startet |

## Oppsett

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python -m data.osm_network      # laster ned og bearbeider veinettet (caches)
python -m app.network_map       # lager output/step1_network.html
```

Åpne `output/step1_network.html` i en nettleser. Hold musa over en vei for å se
fartsgrense, felt, kapasitet og hvor verdiene kommer fra.

Bruk `python -m data.osm_network --force` for å hente alt på nytt.

## Struktur

```
config/
  settings.yaml       modellområde (bbox), datakilder, elver
  road_classes.yaml   kapasitet, standard felt/fart per veiklasse  <- juster her
data/
  config.py           innlesing av config, cache-stier
  osm_source.py       nedlasting av rå OSM-data og filtrering til kjørbart veinett
  osm_network.py      graf -> lenker med felt, fart, kapasitet, fri-flyt-tid
model/                (steg 2) trafikkfordeling
scenarios/            (steg 4) scenarioer
app/
  network_map.py      steg 1-kart (folium)
cache/                nedlastede data (ikke i git)
output/               kart og resultater (ikke i git)
```

## Datakilder

### Veinett: OpenStreetMap

Overpass-API-et (som OSMnx vanligvis bruker) brukes **ikke**. Hovedserveren
(overpass-api.de) svarte ikke fra miljøet modellen ble bygget i, og vi vil ikke
bruke speilservere hos ukjente eller uønskede operatører. I stedet:

1. **BBBike-utdrag for Oslo** (`download.bbbike.org`, Tyskland): en ferdig
   `.osm.pbf`-fil, ca. 45 MB, som dekker lon 10.40–11.10 / lat 59.75–60.04.
2. **Det offisielle OSM-API-et** (`api.openstreetmap.org`, OSM Foundation) for
   stripen øst for lon 11.10 (Fetsund). Hentes i 4 små fliser, med pause
   mellom kallene og ny forsøk ved HTTP 429.

`data/osm_source.py` filtrerer begge kildene med **det samme filteret som OSMnx
bruker for `network_type="drive"`**, slår dem sammen og skriver én OSM-fil som
OSMnx leser med `graph_from_xml`. Deretter kuttes nettet mot bbox, kun den
største sammenhengende komponenten beholdes, og grafen forenkles. Dette er
samme behandling som `graph_from_bbox` gjør.

Kildene kan byttes i `config/settings.yaml` (`osm.sources`).

Modellområdet er lat 59.920–60.012, lon 10.930–11.185. Det er litt større enn
59.92–60.00 / 10.95–11.15, slik at Skedsmokorset og Fetsund-brua kommer med.

### Elver og bruer

Nitelva, Glomma og Leira hentes fra de samme OSM-filene. Nitelva ligger i OSM
som en waterway-relasjon ("Hakadalselva/Nitelva"), så relasjonsmedlemmene tas
med. En lenke regnes som elvekryssing når den krysser elvas senterlinje og ikke
er en tunnel. Kartet viser et punkt der veien krysser elva.

## Antagelser vs. målinger (steg 1)

| Størrelse | Kilde | Type |
|---|---|---|
| Veigeometri, veiklasse (`highway`), enveiskjøring, navn, vegnummer | OSM | data (kartlagt, ikke målt) |
| Fartsgrense | OSM `maxspeed` der den finnes (`speed_src = osm`), ellers standard per klasse (`default`) | data / **antagelse** |
| Antall felt per retning | OSM `lanes:forward/backward` eller `lanes` (toveis: delt på 2) der den finnes, ellers standard per klasse | data / **antagelse** |
| Kapasitet per felt | `config/road_classes.yaml` (f.eks. 1800 motorvei, 900 tertiærvei) | **antagelse** |
| Fri-flyt-fart = fartsgrense × faktor (0.70–1.00 per klasse) | `config/road_classes.yaml` | **antagelse** |
| Rundkjøringer: kapasitet × 0.8 | `config/road_classes.yaml` | **antagelse** |
| Elvekryssing | geometrisk snitt veilenke × elvelinje | utledet |

Andel lenker der felt/fart kommer fra OSM (resten er standardverdier):

| Klasse | felt fra OSM | fart fra OSM |
|---|---|---|
| motorway | 100 % | 100 % |
| trunk | 66 % | 100 % |
| primary | 34 % | 100 % |
| secondary | 25 % | 100 % |
| tertiary | 8 % | 69 % |
| residential | 1 % | 22 % |

Altså er fartsgrensene på hovedveinettet godt dekket. Antall felt er bare godt
dekket på motorvei/trunk. NVDB kan forbedre dette senere (valgfritt punkt 5).

Når en lenke er slått sammen av flere OSM-veier, gjelder dette:
- veiklasse = den viktigste klassen
- felt = det laveste tallet (flaskehals)
- fart = snittet

## Lisens for data

Veidata © OpenStreetMap-bidragsytere, lisensiert under ODbL.
