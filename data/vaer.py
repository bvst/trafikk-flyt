"""Vær per time fra Meteorologisk institutt (Frost-API-et), til å forklare hendelser i bussdataene.

  python -m data.vaer 2026-12-14

Frost krever en gratis klient-ID (https://frost.met.no/auth/requestCredentials.html), sendt
som brukernavn i HTTP Basic med tomt passord. Den leses fra miljøvariabelen FROST_CLIENT_ID;
i skymiljøet legges den inn av nettverksproxyen, og variabelen trengs ikke.

Stasjoner (nærmeste med data): temperatur Kjeller (SN4200), nedbør per time Oslo–Vestli
(SN18270, 7,5 km; Skedsmo–Hellerud har bare døgnnedbør). Lagres i data/sanntid/vaer/<dato>.json.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

API = "https://frost.met.no/observations/v0.jsonld"
TZ = ZoneInfo("Europe/Oslo")
DIR = Path(__file__).parent / "sanntid" / "vaer"
SERIES = {"temp_c": ("SN4200", "air_temperature"),
          "nedbor_mm": ("SN18270", "sum(precipitation_amount PT1H)")}


def _get(source: str, element: str, day: dt.date) -> dict[int, float]:
    a = dt.datetime.combine(day, dt.time(), TZ).astimezone(dt.timezone.utc)
    b = a + dt.timedelta(days=1)
    auth = (os.environ["FROST_CLIENT_ID"], "") if os.environ.get("FROST_CLIENT_ID") else None
    r = requests.get(API, auth=auth, timeout=60, params={
        "sources": source, "elements": element,
        "referencetime": f"{a:%Y-%m-%dT%H:%M}/{b:%Y-%m-%dT%H:%M}"})
    if r.status_code == 404:
        return {}
    r.raise_for_status()
    out = {}
    for x in r.json()["data"]:
        t = dt.datetime.fromisoformat(x["referenceTime"].replace("Z", "+00:00")).astimezone(TZ)
        out[t.hour] = x["observations"][0]["value"]
    return out


def weather(day: str) -> dict | None:
    """{'temp_c': {time: verdi}, 'nedbor_mm': {...}} for dagen (lokal tid). Lagres når dagen er over."""
    f = DIR / f"{day}.json"
    if f.exists():
        return json.loads(f.read_text())
    d = dt.date.fromisoformat(day)
    try:
        w = {k: _get(s, e, d) for k, (s, e) in SERIES.items()}
    except Exception:
        return None
    w = {k: {str(h): v for h, v in sorted(x.items())} for k, x in w.items()}
    if d < dt.datetime.now(TZ).date() and any(w.values()):
        DIR.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(w, indent=1))
    return w


def describe(day: str, h0: int, h1: int) -> str:
    """Kort tekst om været fra time h0 til h1 (inkl.)."""
    w = weather(day)
    if not w:
        return "(ingen værdata)"
    t = [w["temp_c"][str(h)] for h in range(h0, h1 + 1) if str(h) in w["temp_c"]]
    p = [w["nedbor_mm"][str(h)] for h in range(h0 - 3, h1 + 1) if str(h) in w["nedbor_mm"]]
    before = [w["nedbor_mm"][str(h)] for h in range(0, h0 - 3) if str(h) in w["nedbor_mm"]]
    tt = f"{min(t):.0f} til {max(t):.0f} °C" if t else "temperatur ukjent"
    if not p:
        return f"{tt}, nedbør ukjent"
    kind = "snø" if t and max(t) < 0.5 else "nedbør"
    start = next((h for h in range(h0 - 3, h1 + 1) if w["nedbor_mm"].get(str(h), 0) > 0), None)
    txt = f"{tt}, {sum(p):.1f} mm {kind}" + (f" fra ca. kl. {start}" if start is not None else "")
    if sum(p) > 0 and not any(before):
        txt += " (første nedbør den dagen)"
    return txt


if __name__ == "__main__":
    day = sys.argv[1] if len(sys.argv) > 1 else dt.datetime.now(TZ).date().isoformat()
    print(json.dumps(weather(day), indent=1))
