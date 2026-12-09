/* Webapp: kart, klikk-for-å-stenge, kjør modell, vis belastning/differanse.
 * Beregning: via FastAPI-serveren (python -m app.server) hvis den svarer,
 * ellers i nettleseren med solver.js.
 */
{
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (v, nd = 0) => v == null || !isFinite(v) ? "–" :
  v.toLocaleString("nb-NO", { minimumFractionDigits: nd, maximumFractionDigits: nd });
const sgn = (v, nd = 0) => (v > 0 ? "+" : v < 0 ? "−" : "±") + fmt(Math.abs(v), nd);
const CLASS_NO = { motorway: "motorvei", motorway_link: "motorveirampe", trunk: "hovedvei", trunk_link: "rampe",
  primary: "primærvei", primary_link: "rampe", secondary: "sekundærvei", secondary_link: "rampe", tertiary: "tertiærvei",
  tertiary_link: "rampe", unclassified: "uklassifisert", residential: "boligvei", living_street: "gatetun",
  service: "tjenestevei", road: "vei" };
const ACTION = { close: "Stengt", capacity: "Halv kapasitet", speed: "30 km/t" };

const S = { data: null, base: null, scen: null, view: "base", engine: "browser", baseIsJs: false,
            changes: [], featLayers: [], linkFeat: null, overlay: null, counts: null, busy: false };

// ---------------------------------------------------------------- lasting
async function loadJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`);
  const reader = r.body.getReader(); const chunks = []; let got = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value); got += value.length;
    $("#loading").textContent = `Laster modellen … ${(got / 1e6).toFixed(1)} MB`;
  }
  const buf = new Uint8Array(got); let o = 0;
  for (const c of chunks) { buf.set(c, o); o += c.length; }
  return JSON.parse(new TextDecoder().decode(buf));
}

function decode(arr) {
  const pts = []; let la = 0, lo = 0;
  for (let i = 0; i < arr.length; i += 2) { la += arr[i]; lo += arr[i + 1]; pts.push([la / 1e5, lo / 1e5]); }
  return pts;
}

async function detectServer() {
  // Python-serveren finnes bare når appen kjøres lokalt med app.server (ikke i en innebygd ramme)
  if (!/^https?:$/.test(location.protocol) || window.top !== window) return false;
  try {
    const ctl = new AbortController(); setTimeout(() => ctl.abort(), 1500);
    const r = await fetch("api/health", { signal: ctl.signal });
    return r.ok && (await r.json()).ok === true;
  } catch { return false; }
}

// ---------------------------------------------------------------- kart
let map, renderer;
function initMap() {
  const d = S.data, [w, s, e, n] = d.meta.bbox;
  renderer = L.canvas({ tolerance: 7 });
  map = L.map("map", { renderer, zoomControl: true, attributionControl: true, preferCanvas: true });
  map.attributionControl.setPrefix(false).addAttribution("© OpenStreetMap-bidragsytere");
  map.fitBounds([[s, w], [n, e]]);
  L.rectangle([[s, w], [n, e]], { color: "#777", weight: 1, dashArray: "5 5", fill: false, interactive: false }).addTo(map);
  for (const r of d.rivers) L.polyline(decode(r.line), { color: "#8fc1e3", weight: 4, opacity: .7, interactive: false }).addTo(map);
  for (const [name, [la, lo]] of Object.entries(d.meta.places))
    L.marker([la, lo], { interactive: false, icon: L.divIcon({ className: "", html: `<div class="place">${esc(name)}</div>`, iconSize: [0, 0] }) }).addTo(map);

  S.linkFeat = new Int32Array(d.links.a.length).fill(-1);
  d.features.forEach(([ab, ba, enc], fi) => {
    S.linkFeat[ab] = fi; if (ba >= 0) S.linkFeat[ba] = fi;
    const pl = L.polyline(decode(enc), { weight: 1 });
    pl.on("click", ev => openPopup(fi, ev.latlng));
    S.featLayers.push(pl);
  });
  // tegn lavere klasser først
  const order = d.features.map((f, i) => i).sort((i, j) => d.links.cls[d.features[j][0]] - d.links.cls[d.features[i][0]]);
  for (const i of order) S.featLayers[i].addTo(map);
  S.overlay = L.layerGroup().addTo(map);
  S.counts = L.layerGroup();
}

function featIds(fi) { const [ab, ba] = S.data.features[fi]; return ba >= 0 ? [ab, ba] : [ab]; }
// Lenker som endres når man trykker på en vei: begge retninger, og den andre
// kjørebanen hvis veien har adskilte kjørebaner.
function actionIds(fi) { const p = S.data.features[fi][3]; return p >= 0 ? featIds(fi).concat(featIds(p)) : featIds(fi); }

function colorVC(vc) {
  const c = S.data.meta.colors;
  if (!isFinite(vc) || vc <= 0.01) return "#b9bcc2";
  return vc <= c.green_max ? "#1a9850" : vc <= c.yellow_max ? "#e3b505" : "#d73027";
}

function restyle() {
  const d = S.data, res = S.view === "base" ? S.base : S.scen;
  const minorCls = new Set([10, 11, 12, 13]);
  S.featLayers.forEach((pl, fi) => {
    const ids = featIds(fi), minor = minorCls.has(d.links.cls[ids[0]]);
    let st;
    if (S.view === "diff") {
      let df = 0; for (const i of ids) df += S.scen.volume[i] - S.base.volume[i];
      st = Math.abs(df) < 20 ? { color: "#c3c6cc", weight: minor ? 0.6 : 1, opacity: .7 }
        : { color: df > 0 ? "#c51b7d" : "#2166ac", weight: 1.5 + Math.min(10, Math.abs(df) / 150), opacity: .9 };
    } else {
      let vc = 0, vol = 0;
      for (const i of ids) { vol += res.volume[i]; if (res.alive[i]) vc = Math.max(vc, res.volume[i] / res.cap[i]); }
      st = { color: colorVC(vc), weight: (minor ? 0.8 : 1.2) + Math.min(8, vol / 450), opacity: .9 };
    }
    pl.setStyle(st);
  });
  drawOverlay(); drawLegend();
  if (S.view === "base") S.counts.addTo(map); else S.counts.remove();
}

function changedSet() {
  const m = new Map();
  for (const ch of S.changes) for (const id of ch.ids) m.set(id, ch.action);
  return m;
}

function drawOverlay() {
  S.overlay.clearLayers();
  const done = new Set(), cs = changedSet();
  for (const [id, act] of cs) {
    const fi = S.linkFeat[id];
    if (fi < 0 || done.has(fi)) continue;
    done.add(fi);
    L.polyline(S.featLayers[fi].getLatLngs(), act === "close"
      ? { color: "#000", weight: 5, dashArray: "4 6", opacity: .95, interactive: false }
      : { color: "#6a3d9a", weight: 2, dashArray: "1 6", opacity: .6, interactive: false }).addTo(S.overlay);
  }
}

function drawLegend() {
  const c = S.data.meta.colors, el = $("#legend");
  if (S.view === "diff") {
    el.innerHTML = `<b>Endring i trafikk</b><div><i style="background:#c51b7d"></i>Mer trafikk</div>
      <div><i style="background:#2166ac"></i>Mindre trafikk</div><div><i style="background:#000"></i>Stengt</div>
      <div><i style="background:#6a3d9a;opacity:.6"></i>Endret kapasitet/fart</div>
      <div style="color:#888">Bredde = endring (kjt/t)</div>`;
  } else {
    el.innerHTML = `<b>Belastning (v/c) ${S.view === "base" ? "i dag" : "scenario"}</b>
      <div><i style="background:#1a9850"></i>≤ ${c.green_max}</div><div><i style="background:#e3b505"></i>${c.green_max}–${c.yellow_max}</div>
      <div><i style="background:#d73027"></i>&gt; ${c.yellow_max}</div><div style="color:#888">Bredde = trafikkmengde</div>
      ${S.view === "base" ? '<div style="color:#888">Sirkler = tellepunkter (GEH)</div>' : ""}`;
  }
}

function drawCounts() {
  S.counts.clearLayers();
  for (const c of S.data.counts) {
    if (c.count == null || !c.links.length) continue;
    const m = c.links.reduce((s, i) => s + S.base.volume[i], 0), g = geh(m, c.count);
    const col = g < 5 ? "#1a9850" : g < 10 ? "#e3b505" : "#d73027";
    L.circleMarker([c.lat, c.lon], { radius: 8, color: "#000", weight: 1, dashArray: c.used_for === "validering" ? "3" : null,
      fillColor: col, fillOpacity: .95 })
      .bindPopup(`<div class="pop"><h3>${esc(c.name)}</h3><div class="m">${esc(c.ref)}</div>
        Målt 07–08: <b>${fmt(c.count)}</b> kjt/t (begge retninger)<br>Modell: <b>${fmt(m)}</b> kjt/t<br>
        GEH ${fmt(g, 1)} · brukt til ${esc(c.used_for)}${c.aadt ? `<br>ÅDT: ${fmt(c.aadt)}` : ""}</div>`)
      .addTo(S.counts);
  }
}
const geh = (m, c) => Math.sqrt(2 * (m - c) ** 2 / (m + c));

// ---------------------------------------------------------------- popup og endringer
function openPopup(fi, latlng) {
  const d = S.data, ids = actionIds(fi), Lk = d.links, i0 = ids[0];
  const cs = changedSet(), act = cs.get(i0);
  const dirRows = ids.map((i, k) => {
    const b = S.base.volume[i], cap = S.base.cap[i];
    let s = `<div>Retning ${k + 1}: <b>${fmt(b)}</b> kjt/t, v/c ${fmt(b / cap, 2)}`;
    if (S.scen) { const v = S.scen.volume[i]; s += ` → scenario <b>${fmt(v)}</b> (${sgn(v - b)})`; }
    return s + "</div>";
  }).join("");
  const name = Lk.name[i0] || (Lk.ref[i0] ? `Vei ${Lk.ref[i0]}` : "Vei uten navn");
  const src = x => x === "osm" ? "OSM" : "antatt";
  const html = `<div class="pop"><h3>${esc(name)}</h3>
    <div class="m">${esc(CLASS_NO[d.classes[Lk.cls[i0]]] || "")}${Lk.ref[i0] ? " · vegnr " + esc(Lk.ref[i0]) : ""}${Lk.river[i0] ? " · bru over " + esc(Lk.river[i0]) : ""}</div>
    ${dirRows}
    <div class="m">Kapasitet ${fmt(Lk.cap[i0])} kjt/t per retning · ${fmt(Lk.speed[i0])} km/t (${src(Lk.speed_src[i0])}) · ${fmt(Lk.lanes[i0], 1)} felt (${src(Lk.lanes_src[i0])})</div>
    <div>${act ? `<b>${ACTION[act]}</b><br><button class="btn" data-undo="${fi}">Angre endring</button>` :
      `<button class="btn primary" data-act="close" data-fi="${fi}">Steng</button><button class="btn" data-act="capacity" data-fi="${fi}">Halv kapasitet</button><button class="btn" data-act="speed" data-fi="${fi}">30 km/t</button>`}</div></div>`;
  L.popup({ maxWidth: 300 }).setLatLng(latlng).setContent(html).openOn(map);
}

document.addEventListener("click", ev => {
  const t = ev.target.closest("button[data-act],button[data-undo]");
  if (!t) return;
  if (t.dataset.undo) {
    const ids = new Set(actionIds(+t.dataset.undo));
    S.changes = S.changes.map(ch => ({ ...ch, ids: ch.ids.filter(i => !ids.has(i)) })).filter(ch => ch.ids.length);
  } else {
    const fi = +t.dataset.fi, act = t.dataset.act, i0 = featIds(fi)[0], Lk = S.data.links;
    S.changes.push({ label: `${ACTION[act]}: ${Lk.name[i0] || Lk.ref[i0] || "vei " + i0}`, action: act, ids: actionIds(fi),
                     factor: act === "capacity" ? 0.5 : 1, speed_kmh: act === "speed" ? 30 : null });
  }
  map.closePopup(); changesChanged();
});

function changesChanged() {
  $("#changes").innerHTML = S.changes.map((c, k) =>
    `<div class="chip"><span>${esc(c.label)}</span><button aria-label="Fjern" data-rm="${k}">×</button></div>`).join("");
  $("#run").disabled = S.busy || !S.changes.length;
  $("#reset").disabled = S.busy || (!S.changes.length && !S.scen);
  drawOverlay();
}
$("#changes").addEventListener("click", ev => {
  const b = ev.target.closest("button[data-rm]");
  if (b) { S.changes.splice(+b.dataset.rm, 1); changesChanged(); }
});
$("#preset").addEventListener("change", ev => {
  const p = S.data.presets[+ev.target.value];
  if (!p) return;
  for (const c of p.changes)
    S.changes.push({ label: p.name, action: c.action, ids: c.ids, factor: c.factor, speed_kmh: c.speed_kmh });
  ev.target.value = ""; changesChanged();
  const b = L.latLngBounds([]);
  for (const c of p.changes) for (const id of c.ids) if (S.linkFeat[id] >= 0) b.extend(S.featLayers[S.linkFeat[id]].getBounds());
  if (b.isValid()) map.fitBounds(b, { maxZoom: 15, padding: [40, 40] });
});
$("#reset").addEventListener("click", () => {
  S.changes = []; S.scen = null; $("#results").hidden = true; setView("base");
  $("#v-scen").disabled = $("#v-diff").disabled = true; changesChanged(); $("#status").textContent = "";
});
for (const v of ["base", "scen", "diff"]) $("#v-" + v).addEventListener("click", () => setView(v));
function setView(v) {
  S.view = v;
  for (const k of ["base", "scen", "diff"]) $("#v-" + k).setAttribute("aria-pressed", String(k === v));
  restyle();
}

// ---------------------------------------------------------------- kjøring
function progress(frac, text) {
  $("#prog").hidden = frac == null; $("#prog i").style.width = `${Math.round((frac || 0) * 100)}%`;
  if (text != null) $("#status").textContent = text;
}

async function solveBrowser(changes, label) {
  const target = 2e-4;
  return TrafikkSolver.solve(S.data, changes, { gap: target, maxIter: 60, onProgress: async (it, gap) => {
    const f = Math.min(1, Math.max(0, Math.log10(1 / Math.max(gap, 1e-9)) / Math.log10(1 / target)));
    progress(f, `${label}: iterasjon ${it}, relativ gap ${gap.toExponential(1)}`);
    await new Promise(r => setTimeout(r, 0));
  } });
}

async function solveServer(changes) {
  const r = await fetch("api/run", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ changes: changes.map(({ action, ids, factor, speed_kmh }) => ({ action, ids, factor, speed_kmh })) }) });
  if (!r.ok) throw new Error(`Server: HTTP ${r.status} ${await r.text()}`);
  const j = await r.json();
  const ev = TrafikkSolver.evaluate(S.data, changes, j.volume);
  return { ...ev, volume: Float64Array.from(j.volume), lost: j.lost, odTime: j.od_time, iterations: j.iterations, gap: j.gap };
}

$("#run").addEventListener("click", async () => {
  S.busy = true; changesChanged();
  const changes = S.changes.map(({ action, ids, factor, speed_kmh }) => ({ action, ids, factor, speed_kmh }));
  const t0 = performance.now();
  try {
    if (S.engine === "server") {
      progress(0.3, "Beregner på serveren (Python) …");
      S.scen = await solveServer(changes);
    } else {
      if (!S.baseIsJs) { // samme motor for i dag og scenario gir rene differanser
        const b = await solveBrowser([], "Dagens situasjon");
        S.base = { ...b }; S.baseIsJs = true; drawCounts();
      }
      S.scen = await solveBrowser(changes, "Scenario");
    }
    progress(null, `Ferdig på ${((performance.now() - t0) / 1000).toFixed(1)} s (${S.scen.iterations} iterasjoner, relativ gap ${S.scen.gap.toExponential(1)}).`);
    $("#v-scen").disabled = $("#v-diff").disabled = false;
    showResults(); setView("diff");
  } catch (e) {
    progress(null, "Feil: " + e.message); console.error(e);
  } finally { S.busy = false; changesChanged(); }
});

function showResults() {
  const b = S.base, s = S.scen, d = S.data, Lk = d.links, L = Lk.a.length;
  $("#results").hidden = false;
  const over = r => { let n = 0; for (let i = 0; i < L; i++) if (r.alive[i] && r.volume[i] / r.cap[i] > 1) n++; return n; };
  const dvh = s.vehHours - b.vehHours;
  $("#kpis").innerHTML = [
    [sgn(dvh, 0) + " t", `kjøretimer i nettet (${sgn(100 * dvh / b.vehHours, 1)} %)`],
    [fmt(s.vehHours, 0) + " t", `kjøretimer, i dag ${fmt(b.vehHours, 0)}`],
    [sgn(s.vehKm - b.vehKm, 0), "kjøretøy-km"],
    [`${over(b)} → ${over(s)}`, "lenker over kapasitet (v/c > 1)"],
  ].map(([v, t]) => `<div class="kpi"><b>${v}</b><span>${t}</span></div>`).join("");
  $("#warn").innerHTML = s.lost > 1 ? `<div class="warn"><b>${fmt(s.lost)} turer (kjt/t) kommer ikke frem.</b> Veinettet i modellen er delt i to, og omkjøringen kan ligge utenfor modellområdet. Disse turene er ikke med i kjøretimene, så økningen er for lav.</div>` : "";

  // topp 10 (slå sammen lenker på samme vei med samme endring)
  const cs = changedSet(), rows = [], seen = new Map();
  for (let i = 0; i < L; i++) {
    const df = s.volume[i] - b.volume[i];
    if (df <= 0 || cs.has(i)) continue;
    rows.push([df, i]);
  }
  rows.sort((x, y) => y[0] - x[0]);
  const top = [];
  for (const [df, i] of rows) {
    const k = `${Lk.name[i]}|${Lk.ref[i]}|${Math.round(df)}`;
    if (seen.has(k)) continue;
    seen.set(k, 1); top.push(i);
    if (top.length === 10) break;
  }
  $("#top tbody").innerHTML = top.map(i => `<tr class="click" data-link="${i}"><td>${esc(Lk.name[i] || (Lk.ref[i] ? "Vei " + Lk.ref[i] : "Uten navn"))}${Lk.ref[i] && Lk.name[i] ? ` <span class="hint">(${esc(Lk.ref[i])})</span>` : ""}</td>
    <td class="n">${fmt(b.volume[i])}</td><td class="n">${fmt(s.volume[i])}</td><td class="n">${sgn(s.volume[i] - b.volume[i])}</td>
    <td class="n">${fmt(s.volume[i] / s.cap[i], 2)}</td></tr>`).join("");

  const bt = b.odTime || d.base.od_time;
  const od = Object.keys(s.odTime).map(k => [k, bt[k], s.odTime[k]])
    .map(([k, x, y]) => [k, x, y, y == null ? Infinity : y - x]).sort((p, q) => q[3] - p[3]).slice(0, 10);
  $("#odt tbody").innerHTML = od.map(([k, x, y, dd]) => `<tr><td>${esc(k.replace("|", " → "))}</td><td class="n">${fmt(x, 1)}</td>
    <td class="n">${y == null ? "ikke mulig" : fmt(y, 1)}</td><td class="n">${dd === Infinity ? "–" : sgn(dd, 1)}</td></tr>`).join("");
}
$("#top").addEventListener("click", ev => {
  const tr = ev.target.closest("tr[data-link]");
  if (!tr) return;
  const fi = S.linkFeat[+tr.dataset.link];
  if (fi < 0) return;
  const pl = S.featLayers[fi];
  map.fitBounds(pl.getBounds(), { maxZoom: 16, padding: [60, 60] });
  openPopup(fi, pl.getCenter());
  document.querySelector(".mapwrap").scrollIntoView({ behavior: "smooth", block: "start" });
});

function showModelInfo() {
  const c = S.data.calibration || {}, a = c.etter_kalibrering || {}, f = c.for_kalibrering || {};
  const row = (t, x) => x ? `<tr><td>${t}</td><td class="n">${x.punkter}</td><td class="n">${fmt(x.median_GEH, 1)}</td><td class="n">${fmt(x.snitt_abs_avvik_pct, 0)} %</td><td class="n">${fmt(x.R2, 2)}</td></tr>` : "";
  $("#calib").innerHTML = `<h2>Kalibrering mot tellinger</h2><div class="scroll"><table><thead><tr><th></th><th class="n">Punkter</th><th class="n">Median GEH</th><th class="n">Avvik</th><th class="n">R²</th></tr></thead><tbody>
    ${row("Før, kalibreringspunkter", f.kalibrering)}${row("Før, valideringspunkter", f.validering)}
    ${row("Etter, kalibreringspunkter", a.kalibrering)}${row("<b>Etter, valideringspunkter</b>", a.validering)}</tbody></table></div>
    <p class="hint">Valideringspunktene er ikke brukt i kalibreringen og gir det ærligste bildet av treffsikkerheten.</p>`;
  $("#counts tbody").innerHTML = S.data.counts.filter(c => c.count != null && c.links.length).map(c => {
    const m = c.links.reduce((s, i) => s + S.base.volume[i], 0), g = geh(m, c.count);
    return `<tr><td>${esc(c.name)}${c.used_for === "validering" ? " <i>V</i>" : ""}</td><td class="n">${fmt(c.count)}</td><td class="n">${fmt(m)}</td>
      <td class="n" style="color:${g < 5 ? "var(--g)" : g < 10 ? "inherit" : "var(--r)"}">${fmt(g, 1)}</td></tr>`;
  }).join("");
  $("#src").textContent = S.data.meta.sources;
}

function showRanking() {
  const r = S.data.ranking || [];
  if (!r.length) return;
  $("#rank-box").hidden = false;
  $("#rank tbody").innerHTML = r.map(x => `<tr${x.preset != null ? ` data-preset="${x.preset}" style="cursor:pointer"` : ""}>
    <td>${esc(x.name.replace(/^Tiltak: /, ""))}${x.type === "plan" ? "" : " <span class=\"hint\">(tiltak)</span>"}${x.edge ? " <i>G</i>" : ""}</td>
    <td class="n" style="color:${x.saved_vh > 0.5 ? "var(--g)" : x.saved_vh < -0.5 ? "var(--r)" : "inherit"}">${fmt(x.saved_vh, 1)}</td></tr>`).join("");
}
$("#rank").addEventListener("click", ev => {
  const tr = ev.target.closest("tr[data-preset]");
  if (!tr) return;
  const sel = $("#preset");
  S.changes.length = 0;  // ett scenario om gangen fra tabellen
  sel.value = tr.dataset.preset;
  sel.dispatchEvent(new Event("change"));
  sel.scrollIntoView({ behavior: "smooth", block: "center" });
});

// ---------------------------------------------------------------- start
window.trafikkApp = { state: S, map: () => map };  // for feilsøking og tester
(async () => {
  try {
    S.data = await loadJSON("data.json");
    S.engine = (await detectServer()) ? "server" : "browser";
    $("#engine").textContent = S.engine === "server" ? "Beregning: Python-server" : "Beregning: i nettleseren";
    const ev = TrafikkSolver.evaluate(S.data, [], S.data.base.volume);
    S.base = { ...ev, volume: Float64Array.from(S.data.base.volume), odTime: S.data.base.od_time };
    initMap();
    S.data.presets.forEach((p, i) => $("#preset").insertAdjacentHTML("beforeend", `<option value="${i}">${esc(p.name)}</option>`));
    drawCounts(); showModelInfo(); showRanking(); restyle(); changesChanged();
    $("#loading").remove();
  } catch (e) {
    $("#loading").textContent = "Kunne ikke laste modellen: " + e.message; console.error(e);
  }
})();
}
