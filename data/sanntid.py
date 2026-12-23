"""Målt bussforsinkelse fra Enturs sanntidsdata.

  python -m data.sanntid hent auto      # perioden som pågår eller nettopp er ferdig
  python -m data.sanntid hent rush      # avganger 06:30–09:30 i dag
  python -m data.sanntid hent ettermiddag  # avganger 14:00–17:30 i dag
  python -m data.sanntid hent kveld     # avganger 18:30–21:30 i dag

VIKTIG: API-et beholder faktiske tider bare i omtrent en time etter passeringen. Hent derfor
hver time i perioden (f.eks. 07:41, 08:41, 09:41). Hver henting slås sammen med det som
allerede ligger i dagens fil.
  python -m data.sanntid oppsummer      # forsinkelse per holdeplasspar, alle dager samlet
  python -m data.sanntid hendelser      # halvtimer med unormalt store forsinkelser (holdes utenfor)
                                        # og avviksmeldingene fra Ruter i samme tidsrom
  python -m data.sanntid avvik          # hent bare avviksmeldingene (gjøres også av «hent»)

Avviksmeldinger: Enturs SIRI-SX (åpent) gir bare meldinger som er aktive nå eller nylig, så
de lagres ved hver henting i data/sanntid/avvik/<dato>.json, for linjene og holdeplassene i
området (data/sanntid/omraade.json). Meldingen sier ofte årsaken («mye trafikk og kø»,
«uforutsette forhold», «veiarbeid»).

Enturs reiseplanlegger-API (åpent, krever bare en klientnavn-header) gir for hver
holdeplass når bussene faktisk kom og gikk, også for avganger tidligere samme dag.
Vi henter alle bussholdeplassene i modellområdet og lagrer passeringene i
data/sanntid/<dato>_<periode>.csv.gz (i git, små filer).

Forsinkelse per holdeplasspar = median faktisk kjøretid (avgang A -> ankomst B) for
busser som går fra A i rushet (morgen 07–08, ettermiddag 14:30–17), minus median faktisk
kjøretid for samme par om kvelden (19–21:30), da det er lite kø. Først median per dag,
så median over dagene, slik at én dag med mange passeringer ikke styrer resultatet.
Halvtimer med en hendelse (median forsinkelse over INCIDENT_LATE_MIN i hele området)
holdes utenfor og listes for seg:  python -m data.sanntid hendelser
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import logging
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

log = logging.getLogger(__name__)
API = "https://api.entur.io/journey-planner/v3/graphql"
HEADERS = {"ET-Client-Name": "trafikk-flyt-modell", "Content-Type": "application/json"}
TZ = ZoneInfo("Europe/Oslo")
SX_API = "https://api.entur.io/realtime/v1/rest/sx"
SX_DATASETS = ["RUT"]
_NS = {"s": "http://www.siri.org.uk/siri"}
_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
DIR = Path(__file__).parent / "sanntid"
PERIODS = {"rush": ("06:30", 3 * 3600), "ettermiddag": ("14:00", int(3.5 * 3600)), "kveld": ("18:30", 3 * 3600)}
WINDOWS = {"rush": (7 * 60, 8 * 60), "ettermiddag": (14 * 60 + 30, 17 * 60),
           "kveld": (19 * 60, 21 * 60 + 30)}   # avgang fra A, minutter
MIN_OBS = 5          # minst så mange passeringer i hver periode for å bruke et holdeplasspar
# Hendelser (ulykke, snø, stengt vei): en halvtime der bussene i området i median er mer enn
# så mange minutter forsinket, regnes som unormal og holdes utenfor. Vanlige hverdager ligger på
# 2–6 min (des. 2026); mandag 14.12. kl. 15:30–17:30 lå på 8–14 min.
INCIDENT_LATE_MIN = 7.0

QUERY = """query($ids: [String]!, $start: DateTime!, $range: Int!) {
  quays(ids: $ids) { id estimatedCalls(startTime: $start, timeRange: $range, numberOfDepartures: 300,
                                       includeCancelledTrips: false) {
    stopPositionInPattern realtime aimedArrivalTime aimedDepartureTime actualArrivalTime actualDepartureTime
    serviceJourney { id line { publicCode transportMode } } date } } }"""


# Juleferie o.l.: lagres, men tas ikke med i oppsummeringen (ikke vanlige hverdager)
EXCLUDE = [("2026-12-19", "2027-01-03")]


def bus_quays() -> list[str]:
    """Bussholdeplasser i modellområdet. Lagres i data/sanntid/quays.json, slik at
    innsamlingen ikke trenger rutedataene (cache/) for å kjøre."""
    f = DIR / "quays.json"
    if f.exists():
        return json.loads(f.read_text())
    from .gtfs import build_patterns
    p = build_patterns()
    ids = sorted({s for q in p["patterns"] if q["mode"] == "bus" for s in q["stops"]})
    DIR.mkdir(exist_ok=True)
    f.write_text(json.dumps(ids))
    return ids


def _min(ts: str | None, day: dt.date) -> float:
    """ISO-tid -> minutter etter midnatt (lokal tid) på servicedagen."""
    if not ts:
        return np.nan
    t = dt.datetime.fromisoformat(ts).astimezone(TZ)
    return (t - dt.datetime.combine(day, dt.time(), TZ)).total_seconds() / 60


def fetch(period: str, day: dt.date | None = None) -> Path:
    day = day or dt.datetime.now(TZ).date()
    hhmm, rng = PERIODS[period]
    start = dt.datetime.combine(day, dt.time.fromisoformat(hhmm), TZ).isoformat()
    ids = bus_quays()
    rows = []
    for k in range(0, len(ids), 40):
        batch = ids[k:k + 40]
        for attempt in range(4):
            try:
                r = requests.post(API, headers=HEADERS, timeout=60,
                                  json={"query": QUERY, "variables": {"ids": batch, "start": start, "range": rng}})
                r.raise_for_status()
                data = r.json()
                if "errors" in data:
                    raise RuntimeError(data["errors"])
                break
            except Exception as exc:   # nettverk/API: prøv igjen
                log.warning("Forsøk %d feilet: %s", attempt + 1, exc)
                time.sleep(5 * (attempt + 1))
        else:
            raise SystemExit("Fikk ikke hentet sanntidsdata fra Entur")
        for q in data["data"]["quays"] or []:
            if not q:
                continue
            for c in q["estimatedCalls"]:
                sj = c["serviceJourney"]
                if sj["line"]["transportMode"] != "bus" or c["date"] != day.isoformat():
                    continue
                rows.append({"quay": q["id"], "journey": sj["id"], "line": sj["line"]["publicCode"],
                             "pos": c["stopPositionInPattern"], "realtime": c["realtime"],
                             "aimed_arr": _min(c["aimedArrivalTime"], day), "aimed_dep": _min(c["aimedDepartureTime"], day),
                             "actual_arr": _min(c["actualArrivalTime"], day),
                             "actual_dep": _min(c["actualDepartureTime"], day)})
        time.sleep(0.3)
    df = pd.DataFrame(rows).round(3)
    DIR.mkdir(exist_ok=True)
    f = DIR / f"{day.isoformat()}_{period}.csv.gz"
    if f.exists() and len(df):
        df = merge(pd.read_csv(f), df)
    with gzip.open(f, "wt", encoding="utf-8") as fh:
        df.to_csv(fh, index=False)
    n_act = int(df.actual_arr.notna().sum()) if len(df) else 0
    log.info("Lagret %s: %d passeringer, %d med faktisk tid", f.name, len(df), n_act)
    return f


def _text(el, tag: str) -> str:
    """Norsk tekst (bokmål) om den finnes, ellers første."""
    items = el.findall(f"s:{tag}", _NS)
    no = [x.text for x in items if x.get(_LANG) == "NO" and x.text]
    return (no or [x.text for x in items if x.text] or [""])[0]


def parse_sx(xml: bytes, lines: set, places: set, quays: set, journeys: set = frozenset()) -> list[dict]:
    """Avviksmeldinger (SIRI-SX) som gjelder linjene, holdeplassene eller bussturene i området.
    Meldinger om én avgang («ca. 12 minutter forsinket») viser bare til turen (ServiceJourney)."""
    out = []
    for el in ET.fromstring(xml).iter("{http://www.siri.org.uk/siri}PtSituationElement"):
        raw = ET.tostring(el, encoding="unicode")
        refs = lambda tag: {x.text for x in el.iter(f"{{http://www.siri.org.uk/siri}}{tag}") if x.text}
        l, q, sp = refs("LineRef") & lines, refs("StopPointRef") & quays, refs("StopPlaceRef") & places
        j = (refs("VehicleJourneyRef") | refs("DatedVehicleJourneyRef")) & journeys
        if not (l or q or sp or j):
            continue
        vp = el.find("s:ValidityPeriod", _NS)
        out.append({
            "id": el.findtext("s:SituationNumber", "", _NS), "version": el.findtext("s:Version", "", _NS),
            "created": el.findtext("s:CreationTime", "", _NS), "progress": el.findtext("s:Progress", "", _NS),
            "start": vp.findtext("s:StartTime", "", _NS) if vp is not None else "",
            "end": vp.findtext("s:EndTime", "", _NS) if vp is not None else "",
            "type": el.findtext("s:ReportType", "", _NS), "severity": el.findtext("s:Severity", "", _NS),
            "summary": _text(el, "Summary"), "description": _text(el, "Description"),
            "lines": sorted(x.split(":")[-1] for x in l), "quays": sorted(q | sp),
            "journeys": sorted(j), "_raw_len": len(raw)})
    return out


def fetch_sx(day: dt.date | None = None) -> Path | None:
    """Lagrer avviksmeldingene for området; slår sammen med tidligere hentinger samme dag."""
    day = day or dt.datetime.now(TZ).date()
    area = json.loads((DIR / "omraade.json").read_text())
    lines, places, quays = set(area["lines"]), set(area["places"]), set(bus_quays())
    # Bussturene i området i dag (fra sanntidsfilene), med linjenummer
    jl = {}
    for f in DIR.glob(f"{day.isoformat()}_*.csv.gz"):
        d = pd.read_csv(f, usecols=["journey", "line"]).drop_duplicates("journey")
        jl.update(zip(d.journey, d.line.astype(str)))
    found = []
    for ds in SX_DATASETS:
        r = requests.get(SX_API, params={"datasetId": ds}, headers={"ET-Client-Name": HEADERS["ET-Client-Name"]},
                         timeout=60)
        r.raise_for_status()
        found += parse_sx(r.content, lines, places, quays, set(jl))
    for m in found:   # linjenummer for meldinger som bare viser til en tur
        m["lines"] = sorted(set(m["lines"]) | {jl[j] for j in m["journeys"] if j in jl})
    d = DIR / "avvik"
    d.mkdir(exist_ok=True)
    f = d / f"{day.isoformat()}.json"
    old = {m["id"]: m for m in json.loads(f.read_text())} if f.exists() else {}
    now = dt.datetime.now(TZ).isoformat(timespec="minutes")
    for m in found:
        m.pop("_raw_len", None)
        prev = old.get(m["id"], {})
        old[m["id"]] = {**m, "first_seen": prev.get("first_seen", now), "last_seen": now}
    f.write_text(json.dumps(sorted(old.values(), key=lambda m: m["created"]), indent=1, ensure_ascii=False))
    log.info("Avviksmeldinger for området: %d nå, %d hittil i dag -> %s", len(found), len(old), f.name)
    return f


def sx_messages(day: str, start_min: float, end_min: float) -> list[dict]:
    """Lagrede meldinger for dagen som var gyldige i tidsrommet (minutter etter midnatt)."""
    f = DIR / "avvik" / f"{day}.json"
    if not f.exists():
        return []
    d0 = dt.datetime.combine(dt.date.fromisoformat(day), dt.time(), TZ)
    a, b = d0 + dt.timedelta(minutes=start_min), d0 + dt.timedelta(minutes=end_min)
    out = []
    for m in json.loads(f.read_text()):
        s = dt.datetime.fromisoformat(m["start"]) if m["start"] else dt.datetime.fromisoformat(m["created"])
        e = dt.datetime.fromisoformat(m["end"]) if m["end"] else b
        if s < b and e > a:
            out.append(m)
    return out


def merge(old: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    """Slå sammen to hentinger samme dag: én rad per (tur, holdeplass, posisjon), og faktisk
    tid fra den hentingen som har den (API-et glemmer faktiske tider etter ca. en time)."""
    key = ["journey", "quay", "pos"]
    both = pd.concat([old, new], ignore_index=True)
    both["_has"] = both.actual_arr.notna() | both.actual_dep.notna()
    both = both.sort_values("_has", kind="stable")       # rader med faktisk tid sist
    out = both.drop_duplicates(key, keep="last").drop(columns="_has")
    return out.sort_values(["quay", "aimed_arr"]).reset_index(drop=True)


def current_period(now: dt.datetime | None = None) -> str | None:
    """Perioden som pågår eller sluttet for under en time siden (for timevis henting)."""
    now = now or dt.datetime.now(TZ)
    m = now.hour * 60 + now.minute
    for name, (hhmm, rng) in PERIODS.items():
        h, mi = map(int, hhmm.split(":"))
        start = h * 60 + mi
        if start <= m <= start + rng / 60 + 60:
            return name
    return None


def runs() -> pd.DataFrame:
    """Faktisk kjøretid per holdeplasspar og tur, alle innsamlede filer."""
    out = []
    for f in sorted(DIR.glob("*.csv.gz")):
        day, period = f.name[:10], f.name[11:].split(".")[0]
        if any(a <= day <= b for a, b in EXCLUDE) or dt.date.fromisoformat(day).weekday() > 4:
            continue
        d = pd.read_csv(f)
        if d.empty:
            continue
        d = d.sort_values(["journey", "pos"])
        g = d.groupby("journey", sort=False)
        d["b"], d["bpos"], d["b_arr"], d["b_aimed"] = g.quay.shift(-1), g.pos.shift(-1), g.actual_arr.shift(-1), \
            g.aimed_arr.shift(-1)
        p = d[(d.bpos == d.pos + 1) & d.actual_dep.notna() & d.b_arr.notna()].copy()
        p["run"] = p.b_arr - p.actual_dep
        p["late"] = p.b_arr - p.b_aimed
        p = p[(p.run > 0) & (p.run < 30)]
        p["day"], p["period"] = day, period
        out.append(p[["day", "period", "quay", "b", "line", "journey", "actual_dep", "run", "late"]])
    if not out:
        return pd.DataFrame()
    r = pd.concat(out, ignore_index=True)
    r["slot"] = (r.actual_dep // 30 * 30).astype(int)
    bad = incidents(r)
    key = set(zip(bad.day, bad.slot))
    r["incident"] = [(d, s) in key for d, s in zip(r.day, r.slot)]
    return r


MODEL_HOUR = {"morgen": ("rush", 7 * 60, 8 * 60), "ettermiddag": ("ettermiddag", 15 * 60, 16 * 60)}


def hour_times(model_period: str) -> pd.DataFrame:
    """Målt kjøretid per holdeplasspar i timen modellen gjelder (07–08 / 15–16) og om kvelden.

    Indeks (a, b). maalt og kveld: median per dag, så median over dagene, uten halvtimer med
    hendelse. n_maalt: passeringer i timen, dager: antall dager. Tom tabell uten data."""
    per, lo, hi = MODEL_HOUR[model_period]
    r = runs()
    if r.empty:
        return pd.DataFrame(columns=["maalt", "n_maalt", "dager", "kveld"])
    r = r[~r.incident].rename(columns={"quay": "a"})
    h = r[(r.period == per) & (r.actual_dep >= lo) & (r.actual_dep < hi)]
    klo, khi = WINDOWS["kveld"]
    k = r[(r.period == "kveld") & (r.actual_dep >= klo) & (r.actual_dep < khi)]
    med = lambda d: d.groupby(["a", "b", "day"]).run.median().groupby(level=[0, 1]).median()
    return pd.DataFrame({"maalt": med(h), "n_maalt": h.groupby(["a", "b"]).size(),
                         "dager": h.groupby(["a", "b"]).day.nunique(), "kveld": med(k)})


def incidents(r: pd.DataFrame) -> pd.DataFrame:
    """Halvtimer der bussene i hele området i median er mer enn INCIDENT_LATE_MIN forsinket."""
    g = r.groupby(["day", "slot"]).late.agg(["median", "size"]).reset_index()
    return g[(g["median"] > INCIDENT_LATE_MIN) & (g["size"] >= 20)].rename(columns={"median": "late", "size": "n"})


def _median_of_days(df: pd.DataFrame, col: str) -> pd.Series:
    """Median per (a, b, dag), så median over dagene."""
    return df.groupby(["a", "b", "day"])[col].median().groupby(level=[0, 1]).median()


def realtime_delay(period: str = "rush", with_incidents: bool = False) -> dict | None:
    r = runs()
    if r.empty:
        return None
    r = r.rename(columns={"quay": "a"})
    excluded = r[r.incident] if not with_incidents else r.iloc[:0]
    if not with_incidents:
        r = r[~r.incident]
    lo, hi = WINDOWS[period]
    hours = (hi - lo) / 60
    rush = r[(r.period == period) & (r.actual_dep >= lo) & (r.actual_dep < hi)]
    rlo, rhi = WINDOWS["kveld"]
    ref = r[(r.period == "kveld") & (r.actual_dep >= rlo) & (r.actual_dep < rhi)]
    if rush.empty or ref.empty:
        return None
    days = sorted(rush.day.unique())
    gr = rush.groupby(["a", "b"])
    a = pd.DataFrame({"rush": _median_of_days(rush, "run"), "n": gr.size(), "late": _median_of_days(rush, "late"),
                      "p90": gr.run.quantile(0.9), "ndays": gr.day.nunique(),
                      "lines": gr.line.agg(lambda x: sorted({str(v) for v in x}))})
    k = pd.DataFrame({"ref": _median_of_days(ref, "run"), "nref": ref.groupby(["a", "b"]).size()})
    a = a.join(k, how="inner")
    # Busser per time: timene som faktisk er med per dag (uten halvtimer med hendelse)
    cut = excluded[(excluded.slot >= lo) & (excluded.slot < hi)].groupby("day").slot.nunique()
    day_h = {d: hours - 0.5 * cut.get(d, 0) for d in days}
    obs_h = rush.groupby(["a", "b"]).day.agg(lambda x: sum(day_h[d] for d in set(x)))
    a = a.join(obs_h.rename("obs_h"))
    a = a[(a.n >= MIN_OBS) & (a.nref >= MIN_OBS)].reset_index()
    pairs = [{"a": x.a, "b": x.b, "rush": round(x.rush, 2), "ref": round(x.ref, 2),
              "extra": round(x.rush - x.ref, 2), "p90": round(x.p90, 2), "late": round(x.late, 2),
              "buses": round(x.n / max(x.obs_h, 0.5), 1), "days": int(x.ndays), "lines": x.lines}
             for x in a.itertuples()]
    ex = excluded[excluded.period.isin([period, "kveld"])]
    skipped = sorted({f"{d} {s // 60:02d}:{s % 60:02d}" for d, s in zip(ex.day, ex.slot)})
    return {"source": "Entur sanntid (reiseplanlegger-API), målte passeringer", "period": period, "method":
            f"faktisk kjøretid {lo / 60:g}–{hi / 60:g} minus {rlo / 60:g}–{rhi / 60:g}; median per dag, "
            f"så median over dagene; halvtimer med hendelse (median forsinkelse > {INCIDENT_LATE_MIN:g} min) "
            f"holdt utenfor", "days": len(days), "first": days[0], "last": days[-1],
            "excluded_slots": skipped, "pairs": pairs}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("hent")
    h.add_argument("periode", choices=list(PERIODS) + ["auto"])
    h.add_argument("--dato", help="YYYY-MM-DD (standard i dag)")
    o = sub.add_parser("oppsummer")
    o.add_argument("periode", nargs="?", default="rush", choices=["rush", "ettermiddag"])
    o.add_argument("--med-hendelser", action="store_true", help="ta med halvtimer med hendelser")
    sub.add_parser("hendelser", help="halvtimer med unormalt store forsinkelser")
    sub.add_parser("avvik", help="hent avviksmeldingene for området nå")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if a.cmd == "hent":
        per = current_period() if a.periode == "auto" else a.periode
        if per is None:
            print("Ingen innsamlingsperiode nå (rush 06:30–10:30, ettermiddag 14:00–18:30, kveld 18:30–22:30)")
            return
        fetch(per, dt.date.fromisoformat(a.dato) if a.dato else None)
        if not a.dato:
            try:
                fetch_sx()
            except Exception as exc:   # avvik er tillegg: skal ikke stoppe innsamlingen
                log.warning("Fikk ikke hentet avviksmeldinger: %s", exc)
    elif a.cmd == "avvik":
        fetch_sx()
    elif a.cmd == "hendelser":
        r = runs()
        bad = incidents(r) if not r.empty else r
        if bad.empty:
            print("Ingen hendelser funnet.")
            return
        for day, g in bad.groupby("day"):
            print(day, ", ".join(f"{s // 60:02d}:{s % 60:02d} ({l:.0f} min, {n} passeringer)"
                                 for s, l, n in zip(g.slot, g.late, g.n)))
            from .vaer import describe
            print("   Vær:", describe(day, int(g.slot.min()) // 60, int(g.slot.max()) // 60))
            msgs = sx_messages(day, g.slot.min() - 60, g.slot.max() + 30)
            if not msgs and not (DIR / "avvik" / f"{day}.json").exists():
                print("   (ingen avviksmeldinger lagret for dagen – innsamlingen startet 15.12.2026)")
            causes = pd.Series([m["description"].split(". ")[-1] if "skyldes" in m["description"] else
                                m["summary"] for m in msgs]).value_counts()
            for txt, n in causes.head(8).items():
                print(f"   {n:3d} × {txt[:140]}")
    else:
        d = realtime_delay(a.periode, a.med_hendelser)
        if not d:
            print("For lite data ennå: trenger både rush og kveld.")
            return
        print(f"{d['days']} dager ({d['first']}–{d['last']}), {len(d['pairs'])} holdeplasspar")
        if d["excluded_slots"]:
            print("Holdt utenfor (hendelser):", ", ".join(d["excluded_slots"]))
        df = pd.DataFrame(d["pairs"])
        df["bussminutter"] = (df.extra.clip(lower=0) * df.buses).round(1)
        print(df.sort_values("bussminutter", ascending=False).head(25).to_string(index=False))


if __name__ == "__main__":
    main()
