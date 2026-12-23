/* Trafikkfordeling i nettleseren. Samme metode som Python-modellen:
 *   Veinett: brukerlikevekt med Frank-Wolfe og BPR, busser som fast last:
 *     t(v) = t0 * (1 + alpha * ((v + busser*pcu) / c)^beta)
 *   Kollektiv (model/transit.py): kollektivgraf med gange, venting, påstigning og
 *     tid om bord; bussens kjøretid = rutetabell + endring i veitid.
 *   Reisemiddelvalg (model/modechoice.py): inkrementell logit bil/kollektiv med
 *     tilbakekobling (MSA) mellom bilturer, kø og reisetider.
 * Fungerer i nettleser (window.TrafikkSolver) og Node (module.exports).
 *
 * Endringer: [{action, ids, factor, speed_kmh, take_lane, lines, zones, nok}]
 *   close | capacity | speed | bus_lane | transit_only   (ids = veilenker)
 *   frequency (lines, factor) | fare (factor) | parking (zones, nok)
 */
(function (root) {
  "use strict";
  const LINK_ACTIONS = new Set(["close", "capacity", "speed", "bus_lane", "transit_only"]);

  // ------------------------------------------------------------------ veinett
  function buildNet(data, changes) {
    const Lk = data.links, C = data.connectors;
    const L = Lk.a.length, M = L + C.a.length, n = data.n_nodes;
    const a = new Int32Array(M), b = new Int32Array(M);
    const t0 = new Float64Array(M), cap = new Float64Array(M), len = new Float64Array(M);
    const alive = new Uint8Array(M).fill(1), free = new Uint8Array(L), closed = new Uint8Array(L);
    for (let i = 0; i < L; i++) {
      a[i] = Lk.a[i]; b[i] = Lk.b[i]; t0[i] = Lk.t0[i]; cap[i] = Lk.cap[i]; len[i] = Lk.len[i];
    }
    for (let k = 0; k < C.a.length; k++) {
      const i = L + k;
      a[i] = C.a[k]; b[i] = C.b[k]; t0[i] = C.t0[k]; cap[i] = Infinity; len[i] = 0;
    }
    for (const ch of changes || []) {
      if (!LINK_ACTIONS.has(ch.action)) continue;
      for (const id of ch.ids) {
        if (id < 0 || id >= L) continue;
        if (ch.action === "close") { alive[id] = 0; closed[id] = 1; }
        else if (ch.action === "capacity") cap[id] *= ch.factor;
        else if (ch.action === "speed") t0[id] = Lk.len[id] / 1000 / (ch.speed_kmh * Lk.ff[id]) * 60;
        else if (ch.action === "transit_only") { alive[id] = 0; free[id] = 1; }
        else if (ch.action === "bus_lane") {
          free[id] = 1;
          if (ch.take_lane !== false) {   // bilene mister ett felt; ett felt -> stengt for bil
            const ln = Lk.lanes[id] || 1;
            if (ln <= 1) alive[id] = 0; else cap[id] *= (ln - 1) / ln;
          }
        }
      }
    }
    return Object.assign(csr(n, a, b, alive), { L, M, t0, cap, len, alive, free, closed });
  }

  function csr(n, a, b, alive) {
    const M = a.length, deg = new Int32Array(n + 1);
    for (let i = 0; i < M; i++) if (!alive || alive[i]) deg[a[i] + 1]++;
    for (let v = 0; v < n; v++) deg[v + 1] += deg[v];
    const adj = new Int32Array(deg[n]), fill = deg.slice(0, n);
    for (let i = 0; i < M; i++) if (!alive || alive[i]) adj[fill[a[i]]++] = i;
    return { n, a, b, start: deg, adj };
  }

  // Binærheap med "lat sletting"
  function Heap(cap) {
    this.k = new Float64Array(cap); this.v = new Int32Array(cap); this.size = 0;
  }
  Heap.prototype.push = function (key, val) {
    if (this.size >= this.k.length) {
      const k2 = new Float64Array(this.k.length * 2); k2.set(this.k); this.k = k2;
      const v2 = new Int32Array(this.v.length * 2); v2.set(this.v); this.v = v2;
    }
    let i = this.size++;
    const K = this.k, V = this.v;
    while (i > 0) {
      const p = (i - 1) >> 1;
      if (K[p] <= key) break;
      K[i] = K[p]; V[i] = V[p]; i = p;
    }
    K[i] = key; V[i] = val;
  };
  Heap.prototype.pop = function () { // returnerer verdi, nøkkel i this.lastKey
    const K = this.k, V = this.v;
    const topV = V[0]; this.lastKey = K[0];
    const key = K[--this.size], val = V[this.size];
    let i = 0;
    for (;;) {
      let c = 2 * i + 1;
      if (c >= this.size) break;
      if (c + 1 < this.size && K[c + 1] < K[c]) c++;
      if (K[c] >= key) break;
      K[i] = K[c]; V[i] = V[c]; i = c;
    }
    K[i] = key; V[i] = val;
    return topV;
  };

  function dijkstra(g, cost, src, ws) {
    const { dist, pred, order, heap } = ws;
    dist.fill(Infinity); pred.fill(-1);
    dist[src] = 0; heap.size = 0; heap.push(0, src);
    let cnt = 0;
    const S = g.start, A = g.adj, B = g.b;
    while (heap.size) {
      const u = heap.pop(), du = heap.lastKey;
      if (du > dist[u]) continue;
      order[cnt++] = u;
      for (let e = S[u]; e < S[u + 1]; e++) {
        const li = A[e], v = B[li], nd = du + cost[li];
        if (nd < dist[v]) { dist[v] = nd; pred[v] = li; heap.push(nd, v); }
      }
    }
    return cnt;
  }

  function workspace(n) {
    return { dist: new Float64Array(n), pred: new Int32Array(n), order: new Int32Array(n),
             nodeflow: new Float64Array(n), heap: new Heap(4 * n) };
  }

  function bpr(net, x, pre, out, al, be) {
    for (let i = 0; i < net.M; i++) {
      const c = net.cap[i];
      out[i] = c === Infinity ? net.t0[i] : net.t0[i] * (1 + al * Math.pow((x[i] + (pre ? pre[i] : 0)) / c, be));
    }
    return out;
  }

  // OD (tett Z x Z) gruppert per opprinnelse
  function groupOD(od, Z) {
    const out = [];
    for (let i = 0; i < Z; i++) {
      const d = [], v = [];
      for (let j = 0; j < Z; j++) { const x = od[i * Z + j]; if (x > 0) { d.push(j); v.push(x); } }
      out.push({ d: Int32Array.from(d), v: Float64Array.from(v) });
    }
    return out;
  }

  // All-or-nothing. onode(z)/dnode(z): nodeindekser.
  function aon(g, M, cost, odBy, onode, dnode, ws) {
    const vol = new Float64Array(M);
    const { dist, pred, order, nodeflow } = ws;
    let lost = 0;
    for (let oi = 0; oi < odBy.length; oi++) {
      const o = odBy[oi];
      if (!o.d.length) continue;
      const cnt = dijkstra(g, cost, onode[oi], ws);
      nodeflow.fill(0);
      for (let k = 0; k < o.d.length; k++) {
        const node = dnode[o.d[k]];
        if (dist[node] === Infinity) lost += o.v[k]; else nodeflow[node] += o.v[k];
      }
      for (let k = cnt - 1; k > 0; k--) {
        const x = order[k], f = nodeflow[x];
        if (f === 0) continue;
        const li = pred[x];
        vol[li] += f; nodeflow[g.a[li]] += f;
      }
    }
    return { vol, lost };
  }

  // Brukerlikevekt (Frank-Wolfe) for tett OD-matrise
  async function assignUE(data, net, pre, od, opts, ws) {
    const [al, be] = data.meta.bpr, M = net.M, Z = data.zones.id.length;
    const on = data.zones.onode, dn = data.zones.dnode;
    const odBy = groupOD(od, Z);
    const t = new Float64Array(M), tt = new Float64Array(M), d = new Float64Array(M), z = new Float64Array(M);
    bpr(net, new Float64Array(M), pre, t, al, be);
    let { vol: x, lost } = aon(net, M, t, odBy, on, dn, ws);
    let gap = Infinity, it = 0;
    for (it = 1; it <= opts.maxIter; it++) {
      bpr(net, x, pre, t, al, be);
      const y = aon(net, M, t, odBy, on, dn, ws).vol;
      let tx = 0, ty = 0;
      for (let i = 0; i < M; i++) { tx += t[i] * x[i]; ty += t[i] * y[i]; }
      gap = tx > 0 ? (tx - ty) / tx : 0;
      if (opts.onProgress) await opts.onProgress(it, gap);
      if (gap < opts.gap) break;
      for (let i = 0; i < M; i++) d[i] = y[i] - x[i];
      let lo = 0, hi = 1;
      for (let s = 0; s < 25; s++) {
        const mid = (lo + hi) / 2;
        for (let i = 0; i < M; i++) z[i] = x[i] + mid * d[i];
        bpr(net, z, pre, tt, al, be);
        let g = 0;
        for (let i = 0; i < M; i++) g += tt[i] * d[i];
        if (g > 0) hi = mid; else lo = mid;
      }
      const step = (lo + hi) / 2;
      for (let i = 0; i < M; i++) x[i] += step * d[i];
    }
    bpr(net, x, pre, t, al, be);
    return { x, t, lost, it, gap };
  }

  // Reisetid bil mellom alle soner (Z x Z), Infinity = ikke mulig
  function carSkim(data, net, t, ws) {
    const Z = data.zones.id.length, on = data.zones.onode, dn = data.zones.dnode;
    const out = new Float64Array(Z * Z);
    for (let i = 0; i < Z; i++) {
      dijkstra(net, t, on[i], ws);
      for (let j = 0; j < Z; j++) out[i * Z + j] = ws.dist[dn[j]];
    }
    return out;
  }

  function denseOD(data) {
    const Z = data.zones.id.length, od = new Float64Array(Z * Z);
    for (const [i, j, v] of data.od) od[i * Z + j] = v;
    const T = data.transit;
    if (T) { const m = T.mc; for (let k = 0; k < m.idx.length; k++) od[m.idx[k]] = m.car0[k]; }
    return od;
  }

  // ------------------------------------------------------------------ kollektiv
  function prepTransit(data) {
    if (data._T) return data._T;
    const T = data.transit, G = T.graph, Z = data.zones.id.length, m = T.mc;
    const nl = G.a.length;
    const g = csr(G.n, Int32Array.from(G.a), Int32Array.from(G.b), null);
    const isBoard = new Uint8Array(nl), ivt = [];
    for (let i = 0; i < nl; i++) {
      if ((G.kind[i] === 0 || G.kind[i] === 4) && G.pat[i] >= 0) isBoard[i] = 1;
      if (G.kind[i] === 2) ivt.push(i);
    }
    const P = T.patterns.length;
    const nk = m.idx.length, total = new Float64Array(nk), maskSet = new Uint8Array(Z * Z);
    for (let k = 0; k < nk; k++) { total[k] = m.car0[k] / (1 - m.p0[k]); maskSet[m.idx[k]] = 1; }
    const on = Int32Array.from({ length: Z }, (_, i) => i), dn = Int32Array.from({ length: Z }, (_, i) => Z + i);
    data._T = { T, g, nl, isBoard, ivt: Int32Array.from(ivt), P, total, maskSet, on, dn, Z,
                trips0: Float64Array.from(T.patterns.map(q => q.trips_h)), ws: workspace(G.n) };
    return data._T;
  }

  function busVph(data, segs, trips) {
    const L = data.links.a.length, v = new Float64Array(L), pats = data.transit.patterns;
    for (let i = 0; i < pats.length; i++) {
      const ss = segs[i];
      if (!ss) continue;
      for (const s of ss) if (s) for (const l of s) v[l] += trips[i];
    }
    return v;
  }

  // Kollektivdelen av scenarioet: avganger, pris, parkering, omkjøring for busser
  function transitScenario(data, net, changes, ws) {
    const tp = prepTransit(data), pats = data.transit.patterns, Z = tp.Z, L = net.L;
    const trips = Float64Array.from(tp.trips0);
    let fare = 1, parking = null;
    for (const ch of changes || []) {
      if (ch.action === "frequency") {
        const want = new Set((ch.lines || []).map(String));
        pats.forEach((q, i) => { if (want.has(String(q.line))) trips[i] *= ch.factor; });
      } else if (ch.action === "fare") fare *= ch.factor;
      else if (ch.action === "parking") {
        parking = parking || new Float64Array(Z);
        for (const z of ch.zones) parking[z] += ch.nok;
      }
    }
    // Busser over stengte lenker legges om (raskeste vei i fri flyt utenom de stengte)
    const segs = pats.map(q => q.segs ? q.segs.map(s => s && s.slice()) : q.segs);
    const rerouted = [], lostSegs = [];
    let anyClosed = false;
    for (let i = 0; i < L; i++) if (net.closed[i]) { anyClosed = true; break; }
    if (anyClosed) {
      const rg = data._roadGraph || (data._roadGraph = csr(data.n_nodes, Int32Array.from(data.links.a),
        Int32Array.from(data.links.b), null));
      const cost = new Float64Array(L);
      for (let i = 0; i < L; i++) cost[i] = net.closed[i] ? 1e9 : data.links.t0[i];
      segs.forEach((ss, i) => {
        if (!ss) return;
        ss.forEach((s, k) => {
          if (!s || !s.some(l => net.closed[l])) return;
          const a0 = data.links.a[s[0]], b0 = data.links.b[s[s.length - 1]];
          dijkstra(rg, cost, a0, ws);
          let pl = null;
          if (ws.dist[b0] < 1e8) {
            pl = []; let x = b0;
            while (x !== a0) { const li = ws.pred[x]; pl.push(li); x = data.links.a[li]; }
            pl.reverse();
          }
          ss[k] = pl;
          (pl ? rerouted : lostSegs).push([i, k]);
        });
      });
    }
    const bus = busVph(data, segs, trips), pre = new Float64Array(net.M), pcu = data.transit.pcu;
    for (let i = 0; i < L; i++) { if (net.free[i]) bus[i] = 0; pre[i] = bus[i] * pcu; }
    return { trips, fare, parking, segs, free: net.free, rerouted, lost: lostSegs, bus, pre };
  }

  // Kostnad per lenke i kollektivgrafen (generaliserte minutter)
  function ptCosts(data, ts, roadTime, baseTime) {
    const tp = prepTransit(data), T = data.transit, G = T.graph, pp = T.params, pats = T.patterns;
    const c = Float64Array.from(G.cost), t0 = data.links.t0;
    const wait = new Float64Array(tp.P), dead = new Uint8Array(tp.P);
    for (let i = 0; i < tp.P; i++) {
      const hw = 60 / Math.max(ts.trips[i], 1e-6);
      wait[i] = pp.wait_weight * Math.min(hw / 2, pp.max_wait_min) + pp.boarding_penalty_min;
      dead[i] = ts.trips[i] <= 0 ? 1 : 0;
    }
    // Endring i bussens kjøretid per segment
    const delta = pats.map((q, i) => {
      const s0 = q.segs, s1 = ts.segs[i];
      if (q.mode !== "bus" || !s0) return null;
      return s0.map((a, k) => {
        if (!a) return 0;
        const b = s1[k];
        if (!b) return pp.lost_segment_min;
        let sb = 0, sa = 0;
        for (const l of b) sb += ts.free[l] ? t0[l] : roadTime[l];
        for (const l of a) sa += baseTime[l];
        // Umodellert kø (målt busstid minus veimodellen) forsvinner der bussen får eget felt
        const ex = q.extra ? q.extra[k] : 0;
        if (ex > 0) {
          let tot = 0, fr = 0;
          for (const l of a) { tot += t0[l]; if (ts.free[l]) fr += t0[l]; }
          if (tot > 0) sb -= ex * fr / tot;
        }
        return sb - sa;
      });
    });
    for (let i = 0; i < tp.nl; i++) {
      const p = G.pat[i];
      if (p < 0) continue;
      if (tp.isBoard[i]) c[i] += wait[p];
      if (dead[p]) c[i] = Infinity;
    }
    for (const i of tp.ivt) {
      const dd = delta[G.pat[i]];
      c[i] = Math.max(c[i] + (dd ? dd[G.pos[i]] : 0), 0.2);
    }
    for (let i = 0; i < tp.nl; i++) c[i] = Math.max(c[i], pp.eps);
    return c;
  }

  function ptSkim(data, cost) {
    const tp = prepTransit(data), Z = tp.Z, out = new Float64Array(Z * Z);
    for (let i = 0; i < Z; i++) {
      dijkstra(tp.g, cost, i, tp.ws);
      for (let j = 0; j < Z; j++) out[i * Z + j] = tp.ws.dist[Z + j];
    }
    return out;
  }

  function ptLoad(data, cost, pt) {
    const tp = prepTransit(data);
    return aon(tp.g, tp.nl, cost, groupOD(pt, tp.Z), tp.on, tp.dn, tp.ws).vol;
  }

  // Inkrementell logit: nye bilturer (tett Z x Z) for nye tider
  function split(data, base, od0, tc, gpt, ts) {
    const tp = prepTransit(data), m = data.transit.mc, Z = tp.Z, car = Float64Array.from(od0);
    const vot = m.vot, beta = m.beta, fareTerm = (ts.fare - 1) * m.base_fare / vot;
    for (let k = 0; k < m.idx.length; k++) {
      const q = m.idx[k], j = q % Z, g1 = gpt[q], tc1 = tc[q];
      if (!isFinite(g1)) { car[q] = tp.total[k]; continue; }
      let dvc = isFinite(tc1) ? beta * (tc1 - base.tc[q]) : -50;
      if (ts.parking) dvc += beta * ts.parking[j] / vot;
      const dvp = beta * (g1 - base.gpt[q] + fareTerm), p0 = m.p0[k];
      const ep = p0 * Math.exp(clip(dvp)), ec = (1 - p0) * Math.exp(clip(dvc));
      car[q] = tp.total[k] * ec / (ep + ec);
    }
    return car;
  }
  const clip = v => Math.max(-50, Math.min(50, v));

  // Spart reisetid for alle reisende (logsum), timer
  function benefit(data, base, sol) {
    const tp = prepTransit(data), m = data.transit.mc, Z = tp.Z, ts = sol.ts;
    const beta = m.beta, vot = m.vot, fareTerm = (ts.fare - 1) * m.base_fare / vot;
    let withChoice = 0, without = 0;
    for (let k = 0; k < m.idx.length; k++) {
      const q = m.idx[k], j = q % Z, g1 = sol.gpt[q], tc1 = sol.tc[q];
      if (!isFinite(tc1) && !isFinite(g1)) continue;
      let dvc = beta * ((isFinite(tc1) ? tc1 : 1e3) - base.tc[q]);
      if (ts.parking) dvc += beta * ts.parking[j] / vot;
      const dvp = isFinite(g1) ? beta * (g1 - base.gpt[q] + fareTerm) : -50, p0 = m.p0[k];
      const dls = Math.log(p0 * Math.exp(clip(dvp)) + (1 - p0) * Math.exp(clip(dvc)));
      withChoice += tp.total[k] * dls / -beta;
    }
    for (let q = 0; q < Z * Z; q++) {
      if (tp.maskSet[q] || !isFinite(sol.tc[q]) || !base.od[q]) continue;
      without += base.od[q] * ((isFinite(base.tc[q]) ? base.tc[q] : 0) - sol.tc[q]);
    }
    withChoice /= 60; without /= 60;
    let fare0 = 0, fare1 = 0, park = 0;
    for (let q = 0; q < Z * Z; q++) {
      fare0 += base.pt[q] * m.base_fare; fare1 += sol.pt[q] * m.base_fare * ts.fare;
      if (ts.parking) park += sol.od[q] * ts.parking[q % Z];
    }
    const rev = fare1 - fare0 + park, users = withChoice + without;
    return { users, withChoice, without, revenue: rev, netto: users + rev / (vot * 60) };
  }

  // Per linje: avganger, kjøretid i området og passasjerer (dagens og scenario)
  function lineTable(data, base, sol) {
    const tp = prepTransit(data), G = data.transit.graph, pats = data.transit.patterns;
    const rows = new Map();
    const run0 = new Float64Array(tp.P), run1 = new Float64Array(tp.P), p0 = new Float64Array(tp.P), p1 = new Float64Array(tp.P);
    for (const i of tp.ivt) { run0[G.pat[i]] += base.cost[i]; run1[G.pat[i]] += sol.cost[i]; }
    for (let i = 0; i < tp.nl; i++) {
      const k = G.kind[i], p = G.pat[i];
      if (p >= 0 && (k === 0 || k === 4)) { p0[p] += base.load[i]; p1[p] += sol.load[i]; }
    }
    pats.forEach((q, i) => {
      const key = q.mode + "|" + q.line;
      const r = rows.get(key) || { line: q.line, mode: q.mode, trips0: 0, trips: 0, w: 0, kt0: 0, kt1: 0, pass0: 0, pass: 0 };
      const w = Math.max(q.trips_h, 0.01);
      r.trips0 += q.trips_h; r.trips += sol.ts.trips[i]; r.w += w; r.kt0 += run0[i] * w; r.kt1 += run1[i] * w;
      r.pass0 += p0[i]; r.pass += p1[i];
      rows.set(key, r);
    });
    return [...rows.values()].map(r => ({ line: r.line, mode: r.mode, trips0: r.trips0, trips: r.trips,
      run0: r.kt0 / r.w, run: r.kt1 / r.w, pass0: r.pass0, pass: r.pass }))
      .sort((x, y) => y.pass0 - x.pass0);
  }

  // ------------------------------------------------------------------ hovedfunksjon
  // opts: {maxIter, gap, onProgress(iter, gap), onStage(text), modeChoice}
  async function solve(data, changes, opts) {
    opts = Object.assign({ maxIter: 80, gap: 1e-4, onProgress: null, onStage: null, modeChoice: true }, opts || {});
    const stage = async t => { if (opts.onStage) await opts.onStage(t); };
    const net = buildNet(data, changes), L = net.L;
    const ws = workspace(net.n);
    const hasT = !!data.transit;
    let ts = null, pre = null;
    if (hasT) { ts = transitScenario(data, net, changes, ws); pre = ts.pre; }
    else if (data.bus_vph) { pre = new Float64Array(net.M); for (let i = 0; i < L; i++) if (!net.free[i]) pre[i] = data.bus_vph[i]; }

    const od0 = data._od0 || (data._od0 = denseOD(data));
    let od = od0, hist = [];
    await stage("Biltrafikk");
    let r = await assignUE(data, net, pre, od, opts, ws);
    let tc = carSkim(data, net, r.t, ws);
    const out = { ts, history: hist };
    if (hasT) {
      const base = data._baseT;   // satt når dagens situasjon er beregnet (se under)
      const tp = prepTransit(data), mc = data.transit.mc;
      const roadTime = t => { const rt = new Float64Array(L); for (let i = 0; i < L; i++) rt[i] = net.alive[i] ? t[i] : data.links.t0[i]; return rt; };
      const baseTime = base ? base.roadTime : roadTime(r.t);
      let cost = ptCosts(data, ts, roadTime(r.t), baseTime);
      if (base && opts.modeChoice) {
        for (let k = 1; k <= mc.max_iterations; k++) {
          const gpt = ptSkim(data, cost);
          const car = split(data, base, od0, tc, gpt, ts);
          let num = 0, den = 0;
          for (let q = 0; q < car.length; q++) { num += Math.abs(car[q] - od[q]); den += od[q]; }
          const change = num / den;
          hist.push(change);
          if (change < mc.tolerance) break;
          const nod = new Float64Array(od.length);
          for (let q = 0; q < od.length; q++) nod[q] = od[q] + (car[q] - od[q]) / k;
          od = nod;
          await stage(`Reisemiddelvalg, runde ${k} (${(100 * change).toFixed(2)} % av bilturene byttet)`);
          r = await assignUE(data, net, pre, od, opts, ws);
          tc = carSkim(data, net, r.t, ws);
          cost = ptCosts(data, ts, roadTime(r.t), baseTime);
        }
      }
      const gpt = ptSkim(data, cost);
      const pt = new Float64Array(od.length);
      for (let k = 0; k < mc.idx.length; k++) { const q = mc.idx[k]; pt[q] = isFinite(gpt[q]) ? tp.total[k] - od[q] : 0; }
      const load = ptLoad(data, cost, pt);
      Object.assign(out, { cost, gpt, pt, load, roadTime: roadTime(r.t) });
      if (!base && !(changes || []).length) {
        data._baseT = { roadTime: out.roadTime, tc, gpt, cost, load, pt, od: od0 };
      }
    }
    // Resultater per veilenke
    let vh = 0, vkm = 0, lost = 0, cars = 0;
    const volume = new Float64Array(L), time = new Float64Array(L), cap = new Float64Array(L), preL = new Float64Array(L);
    for (let i = 0; i < L; i++) {
      volume[i] = net.alive[i] ? r.x[i] : 0;
      time[i] = r.t[i]; cap[i] = net.cap[i]; preL[i] = pre ? pre[i] : 0;
      if (net.alive[i]) { vh += r.x[i] * r.t[i] / 60; vkm += r.x[i] * net.len[i] / 1000; }
    }
    for (let q = 0; q < od.length; q++) { cars += od[q]; if (!isFinite(tc[q])) lost += od[q]; }
    const Z = data.zones.id.length, odTime = {}, rp = data.report_places, names = Object.keys(rp);
    for (const a of names) for (const b of names) if (a !== b) {
      const v = tc[rp[a] * Z + rp[b]];
      odTime[a + "|" + b] = isFinite(v) ? v : null;
    }
    Object.assign(out, { volume, time, cap, pre: preL, alive: net.alive.slice(0, L), iterations: r.it, gap: r.gap,
      lost, odTime, vehHours: vh, vehKm: vkm, carTrips: cars, tc, od,
      bus: ts ? ts.bus : (data.bus_vph ? Float64Array.from(data.bus_vph) : null) });
    if (hasT) {
      let ptSum = 0; for (let q = 0; q < out.pt.length; q++) ptSum += out.pt[q];
      out.ptTrips = ptSum;
      out.rerouted = ts.rerouted.length; out.lostSegments = ts.lost.length;
      if (data._baseT) {
        out.benefit = opts.modeChoice ? benefit(data, data._baseT, out) : null;
        out.lines = lineTable(data, data._baseT, out);
      }
    }
    return out;
  }

  // Kjøretimer m.m. for gitte lenkevolumer (f.eks. fra Python-serveren)
  function evaluate(data, changes, volume) {
    const [al, be] = data.meta.bpr;
    const net = buildNet(data, changes), L = net.L;
    let bus = data.bus_vph ? Float64Array.from(data.bus_vph) : new Float64Array(L);
    if (data.transit) bus = transitScenario(data, net, changes, workspace(net.n)).bus;
    const pcu = data.transit ? data.transit.pcu : 2.5;
    const time = new Float64Array(L), cap = new Float64Array(L), pre = new Float64Array(L);
    let vh = 0, vkm = 0;
    for (let i = 0; i < L; i++) {
      cap[i] = net.cap[i]; pre[i] = bus[i] * pcu;
      time[i] = net.t0[i] * (1 + al * Math.pow((volume[i] + pre[i]) / net.cap[i], be));
      if (net.alive[i]) { vh += volume[i] * time[i] / 60; vkm += volume[i] * net.len[i] / 1000; }
    }
    return { time, cap, pre, bus, alive: net.alive.slice(0, L), vehHours: vh, vehKm: vkm };
  }

  const api = { solve, buildNet, evaluate };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.TrafikkSolver = api;
})(typeof self !== "undefined" ? self : this);
