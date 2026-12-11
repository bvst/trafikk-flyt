"""Kjør alle stegene i rekkefølge (bruker cache der data allerede er lastet ned).

  python run_all.py
"""
import subprocess
import sys

STEPS = [
    ("Steg 1: veinett fra OSM", ["-m", "data.osm_network"]),
    ("Steg 1: kart over veinettet", ["-m", "app.network_map"]),
    ("Steg 2: SSB-rutenett (bosatte, sysselsatte)", ["-m", "data.ssb_grid"]),
    ("Steg 2: soner, OD og fordeling (ukalibrert)", ["-m", "model.run_base"]),
    ("Steg 3: tellinger fra trafikkdata.no", ["-m", "data.trafikkdata"]),
    ("Kollektiv: rutetider fra Entur (GTFS)", ["-m", "data.gtfs"]),
    ("Steg 3: kalibrering og GEH", ["-m", "model.calibration"]),
    ("Steg 3: kart med belastning og tellepunkter", ["-m", "app.maps"]),
    ("Steg 4: eksempelscenarioer", ["-m", "scenarios.run", "--all"]),
    ("Steg 6: tiltakssøk (flaskehalser, kollektiv, planer)", ["-m", "scenarios.tiltak"]),
    ("Steg 5: eksport til webappen", ["-m", "app.export_web"]),
]

for title, args in STEPS:
    print(f"\n===== {title} =====", flush=True)
    r = subprocess.run([sys.executable, *args])
    if r.returncode:
        sys.exit(f"Stoppet: '{title}' feilet")
print("\nFerdig. Start webappen med:  python -m app.server   (http://localhost:8000)")
