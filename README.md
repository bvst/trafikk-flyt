# trafikk-flyt – trafikkmodell for Lillestrøm

Statisk trafikkmodell for morgenrushet (07–08) i Lillestrøm sentrum og omland:
Strømmen, Kjeller, Skedsmokorset, Fetsund, Lørenskog og koblingen til E6.
Modellen viser hvordan trafikken fordeler seg på dagens veinett, og hva som
skjer når en vei eller bru stenges, får lavere kapasitet eller ny fartsgrense.

**Metode i én setning:** soner fra SSBs 250 m-rutenett → turer fra bosatte og
sysselsatte → gravitasjonsmodell → brukerlikevekt (Frank-Wolfe, BPR) →
OD-matrisen justeres mot 35 tellepunkter fra trafikkdata.no.

## Status

| Steg | Innhold | Status |
|---|---|---|
| 1 | Veinett fra OSM, vist på kart | ferdig |
| 2 | Soner, OD-matrise (gravitasjonsmodell), trafikkfordeling, belastningskart | ferdig |
| 3 | Tellinger fra trafikkdata.no, GEH og avvik, OD-kalibrering | ferdig |
| 4 | Scenarioer, differansekart, topp 10, reisetider | ferdig |
| 5 | Webapp (FastAPI + Leaflet) med trykk-for-å-stenge | ferdig |
| 6 | Kjente planer som scenarioer + automatisk tiltakssøk | ferdig |
| – | NVDB-fartsgrenser (valgfritt) | ikke gjort |

## Oppsett og kjøring

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python run_all.py          # alle stegene, ca. 2–3 min (data caches i cache/)
python -m app.server       # webappen på http://localhost:8000
python -m pytest -q        # enhetstester
node tests/solver_check.js # JS-løseren mot Python-resultatet
```

Hvert steg kan også kjøres for seg:

| Kommando | Gjør | Resultat |
|---|---|---|
| `python -m data.osm_network` | henter og bearbeider veinettet | `cache/network/links.gpkg` |
| `python -m app.network_map` | kart over veinettet | `output/step1_network.html` |
| `python -m data.ssb_grid` | bosatte og sysselsatte per 250 m-rute | `cache/ssb/grid250_area.gpkg` |
| `python -m model.run_base` | soner, gravitasjonsmodell, fordeling (ukalibrert) | `output/base_uncalibrated/` |
| `python -m data.trafikkdata` | tellinger 07–08 og ÅDT | `cache/trafikkdata/` |
| `python -m model.calibration` | kalibrering og GEH | `output/base/` |
| `python -m app.maps` | kart med belastning og tellepunkter | `output/step2_3_loading.html` |
| `python -m scenarios.run --all` | eksempelscenarioene | `output/scenarios/<navn>/` |
| `python -m scenarios.run min.yaml` | ett scenario | samme |
| `python -m scenarios.tiltak` | tester +50 % kapasitet på de 20 største flaskehalsene og rangerer | `output/tiltak/rangering.csv`, `scenarios/tiltak/` |
| `python -m app.export_web` | data til webappen | `output/webapp/` |

## Webappen

`python -m app.server` åpner kartet på http://localhost:8000.

- Trykk på en vei, og velg **Steng**, **Halv kapasitet** eller **30 km/t**.
  Endringen gjelder begge retninger. Har veien adskilte kjørebaner, endres
  begge kjørebanene.
- Eller velg et ferdig scenario i nedtrekkslisten.
- **Kjør modellen** viser differansekartet (rødlilla = mer trafikk, blå =
  mindre), endringen i kjøretimer, de 10 lenkene med størst økning og
  reisetiden mellom utvalgte steder.
- Visningene **I dag** og **Scenario** farger veiene etter belastning:
  grønn v/c ≤ 0,7, gul 0,7–0,9, rød > 0,9.
- I visningen **I dag** er tellepunktene sirkler, farget etter GEH.

Appen regner med Python-modellen via serveren når den finnes. Ellers regner den
selv i nettleseren med `app/web/solver.js`, som er samme algoritme skrevet i
JavaScript. Derfor virker den også som en statisk side, for eksempel på mobil.
De to løserne gir nesten like svar: korrelasjon 0,9999 og 0,6 % avvik.

## Struktur

```
config/
  settings.yaml        modellområde (bbox), OSM-kilder, elver
  road_classes.yaml    kapasitet, standard felt og fart per veiklasse   <- antagelser
  model.yaml           soner, turrater, gravitasjon, BPR, tellinger, kalibrering <- antagelser
data/                  nedlasting og bearbeiding (OSM, SSB, trafikkdata.no)
model/                 soner, nettverk, etterspørsel, Frank-Wolfe, kalibrering
scenarios/             scenario-format, kjøring, examples/*.yaml
app/                   kart (folium), webapp (web/), FastAPI-server, eksport
tests/                 enhetstester + sjekk av JS-løseren
cache/  output/        nedlastede data og resultater (ikke i git)
```

## Data og kilder

| Data | Kilde | Type |
|---|---|---|
| Veinett: geometri, veiklasse, enveiskjøring, navn, vegnummer | OpenStreetMap via BBBike-utdrag for Oslo (Tyskland) + OSM-API-et for stripen øst for lon 11,10 | kartlagt |
| Fartsgrense, antall felt | OSM der taggen finnes, ellers standard per klasse | kartlagt / **antatt** |
| Bosatte per 250 m-rute (2021, foreløpige tall) | SSB, rutenettstatistikk | **målt** (register) |
| Sysselsatte per 250 m-rute, etter arbeidssted (2022) | SSB, virksomhetsstatistikk på rutenett | **målt** (register) |
| Timetrafikk 07–08 og ÅDT, 35 tellepunkter | Statens vegvesen, trafikkdata.no (GraphQL) | **målt** |

**OSM uten Overpass.** Overpass-hovedserveren svarte ikke fra miljøet modellen
ble bygget i, og speilservere hos uønskede operatører brukes ikke. Derfor brukes
BBBike-utdraget og OSM-API-et i stedet. Begge filtreres med samme filter som
OSMnx bruker for `network_type="drive"` (`data/osm_source.py`). Kildene kan
byttes i `config/settings.yaml`.

**Modellområdet** er lat 59,920–60,012 og lon 10,930–11,185. Det er litt større
enn 59,92–60,00 / 10,95–11,15, slik at Skedsmokorset og Fetsund-brua kommer med.

**Tellinger.** Timen 07–08, median av opptil 30 typiske hverdager (tirsdag–torsdag)
i ukene 37–39, 41–43 og 45–48 i 2026. Uke 40 (høstferie) er ikke med. Bare timer
med minst 95 % dekningsgrad brukes. Vi sammenligner trafikken i begge retninger
samlet. Ramper ("Avrampe"/"Pårampe") kobles til riktig rampe ut fra navnet.

## Antagelser (det som ikke er målt)

Alle disse ligger i `config/` og kan justeres.

| Antagelse | Verdi | Fil |
|---|---|---|
| Kapasitet per felt | 1800 motorvei, 1600 trunk, 1200 primær, 1000 sekundær, 900 tertiær, 600 boligvei (kjt/t) | `road_classes.yaml` |
| Fri-flyt-fart | fartsgrense × 0,70–1,00 per klasse | `road_classes.yaml` |
| Rundkjøring | kapasitet × 0,8 | `road_classes.yaml` |
| Felt når OSM mangler | 2 per retning på motorvei/trunk, ellers 1 | `road_classes.yaml` |
| Soner | 1 km-ruter, delt i 500 m der bosatte + sysselsatte > 2500; 216 interne soner | `model.yaml` |
| Eksterne soner | 22 der motorvei–sekundærvei krysser grensen | `model.yaml` |
| Turrater 07–08 (bilfører) | 0,085 per bosatt + 0,015 per sysselsatt (fra); 0,015 per bosatt + 0,13 per sysselsatt (til) | `model.yaml` |
| Trafikk ved grensen (før kalibrering) | 2200 motorvei, 1000 trunk, 600 primær, 300 sekundær (kjt/t per retning) | `model.yaml` |
| Gravitasjonsmodell | f(c) = exp(−0,10 · minutter); turer innad i en sone tas ikke med | `model.yaml` |
| BPR | t = t0 · (1 + 0,15 · (v/c)^4) | `model.yaml` |
| Etterspørsel i scenarioer | fast: ny rute, men ikke nytt mål, reisemiddel eller tidspunkt | – |

Første anslag for turratene (0,12 / 0,18) ga ca. 1,8 ganger for mye trafikk mot
tellingene, så de er skalert ned. Kalibreringen justerer resten.

## Kalibrering og validering (steg 3)

OD-celler hvis rute passerer tellepunkter skaleres med det geometriske snittet
av telling/modell, dempet, i 12 runder med ny trafikkfordeling hver gang. Hvert
fjerde tellepunkt (8 av 35) brukes ikke i kalibreringen, bare til validering.

| | Punkter | Median GEH | GEH < 5 | Snitt abs. avvik | R² |
|---|---|---|---|---|---|
| Før, kalibreringspunkter | 27 | 13,2 | 26 % | 52 % | 0,81 |
| Før, valideringspunkter | 8 | 14,5 | 0 % | 63 % | 0,71 |
| Etter, kalibreringspunkter | 27 | 1,4 | 85 % | 5 % | 0,98 |
| **Etter, valideringspunkter** | 8 | 11,7 | 25 % | 42 % | 0,92 |

Valideringstallene er de ærlige: modellen treffer godt på punktene den er
justert mot, men dårligere på punkter den ikke har sett. Valideringspunktene er
for det meste ramper og E6, som er vanskeligst. Tabell per punkt:
`output/base/counts_comparison.csv`. Den vises også i webappen.

## Scenarioer (steg 4)

Et scenario er en YAML-fil med en liste over endringer:

```yaml
name: Steng Lillestrømbrua
description: Lillestrømbrua over Nitelva stengt i begge retninger.
changes:
  - action: close                    # close | capacity | speed
    select: {name_contains: Lillestrømbrua}
  - action: capacity
    links: [126, 3215]               # eller lenke-id-er direkte
    factor: 0.5
  - action: speed
    select: {area: [59.948, 59.962, 11.035, 11.065], road_class: [secondary, tertiary]}
    speed_kmh: 30
```

`select` kan bruke `name_contains`, `ref`, `river_crossing`, `road_class`, `area`,
`lanes` (antall felt) og `direction` (`east`/`west`/`north`/`south`). Med `direction` og
`both_directions: false` stenges bare én kjøreretning, for eksempel for envei:

```yaml
  - action: close
    select: {name_contains: Sørumsgata, direction: west}   # stenger retning vestover
    both_directions: false
```
Lenke-id-er står i popupen i webappen og i kartene.

Resultater for eksempelscenarioene (endring i kjøretimer i veinettet, 07–08):

| Scenario | Kjøretimer | Merknad |
|---|---|---|
| Steng Lillestrømbrua | +112 t (+3,1 %) | Trafikken flytter til Rælingsbrua og Brogata (v/c opptil 1,6); Fetsund ↔ Fjerdingby +3,4 min |
| 30 km/t i Lillestrøm sentrum | +63 t (+1,8 %) | Mer trafikk på Rv 22 Fetveien rundt sentrum |
| Rv 159 halv kapasitet | +36 t (+1,0 %) | |
| Steng Rælingsbrua | +6 t (+0,2 %) | Trafikken flytter til Lillestrømbrua |
| Steng Fetsund bru | **ikke meningsfullt** | 1565 turer/t kommer ikke frem, fordi omkjøringen (via Sørumsand) ligger utenfor modellområdet |

## Planer og tiltak (steg 6)

### Kjente planer, lagt inn som scenarioer (`scenarios/examples/plan_*.yaml`)

| Scenario | Kilde | Status | Kjøretimer 07–08 |
|---|---|---|---|
| Ny Glomma-bru Fetsund, to felt i hver retning, Gardervegen–Kringenkrysset (3,1 km, ny bru rett sør for dagens) | [Statens vegvesen: Rv. 22 Glommakryssing](https://www.vegvesen.no/vegprosjekter/riksveg/rv22glommakryssing/) | Reguleringsplan sendt kommunen juni 2026, vedtak trolig 2027, byggestart tidligst des. 2029, åpning vinter 2034, 5,1 mrd. kr, bompenger | −0,6 t |
| Sørumsgata i anleggsperioden 2027: ett felt med lysregulering (40 % kapasitet i begge retninger) | Nye vannledninger, etappevis fra Fetveien mot sentrum ([RB 18.11.2026](https://www.rb.no/stenger-ett-felt-i-lillestrom-slik-skal-de-handtere-trafikken/s/80-43-112591)) | Midlertidig, start 2027 | ±0 t |
| Jonas Lies gate som kollektivgate mellom rundkjøringene i Brogata og Adolph Tidemands gate (lenke 1406 og 1411) | Detaljregulering for Romerike helsebygg og Lillestrøm bussterminal, omtalt i [forslag til planprogram for Lillestrøm knutepunkt (mars 2026)](https://www.lillestrom.kommune.no/contentassets/0001171110de4d659a3ddf0e4c0c3495/forslag-til-planprogram-for-lillestrom-knutepunkt_170326.pdf); gata sperres for bil i byggeperioden på fire år ([RB 26.12.2025](https://www.rb.no/vil-stenge-bussterminalen-i-fire-ar/s/5-43-2640233)) | Offentlig ettersyn 2023, andregangsbehandling ventet 2026 | +3,2 t |
| Eldre forslag: Brogata og Jonas Lies gate bilfrie | [Byutviklingsplan for Lillestrøm by (2017)](https://cms12.regjeringen.no/contentassets/62e1339af1864218bc6b6719680579de/2017-28-lillestrom-byutviklingsplan-for-lillestrom-by.pdf) | Forslag fra 2017, ikke fulgt opp som eget vedtak | +18,3 t |

**Fetsund-brua.** Morgenrushet viser lite kø på selve brua: modellen har v/c ≈ 0,5
(ca. 790 kjt/t per retning, tellingene ved Kringen og Circle K stemmer). Ny firefelts bru
gir derfor bare 0,6 sparte kjøretimer. Selv om dagens bru i virkeligheten har bare
halvparten av antatt kapasitet (kryssene ved brua begrenser), blir gevinsten under
3 kjøretimer. Køen i Fetsund sitter trolig i kryssene og i ettermiddagsrushet østover,
som modellen ikke dekker. Kringen ligger dessuten bare 0,5 km fra modellgrensen.

**Sørumsgata.** Gaten har bare 50–130 kjt/t per retning i modellen, godt under det ett
lysregulert felt slipper gjennom (ca. 400). Derfor gir anleggsperioden ingen effekt i
modellen. Trafikken er trolig for lav, siden det ikke finnes noe tellepunkt i gata. Er den
reelle trafikken over ca. 400 kjt/t i rushet, blir lyskrysset en tydelig flaskehals.

**Jonas Lies gate.** Når den blir kollektivgate, flytter biltrafikken til Adolph Tidemands
gate, Nittedalsgata og boliggatene Brogata (den nordlige delen) og Voldgata (fra 0 til ca.
260 kjt/t). Det trengs trolig tiltak mot gjennomkjøring der.

### Automatisk tiltakssøk (`python -m scenarios.tiltak`)

1. Lenker med v/c ≥ 0,85 i dag slås sammen til flaskehalser (lenker som henger sammen).
2. De rangeres etter forsinkelse i dag, og de 20 største testes én og én med +50 %
   kapasitet (som ett ekstra felt eller et kryss med større kapasitet).
3. Rangert etter sparte kjøretimer i hele nettet. De beste lagres i `scenarios/tiltak/`
   og vises i webappen.

| Tiltak | Sparte kjøretimer | Merknad |
|---|---|---|
| Starveien / E6-rampene ved Karihaugen (to flaskehalser) | 12,0 og 8,9 | Nær modellgrensen, usikkert |
| Nordbyveien (Fv 158) ved Hvam | 3,8 | Mest robuste funn innenfor området |
| Rv 22 ved Hvam | 1,9 | |
| Øvrige 16 flaskehalser | under 0,5 hver | |

Hele veinettet bruker 3554 kjøretimer i morgenrushet. Bare **97 av dem (2,7 %) er
køforsinkelse på strekningene**; resten er kjøretid ved fri flyt. Modellen har ingen
kryssmodell, så den største reelle kilden til kø (lyskryss, rundkjøringer og
flettinger) er ikke med. Tiltakssøket peker derfor ut **hvor** strekningene er
fulle, men undervurderer gevinsten av å utbedre kryss. Med fast etterspørsel er
gevinsten samtidig et øvre anslag, fordi mer kapasitet over tid gir mer biltrafikk.

## Begrensninger

- **Statisk modell for én time.** Kø som bygger seg opp og forplanter seg bakover
  modelleres ikke; v/c > 1 betyr «mer enn kapasitet», ikke en kølengde.
- **Ingen kryssmodell.** Svingebevegelser, lyskryss og vikeplikt er ikke med.
  Kapasiteten ligger på strekningene.
- **Fast etterspørsel.** Ved stengninger antar modellen at alle fortsatt kjører
  samme tur. I virkeligheten reiser noen annerledes eller lar være, så
  forsinkelsen er trolig et øvre anslag.
- **Grensen for modellområdet.** Trafikk på mindre veier over grensen er ikke
  med. Omkjøringer utenfor området finnes ikke (se Fetsund bru).
- **Kalibrering mot 35 punkter** kan gi en OD-matrise som passer tellingene uten
  å være riktig andre steder. Se valideringstallene.
- **Lenker uten tellinger** (særlig lokalveier) er mindre sikre.

## Lisens for data

Veidata © OpenStreetMap-bidragsytere (ODbL). Rutenettstatistikk © SSB.
Trafikkdata © Statens vegvesen (NLOD).
