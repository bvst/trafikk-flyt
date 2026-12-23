# trafikk-flyt – trafikkmodell for Lillestrøm

Statisk trafikkmodell for morgenrushet (07–08) i Lillestrøm sentrum og omland:
Strømmen, Kjeller, Skedsmokorset, Fetsund, Lørenskog og koblingen til E6.
Modellen viser hvordan trafikken fordeler seg på dagens veinett, og hva som
skjer når en vei eller bru stenges, får lavere kapasitet eller ny fartsgrense.
Busser og tog er med (rutetider fra Entur), og folk kan bytte mellom bil og
kollektiv når reisetider, avganger, billettpris eller parkering endres.

**Metode i én setning:** soner fra SSBs 250 m-rutenett → turer fra bosatte og
sysselsatte → gravitasjonsmodell → brukerlikevekt (Frank-Wolfe, BPR) →
OD-matrisen justeres mot 35 tellepunkter fra trafikkdata.no. Bussene ligger i
veinettet som fast last, og en logit-modell fordeler reisene mellom bil og kollektiv.

## Status

| Steg | Innhold | Status |
|---|---|---|
| 1 | Veinett fra OSM, vist på kart | ferdig |
| 2 | Soner, OD-matrise (gravitasjonsmodell), trafikkfordeling, belastningskart | ferdig |
| 3 | Tellinger fra trafikkdata.no, GEH og avvik, OD-kalibrering | ferdig |
| 4 | Scenarioer, differansekart, topp 10, reisetider | ferdig |
| 5 | Webapp (FastAPI + Leaflet) med trykk-for-å-stenge | ferdig |
| 6 | Kjente planer som scenarioer + automatisk tiltakssøk | ferdig |
| 7 | Kollektiv trinn 1: busser fra rutetidene i veinettet, kollektivfelt og kollektivgate | ferdig |
| 8 | Kollektiv trinn 2: kollektivnett, valg mellom bil og kollektiv med tilbakekobling | ferdig |
| 9 | Ettermiddagsrushet 15–16 (egne tellinger, rutetider, kalibrering, scenarioer) | ferdig |
| 10 | Mikrosimulering av Lillestrøm by i SUMO (kryss, kø, busser), kalibrert mot målte busstider | ferdig |
| – | NVDB-fartsgrenser (valgfritt) | ikke gjort |

## Oppsett og kjøring

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python run_all.py          # alle stegene, ca. 15 min (data caches i cache/)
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
| `python -m data.gtfs` | rutetider fra Entur, rutemønstre 07–08 | `cache/transit/patterns.json` |
| `python -m model.calibration` | kalibrering og GEH (bussene trekkes fra tellingene) | `output/base/` |
| `python -m app.maps` | kart med belastning og tellepunkter | `output/step2_3_loading.html` |
| `python -m scenarios.run --all` | eksempelscenarioene (med valg bil/kollektiv) | `output/scenarios/<navn>/` |
| `python -m scenarios.run --all --fast-ettersporsel` | samme, men bilturene holdes faste | samme |
| `python -m scenarios.run min.yaml` | ett scenario | samme |
| `python -m scenarios.tiltak` | tester flaskehalser (+50 %), dobbel frekvens og nye kollektivfelt, og rangerer | `output/tiltak/rangering.csv`, `scenarios/tiltak/` |
| `python -m app.export_web` | data til webappen | `output/webapp/` |
| `python -m micro.build_net` | SUMO-veinett for Lillestrøm by | `cache/micro/lillestrom.net.xml` |
| `python -m micro.run` | SUMO: etterspørsel fra makromodellen, rutevalg, simulering, oppsummering | `output/micro/` |
| `python -m micro.validate` | SUMO mot målte busstider per holdeplasspar | `output/micro/buss_validering.csv` |
| `python -m micro.calibrate` | sett ned farten der bussene har mer kø enn SUMO gir | `config/micro_friksjon.json` |

## Webappen

`python -m app.server` åpner kartet på http://localhost:8000.

- Trykk på en vei, og velg **Steng**, **Halv kapasitet** eller **30 km/t**.
  Endringen gjelder begge retninger. Har veien adskilte kjørebaner, endres
  begge kjørebanene.
- Kollektiv i samme popup: **Kollektivfelt (nytt felt)** (bilene beholder
  feltene sine), **Kollektivfelt (ta et bilfelt)** (har veien bare ett felt,
  blir den stengt for bil) og **Kollektivgate** (stengt for bil, åpen for buss).
  Bussene kjører i fri flyt der.
- Panelet **Kollektivtiltak**: velg en linje og trykk **Hyppigere avganger (×2)**
  eller **Halvparten av avgangene**, eller **Halv billettpris**, **Gratis** og
  **Parkering 50 kr i sentrum**. **Vis busser i kartet** viser busser per time.
- Eller velg et ferdig scenario i nedtrekkslisten.
- **Kjør modellen** viser differansekartet (rødlilla = mer trafikk, blå =
  mindre), endringen i bilturer, kollektivreiser og kjøretimer, spart
  reisetid for alle reisende, kollektivlinjene med størst endring, de 10
  lenkene med størst økning og reisetiden mellom utvalgte steder.
- Visningene **I dag** og **Scenario** farger veiene etter belastning:
  grønn v/c ≤ 0,7, gul 0,7–0,9, rød > 0,9.
- I visningen **I dag** er tellepunktene sirkler, farget etter GEH.

Appen regner med Python-modellen via serveren når den finnes. Ellers regner den
selv i nettleseren med `app/web/solver.js`, som er samme algoritme skrevet i
JavaScript. Derfor virker den også som en statisk side, for eksempel på mobil.
De to løserne gir nesten like svar: samme kjøretimer, bilturer og spart reisetid
innenfor 0,2 t (`node tests/solver_check.js`). Et kollektivscenario tar 2–4 s.

## Struktur

```
config/
  settings.yaml        modellområde (bbox), OSM-kilder, elver
  road_classes.yaml    kapasitet, standard felt og fart per veiklasse   <- antagelser
  model.yaml           soner, turrater, gravitasjon, BPR, tellinger, kalibrering <- antagelser
  transit.yaml         rutetider, kollektivnett, reisemiddelvalg               <- antagelser
data/                  nedlasting og bearbeiding (OSM, SSB, trafikkdata.no, Entur GTFS)
model/                 soner, nettverk, etterspørsel, Frank-Wolfe, kalibrering,
                       transit.py (busser og kollektivnett), modechoice.py (bil/kollektiv)
scenarios/             scenario-format, kjøring, examples/*.yaml
app/                   kart (folium), webapp (web/), FastAPI-server, eksport
micro/                 mikrosimulering i SUMO: nett, etterspørsel, kjøring, kart
config/micro.yaml      område, lysregulering og simulering for SUMO              <- antagelser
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
| Rutetider for buss og tog (Ruter, Vy, Flytoget) | Entur, åpne rutedata (GTFS, NLOD), `storage.googleapis.com/marduk-production/outbound/gtfs/` | **planlagt** (rutetabell) |
| Kollektivandel i dag | Reisevaneundersøkelser: Lillestrøm kommunes sykkelstrategi (2021) oppgir 16 % kollektiv og over 70 % bil for bosatte i kommunen (2020); Oslo/Akershus samlet ca. 21 % | **antatt** ut fra undersøkelser |

**Rutetidene.** Modellen bruker én vanlig hverdag (tirsdag–torsdag) 3–75 dager
fram i tid, valgt automatisk: dagen uten buss for tog og med flest togavganger.
Nå er det onsdag 6. januar 2027. Turer 07–08 som stopper i området, slås sammen
til 95 rutemønstre: 262 bussavganger og 28 togavganger i timen (L1 4 i timen hver
vei, R12, R13, R14, RE10, RE11, FLY1).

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
| Etterspørsel i scenarioer | nytt reisemiddel (bil/kollektiv), men ikke nytt mål eller tidspunkt | – |
| Buss i veinettet | 1 buss = 2,5 personbiler (pcu); holdeplass knyttes til vei innen 150 m | `transit.yaml` |
| Bussens kjøretid | målt (Entur sanntid), ellers rutetabellen, + endring i veitid langs strekningen; uten vei: +30 min | `transit.yaml` |
| Gange til holdeplass | 4,5 km/t, omvei × 1,3, holdeplasser innen 800 m (minst 2, opptil 1500 m) | `transit.yaml` |
| Generalisert kollektivtid | gange × 2 + venting × 2 (halve intervallet, maks 15 min) + 5 min per påstigning + tid om bord | `transit.yaml` |
| Kollektivandel i dag (07–08) | 20 % for reiser inne i området, 30 % inn/ut | `transit.yaml` |
| Tidskoeffisient (logit) | −0,04 per generalisert minutt | `transit.yaml` |
| Tidsverdi | 100 kr/t; billett 25 kr per reise | `transit.yaml` |

Første anslag for turratene (0,12 / 0,18) ga ca. 1,8 ganger for mye trafikk mot
tellingene, så de er skalert ned. Kalibreringen justerer resten.

## Kalibrering og validering (steg 3)

OD-celler hvis rute passerer tellepunkter skaleres med det geometriske snittet
av telling/modell, dempet, i 12 runder med ny trafikkfordeling hver gang. Hvert
fjerde tellepunkt (8 av 35) brukes ikke i kalibreringen, bare til validering.

| | Punkter | Median GEH | GEH < 5 | Snitt abs. avvik | R² |
|---|---|---|---|---|---|
| Før, kalibreringspunkter | 27 | 13,2 | 26 % | 52 % | 0,81 |
| Før, valideringspunkter | 8 | 14,5 | 0 % | 63 % | 0,70 |
| Etter, kalibreringspunkter | 27 | 1,3 | 85 % | 5 % | 0,98 |
| **Etter, valideringspunkter** | 8 | 10,4 | 25 % | 41 % | 0,92 |

Tellingene inneholder busser. Kalibreringen trekker derfor bussene fra tellingen
(målet er biltrafikken), og sammenligningen bruker biler + busser.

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
  - action: close                    # close | capacity | speed | bus_lane | transit_only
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

Kollektivtiltak skrives på samme måte:

```yaml
  - action: bus_lane          # kollektivfelt: bussen kjører i fri flyt
    select: {name_contains: Strømsveien}
    take_lane: false          # false = nytt felt; true = bilene mister et felt
  - action: transit_only      # kollektivgate: stengt for bil, åpen for buss
    links: [1406, 1411]
  - action: frequency         # avganger × factor
    lines: ["100", "110"]
    factor: 2.0
  - action: fare              # billettpris × factor
    factor: 0.5
  - action: parking           # kr per biltur som ender i området
    select: {area: [59.948, 59.962, 11.035, 11.062]}
    nok: 50
```

Resultater for eksempelscenarioene, 07–08. Kjøretimer = bilenes kjøretimer i
veinettet. Spart reisetid = alle reisende, bil og kollektiv (se under).

| Scenario | Kjøretimer | Bilturer | Spart reisetid | Merknad |
|---|---|---|---|---|
| Steng Lillestrømbrua | +109 t (+3,1 %) | −28 | −120 t | Trafikken flytter til Rælingsbrua og Brogata; 1 bussrute legges om |
| 30 km/t i Lillestrøm sentrum | +67 t (+1,9 %) | +10 | −86 t | Mer trafikk på Rv 22 Fetveien rundt sentrum; bussene blir også tregere |
| Rv 159 halv kapasitet | +35 t (+1,0 %) | −16 | −38 t | |
| Steng Rælingsbrua | +8 t (+0,2 %) | +13 | −14 t | 11 bussrute-strekninger legges om |
| Steng Fetsund bru | **ikke meningsfullt** | | | 749 bilturer/t kommer ikke frem, fordi omkjøringen (via Sørumsand) ligger utenfor modellområdet |

## Planer og tiltak (steg 6)

### Kjente planer, lagt inn som scenarioer (`scenarios/examples/plan_*.yaml`)

| Scenario | Kilde | Status | Kjøretimer 07–08 |
|---|---|---|---|
| Ny Glomma-bru Fetsund, to felt i hver retning, Gardervegen–Kringenkrysset (3,1 km, ny bru rett sør for dagens) | [Statens vegvesen: Rv. 22 Glommakryssing](https://www.vegvesen.no/vegprosjekter/riksveg/rv22glommakryssing/) | Reguleringsplan sendt kommunen juni 2026, vedtak trolig 2027, byggestart tidligst des. 2029, åpning vinter 2034, 5,1 mrd. kr, bompenger | −0,6 t |
| Sørumsgata i anleggsperioden 2027: ett felt med lysregulering (40 % kapasitet i begge retninger) | Nye vannledninger, etappevis fra Fetveien mot sentrum ([RB 18.11.2026](https://www.rb.no/stenger-ett-felt-i-lillestrom-slik-skal-de-handtere-trafikken/s/80-43-112591)) | Midlertidig, start 2027 | ±0 t |
| Jonas Lies gate som kollektivgate mellom rundkjøringene i Brogata og Adolph Tidemands gate (lenke 1406 og 1411) | Detaljregulering for Romerike helsebygg og Lillestrøm bussterminal, omtalt i [forslag til planprogram for Lillestrøm knutepunkt (mars 2026)](https://www.lillestrom.kommune.no/contentassets/0001171110de4d659a3ddf0e4c0c3495/forslag-til-planprogram-for-lillestrom-knutepunkt_170326.pdf); gata sperres for bil i byggeperioden på fire år ([RB 26.12.2025](https://www.rb.no/vil-stenge-bussterminalen-i-fire-ar/s/5-43-2640233)) | Offentlig ettersyn 2023, andregangsbehandling ventet 2026 | +4,8 t |
| Eldre forslag: Brogata og Jonas Lies gate bilfrie | [Byutviklingsplan for Lillestrøm by (2017)](https://cms12.regjeringen.no/contentassets/62e1339af1864218bc6b6719680579de/2017-28-lillestrom-byutviklingsplan-for-lillestrom-by.pdf) | Forslag fra 2017; fant ingen egen oppfølging. Lagt inn som kollektivgate (bussene kjører fortsatt) | +18,0 t |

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

**Jonas Lies gate og bussene.** Kollektivgaten gir ingen målbar gevinst for bussene i
modellen, fordi gata ikke har kø i dag. Bussene blir ikke tregere, men heller ikke raskere.

### Automatisk tiltakssøk (`python -m scenarios.tiltak`)

Tre typer tiltak testes, hver for seg, med valg mellom bil og kollektiv:

1. **Flaskehalser:** lenker med v/c ≥ 0,85 i dag slås sammen til flaskehalser. De 15
   med mest forsinkelse testes med +50 % kapasitet (ett ekstra felt eller større kryss).
2. **Hyppigere avganger:** de 8 linjene med flest passasjerer i modellen får dobbelt så
   mange avganger.
3. **Kollektivfelt:** nytt felt (bilene beholder sine) i de 5 gatene der bussene har
   mest forsinkelse i dag.

Rangert etter **netto spart reisetid for alle reisende** (bil og kollektiv), med
endringen i billett- og parkeringsinntekter regnet om med tidsverdien. Bygge- og
driftskostnader er ikke med. De tre beste av hver type lagres i `scenarios/tiltak/`
og vises i webappen.

| Tiltak | Kjøretimer spart | Bilturer | Netto spart reisetid | Merknad |
|---|---|---|---|---|
| Dobbel frekvens buss 100 (Kjeller–Oslo bussterminal) | 29,9 t | −259 | 236 t | 12 → 24 avganger i timen |
| Dobbel frekvens buss 310 | 23,8 t | −200 | 187 t | |
| Dobbel frekvens L1 (tog) | 29,8 t | −189 | 169 t | |
| Dobbel frekvens buss 360, 400, 110, 300, 340 | 8–30 t | −60 til −186 | 49–151 t | |
| Starveien / E6-rampene ved Karihaugen (+50 %) | 10,9 og 8,0 t | 0 | 11 og 8 t | Nær modellgrensen, usikkert |
| Nordbyveien (Fv 158) ved Hvam (+50 %) | 2,4 t | 0 | 3 t | |
| Nye kollektivfelt (Trondheimsveien, Sykehusveien m.fl.) | under 1 t | 0 | under 1 t | Lite kø på strekningene i dag |

Hyppigere avganger slår veitiltakene med god margin, fordi både de som allerede reiser
kollektivt (kortere ventetid) og bilistene (mindre kø) får gevinsten. Driftskostnaden
er ikke med: én ekstra avgang i timen på en linje koster penger hver dag.

Hele veinettet bruker 3539 kjøretimer i morgenrushet. Bare **97 av dem (2,7 %) er
køforsinkelse på strekningene**; resten er kjøretid ved fri flyt. Modellen har ingen
kryssmodell, så den største reelle kilden til kø (lyskryss, rundkjøringer og
flettinger) er ikke med. Tiltakssøket peker derfor ut **hvor** strekningene er
fulle, men undervurderer gevinsten av å utbedre kryss. Mer veikapasitet gir dessuten
over tid mer biltrafikk (nye mål, nye tidspunkt), som modellen ikke fanger.

## Kollektiv (trinn 1 og 2)

### Trinn 1: busser i veinettet

- Rutetidene (Entur GTFS) gir hvert rutemønster med holdeplasser, kjøretid mellom
  holdeplassene og avganger 07–08 (`data/gtfs.py`).
- Bussene legges på veinettet: hver holdeplass knyttes til en av de nærmeste
  veinodene (ikke motorvei), og bussen kjører raskeste vei mellom holdeplassene.
  Strekninger med mer enn 3 ganger luftlinjen + 200 m droppes. 897 av 955
  strekninger ligger på veinettet.
- Bussene er en **fast last** i kapasiteten: 1 buss = 2,5 biler. I et
  **kollektivfelt** eller en **kollektivgate** tar bussen ingen kapasitet fra bilene
  og kjører i fri flyt.
- Bussens kjøretid = målt kjøretid + (veitid i scenarioet − veitid i dag) langs
  strekningen. Målt kjøretid er medianen fra Enturs sanntidsdata i modelltimen (07–08 / 15–16,
  `data/sanntid.py`); rutetabellen brukes der det ikke er målt. Morgen: 836 av 955 buss-strekninger
  er målt, ettermiddag 756 av 850 (11.–18.12.2026).
- **Umodellert kø.** Målt køtid = målt rush minus målt kveld. Veimodellen har ikke kryss og gir
  ofte mindre kø enn det. Forskjellen (morgen 372, ettermiddag 819 bussminutter per time i hele
  området) følger strekningen: et kollektivfelt eller en kollektivgate fjerner den for den delen
  av strekningen som får eget felt. Endringer i biltrafikken påvirker bare den modellerte køen.
  Bilenes reisetid er ikke justert (det finnes ingen målte biltider). Tiltakssøket velger gater
  for kollektivfelt etter målt bussforsinkelse. Kollektivfelt ga før nesten ingen gevinst; nå gir
  nytt kollektivfelt i Strømsveien netto 48 timer om ettermiddagen (før 0,6) og 10 om morgenen.
- Stenges en vei bussen bruker, legges bussen om. Finnes ingen vei, får strekningen
  30 min ekstra.

### Trinn 2: kollektivnett og valg mellom bil og kollektiv

- **Kollektivnettet** (`model/transit.py`): gange fra sonen til holdeplasser, venting,
  påstigning, kjøring, avstigning og gange mellom holdeplasser ved bytte (inntil 300 m).
  Ruter som krysser grensen kobles til eksterne soner i samme retning (innen 5 km).
  Tog er med på samme måte, med rutetabellens tider.
- **Reisemiddelvalg** (`model/modechoice.py`): inkrementell logit. Dagens bilturer
  (kalibrert mot tellinger) og dagens kollektivandel gir totalt antall reiser per
  OD-par. I et scenario endres andelen bare ut fra endringene i reisetid, venting,
  pris og parkering. Konstantene kalibreres slik at kollektivandelen blir 20 %
  inne i området og 30 % inn/ut. Det gir 6 619 kollektivreiser og 24 489 bilturer
  07–08. Gjennomgangstrafikk og par uten kollektivtilbud holdes fast.
- **Kontroll av følsomheten:** tidskoeffisienten −0,04 per generalisert minutt gir
  priselastisitet −0,40, elastisitet for tid om bord −0,25 og for generalisert
  reisetid −1,26. De to første er innenfor det norske studier vanligvis finner
  (pris ca. −0,3 til −0,5).
- **Tilbakekobling:** færre biler → mindre kø → raskere busser og biler → nytt
  valg. Gjentas til under 0,05 % av bilturene bytter (vanligvis 2–4 runder, MSA).
- **Spart reisetid for alle reisende** måles som endring i logsum (konsumentoverskudd),
  i timer. **Netto** tar også med endringen i billett- og parkeringsinntekter,
  regnet om med 100 kr/t, siden dette er penger som bare flyttes.

Eksempler (`scenarios/examples/kollektiv_*.yaml`):

| Scenario | Bilturer | Kollektivreiser | Kjøretimer | Spart reisetid | Netto |
|---|---|---|---|---|---|
| Halv billettpris | −1394 | +1394 | −184 t | 925 t | 272 t (inntekter −65 000 kr) |
| Dobbel frekvens buss 100 og 110 | −289 | +289 | −33 t | 190 t | 262 t |
| L1-toget dobbelt så ofte | −189 | +189 | −30 t | 122 t | 169 t |
| 50 kr parkering i sentrum | −693 | +693 | −86 t | −759 t | 18 t |
| Nytt kollektivfelt Strømsveien | 0 | 0 | −0,1 t | 0,3 t | 0,3 t |
| Kollektivfelt Strømsveien, tar et bilfelt | −79 | +79 | +167 t | −179 t | −160 t |

**Kollektivfelt** gir lite i modellen fordi strekningene der bussene kjører, har lite
kø, og fordi modellen ikke har kryss. I virkeligheten står bussene mest i kø i kryss
og ved påkjøringer, så gevinsten er trolig for lav. Tar kollektivfeltet et bilfelt,
taper bilistene mye mer enn bussene vinner.

### Hvor står bussene i kø?

Modellen har ingen kryss, så den kan ikke selv si hvor bussene blir forsinket. Webappen
har derfor et eget kartlag, **Hvor står bussene i kø?**, med to kilder:

Begge finnes for morgenrushet (07–08) og ettermiddagsrushet (14:30–17). Tellingene på
de 33 tellepunktene i området (12 hverdager i oktober–november 2026) viser at
ettermiddagen har mest trafikk: timen 15–16 har 12 % mer enn 07–08, og 14–17 ligger
alle over 90 % av toppen. Mønsteret er annerledes: Kringen (Fetsund), Nitelva bru,
Strømsveien ved Lørenskog og Varemessa har 1,6–2,2 ganger så mye trafikk som om
morgenen, mens E6, Skedsmokorset og Hvam har mindre.

- **Planlagt rushforsinkelse** (`python -m data.gtfs`, `rush_delay`): Ruters planlagte
  kjøretid mellom to holdeplasser i rushet minus samme strekning etter kl. 19.
  Ruter legger inn ekstra tid der bussene pleier å bli forsinket. Grovt, fordi
  rutetabellen er i hele minutter. Til sammen bare ca. 290 bussminutter ekstra i
  timen om morgenen og 390 om ettermiddagen. Morgen: mest på Lørenskog sentrum → Knatten,
  Ahus → Vittenberg, Kjeller bru, Strømmen–Kjeller, Brauterkrysset og innkjøringen til
  bussterminalen. Ettermiddag: Hestefaret → Skedsmokorset (+4 min per buss), Strømmen
  stasjon, Ahus, Kjeller, Torgenholtet og Hovinbakken.
- **Målt rushforsinkelse** (`data/sanntid.py`): faktiske passeringstider fra Enturs
  sanntidsdata (reiseplanlegger-API-et). API-et beholder faktiske tider bare i omtrent en
  time, så de hentes hver time i periodene (07:41–09:41, 14:41–17:41, 19:41–21:41) med
  `python -m data.sanntid hent auto`, og hver henting slås sammen med dagens fil i `data/sanntid/`.
  Forsinkelse = faktisk kjøretid i rushet minus kjøretid om kvelden 19–21:30, **først median
  per dag, så median over dagene**, så én dag ikke styrer resultatet. **Hendelser** (ulykke,
  snø, stengt vei) holdes utenfor: en halvtime der bussene i hele området i median er mer enn
  7 min forsinket, tas ikke med (vanlig er 2–6 min). `python -m data.sanntid hendelser` lister
  dem, for eksempel mandag 14.12.2026 kl. 15:30–17:30 (8–14 min, kø fra Skjetten). Juleferien
  tas ikke med. **Avviksmeldinger** fra Ruter (Entur SIRI-SX, åpent) for områdets linjer,
  holdeplasser og busser lagres ved hver henting i `data/sanntid/avvik/` (API-et viser bare aktive
  meldinger), og `hendelser` viser årsakene fra meldingene og **været** fra Meteorologisk institutt
  (`data/vaer.py`, Frost-API-et, krever gratis klient-ID). Eksempel: mandag 14.12. kom snøen ca. kl. 16
  i −8 °C, den første nedbøren den dagen – trolig årsaken til forsinkelsene. `python -m data.sanntid oppsummer [rush|ettermiddag] [--med-hendelser]` viser
  de verste strekningene; `python -m app.export_web` legger dem i kartet.

**Passasjertall per linje** (`linjer.csv` i hvert scenario og i webappen) er fordelt
alt-eller-ingenting: alle mellom to soner tar raskeste reisevei. Derfor kan
passasjerer hoppe mellom parallelle linjer. Summen over flere linjer er sikrere enn
tallet for én linje.

## Ettermiddagsrushet (15–16)

Hele modellen finnes også for ettermiddagen. Velg periode med en miljøvariabel:

```bash
TRAFIKK_PERIODE=ettermiddag python -m data.trafikkdata     # tellinger 15–16
TRAFIKK_PERIODE=ettermiddag python -m model.calibration    # rutetider 15–16 + kalibrering
TRAFIKK_PERIODE=ettermiddag python -m scenarios.run --all
TRAFIKK_PERIODE=ettermiddag python -m scenarios.tiltak     # lagrer i scenarios/tiltak_ettermiddag/
TRAFIKK_PERIODE=ettermiddag python -m app.export_web       # output/webapp/data_ettermiddag.json
```

Resultatene havner i `output/ettermiddag/`. Overstyringene står under `periods:` i
`config/model.yaml` og `config/transit.yaml`. `run_all.py` kjører begge periodene.
I webappen velger du **Morgen 07–08** eller **Ettermiddag 15–16** øverst.

**Hvorfor 15–16:** timen med mest trafikk på tellepunktene i området (se over).

**Startmatrise:** morgenens kalibrerte OD-matrise speilet (turen hjem er morgenturen
motsatt vei), skalert med forholdet mellom tellingene 15–16 og 07–08 (1,12). Den treffer
allerede ganske godt før kalibreringen (median GEH 9,0, R² 0,93), og kalibreringen mot
tellingene 15–16 justerer resten (handel, henting, fritid).

| | Punkter | Median GEH | GEH < 5 | Snitt abs. avvik | R² |
|---|---|---|---|---|---|
| Før, kalibreringspunkter | 27 | 9,0 | 33 % | 26 % | 0,93 |
| Før, valideringspunkter | 8 | 8,3 | 38 % | 30 % | 0,92 |
| Etter, kalibreringspunkter | 27 | 1,7 | 78 % | 6 % | 0,98 |
| **Etter, valideringspunkter** | 8 | 11,0 | 38 % | 36 % | 0,91 |

Valideringspunktene blir litt dårligere av kalibreringen (8,3 → 11,0): justeringen mot
kalibreringspunktene flytter trafikk bort fra Solheimveien i Lørenskog sentrum (modellen
har 400 mot 1258 talt) og til Nordbyveien (2315 mot 1368). Ettermiddagen er altså ikke
sikrere enn morgenen; resultatene bør leses med samme forsiktighet.

**Morgen og ettermiddag sammenlignet:**

| | Morgen 07–08 | Ettermiddag 15–16 |
|---|---|---|
| Bilturer | 24 489 | 28 350 (+16 %) |
| Kollektivreiser | 6 619 | 7 765 |
| Kjøretimer i veinettet | 3 539 | 3 939 (+11 %) |
| Lenker over kapasitet (v/c > 1) | 44 | 90 |

| Scenario | Morgen: kjøretimer / netto | Ettermiddag: kjøretimer / netto |
|---|---|---|
| Halv billettpris | −184 t / 272 t | −215 t / 328 t |
| Dobbel frekvens buss 100 og 110 | −33 t / 262 t | −38 t / 300 t |
| L1-toget dobbelt så ofte | −30 t / 169 t | −32 t / 180 t |
| Steng Lillestrømbrua | +109 t / −112 t | +124 t / −127 t |
| Ny Glomma-bru Fetsund | −0,6 t / 0,7 t | −0,8 t / 0,9 t |
| Jonas Lies gate kollektivgate | +4,8 t / −4,8 t | +9,7 t / −10,1 t |
| Kollektivfelt Strømsveien, tar et bilfelt | +167 t / −160 t | +231 t / −214 t |

Det samme mønsteret, men større utslag om ettermiddagen fordi det er mer trafikk.
**Fetsund-brua gir fortsatt nesten ingenting** i modellen, også om ettermiddagen: brua
har v/c rundt 0,6. Køen der sitter trolig i kryssene, som modellen ikke har.
Tiltakssøket finner andre flaskehalser om ettermiddagen: **Nordbyveien/Skjettenveien ved
Sagdalen** (+50 % kapasitet: 18 t netto) og Trondheimsveien ved Hvam (12 t, nær grensen).
Hyppigere avganger på buss 100, 310 og L1 er fortsatt de beste tiltakene.

## Mikrosimulering av Lillestrøm by (SUMO)

Makromodellen har ikke kryss. Derfor er Lillestrøm by (sentrum, Lillestrømbrua, Varemessa,
Rv 159-krysset, Fetveien til Kjeller) også bygd i [SUMO](https://eclipse.dev/sumo/).
SUMO simulerer hver bil og buss med felt, vikeplikt, rundkjøringer og lyskryss. Modellen
er kalibrert mot tellingene og mot målte busstider fra sanntidsdataene.

```bash
pip install eclipse-sumo sumolib       # står i requirements.txt
python -m micro.run --rebuild          # nett + etterspørsel + rutevalg + simulering, ca. 8 min
TRAFIKK_PERIODE=ettermiddag python -m micro.run --rebuild-demand
python run_all.py --sumo               # eller alt sammen
```

**Slik er modellen bygd**

| Del | Hvordan | Kilde / antagelse |
|---|---|---|
| Veinett | `netconvert` fra samme OSM-utdrag (BBBike), felt, svingefelt, svingeforbud, rundkjøringer | OSM. 1980 kanter, 898 noder, 18 rundkjøringer |
| Rundkjøringer | i tofelts rundkjøringer med tofelts utkjøring får indre felt kjøre ut i indre felt (13 utkjøringer). `netconvert` lar ellers bare ytre felt kjøre ut, og da får rundkjøringene på hovedveiene omtrent halv kapasitet | rettet i `micro/build_net.py` |
| Lyskryss | de 14 signalene i OSM (7 kryss + gangfeltlys). Programmet er ikke åpne data: trafikkstyrt, 90 s syklus | ANTAGELSE (`config/micro.yaml`) |
| Biler | delområde-uttrekk fra makromodellens likevekt: hver OD-rute som går gjennom området blir en tur fra der den kommer inn (eller sonen) til der den går ut | kalibrert OD (morgen/ettermiddag) |
| Bilførere | tidssteg 0,5 s, `sigma` 0,2, `jmTimegapMinor` 0,5 s, `impatience` 0,3 | kalibrert mot målte busstider (under) |
| Rutevalg i området | dynamisk likevekt i SUMO (`duaIterate`, 10 runder). SUMO velger selv rute ut fra kø og kryss | |
| Busser | 37 rutemønstre, 115 busser per time fra rutetabellen, stopper 20 s ved hver holdeplass. Holdeplassene legges på kantene som gir kortest samlet rute (ikke bare nærmeste kant) | Entur GTFS; stopptid ANTAGELSE |
| Bussenes fart | akselerasjon 0,8 og brems 1,0 m/s², 80 % av fartsgrensen | kalibrert: samme kjøretid uten kø som målt om kvelden |
| Tid | 15 min oppvarming, timen som måles, 10 min nedkjøring | |

**Resultater** (`output/micro/`, `output/ettermiddag/micro/`): `kart.html` (tidstap per gate og
de 15 verste kryssene), `kryss.csv`, `tilfarter.csv`, `tellinger.csv`, `busser.csv`,
`buss_validering.csv`, `kanter.geojson` og `summary.json`. Tidstap i en kø regnes til krysset som
stopper køen, og alle nodene i en rundkjøring regnes som ett kryss.

| | Morgen 07–08 | Ettermiddag 15–16 |
|---|---|---|
| Bilturer i området i timen | 8054 | 8954 |
| Snitt reisetid i området / tidstap | 5,4 / 1,6 min | 5,8 / 1,5 min |
| Sum tidstap (kjøretøytimer) | 214 | 216 |
| Biler som fortsatt kjører når perioden er over | 887 | 903 |
| Median GEH, 9 tellepunkter: SUMO / makro | 2,7 / 1,3 | 3,0 / 2,0 |
| Kryss med mest tidstap | rundkjøringene i begge ender av Lillestrømbrua, Fetveien/Skedsmo kirkevei, Fetveien/Storgata | de samme fire |

**Kalibrering mot målte busstider** (`python -m micro.validate`, kjøres også av `micro.run`).
For hvert par av holdeplasser sammenlignes kjøretiden i SUMO med den målte (Entur sanntid, samme
klokketime, median av dagene). Køtid er kjøretid i rushet minus kjøretid uten kø: målt som
rush minus kveld, i SUMO som full simulering minus en simulering med bare bussene.

| | Morgen | Ettermiddag |
|---|---|---|
| Holdeplasspar som sammenlignes | 69 | 71 |
| Kjøretid uten kø, bussminutter/time: målt kveld / SUMO | 512 / 487 | 496 / 464 |
| Kjøretid i rushet: målt / SUMO | 572 / 536 | 700 / 649 |
| Køtid: målt / SUMO | 60 / 48 | 204 / 185 |
| Snitt avvik i køtid per par | 0,19 min | 0,10 min (0,45 uten friksjon) |
| Snitt avvik i kjøretid per par (første versjon) | 0,27 min (1,68) | 0,28 min (1,08) |
| Par der SUMO bommer mer enn 2 min på køtiden | 0 | 0 |

Første versjon (desember 2026) hadde tre feil som målingene avslørte:
1. **Rundkjøringene hadde halv kapasitet** (bare ytre felt fikk kjøre ut). Det ga 40 min kø på Nedre
   Rælingsveg om morgenen, der bussene i virkeligheten bruker 1,4 min. Etter rettingen: 2,5 min.
2. **Vikeplikt slapp for få gjennom** med SUMOs standardverdier (1 s tidssteg, nølende førere).
3. **Holdeplasser lå på feil kant** (feil kjøreretning eller parallellgate), så noen busser måtte snu
   eller kjøre en sløyfe. Det så ut som 2–5 min kø som ikke finnes.

**Målt friksjon om ettermiddagen** (`python -m micro.calibrate`, lagret i `config/micro_friksjon.json`).
Etter rettingene hadde SUMO fortsatt nesten ingen kø i sentrum om ettermiddagen (35 bussminutter per
time mot 204 målt). Modellen mangler fotgjengere i gangfeltene, virkelige lysprogram, varelevering og
parkering, og sentrumstrafikken er usikker (tellepunktene ligger på hovedveiene rundt). Derfor er farten
satt ned på strekningene der bussene har mer kø enn SUMO ga, til bussenes kjøretid blir som målt:
- 224 kanter, 15,6 km av 200 km vei. Farten gjelder alle kjøretøy (variabelt fartsskilt i SUMO).
- Sterkest på Rælingsbrua (13 % av fartsgrensen), Nedre Rælingsveg ved brua (34 %), Adolph Tidemands
  gate (33 %), Solheimsgata, Sørumsgata, Alexander Kiellands gate og Jonas Lies gate (36–45 %).
- Linje 360 Eikeliveien–bussterminalen: 8,7 min i SUMO mot 10,0 målt (1,8 uten friksjon).
- Om morgenen trengs ingen friksjon.
- **Forbehold:** friksjonen sier at det går sakte der, ikke hvorfor. Et tiltak som fjerner årsaken
  (nytt lysprogram, færre gangfelt, mindre trafikk) gir derfor ikke kortere kø i modellen av seg selv.
  Tiltak som flytter bussene bort fra strekningen, eller gir dem eget felt, kan vurderes.
- Kjør `micro.calibrate` på nytt når det er samlet inn flere dager, og deretter `micro.run`.

**Hvor god er den nå?**
- Begge rushperiodene stemmer nå godt mot busstidene, og morgenen også mot tellingene
  (Dammensvika 1258 mot 1308 telt, før 644).
- Om ettermiddagen får Dammensvika for mye trafikk (1481 mot 1210): biler velger Nedre Rælingsveg
  sørover når sentrum går sakte.
- Rv 159 ved Varemessa får fortsatt for lite trafikk (ettermiddag 1729 mot 2090), rampene der treffer dårlig.
- Lysprogrammene er antagelser.

## Begrensninger

- **Statisk modell for én time.** Kø som bygger seg opp og forplanter seg bakover
  modelleres ikke; v/c > 1 betyr «mer enn kapasitet», ikke en kølengde.
- **Ingen kryssmodell i makromodellen.** Svingebevegelser, lyskryss og vikeplikt er ikke med;
  kapasiteten ligger på strekningene. For Lillestrøm by finnes SUMO-modellen (over), som har kryss.
- **Reisemiddelvalg bare mellom bil og kollektiv.** Folk bytter ikke reisemål eller
  tidspunkt, og sykkel og gange er ikke med. Kollektivandelen i dag er antatt ut fra
  reisevaneundersøkelser, ikke målt per OD-par. Ingen trengsel om bord.
- **Busser i kryss.** Bussenes forsinkelse i kryss er med som målt «umodellert kø» (se over), men
  modellen vet ikke hvor på strekningen køen står. Et kollektivfelt regnes å fjerne køen i forhold
  til hvor stor del av strekningen det dekker. Står køen bare i krysset i enden, blir gevinsten
  for stor for et kort felt og for liten for et felt bare ved krysset.
- **Grensen for modellområdet.** Trafikk på mindre veier over grensen er ikke
  med. Omkjøringer utenfor området finnes ikke (se Fetsund bru).
- **Kalibrering mot 35 punkter** kan gi en OD-matrise som passer tellingene uten
  å være riktig andre steder. Se valideringstallene.
- **Lenker uten tellinger** (særlig lokalveier) er mindre sikre.

## Lisens for data

Veidata © OpenStreetMap-bidragsytere (ODbL). Rutenettstatistikk © SSB.
Trafikkdata © Statens vegvesen (NLOD). Rutedata © Entur (NLOD).
