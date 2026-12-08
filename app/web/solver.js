/* Trafikkfordeling i nettleseren: brukerlikevekt med Frank-Wolfe og BPR.
 * Samme metode som model/assignment.py:
 *   t(v) = t0 * (1 + alpha * (v/c)^beta)
 *   all-or-nothing per opprinnelse (Dijkstra), linjesøk med bisection.
 * Fungerer i nettleser (window.TrafikkSolver) og Node (module.exports).
 */
(function (root) {
  "use strict";

  // Bygg nettverk for et scenario. changes: [{action, ids, factor, speed_kmh}]
  function buildNet(data, changes) {
    const Lk = data.links, C = data.connectors;
    const L = Lk.a.length, M = L + C.a.length, n = data.n_nodes;
    const a = new Int32Array(M), b = new Int32Array(M);
    const t0 = new Float64Array(M), cap = new Float64Array(M), len = new Float64Array(M);
    const alive = new Uint8Array(M).fill(1);
    for (let i = 0; i < L; i++) {
      a[i] = Lk.a[i]; b[i] = Lk.b[i]; t0[i] = Lk.t0[i]; cap[i] = Lk.cap[i]; len[i] = Lk.len[i];
    }
    for (let k = 0; k < C.a.length; k++) {
      const i = L + k;
      a[i] = C.a[k]; b[i] = C.b[k]; t0[i] = C.t0[k]; cap[i] = Infinity; len[i] = 0;
    }
    for (const ch of changes || []) {
      for (const id of ch.ids) {
        if (id < 0 || id >= L) continue;
        if (ch.action === "close") alive[id] = 0;
        else if (ch.action === "capacity") cap[id] = Lk.cap[id] * ch.factor;
        else if (ch.action === "speed") t0[id] = Lk.len[id] / 1000 / (ch.speed_kmh * Lk.ff[id]) * 60;
      }
    }
    // CSR over levende lenker
    const deg = new Int32Array(n + 1);
    for (let i = 0; i < M; i++) if (alive[i]) deg[a[i] + 1]++;
    for (let v = 0; v < n; v++) deg[v + 1] += deg[v];
    const adj = new Int32Array(deg[n]), fill = deg.slice(0, n);
    for (let i = 0; i < M; i++) if (alive[i]) adj[fill[a[i]]++] = i;
    return { n, L, M, a, b, t0, cap, len, alive, start: deg, adj };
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

  function dijkstra(net, cost, src, dist, pred, order, heap) {
    dist.fill(Infinity); pred.fill(-1);
    dist[src] = 0; heap.size = 0; heap.push(0, src);
    let cnt = 0;
    const S = net.start, A = net.adj, B = net.b;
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

  function bpr(net, x, out, al, be) {
    for (let i = 0; i < net.M; i++) {
      const c = net.cap[i];
      out[i] = c === Infinity ? net.t0[i] : net.t0[i] * (1 + al * Math.pow(x[i] / c, be));
    }
    return out;
  }

  // OD gruppert per opprinnelse
  function prepareOD(data) {
    const Z = data.zones.id.length, by = Array.from({ length: Z }, () => ({ d: [], v: [] }));
    for (const [i, j, v] of data.od) { by[i].d.push(j); by[i].v.push(v); }
    return by.map(o => ({ d: Int32Array.from(o.d), v: Float64Array.from(o.v) }));
  }

  function aon(net, cost, data, odBy, ws) {
    const vol = new Float64Array(net.M);
    const { dist, pred, order, nodeflow, heap } = ws;
    const on = data.zones.onode, dn = data.zones.dnode;
    let lost = 0;
    for (let oi = 0; oi < odBy.length; oi++) {
      const o = odBy[oi];
      if (!o.d.length) continue;
      const cnt = dijkstra(net, cost, on[oi], dist, pred, order, heap);
      nodeflow.fill(0);
      for (let k = 0; k < o.d.length; k++) {
        const node = dn[o.d[k]];
        if (dist[node] === Infinity) lost += o.v[k]; else nodeflow[node] += o.v[k];
      }
      for (let k = cnt - 1; k > 0; k--) {
        const x = order[k], f = nodeflow[x];
        if (f === 0) continue;
        const li = pred[x];
        vol[li] += f; nodeflow[net.a[li]] += f;
      }
    }
    return { vol, lost };
  }

  function workspace(n) {
    return { dist: new Float64Array(n), pred: new Int32Array(n), order: new Int32Array(n),
             nodeflow: new Float64Array(n), heap: new Heap(4 * n) };
  }

  // Hovedfunksjon. opts: {maxIter, gap, onProgress(iter, gap)}
  async function solve(data, changes, opts) {
    opts = Object.assign({ maxIter: 80, gap: 1e-4, onProgress: null }, opts || {});
    const [al, be] = data.meta.bpr;
    const net = buildNet(data, changes);
    const odBy = data._odBy || (data._odBy = prepareOD(data));
    const ws = workspace(net.n);
    const t = new Float64Array(net.M), tt = new Float64Array(net.M);
    let { vol: x, lost } = aon(net, net.t0, data, odBy, ws);
    let gap = Infinity, it = 0;
    for (it = 1; it <= opts.maxIter; it++) {
      bpr(net, x, t, al, be);
      const r = aon(net, t, data, odBy, ws), y = r.vol;
      let tx = 0, ty = 0;
      for (let i = 0; i < net.M; i++) { tx += t[i] * x[i]; ty += t[i] * y[i]; }
      gap = tx > 0 ? (tx - ty) / tx : 0;
      if (opts.onProgress) await opts.onProgress(it, gap);
      if (gap < opts.gap) break;
      const d = new Float64Array(net.M);
      for (let i = 0; i < net.M; i++) d[i] = y[i] - x[i];
      let lo = 0, hi = 1;
      const z = new Float64Array(net.M);
      for (let s = 0; s < 25; s++) {
        const mid = (lo + hi) / 2;
        for (let i = 0; i < net.M; i++) z[i] = x[i] + mid * d[i];
        bpr(net, z, tt, al, be);
        let g = 0;
        for (let i = 0; i < net.M; i++) g += tt[i] * d[i];
        if (g > 0) hi = mid; else lo = mid;
      }
      const step = (lo + hi) / 2;
      for (let i = 0; i < net.M; i++) x[i] += step * d[i];
    }
    bpr(net, x, t, al, be);
    // Reisetider mellom rapportsteder
    const odTime = {};
    const rp = data.report_places, names = Object.keys(rp);
    for (const a of names) {
      dijkstra(net, t, data.zones.onode[rp[a]], ws.dist, ws.pred, ws.order, ws.heap);
      for (const b of names) if (a !== b) {
        const v = ws.dist[data.zones.dnode[rp[b]]];
        odTime[a + "|" + b] = v === Infinity ? null : v;
      }
    }
    const L = net.L, volume = new Float64Array(L), time = new Float64Array(L), cap = new Float64Array(L);
    let vh = 0, vkm = 0;
    for (let i = 0; i < L; i++) {
      volume[i] = net.alive[i] ? x[i] : 0;
      time[i] = t[i]; cap[i] = net.cap[i];
      if (net.alive[i]) { vh += x[i] * t[i] / 60; vkm += x[i] * net.len[i] / 1000; }
    }
    return { volume, time, cap, alive: net.alive.slice(0, L), iterations: it, gap, lost, odTime,
             vehHours: vh, vehKm: vkm };
  }

  // Kjøretimer m.m. for gitte lenkevolumer (f.eks. fra Python-serveren)
  function evaluate(data, changes, volume) {
    const [al, be] = data.meta.bpr;
    const net = buildNet(data, changes), L = net.L;
    const time = new Float64Array(L), cap = new Float64Array(L);
    let vh = 0, vkm = 0;
    for (let i = 0; i < L; i++) {
      cap[i] = net.cap[i];
      time[i] = net.t0[i] * (1 + al * Math.pow(volume[i] / net.cap[i], be));
      if (net.alive[i]) { vh += volume[i] * time[i] / 60; vkm += volume[i] * net.len[i] / 1000; }
    }
    return { time, cap, alive: net.alive.slice(0, L), vehHours: vh, vehKm: vkm };
  }

  const api = { solve, buildNet, evaluate };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.TrafikkSolver = api;
})(typeof self !== "undefined" ? self : this);
