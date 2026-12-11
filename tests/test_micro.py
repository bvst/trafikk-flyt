"""Delområde-uttrekket til SUMO (krever ikke SUMO installert)."""
import numpy as np

from micro.demand import _runs


def test_runs_split_path_into_inside_parts():
    inside = np.array([False, True, True, False, True, False])
    assert _runs([0, 1, 2, 3, 4, 5], inside) == [[1, 2], [4]]
    assert _runs([1, 2], inside) == [[1, 2]]
    assert _runs([0, 3, 5], inside) == []
