// Sammenlign JS-løseren med Python-resultatene.
// Kjør: node tests/solver_check.js output/webapp/data.json
// Sjekker: dagens situasjon (volum mot Python), at dagens situasjon gir null endring i
// reisemiddelvalg, og noen scenarioer mot output/scenarios/*/summary.json.
const fs = require("fs");
const path = require("path");
const S = require("../app/web/solver.js");

function slug(name) {
  return name.toLowerCase().replace(/æ/g, "ae").replace(/ø/g, "o").replace(/å/g, "a")
    .replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
}

(async () => {
  const data = JSON.parse(fs.readFileSync(process.argv[2] || "output/webapp/data.json"));
  let ok = true;
  let t = Date.now();
  const r = await S.solve(data, [], { gap: 1e-4, maxIter: 200 });
  const py = data.base.volume;
  let num = 0, den = 0, maxd = 0, sx = 0, sy = 0, sxx = 0, syy = 0, sxy = 0, n = py.length;
  for (let i = 0; i < n; i++) {
    const a = r.volume[i], b = py[i];
    maxd = Math.max(maxd, Math.abs(a - b)); num += Math.abs(a - b); den += b;
    sx += a; sy += b; sxx += a * a; syy += b * b; sxy += a * b;
  }
  const corr = (n * sxy - sx * sy) / Math.sqrt((n * sxx - sx * sx) * (n * syy - sy * sy));
  console.log(`Dagens: ${r.iterations} iter, gap ${r.gap.toExponential(2)}, ${(Date.now() - t) / 1000}s, ` +
              `kjøretimer ${r.vehHours.toFixed(1)}, bilturer ${r.carTrips.toFixed(0)}, kollektivreiser ${(r.ptTrips || 0).toFixed(0)}`);
  console.log(`Mot Python: korrelasjon ${corr.toFixed(5)}, sum|diff|/sum ${(num / den * 100).toFixed(2)} %, maks diff ${maxd.toFixed(1)}`);
  ok = ok && corr > 0.995;

  if (data.transit) {
    const z = await S.solve(data, [{ action: "fare", factor: 1 }], { gap: 1e-4, maxIter: 200 });
    console.log(`Uten endring: bilturer ${(z.carTrips - r.carTrips).toFixed(2)}, spart ${z.benefit.users.toFixed(2)} t`);
    ok = ok && Math.abs(z.carTrips - r.carTrips) < 1 && Math.abs(z.benefit.users) < 1;
  }

  const want = ["Kollektiv: dobbel frekvens på linje 100 og 110", "Kollektiv: halv billettpris",
                "Kollektiv: 50 kr parkering i Lillestrøm sentrum", "Steng Lillestrømbrua",
                "Plan: Jonas Lies gate kollektivgate", "Kollektiv: kollektivfelt i Strømsveien (tar et bilfelt)",
                "Kollektiv: nytt kollektivfelt Nedre Rælingsveg", "Kollektiv: Rælingsbrua som kollektivgate"];
  for (const name of want) {
    const p = data.presets.find(p => p.name.startsWith(name));
    if (!p) { console.log(`(fant ikke ${name})`); continue; }
    t = Date.now();
    const s = await S.solve(data, p.changes, { gap: 1e-4, maxIter: 200 });
    const sdir = data.meta.period && data.meta.period !== "morgen" ? `output/${data.meta.period}/scenarios` : "output/scenarios";
    const f = path.join(sdir, slug(p.name), "summary.json");
    const q = fs.existsSync(f) ? JSON.parse(fs.readFileSync(f)) : {};
    const dvh = s.vehHours - r.vehHours, dcar = s.carTrips - r.carTrips;
    console.log(`${p.name} (${(Date.now() - t) / 1000}s)\n` +
      `  JS:     kjt-timer ${dvh.toFixed(1)}, bilturer ${dcar.toFixed(0)}, spart alle ${s.benefit ? s.benefit.users.toFixed(1) : "-"}, netto ${s.benefit ? s.benefit.netto.toFixed(1) : "-"}\n` +
      `  Python: kjt-timer ${q.endring_kjoretimer}, bilturer ${q.bilturer_scenario - q.bilturer_dagens}, spart alle ${q.spart_reisetid_alle_timer}, netto ${q.netto_timer_inkl_inntekter}`);
    if (q.bilturer_dagens != null) {
      const tolCar = Math.max(30, 0.1 * Math.abs(q.bilturer_scenario - q.bilturer_dagens));
      if (Math.abs(dcar - (q.bilturer_scenario - q.bilturer_dagens)) > tolCar) { ok = false; console.log("  AVVIK i bilturer"); }
    }
  }
  process.exit(ok ? 0 : 1);
})();
