"""Kjør alle stegene i rekkefølge (bruker cache der data allerede er lastet ned).

  python run_all.py           # makromodellen (ca. 15 min)
  python run_all.py --sumo    # + mikrosimulering av Lillestrøm by i SUMO (ca. 20 min ekstra)
"""
import os
import subprocess
import sys

PM = {"TRAFIKK_PERIODE": "ettermiddag"}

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
    # Ettermiddagsrushet 15–16: samme stegene med egne tellinger og rutetider
    ("Ettermiddag: tellinger 15–16", ["-m", "data.trafikkdata"], PM),
    ("Ettermiddag: kalibrering", ["-m", "model.calibration"], PM),
    ("Ettermiddag: eksempelscenarioer", ["-m", "scenarios.run", "--all"], PM),
    ("Ettermiddag: tiltakssøk", ["-m", "scenarios.tiltak"], PM),
    ("Ettermiddag: eksport til webappen", ["-m", "app.export_web"], PM),
]

if "--sumo" in sys.argv:
    STEPS += [
        ("SUMO: veinett for Lillestrøm by", ["-m", "micro.build_net"]),
        ("SUMO: morgenrush", ["-m", "micro.run", "--rebuild-demand"]),
        ("SUMO: ettermiddagsrush", ["-m", "micro.run", "--rebuild-demand"], PM),
    ]

for title, args, *env in STEPS:
    print(f"\n===== {title} =====", flush=True)
    r = subprocess.run([sys.executable, *args], env={**os.environ, **(env[0] if env else {})})
    if r.returncode:
        sys.exit(f"Stoppet: '{title}' feilet")
print("\nFerdig. Start webappen med:  python -m app.server   (http://localhost:8000)")
