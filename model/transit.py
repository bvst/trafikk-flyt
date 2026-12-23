"""Kollektivtrafikk: busser i veinettet (trinn 1) og kollektivnett for reisemiddelvalg (trinn 2).

Busser i veinettet
  Hvert bussmønster (data/gtfs.py) legges på veinettet: holdeplassene knyttes til
  nærmeste veinoder (Viterbi over noen kandidater), og bussen kjører raskeste vei
  mellom holdeplassene. Bussene blir en fast last i kapasiteten (pcu per buss).
  Bussens kjøretid mellom to holdeplasser = rutetabellens tid + endringen i
  veitiden langs strekningen (kø, kollektivfelt, omkjøring). Rutetabellen er
  dermed utgangspunktet, modellen gir bare endringen.

Målte busstider (data/sanntid.py, Entur sanntid)
  Der det finnes målinger for et holdeplasspar, brukes målt kjøretid i modelltimen i stedet
  for rutetabellens. Målt køtid = målt rush minus målt kveld. Veimodellen har ikke kryss og
  gir ofte mindre kø enn det. Resten («umodellert kø») følger strekningen: et kollektivfelt
  eller en kollektivgate fjerner den for den delen av strekningen som får eget felt, mens
  endringer i biltrafikken bare påvirker den modellerte delen.

Kollektivnett
  Noder: sonesentre, holdeplasser (stoppested) og «linje ved holdeplass».
  Lenker: gange til og fra holdeplass, påstigning (venting + straff), kjøring,
  avstigning og gange mellom holdeplasser ved bytte. Ruter som krysser grensen
  kobles til eksterne soner i samme retning. Generalisert reisetid i minutter:
     gange*2 + venting*2 (halve intervallet, maks 15 min) + 5 min per påstigning + tid om bord
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

import geopandas as gpd
import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra
from scipy.spatial import cKDTree

from data import config
from data.gtfs import build_patterns
from data.ssb_grid import CRS
from .network import Network

log = logging.getLogger(__name__)
EPS = 1e-4
LOST_SEGMENT_MIN = 30.0  # straff når en buss ikke lenger kommer frem  # minste lenkekostnad (Dijkstra i scipy ignorerer eksplisitte nuller)


def _utm(lat, lon) -> np.ndarray:
    p = gpd.GeoSeries(gpd.points_from_xy(np.atleast_1d(lon), np.atleast_1d(lat)), crs="EPSG:4326").to_crs(CRS)
    return np.c_[p.x, p.y]


def _road_graph(net: Network, cost: np.ndarray, L: int):
    """CSR over veilenkene (uten sonekoblinger), billigste lenke per nodepar."""
    a, b = net.a[:L], net.b[:L]
    cost = cost[:L]
    n = len(net.node_ids)
    key = a * n + b
    order = np.lexsort((cost, key))
    first = np.r_[True, key[order][1:] != key[order][:-1]]
    sel = order[first]
    g = csr_matrix((np.maximum(cost[sel], EPS), (a[sel], b[sel])), shape=(n, n))
    return g, dict(zip(key[sel].tolist(), sel.tolist())), n


def _path_links(pred_row: np.ndarray, src: int, dst: int, pair_link: dict, n: int) -> list[int] | None:
    out, x = [], dst
    while x != src:
        p = pred_row[x]
        if p < 0:
            return None
        out.append(pair_link[int(p) * n + int(x)])
        x = p
    return out[::-1]


# --------------------------------------------------------------------- busser i veinettet
def route_buses(patterns: dict, net: Network, links: gpd.GeoDataFrame, nodes: gpd.GeoDataFrame) -> list:
    """Veilenker per segment (mellom to holdeplasser) for hvert bussmønster.
    None for segmenter som ikke kan legges på veinettet (lang omvei eller utenfor nettet)."""
    p = config.transit_params()["bus"]
    L = len(links)
    nxy = _utm(nodes.y.to_numpy(), nodes.x.to_numpy())
    # Holdeplasser knyttes ikke til motorvei/ramper (der står ingen holdeplasser)
    bad_cls = {"motorway", "motorway_link"}
    bad = set(links.u[links.road_class.isin(bad_cls)]) | set(links.v[links.road_class.isin(bad_cls)])
    okn = np.array([i for i, o in enumerate(nodes.osmid) if o not in bad])
    tree = cKDTree(nxy[okn])
    S = patterns["stops"]
    sxy = {sid: _utm(s["lat"], s["lon"])[0] for sid, s in S.items()}

    cand = {}
    for sid, xy in sxy.items():
        dd, ii = tree.query(xy, k=4)
        c = [(int(okn[i]), float(d)) for d, i in zip(dd, ii) if d <= p["snap_max_m"]]
        cand[sid] = c
    srcs = sorted({c for v in cand.values() for c, _ in v})
    g, pair_link, n = _road_graph(net, net.t0, L)
    glen = csr_matrix((np.maximum(links.length_m.to_numpy(), EPS), (net.a[:L], net.b[:L])), shape=(n, n))
    dist, pred = dijkstra(g, directed=True, indices=srcs, return_predecessors=True)
    row = {s: i for i, s in enumerate(srcs)}
    length = links.length_m.to_numpy()

    out = []
    for q in patterns["patterns"]:
        segs = []
        if q["mode"] != "bus":
            out.append(None)
            continue
        st = q["stops"]
        # Viterbi: velg kandidatnode per holdeplass som gir kortest sammenhengende rute
        best = [{c: (d / 100.0, None) for c, d in cand[st[0]]}]
        for k in range(1, len(st)):
            cur = {}
            for c, d in cand[st[k]]:
                opts = [(v[0] + dist[row[pc], c] + d / 100.0, pc) for pc, v in best[-1].items()
                        if np.isfinite(dist[row[pc], c])]
                if opts:
                    cur[c] = min(opts)
            if not cur:  # brudd: start på nytt fra denne holdeplassen
                cur = {c: (d / 100.0, None) for c, d in cand[st[k]]}
            best.append(cur)
        # Spor baklengs
        chosen = [None] * len(st)
        if best[-1]:
            chosen[-1] = min(best[-1], key=lambda c: best[-1][c][0])
        for k in range(len(st) - 1, 0, -1):
            if chosen[k] is not None and chosen[k] in best[k]:
                chosen[k - 1] = best[k][chosen[k]][1]
            if chosen[k - 1] is None and best[k - 1]:
                chosen[k - 1] = min(best[k - 1], key=lambda c: best[k - 1][c][0])
        for k in range(len(st) - 1):
            a, b = chosen[k], chosen[k + 1]
            if a is None or b is None or a == b:
                segs.append(None if a is None or b is None else [])
                continue
            pl = _path_links(pred[row[a]], a, b, pair_link, n)
            if pl is None:
                segs.append(None)
                continue
            crow = np.hypot(*(sxy[st[k + 1]] - sxy[st[k]]))
            if length[pl].sum() > p["max_detour"] * crow + 200:
                segs.append(None)
                continue
            segs.append(pl)
        out.append(segs)
    n_seg = sum(len(s) for s in out if s)
    n_ok = sum(1 for s in out if s for x in s if x is not None)
    log.info("Busser lagt på veinettet: %d av %d segmenter", n_ok, n_seg)
    return out


def bus_vph(patterns: dict, seg_links: list, L: int, trips_h: np.ndarray | None = None) -> np.ndarray:
    """Busser per time per veilenke."""
    v = np.zeros(L)
    for i, (q, segs) in enumerate(zip(patterns["patterns"], seg_links)):
        if not segs:
            continue
        f = q["trips_h"] if trips_h is None else trips_h[i]
        for s in segs:
            if s:
                np.add.at(v, np.asarray(s, int), f)
    return v


def load_bus_routes(net: Network, links, nodes, force: bool = False) -> tuple[dict, list]:
    patterns = build_patterns()
    f = config.cache_dir("transit") / f"bus_links{config.period_suffix()}.json"
    sig = [len(links), len(nodes), patterns["date"], len(patterns["patterns"])]
    if f.exists() and not force:
        d = json.loads(f.read_text())
        if d["sig"] == sig:
            return patterns, d["segs"]
    segs = route_buses(patterns, net, links, nodes)
    f.write_text(json.dumps({"sig": sig, "segs": segs}))
    return patterns, segs


def attach_buses(net: Network, links, nodes) -> Network:
    """Legger bussene inn som fast last (pcu) i nettverket. Returnerer nytt nettverk."""
    if not config.transit_params().get("enabled", True):
        return net
    patterns, segs = load_bus_routes(net, links, nodes)
    L = len(links)
    bv = bus_vph(patterns, segs, L)
    pad = np.zeros(len(net.a) - L)
    return net.copy_with(preload=np.r_[bv * config.transit_params()["bus"]["pcu"], pad],
                         bus_vph=np.r_[bv, pad])


# --------------------------------------------------------------------- scenario for kollektiv
@dataclass
class TransitScenario:
    seg_links: list                 # veilenker per segment (etter omkjøring)
    trips_h: np.ndarray             # avganger per mønster
    free: np.ndarray                # bool per veilenke: buss kjører i eget felt (fri flyt)
    fare_factor: float = 1.0
    parking: np.ndarray | None = None   # kr per biltur som ender i sonen
    rerouted: list = field(default_factory=list)   # (mønster, segment) som er lagt om
    lost: list = field(default_factory=list)       # segmenter uten mulig rute


# --------------------------------------------------------------------- kollektivnett
class TransitModel:
    """Kollektivgraf + reisemiddelvalg. Bygges én gang per kontekst."""

    def __init__(self, patterns: dict, seg_links: list, net: Network, links, zones, base_time: np.ndarray,
                 measured="auto"):
        self.P = config.transit_params()
        self.patterns = patterns
        self.seg_links = seg_links
        self.L = len(links)
        self.zone_ids = list(net.zone_ids)
        self.base_time = base_time[: self.L].copy()     # veitider i dagens situasjon
        self.t0 = net.t0[: self.L].copy()
        self.road_net = net
        if isinstance(measured, str):
            measured = _measured_times()
        self._measure(measured)
        self._build(zones)

    def _measure(self, measured: dict) -> None:
        """Målt kjøretid og umodellert kø per (mønster, segment). measured: (a, b) -> (rush, kveld) i min."""
        self.seg_run, self.seg_extra, self.seg_queue = [], [], []
        n = hit = 0
        for q, segs in zip(self.patterns["patterns"], self.seg_links):
            m = len(q["stops"]) - 1
            run = np.asarray(q["run_min"][:m], float).copy()
            extra, queue = np.zeros(m), np.full(m, np.nan)
            if q["mode"] == "bus":
                for k in range(m):
                    n += 1
                    v = measured.get((q["stops"][k], q["stops"][k + 1]))
                    if v is None:
                        continue
                    hit += 1
                    run[k] = max(v[0], 0.2)
                    queue[k] = max(v[0] - v[1], 0.0)
                    if segs and segs[k]:
                        macro = float((self.base_time[segs[k]] - self.t0[segs[k]]).sum())
                        extra[k] = max(queue[k] - macro, 0.0)
            self.seg_run.append(run); self.seg_extra.append(extra); self.seg_queue.append(queue)
        self.measured_info = {"segmenter": n, "med_maaling": hit,
                              "umodellert_ko_bussmin_t": round(float(sum(
                                  (e * q["trips_h"]).sum() for e, q in zip(self.seg_extra, self.patterns["patterns"]))), 1)}
        if hit:
            log.info("Målte busstider: %d av %d buss-segmenter, umodellert kø %.0f bussminutter per time",
                     hit, n, self.measured_info["umodellert_ko_bussmin_t"])

    def bus_delay_links(self) -> np.ndarray:
        """Bussminutter forsinkelse per time per veilenke: målt køtid der den finnes (fordelt på
        segmentets lenker etter kjøretid), ellers veimodellens."""
        out = np.zeros(self.L)
        for q, segs, queue in zip(self.patterns["patterns"], self.seg_links, self.seg_queue):
            if q["mode"] != "bus" or not segs:
                continue
            for k, s in enumerate(segs):
                if not s:
                    continue
                s = np.asarray(s)
                macro = self.base_time[s] - self.t0[s]
                if np.isnan(queue[k]):
                    out[s] += macro * q["trips_h"]
                else:
                    out[s] += queue[k] * self.t0[s] / self.t0[s].sum() * q["trips_h"]
        return out

    # ---- graf
    def _build(self, zones):
        pp = self.P["pt_network"]
        pats = self.patterns["patterns"]
        S = self.patterns["stops"]
        wmin = lambda m: m / 1000 * pp["walk_detour"] / pp["walk_kmh"] * 60  # luftlinje m -> min

        places = sorted({s["place"] for s in S.values()})
        pidx = {p: i for i, p in enumerate(places)}
        pxy = {}
        for s in S.values():
            pxy.setdefault(s["place"], []).append(_utm(s["lat"], s["lon"])[0])
        pxy = np.array([np.mean(pxy[p], axis=0) for p in places])

        Z = len(self.zone_ids)
        n_place = len(places)
        # Noder: [soner opprinnelse | soner destinasjon | stoppesteder | linje-ved-holdeplass]
        o_node = np.arange(Z)
        d_node = Z + np.arange(Z)
        place0 = 2 * Z
        rs0 = place0 + n_place
        rs_index = []           # (mønster, posisjon) -> node
        nxt = rs0
        for q in pats:
            rs_index.append(list(range(nxt, nxt + len(q["stops"]))))
            nxt += len(q["stops"])
        self.n_nodes = nxt

        A, B, kind, pat, pos, base = [], [], [], [], [], []

        def add(a, b, k, cost, p=-1, s=-1):
            A.append(a); B.append(b); kind.append(k); base.append(cost); pat.append(p); pos.append(s)

        # Kjøring og påstigning/avstigning
        for i, q in enumerate(pats):
            rs = rs_index[i]
            places_q = [pidx[S[s]["place"]] for s in q["stops"]]
            for k in range(len(rs)):
                add(place0 + places_q[k], rs[k], "board", 0.0, i, k)
                add(rs[k], place0 + places_q[k], "alight", 0.0, i, k)
                if k < len(rs) - 1:
                    dw = q["dwell_min"][k + 1] if k + 1 < len(rs) - 1 else 0.0
                    add(rs[k], rs[k + 1], "ivt", self.seg_run[i][k] + dw, i, k)
        # Gange mellom stoppesteder (bytte)
        tr = cKDTree(pxy)
        for a, b in tr.query_pairs(pp["transfer_walk_max_m"]):
            c = pp["walk_weight"] * wmin(np.hypot(*(pxy[a] - pxy[b])))
            add(place0 + a, place0 + b, "walk", c)
            add(place0 + b, place0 + a, "walk", c)

        # Sonetilknytning: interne soner via gange, eksterne via ruter som krysser grensen
        zi = zones.set_index("zone_id")
        place_routes = {}
        for i, q in enumerate(pats):
            for k, s in enumerate(q["stops"]):
                place_routes.setdefault(pidx[S[s]["place"]], []).append((i, k))
        for zpos, z in enumerate(self.zone_ids):
            r = zi.loc[z]
            if r.kind != "intern":
                continue
            xy = np.array([r.cx, r.cy])
            d, ii = tr.query(xy, k=min(30, n_place))
            sel = [(dd, j) for dd, j in zip(d, ii) if dd <= pp["access_max_m"]]
            if len(sel) < pp["access_min_stops"]:
                sel = [(dd, j) for dd, j in zip(d, ii) if dd <= pp["access_far_max_m"]][: pp["access_min_stops"]]
            for dd, j in sel:
                c = pp["walk_weight"] * wmin(max(dd, 50))
                for i, k in place_routes.get(j, []):
                    q = pats[i]
                    if k < len(q["stops"]) - 1 or q["exit"]:
                        add(o_node[zpos], rs_index[i][k], "access", c, i, k)   # + venting legges til
                    if k > 0 or q["enter"]:
                        add(rs_index[i][k], d_node[zpos], "egress", c, i, k)

        ext = zones[zones.kind == "ekstern"]
        exy = np.c_[ext["cx"], ext["cy"]]
        epos = [self.zone_ids.index(z) for z in ext.zone_id]
        w, s_, e, n_ = config.bbox()
        radius = pp.get("gateway_radius_m", 5000)
        self.gateways = {}
        for i, q in enumerate(pats):
            first_xy = _utm(S[q["stops"][0]]["lat"], S[q["stops"][0]]["lon"])[0]
            last_xy = _utm(S[q["stops"][-1]]["lat"], S[q["stops"][-1]]["lon"])[0]
            for side, info, inner in (("enter", q["enter"], first_xy), ("exit", q["exit"], last_xy)):
                if not info:
                    continue
                cross = _boundary_point(inner, _utm(info["lat"], info["lon"])[0])
                dd = np.hypot(*(exy - cross).T)
                hits = [j for j in np.argsort(dd) if dd[j] <= radius] or [int(np.argmin(dd))]
                self.gateways[(i, side)] = [ext.zone_id.iloc[j] for j in hits]
                for j in hits:
                    if side == "enter":
                        add(o_node[epos[j]], rs_index[i][0], "access", info["min"], i, 0)
                    else:
                        add(rs_index[i][-1], d_node[epos[j]], "egress", info["min"], i, len(q["stops"]) - 1)

        self.A, self.B = np.array(A), np.array(B)
        self.kind = np.array(kind)
        self.pat, self.pos = np.array(pat), np.array(pos)
        self.base_cost = np.array(base, float)
        self.o_node, self.d_node = o_node, d_node
        self.places = places
        self.place_xy = pxy
        self.rs_index = rs_index
        self.is_board = np.isin(self.kind, ["board", "access"]) & (self.pat >= 0)
        # Eksterne tilknytninger «enter» har allerede påstigning utenfor: venting + straff gjelder også
        self.ivt_mask = self.kind == "ivt"
        log.info("Kollektivnett: %d noder, %d lenker (%d mønstre, %d stoppesteder)",
                 self.n_nodes, len(self.A), len(pats), n_place)

    # ---- scenario
    def base_scenario(self) -> TransitScenario:
        return TransitScenario(seg_links=self.seg_links,
                               trips_h=np.array([q["trips_h"] for q in self.patterns["patterns"]], float),
                               free=np.zeros(self.L, bool))

    def seg_delta(self, ts: TransitScenario, road_time: np.ndarray) -> list:
        """Endring i kjøretid (min) per segment for busser: (scenario - dagens) langs veien."""
        tb = np.where(ts.free, self.t0, road_time[: self.L])
        out = []
        for i, q in enumerate(self.patterns["patterns"]):
            segs0, segs1 = self.seg_links[i], ts.seg_links[i]
            if q["mode"] != "bus" or not segs0:
                out.append(np.zeros(max(len(q["stops"]) - 1, 0)))
                continue
            d = np.zeros(len(segs0))
            for k, (s0, s1) in enumerate(zip(segs0, segs1)):
                if s0 is None:
                    continue          # segmentet ligger ikke på veinettet: rutetabellens tid
                if s1 is None:
                    d[k] = LOST_SEGMENT_MIN   # ingen mulig rute for bussen
                    continue
                d[k] = tb[s1].sum() - self.base_time[s0].sum()
                if self.seg_extra[i][k] > 0:      # umodellert kø forsvinner der bussen får eget felt
                    d[k] -= self.seg_extra[i][k] * free_share(s0, ts.free, self.t0)
            out.append(d)
        return out

    def link_costs(self, ts: TransitScenario, road_time: np.ndarray) -> np.ndarray:
        pp = self.P["pt_network"]
        c = self.base_cost.copy()
        hw = 60.0 / np.maximum(ts.trips_h, 1e-6)
        wait = pp["wait_weight"] * np.minimum(hw / 2, pp["max_wait_min"]) + pp["boarding_penalty_min"]
        b = self.is_board
        c[b] += wait[self.pat[b]]
        # Mønstre uten avganger: kan ikke brukes
        dead = ts.trips_h <= 0
        c[(self.pat >= 0) & dead[np.maximum(self.pat, 0)] & (self.pat >= 0)] = np.inf
        # Bussens kjøretid: rutetabell + endring i veitid
        delta = self.seg_delta(ts, road_time)
        m = self.ivt_mask
        idx = np.where(m)[0]
        dd = np.array([delta[self.pat[j]][self.pos[j]] if len(delta[self.pat[j]]) else 0.0 for j in idx])
        c[idx] = np.maximum(c[idx] + dd, 0.2)
        return np.maximum(c, EPS)

    def network(self) -> Network:
        """Kollektivgrafen som et Network-objekt (gjenbruker AON-lasteren for veinettet)."""
        Z = len(self.zone_ids)
        M = len(self.A)
        return Network(n_nodes=self.n_nodes, a=self.A, b=self.B, t0=self.base_cost, cap=np.full(M, np.inf),
                       length_m=np.zeros(M), link_id=np.full(M, -1), is_connector=np.zeros(M, bool),
                       origin_node={z: int(self.o_node[i]) for i, z in enumerate(self.zone_ids)},
                       dest_node={z: int(self.d_node[i]) for i, z in enumerate(self.zone_ids)},
                       node_ids=np.arange(self.n_nodes), zone_ids=self.zone_ids)

    def skim(self, cost: np.ndarray, od: np.ndarray | None = None):
        """Generalisert reisetid (Z x Z), tid om bord (Z x Z) og lenkelast (passasjerer)."""
        from .assignment import _Loader
        net = self.network()
        Z = len(self.zone_ids)
        ld = _Loader(net, np.ones((Z, Z)) if od is None else od)
        ld.active = np.arange(Z)
        vol, gen = ld.aon(cost) if od is not None else (None, None)
        if od is None:
            gen = self._skim_only(ld, cost)
        ivt = self._ivt_skim(cost)
        return gen, ivt, vol

    def _skim_only(self, ld, cost):
        n = self.n_nodes
        key = self.A * n + self.B
        order = np.lexsort((cost, key))
        first = np.r_[True, key[order][1:] != key[order][:-1]]
        sel = order[first]
        g = csr_matrix((cost[sel], (self.A[sel], self.B[sel])), shape=(n, n))
        dist = dijkstra(g, directed=True, indices=self.o_node)
        return dist[:, self.d_node]

    def _ivt_skim(self, cost):
        """Tid om bord langs raskeste (generaliserte) vei."""
        n = self.n_nodes
        key = self.A * n + self.B
        order = np.lexsort((cost, key))
        first = np.r_[True, key[order][1:] != key[order][:-1]]
        sel = order[first]
        g = csr_matrix((cost[sel], (self.A[sel], self.B[sel])), shape=(n, n))
        ivt_of = dict(zip(key[sel].tolist(), np.where(self.ivt_mask[sel], cost[sel], 0.0).tolist()))
        dist, pred = dijkstra(g, directed=True, indices=self.o_node, return_predecessors=True)
        Z = len(self.zone_ids)
        out = np.full((Z, Z), np.nan)
        for r in range(Z):
            d, pr = dist[r], pred[r]
            fin = np.where(np.isfinite(d))[0]
            acc = np.zeros(n)
            for x in fin[np.argsort(d[fin])].tolist():
                p = pr[x]
                if p >= 0:
                    acc[x] = acc[p] + ivt_of.get(int(p) * n + x, 0.0)
            out[r] = np.where(np.isfinite(d[self.d_node]), acc[self.d_node], np.nan)
        return out


def free_share(seg, free: np.ndarray, t0: np.ndarray) -> float:
    """Andel av segmentet (etter kjøretid i fri flyt) der bussen har eget felt."""
    seg = np.asarray(seg)
    tot = t0[seg].sum()
    return float(t0[seg][free[seg]].sum() / tot) if tot > 0 else 0.0


def _measured_times() -> dict:
    """(holdeplass a, b) -> (målt kjøretid i modelltimen, målt kveld). Tom uten sanntidsdata."""
    try:
        from data.sanntid import hour_times
        t = hour_times(config.period())
    except Exception as ex:  # noqa: BLE001
        log.warning("Ingen målte busstider: %s", ex)
        return {}
    t = t[(t.n_maalt >= 5) & (t.dager >= 2) & t.kveld.notna() & t.maalt.notna()]
    return {k: (float(r.maalt), float(r.kveld)) for k, r in zip(t.index, t.itertuples())}


def _boundary_point(inner: np.ndarray, outer: np.ndarray) -> np.ndarray:
    """Der linjen fra en holdeplass inne i området til en utenfor krysser grensen (UTM)."""
    w, s, e, n = config.bbox()
    corners = _utm([s, n], [w, e])
    x0, y0 = corners[0]
    x1, y1 = corners[1]
    lo, hi = 0.0, 1.0
    inside = lambda p: x0 <= p[0] <= x1 and y0 <= p[1] <= y1
    if not inside(inner):
        return inner
    for _ in range(30):
        mid = (lo + hi) / 2
        if inside(inner + mid * (outer - inner)):
            lo = mid
        else:
            hi = mid
    return inner + lo * (outer - inner)
