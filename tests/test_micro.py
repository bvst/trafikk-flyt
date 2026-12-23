"""Delområde-uttrekket til SUMO (krever ikke SUMO installert)."""
import numpy as np

from micro.demand import _runs


def test_runs_split_path_into_inside_parts():
    inside = np.array([False, True, True, False, True, False])
    assert _runs([0, 1, 2, 3, 4, 5], inside) == [[1, 2], [4]]
    assert _runs([1, 2], inside) == [[1, 2]]
    assert _runs([0, 3, 5], inside) == []


def test_validate_summary_queue_time():
    import pandas as pd
    from micro.validate import summary
    t = pd.DataFrame({"busser_t": [10.0, 5.0], "maalt": [3.0, 2.0], "sumo": [2.0, 4.0], "kveld": [2.0, 2.0],
                      "sumo_fri": [1.5, 2.0]})
    t["avvik"] = t.sumo - t.maalt
    t["ko_maalt"], t["ko_sumo"] = t.maalt - t.kveld, t.sumo - t.sumo_fri
    t["ko_avvik"] = t.ko_sumo - t.ko_maalt
    s = summary(t)
    assert s["ko_maalt_bussmin_t"] == 10 and s["ko_sumo_bussmin_t"] == 15
    assert s["par_over_2min_for_mye_ko"] == 0 and s["snitt_abs_ko_avvik_min"] == round((5 + 10) / 15, 2)


def test_calibrate_step_slows_only_where_buses_are_slower():
    import pandas as pd
    from micro.calibrate import step
    t = pd.DataFrame({"a": ["A", "C"], "b": ["B", "D"], "fra": ["A", "C"], "til": ["B", "D"],
                      "sumo_fri": [1.0, 1.0], "sumo": [1.0, 1.2], "n_sumo": [3, 3],
                      "ko_maalt": [1.0, 0.3], "ko_sumo": [0.0, 0.2]})
    f, rows = step(t, {}, {("A", "B"): {"e1", "e2"}, ("C", "D"): {"e3"}})
    assert f == {"e1": 0.5, "e2": 0.5} and len(rows) == 1      # mål 2 min, SUMO 1 min -> halv fart
    t.loc[0, "sumo"] = 4.0                                       # for sakte: farten opp igjen, maks 1
    assert step(t, f, {("A", "B"): {"e1"}})[0]["e1"] == 1.0
