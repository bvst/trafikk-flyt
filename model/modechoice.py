"""Valg mellom bil og kollektiv (trinn 2): inkrementell logit med tilbakekobling.

For OD-par der minst én ende er inne i modellområdet og kollektiv finnes:
  V_bil  = b * (biltid + parkering/tidsverdi)
  V_koll = K_gruppe + b * (generalisert kollektivtid + billettpris/tidsverdi)
  P_koll = 1 / (1 + exp(V_bil - V_koll))

Dagens bilturer (kalibrert mot tellinger) og dagens kollektivandel fra modellen gir
totalt antall motoriserte turer T = bil / (1 - P_koll). I et scenario regnes ny andel med
inkrementell logit (bare endringer i nytte teller), og bilturene blir T * (1 - P_koll).

Konstantene K (en for turer inne i området, en for turer inn/ut) kalibreres slik at
kollektivandelen blir lik målet i config/transit.yaml. Tidskoeffisienten b er en
antagelse; elastisitetene den gir (pris, tid om bord) skrives ut som kontroll.
Gjennomgangstrafikk (ekstern-ekstern) og par uten kollektivtilbud holdes fast.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

from data import config

log = logging.getLogger(__name__)
P_MAX = 0.8   # høyeste kollektivandel i et OD-par i dagens situasjon (unngår ekstreme T)


@dataclass
class ModeChoice:
    beta: float
    asc: np.ndarray          # konstant per OD-par (fra gruppen)
    mask: np.ndarray         # OD-par med valg
    group: np.ndarray        # 0 = inne i området, 1 = inn/ut
    p0: np.ndarray           # dagens kollektivandel per OD-par
    total: np.ndarray        # motoriserte turer (bil + kollektiv)
    car0: np.ndarray         # dagens bilturer
    tcar0: np.ndarray        # dagens biltid
    gpt0: np.ndarray         # dagens generaliserte kollektivtid
    vot: float               # kr per minutt
    base_fare: float
    info: dict

    def pt0(self) -> np.ndarray:
        return self.total - self.car0

    def split(self, tcar: np.ndarray, gpt: np.ndarray, fare_factor: float = 1.0,
              parking: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
        """Nye bilturer og kollektivturer (Z x Z) for nye tider og kostnader."""
        m = self.mask
        dvc = self.beta * (np.nan_to_num(tcar[m], nan=1e3) - self.tcar0[m])
        if parking is not None:
            dvc += self.beta * np.broadcast_to(parking[None, :], tcar.shape)[m] / self.vot
        g1 = gpt[m]
        dvp = self.beta * ((np.where(np.isfinite(g1), g1, 0) - self.gpt0[m])
                           + (fare_factor - 1) * self.base_fare / self.vot)
        p0 = self.p0[m]
        ep = p0 * np.exp(np.clip(dvp, -50, 50))
        ec = (1 - p0) * np.exp(np.clip(dvc, -50, 50))
        p1 = np.where(np.isfinite(g1), ep / (ep + ec), 0.0)
        car = self.car0.copy()
        pt = np.zeros_like(car)
        car[m] = self.total[m] * (1 - p1)
        pt[m] = self.total[m] * p1
        return car, pt


def _groups(kinds: np.ndarray) -> np.ndarray:
    intern = kinds == "intern"
    g = np.full((len(kinds),) * 2, -1)
    g[np.ix_(intern, intern)] = 0
    g[np.ix_(intern, ~intern)] = 1
    g[np.ix_(~intern, intern)] = 1
    return g


def calibrate(car0: np.ndarray, tcar0: np.ndarray, gpt0: np.ndarray, ivt0: np.ndarray,
              kinds: np.ndarray) -> ModeChoice:
    p = config.transit_params()["mode_choice"]
    grp = _groups(kinds)
    np.fill_diagonal(grp, -1)
    mask = (grp >= 0) & (car0 > 0) & np.isfinite(gpt0) & np.isfinite(tcar0)
    targets = p["target_pt_share"]
    if not isinstance(targets, dict):
        targets = {"intern": targets, "inn_ut": targets}
    tg = [targets["intern"], targets["inn_ut"]]
    vot = p["value_of_time_nok_per_h"] / 60

    def shares(beta, asc_g):
        asc = np.where(grp == 0, asc_g[0], asc_g[1])
        dv = asc + beta * (gpt0 - tcar0)          # V_koll - V_bil
        p0 = np.clip(1 / (1 + np.exp(-np.where(mask, dv, -50))), 0, P_MAX)
        tot = np.where(mask, car0 / (1 - p0), car0)
        return p0, tot

    def solve_asc(beta):
        asc_g = np.zeros(2)
        for g in (0, 1):
            lo, hi = -15.0, 15.0
            mg = mask & (grp == g)
            for _ in range(60):
                mid = (lo + hi) / 2
                a = asc_g.copy(); a[g] = mid
                p0, tot = shares(beta, a)
                share = (tot[mg] - car0[mg]).sum() / tot[mg].sum()
                if share < tg[g]:
                    lo = mid
                else:
                    hi = mid
            asc_g[g] = (lo + hi) / 2
        return asc_g

    def elasticity(beta):
        asc_g = solve_asc(beta)
        p0, tot = shares(beta, asc_g)
        pt = (tot - car0)[mask]
        e = (pt * (1 - p0[mask]) * beta * np.nan_to_num(ivt0[mask])).sum() / pt.sum()
        return e, asc_g

    beta = float(p["beta_per_min"])
    e, asc_g = elasticity(beta)
    p0, tot = shares(beta, asc_g)
    pt = (tot - car0)[mask]
    w = pt * (1 - p0[mask]) * beta
    e_fare = float((w * p["base_fare_nok"] / vot).sum() / pt.sum())
    e_gen = float((w * gpt0[mask]).sum() / pt.sum())
    info = {
        "beta_per_min": round(beta, 4), "konstant_intern": round(float(asc_g[0]), 3),
        "konstant_inn_ut": round(float(asc_g[1]), 3),
        "elastisitet_tid_om_bord": round(float(e), 3),
        "elastisitet_billettpris": round(e_fare, 3),
        "elastisitet_generalisert_tid": round(e_gen, 3),
        "par_med_valg": int(mask.sum()),
        "bilturer_med_valg": round(float(car0[mask].sum())),
        "kollektivturer": round(float((tot - car0)[mask].sum())),
        "kollektivandel_intern": round(float(((tot - car0)[mask & (grp == 0)]).sum() / tot[mask & (grp == 0)].sum()), 3),
        "kollektivandel_inn_ut": round(float(((tot - car0)[mask & (grp == 1)]).sum() / tot[mask & (grp == 1)].sum()), 3),
        "bilturer_uten_valg": round(float(car0[~mask].sum())),
    }
    log.info("Reisemiddelvalg kalibrert: b=%.4f/min, K=%.2f/%.2f, elastisitet tid om bord %.2f, pris %.2f, "
             "%d kollektivturer", beta, asc_g[0], asc_g[1], e, e_fare, info["kollektivturer"])
    return ModeChoice(beta=beta, asc=np.where(grp == 0, asc_g[0], asc_g[1]), mask=mask, group=grp, p0=p0,
                      total=tot, car0=car0, tcar0=tcar0, gpt0=gpt0, vot=vot,
                      base_fare=p["base_fare_nok"], info=info)
