"""Etterspørsel: turproduksjon og dobbelt-begrenset gravitasjonsmodell.

  O_i = a_pop * bosatte_i + a_emp * sysselsatte_i         (interne soner)
  D_j = b_pop * bosatte_j + b_emp * sysselsatte_j
  O/D for eksterne soner = antatt volum inn/ut (config), erstattes i steg 3.
  T_ij = A_i O_i B_j D_j exp(-beta * c_ij),  c_ij = fri-flyt-tid (min)

Interne turer (i = j) tas ikke med i fordelingen; de går i hovedsak på
lokalveier inne i sonen.
"""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd

from data import config

log = logging.getLogger(__name__)


def trip_ends(zones: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    tg = config.model_params()["trip_generation"]
    o = tg["origins"]["population"] * zones["pop"] + tg["origins"]["employment"] * zones["emp"]
    d = tg["destinations"]["population"] * zones["pop"] + tg["destinations"]["employment"] * zones["emp"]
    ext = zones["kind"] == "ekstern"
    o = o.where(~ext, zones["volume_vph"]).fillna(0).to_numpy(float).copy()
    d = d.where(~ext, zones["volume_vph"]).fillna(0).to_numpy(float).copy()
    # Balanser: destinasjonene skaleres slik at sum D = sum O
    d_int = d[~ext.to_numpy()]
    need = o.sum() - d[ext.to_numpy()].sum()
    d[~ext.to_numpy()] = d_int * need / d_int.sum()
    return o, d


def gravity(o: np.ndarray, d: np.ndarray, cost: np.ndarray) -> np.ndarray:
    p = config.model_params()["distribution"]
    f = np.exp(-p["beta_per_min"] * np.nan_to_num(cost, nan=1e6))
    np.fill_diagonal(f, 0.0)
    a, b = np.ones_like(o), np.ones_like(d)
    for it in range(p["furness_iterations"]):
        a = np.divide(1.0, f @ (b * d), out=np.zeros_like(o), where=(f @ (b * d)) > 0)
        b = np.divide(1.0, f.T @ (a * o), out=np.zeros_like(d), where=(f.T @ (a * o)) > 0)
        t = (a * o)[:, None] * (b * d)[None, :] * f
        err = np.abs(t.sum(axis=1) - o).sum() / o.sum()
        if err < p["furness_tolerance"]:
            break
    log.info("Gravitasjonsmodell: %d Furness-iterasjoner, avvik %.4f, %.0f turer", it + 1, err, t.sum())
    return t
