"""Etterspørsel til SUMO fra makromodellen (delområde-uttrekk) + busser fra rutetabellen.

  python -m micro.demand            (TRAFIKK_PERIODE=ettermiddag for ettermiddagsrushet)

Biler
  Likevekten i makromodellen (Frank-Wolfe) er en vektet blanding av korteste-vei-trær,
  ett per iterasjon. Her kjøres den samme likevekten på nytt med kalibrert OD, men vi
  tar vare på trærne og vektene. Hver OD-reise følger dermed de samme rutene som i
  makromodellen, og lenkevolumene blir de samme. Delen av ruten som ligger i
  SUMO-området blir en tur i SUMO:
    - start: på grensen (inngangsport) eller i en sone inne i området
    - slutt: på grensen (utgangsport) eller i en sone inne i området
  Ruten inne i området velger SUMO selv (dynamisk likevekt, se micro/run.py).
  Turene spres jevnt (Poisson) over oppvarming + timen + nedkjøring.

Busser
  Bussmønstrene (data/gtfs.py) med holdeplasser i området. Hver buss starter der ruten
  kommer inn i området, stopper ved holdeplassene (20 s, ANTAGELSE) og kjører ut.
  Avganger per time fra rutetabellen, jevnt fordelt.

Resultat: cache/micro/{trips,buses}{periode}.rou.xml
"""
from __future__ import annotations

import json
import logging
import math
from collections import defaultdict

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra
from shapely.geometry import LineString, Point, box

from data import config
from .common import area, net_dir, params

log = logging.getLogger(__name__)


# --------------------------------------------------------------------- makrolikevekt med trær
def _equilibrium_trees(net, od):
    """Frank-Wolfe som i model/assignment.py, men returnerer [(vekt, pred, pair_link)]."""
    from model.assignment import _Loader, bpr
    p = config.model_params()["assignment"]
    al, be = p["bpr_alpha"], p["bpr_beta"]
    ld = _Loader(net, od)
    n = net.n_nodes
    pre = net.pre()

    def tree(cost):
        order = np.lexsort((cost, ld.key))
        first = np.r_[True, ld.key[order][1:] != ld.key[order][:-1]]
        sel = order[first]
        g = csr_matrix((cost[sel], (net.a[sel], net.b[sel])), shape=(n, n))
        _, pred = dijkstra(g, directed=True, indices=ld.onodes[ld.active], return_predecessors=True)
        return pred.astype(np.int32), dict(zip(ld.key[sel].tolist(), sel.tolist()))

    trees = [tree(net.t0)]
    w = [1.0]
    x, _ = ld.aon(net.t0)
    for it in range(1, p["max_iterations"] + 1):
        t = bpr(net.t0, x + pre, net.cap, al, be)
        y, _ = ld.aon(t)
        tx = float(t @ x)
        gap = (tx - float(t @ y)) / tx if tx > 0 else 0.0
        if gap < p["relative_gap"]:
            break
        d = y - x
        lo, hi = 0.0, 1.0
        for _ in range(25):
            mid = (lo + hi) / 2
            if float(bpr(net.t0, x + mid * d + pre, net.cap, al, be) @ d) > 0:
                hi = mid
            else:
                lo = mid
        lam = (lo + hi) / 2
        x = x + lam * d
        w = [wi * (1 - lam) for wi in w] + [lam]
        trees.append(tree(t))
    log.info("Makrolikevekt: %d trær (gap %.1e)", len(trees), gap)
    return [(wi, pr, pl) for wi, (pr, pl) in zip(w, trees) if wi > 1e-4], ld, x


# --------------------------------------------------------------------- kobling makrolenke -> SUMO-kant
class EdgeMapper:
    def __init__(self, sumo_net, links):
        import pyproj
        self.net = sumo_net
        self.links = links
        w, s, e, n = area()
        self.box = box(w, s, e, n)
        self.cache = {}
        self.geo = links.geometry.to_numpy()
        tr = pyproj.Transformer.from_crs("EPSG:4326", "EPSG:32632", always_xy=True)
        self._utm = tr.transform

    def _xy(self, lon, lat):
        return self.net.convertLonLat2XY(lon, lat)

    @staticmethod
    def _heading(p, q):
        return math.atan2(q[1] - p[1], q[0] - p[0])

    def _link_heading_at(self, li, pt):
        g = self.geo[li]
        c = list(g.coords)
        d = g.project(pt)
        acc = 0.0
        for a, b in zip(c, c[1:]):
            seg = LineString([a, b]).length
            if acc + seg >= d - 1e-12:
                break
            acc += seg
        a, b = self._xy(*a), self._xy(*b)
        return self._heading(a, b)

    def _edge_heading_at(self, edge, xy):
        shp = edge.getShape()
        best, h = 1e18, 0.0
        for a, b in zip(shp, shp[1:]):
            dist = Point(xy).distance(LineString([a, b]))
            if dist < best:
                best, h = dist, self._heading(a, b)
        return best, h

    def point(self, li, where):
        """where: 'start' | 'end' (sonens kobling) | 'in' | 'out' (grensepunkt)."""
        g = self.geo[li]
        if where == "start":
            return Point(g.coords[0])
        if where == "end":
            return Point(g.coords[-1])
        cut = g.intersection(self.box.exterior)
        if cut.is_empty:
            return Point(g.coords[-1] if where == "in" else g.coords[0])
        pts = [cut] if cut.geom_type == "Point" else list(getattr(cut, "geoms", [cut]))
        pts = [p if p.geom_type == "Point" else p.centroid for p in pts]
        pos = [g.project(p) for p in pts]
        return pts[int(np.argmin(pos))] if where == "in" else pts[int(np.argmax(pos))]

    def edge(self, li, where):
        key = (li, where)
        if key in self.cache:
            return self.cache[key]
        pt = self.point(li, where)
        h_link = self._link_heading_at(li, pt)
        xy = self._xy(pt.x, pt.y)
        best = None
        for r in (60, 150, 300):
            cands = self.net.getNeighboringEdges(xy[0], xy[1], r)
            for e, _ in cands:
                if not e.allows("passenger") or e.getFunction() == "internal":
                    continue
                dist, h = self._edge_heading_at(e, xy)
                cosd = math.cos(h - h_link)
                if cosd < 0.3:
                    continue
                score = dist + 40 * (1 - cosd)
                if where == "in" and e.getFromNode().getIncoming() and \
                        any(i.getFromNode() != e.getToNode() for i in e.getFromNode().getIncoming()):
                    score += 40
                if where == "out" and e.getToNode().getOutgoing() and \
                        any(o.getToNode() != e.getFromNode() for o in e.getToNode().getOutgoing()):
                    score += 40
                if e.getLength() < 15 and where in ("start", "end"):
                    score += 20
                if best is None or score < best[0]:
                    best = (score, e.getID())
            if best:
                break
        self.cache[key] = best[1] if best else None
        return self.cache[key]


def _runs(road_links, inside_link):
    """Sammenhengende deler av ruten med lenker som berører området."""
    runs, cur = [], []
    for li in road_links:
        if inside_link[li]:
            cur.append(li)
        elif cur:
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    return runs


def car_demand(sumo_net):
    from model.run_base import prepare
    links, nodes, zones, net = prepare()
    bdir = config.output_dir() / "base"
    od = np.load(bdir / "od_calibrated.npy")
    if not np.array_equal(np.load(bdir / "zone_ids.npy"), np.array(net.zone_ids)):
        raise SystemExit("Sonene har endret seg siden kalibreringen – kjør python -m model.calibration")
    trees, ld, x = _equilibrium_trees(net, od)

    w, s, e, n = area()
    inside_node = ((nodes.x >= w) & (nodes.x <= e) & (nodes.y >= s) & (nodes.y <= n)).to_numpy()
    L = len(links)
    n_road = len(nodes)
    in_u = np.zeros(len(net.a), bool)
    in_v = np.zeros(len(net.a), bool)
    road = np.arange(len(net.a)) < L
    in_u[road] = inside_node[net.a[:L]]
    in_v[road] = inside_node[net.b[:L]]
    inside_link = in_u | in_v
    nn = net.n_nodes

    mapper = EdgeMapper(sumo_net, links)
    flows = defaultdict(float)
    lost = 0.0
    total_in = 0.0
    Z = len(net.zone_ids)
    for wgt, pred, pair_link in trees:
        for row, oi in enumerate(ld.active.tolist()):
            pr = pred[row]
            onode = ld.onodes[oi]
            for dj in range(Z):
                q = od[oi, dj] * wgt
                if q < 1e-4:
                    continue
                path = []
                xnode = int(ld.dnodes[dj])
                while xnode != onode:
                    p = int(pr[xnode])
                    if p < 0:
                        path = None
                        break
                    path.append(pair_link[p * nn + xnode])
                    xnode = p
                if not path:
                    continue
                path.reverse()
                rl = [li for li in path if li < L]
                for run in _runs(rl, inside_link):
                    f, g = run[0], run[-1]
                    a = mapper.edge(f, "start" if in_u[f] else "in")
                    b = mapper.edge(g, "end" if in_v[g] else "out")
                    total_in += q
                    if a is None or b is None or (a == b and len(run) < 2):
                        lost += q
                        continue
                    kind = ("z" if in_u[f] else "g") + ("z" if in_v[g] else "g")
                    flows[(a, b, kind)] += q
    log.info("Bilturer i området: %.0f per time (%.0f mistet ved kobling til SUMO)", total_in, lost)
    return flows, links, nodes, net, x


# --------------------------------------------------------------------- busser
def bus_demand(sumo_net, links, nodes, net):
    from model.transit import load_bus_routes
    patterns, segs = load_bus_routes(net, links, nodes)
    w, s, e, n = area()
    inside_node = ((nodes.x >= w) & (nodes.x <= e) & (nodes.y >= s) & (nodes.y <= n)).to_numpy()
    L = len(links)
    in_u = inside_node[net.a[:L]]
    in_v = inside_node[net.b[:L]]
    inside_link = in_u | in_v
    mapper = EdgeMapper(sumo_net, links)
    S = patterns["stops"]
    out = []
    for q, sg in zip(patterns["patterns"], segs):
        if q["mode"] != "bus" or not sg or q["trips_h"] <= 0:
            continue
        # Hele ruten som lenkerekke; holdeplass k ligger mellom segment k-1 og k
        route, stop_at = [], {}
        for k, seg in enumerate(sg):
            if seg is None:
                continue
            if seg:
                stop_at.setdefault(len(route), q["stops"][k])
            route += seg
        if sg and sg[-1]:
            stop_at.setdefault(len(route) - 1, q["stops"][-1])
        runs = _runs(route, inside_link)
        if not runs:
            continue
        run = max(runs, key=len)
        i0 = route.index(run[0])
        f, g = run[0], run[-1]
        a = mapper.edge(f, "start" if in_u[f] else "in")
        b = mapper.edge(g, "end" if in_v[g] else "out")
        if a is None or b is None:
            continue
        stops = []
        for pos in range(i0, i0 + len(run)):
            if pos in stop_at:
                sid = stop_at[pos]
                st = S[sid]
                if not (w <= st["lon"] <= e and s <= st["lat"] <= n):
                    continue
                li = route[pos]
                xy = sumo_net.convertLonLat2XY(st["lon"], st["lat"])
                lane = _stop_lane(sumo_net, xy, mapper, li)
                if lane:
                    stops.append((sid, st["name"], *lane))
        out.append({"id": f"{q['line']}_{q['id']}", "line": q["line"], "name": q.get("long_name", ""),
                    "trips_h": q["trips_h"], "from": a, "to": b, "stops": stops})
    log.info("Bussmønstre i området: %d, %.0f busser per time", len(out), sum(b["trips_h"] for b in out))
    return out


def _stop_lane(sumo_net, xy, mapper, li):
    """Høyre felt på kanten nærmest holdeplassen, i bussens kjøreretning."""
    pt = Point(sumo_net.convertXY2LonLat(*xy))
    h_link = mapper._link_heading_at(li, mapper.geo[li].interpolate(mapper.geo[li].project(pt)))
    best = None
    for e, _ in sumo_net.getNeighboringEdges(xy[0], xy[1], 60):
        if not e.allows("bus") or e.getLength() < 20:
            continue
        dist, h = mapper._edge_heading_at(e, xy)
        if math.cos(h - h_link) < 0.5:
            continue
        if best is None or dist < best[0]:
            best = (dist, e)
    if not best:
        return None
    e = best[1]
    lane = next((ln for ln in e.getLanes() if ln.allows("bus")), e.getLanes()[0])
    import sumolib.geomhelper as gh
    pos = gh.polygonOffsetWithMinimumDistanceToPoint(xy, lane.getShape())
    end = min(max(pos + 10, 15.0), lane.getLength() - 0.5)
    return lane.getID(), round(end, 1)


# --------------------------------------------------------------------- skriv ruter
CAR_VTYPE = """    <vType id="car" vClass="passenger" sigma="0.5" tau="1.0" speedDev="0.1"/>
"""
BUS_VTYPE = """    <vType id="bus" vClass="bus" length="12" minGap="2.5" accel="1.2" decel="4" maxSpeed="22" guiShape="bus" color="1,0,0"/>
"""


def write(flows, buses, seed=None):
    sp = params()["simulation"]
    rng = np.random.default_rng(sp["seed"] if seed is None else seed)
    T = sp["warmup_s"] + sp["hour_s"] + sp["cooldown_s"]
    suf = config.period_suffix()
    trips = []
    for (a, b, kind), q in flows.items():
        k = rng.poisson(q * T / 3600)
        for t in rng.uniform(0, T, k):
            trips.append((float(t), a, b, kind))
    trips.sort()
    f = net_dir() / f"trips{suf}.rou.xml"
    with open(f, "w", encoding="utf-8") as fh:
        fh.write("<routes>\n" + CAR_VTYPE)
        for i, (t, a, b, kind) in enumerate(trips):
            dp = "random_free" if kind[0] == "z" else "base"
            ap = "random" if kind[1] == "z" else "max"
            fh.write(f'    <trip id="c{i}" type="car" depart="{t:.1f}" from="{a}" to="{b}" '
                     f'departLane="best" departSpeed="max" departPos="{dp}" arrivalPos="{ap}"/>\n')
        fh.write("</routes>\n")
    fb = net_dir() / f"buses{suf}.rou.xml"
    dwell = params()["buses"]["dwell_s"]
    with open(fb, "w", encoding="utf-8") as fh:
        fh.write("<routes>\n" + BUS_VTYPE)
        offs = [float(rng.uniform(0, 3600 / b["trips_h"])) for b in buses]
        for off, b in sorted(zip(offs, buses), key=lambda t: t[0]):   # SUMO krever sortert starttid
            period = 3600 / b["trips_h"]
            fh.write(f'    <flow id="bus{b["id"]}" type="bus" begin="{off:.0f}" end="{T}" '
                     f'period="{period:.0f}" from="{b["from"]}" to="{b["to"]}" departLane="best" departSpeed="max">\n')
            for sid, name, lane, end in b["stops"]:
                fh.write(f'        <stop lane="{lane}" endPos="{end}" duration="{dwell}"/>\n')
            fh.write("    </flow>\n")
        fh.write("</routes>\n")
    meta = {"bilturer": len(trips), "biler_per_time": round(sum(flows.values())),
            "bussmonstre": len(buses), "busser_per_time": round(sum(b["trips_h"] for b in buses)),
            "busser": [{k: v for k, v in b.items() if k != "stops"} | {"holdeplasser": [s[1] for s in b["stops"]]}
                       for b in buses]}
    (net_dir() / f"demand{suf}.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False))
    log.info("Skrev %d bilturer (%s) og %d bussmønstre (%s)", len(trips), f.name, len(buses), fb.name)
    return f, fb


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    import sumolib
    sn = sumolib.net.readNet(str(net_dir() / "lillestrom.net.xml"))
    flows, links, nodes, net, _ = car_demand(sn)
    buses = bus_demand(sn, links, nodes, net)
    write(flows, buses)


if __name__ == "__main__":
    main()
