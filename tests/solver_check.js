// Sammenlign JS-løseren med Python-resultatet i data.json.
// Kjør: node tests/solver_check.js output/webapp/data.json
const fs = require("fs");
const S = require("../app/web/solver.js");
(async () => {
  const data = JSON.parse(fs.readFileSync(process.argv[2] || "output/webapp/data.json"));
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
  console.log(`JS: ${r.iterations} iter, gap ${r.gap.toExponential(2)}, ${(Date.now() - t) / 1000}s, ` +
              `kjøretimer ${r.vehHours.toFixed(1)}, tapte ${r.lost.toFixed(1)}`);
  console.log(`Mot Python: korrelasjon ${corr.toFixed(5)}, sum|diff|/sum ${(num / den * 100).toFixed(2)} %, maks diff ${maxd.toFixed(1)}`);
  const p = data.presets.find(p => p.name.includes("Lillestrømbrua"));
  t = Date.now();
  const s = await S.solve(data, p.changes, { gap: 2e-4, maxIter: 80 });
  console.log(`Scenario ${p.name}: ${s.iterations} iter, ${(Date.now() - t) / 1000}s, kjøretimer ${s.vehHours.toFixed(1)}, ` +
              `Fjerdingby->Fetsund ${s.odTime["Fjerdingby|Fetsund"].toFixed(1)} min (dagens ${data.base.od_time["Fjerdingby|Fetsund"]})`);
  process.exit(corr > 0.995 ? 0 : 1);
})();
