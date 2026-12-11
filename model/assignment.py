"""Statisk brukerlikevekt (Wardrop) med Frank-Wolfe og BPR-funksjon.

  t(v) = t0 * (1 + alpha * ((v + b)/c)^beta),  alpha=0.15, beta=4  (config/model.yaml)

der b er fast last (busser i pcu) som ikke velger rute.

All-or-nothing-lasting gjøres per opprinnelse med Dijkstra (scipy) og
akkumulering av strøm baklengs langs korteste-vei-treet.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra

from data import config
from .network import Network

log = logging.getLogger(__name__)


def bpr(t0, v, cap, alpha, beta):
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.where(np.isfinite(cap), v / cap, 0.0)
    return t0 * (1 + alpha * r**beta)


def _bpr_integral(t0, v, cap, alpha, beta):
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.where(np.isfinite(cap), v / cap, 0.0)
    return t0 * v * (1 + alpha / (beta + 1) * r**beta)


@dataclass
class AssignmentResult:
    volume: np.ndarray
    time: np.ndarray
    iterations: int
    gap: float
    od_time: np.ndarray       # reisetid (min) mellom soner ved likevekt
    gaps: list


class _Loader:
    def __init__(self, net: Network, od: np.ndarray):
        self.net = net
        self.od = od
        self.zones = net.zone_ids
        self.onodes = np.array([net.origin_node[z] for z in self.zones])
        self.dnodes = np.array([net.dest_node[z] for z in self.zones])
        self.active = np.where(od.sum(axis=1) > 0)[0]
        n = net.n_nodes
        self.key = net.a * n + net.b

    def aon(self, cost: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """All-or-nothing: returnerer (lenkevolum, OD-reisetider)."""
        net, n = self.net, self.net.n_nodes
        # Velg billigste lenke per (a,b)-par (parallelle lenker)
        order = np.lexsort((cost, self.key))
        first = np.r_[True, self.key[order][1:] != self.key[order][:-1]]
        sel = order[first]
        g = csr_matrix((cost[sel], (net.a[sel], net.b[sel])), shape=(n, n))
        pair_link = dict(zip(self.key[sel].tolist(), sel.tolist()))

        dist, pred = dijkstra(g, directed=True, indices=self.onodes[self.active], return_predecessors=True)
        vol = np.zeros(len(cost))
        odt = np.full(self.od.shape, np.nan)
        for row, oi in enumerate(self.active):
            d = dist[row]
            odt[oi] = d[self.dnodes]
            demand = self.od[oi]
            nodeflow = np.zeros(n)
            nodeflow[self.dnodes] += demand
            fin = np.where(np.isfinite(d))[0]
            nodes_ = fin[np.argsort(-d[fin])]
            pl = pred[row]
            for x in nodes_.tolist():
                f = nodeflow[x]
                p = pl[x]
                if p < 0 or f == 0:
                    continue
                vol[pair_link[p * n + x]] += f
                nodeflow[p] += f
        return vol, odt


def path_groups(net: Network, cost: np.ndarray, link_group: dict[int, int], n_groups: int,
                zone_ids: list | None = None) -> np.ndarray:
    """Hvilke lenkegrupper (tellepunkter) korteste vei for hvert OD-par passerer.

    Returnerer bool-array (n_groups, Z, Z). Brukes i OD-kalibreringen.
    """
    loader = _Loader(net, np.ones((len(net.zone_ids),) * 2))
    n = net.n_nodes
    order = np.lexsort((cost, loader.key))
    first = np.r_[True, loader.key[order][1:] != loader.key[order][:-1]]
    sel = order[first]
    g = csr_matrix((cost[sel], (net.a[sel], net.b[sel])), shape=(n, n))
    pair_bits = {}
    for li in sel.tolist():
        k = int(loader.key[li])
        pair_bits[k] = 1 << link_group[li] if li in link_group else 0
    dist, pred = dijkstra(g, directed=True, indices=loader.onodes, return_predecessors=True)
    Z = len(net.zone_ids)
    out = np.zeros((n_groups, Z, Z), bool)
    for oi in range(Z):
        d, pr = dist[oi], pred[oi]
        fin = np.where(np.isfinite(d))[0]
        mask = {}
        for x in fin[np.argsort(d[fin])].tolist():
            p = pr[x]
            mask[x] = 0 if p < 0 else mask.get(p, 0) | pair_bits.get(p * n + x, 0)
        for dj, dn in enumerate(loader.dnodes.tolist()):
            m = mask.get(dn, 0)
            gi = 0
            while m:
                if m & 1:
                    out[gi, oi, dj] = True
                m >>= 1
                gi += 1
    return out


def assign(net: Network, od: np.ndarray, warm_start: np.ndarray | None = None) -> AssignmentResult:
    """warm_start: lenkevolumer fra en tidligere løsning med SAMME OD-matrise og samme
    lenker. Med endret OD er de ugyldige (ikke en mulig strøm), og svaret blir feil."""
    p = config.model_params()["assignment"]
    al, be = p["bpr_alpha"], p["bpr_beta"]
    loader = _Loader(net, od)
    t_start = time.time()
    pre = net.pre()

    if warm_start is None:
        x, _ = loader.aon(net.t0)
    else:
        x = warm_start.copy()
    gaps = []
    gap = np.inf
    it = 0
    for it in range(1, p["max_iterations"] + 1):
        t = bpr(net.t0, x + pre, net.cap, al, be)
        y, odt = loader.aon(t)
        tx = float(t @ x)
        gap = (tx - float(t @ y)) / tx if tx > 0 else 0.0
        gaps.append(gap)
        if gap < p["relative_gap"]:
            break
        # Linjesøk (bisection) på den deriverte av Beckmann-objektet
        d = y - x
        lo, hi = 0.0, 1.0
        for _ in range(25):
            mid = (lo + hi) / 2
            if float(bpr(net.t0, x + mid * d + pre, net.cap, al, be) @ d) > 0:
                hi = mid
            else:
                lo = mid
        x = x + (lo + hi) / 2 * d
        if it % 10 == 0:
            log.info("FW iter %d: relativ gap %.2e (%.0f s)", it, gap, time.time() - t_start)
    t = bpr(net.t0, x + pre, net.cap, al, be)
    _, odt = loader.aon(t)
    log.info("Likevekt: %d iterasjoner, relativ gap %.2e, %.0f s", it, gap, time.time() - t_start)
    return AssignmentResult(volume=x, time=t, iterations=it, gap=gap, od_time=odt, gaps=gaps)
