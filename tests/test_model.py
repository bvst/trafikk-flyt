"""Enhetstester for kjernen i modellen.  Kjør:  python -m pytest -q"""
import numpy as np
import pytest

from model.assignment import assign, bpr
from model.calibration import geh
from model.demand import gravity
from model.network import Network


def two_route_net(t0=(10.0, 15.0), cap=(1000.0, 1500.0)) -> Network:
    """To parallelle ruter fra node 0 til node 1. Sone 1 -> sone 2."""
    # veilenker: 0->1 (rute A), 0->1 (rute B); koblinger: 2->0, 0->3, 4->1, 1->5
    a = np.array([0, 0, 2, 0, 4, 1]); b = np.array([1, 1, 0, 3, 1, 5])
    return Network(
        n_nodes=6, a=a, b=b,
        t0=np.array([t0[0], t0[1], 0.01, 0.01, 0.01, 0.01]),
        cap=np.array([cap[0], cap[1], np.inf, np.inf, np.inf, np.inf]),
        length_m=np.ones(6), link_id=np.array([0, 1, -1, -1, -1, -1]),
        is_connector=np.array([False, False, True, True, True, True]),
        origin_node={1: 2, 2: 4}, dest_node={1: 3, 2: 5}, node_ids=np.array([0, 1]), zone_ids=[1, 2])


def test_bpr():
    assert bpr(10.0, 1000.0, 1000.0, 0.15, 4) == pytest.approx(11.5)
    assert bpr(10.0, 0.0, 1000.0, 0.15, 4) == pytest.approx(10.0)


def test_user_equilibrium_equal_times():
    net = two_route_net()
    od = np.array([[0.0, 3000.0], [0.0, 0.0]])
    res = assign(net, od)
    va, vb = res.volume[:2]
    assert va + vb == pytest.approx(3000.0, rel=1e-6)
    ta, tb = res.time[:2]
    assert ta == pytest.approx(tb, rel=2e-3)  # Wardrop: brukte ruter har lik reisetid


def test_all_on_fast_route_when_uncongested():
    net = two_route_net()
    res = assign(net, np.array([[0.0, 100.0], [0.0, 0.0]]))
    assert res.volume[0] == pytest.approx(100.0)
    assert res.volume[1] == pytest.approx(0.0, abs=1e-6)


def test_geh():
    assert geh(100, 100) == pytest.approx(0.0)
    assert geh(150, 100) == pytest.approx(np.sqrt(20))


def test_gravity_row_and_column_sums():
    rng = np.random.default_rng(1)
    cost = rng.uniform(2, 20, (6, 6))
    o = rng.uniform(50, 200, 6)
    d = o[::-1].copy() * o.sum() / o[::-1].sum()
    t = gravity(o, d, cost)
    assert np.allclose(t.sum(axis=1), o, rtol=1e-2)
    assert np.allclose(t.sum(axis=0), d, rtol=1e-2)
    assert np.all(np.diag(t) == 0)


def test_closing_a_route_moves_all_traffic():
    from scenarios.scenario import Change, Scenario, apply
    import geopandas as gpd
    from shapely.geometry import LineString
    net = two_route_net()
    links = gpd.GeoDataFrame({"link_id": [0, 1], "u": [0, 0], "v": [1, 1], "name": ["A", "B"], "ref": [None, None],
                              "river_crossing": [None, None], "road_class": ["primary"] * 2,
                              "free_flow_kmh": [50.0, 50.0], "speed_kmh": [50.0, 50.0], "lanes": [1.0, 2.0]},
                             geometry=[LineString([(0, 0), (1, 0)]), LineString([(0, 0), (1, 1)])], crs="EPSG:4326")
    scen = Scenario("test", changes=[Change(action="close", select={"name_contains": "A"}, both_directions=False)])
    net2, touched = apply(net, links, scen)
    assert touched["close"] == [0]
    res = assign(net2, np.array([[0.0, 500.0], [0.0, 0.0]]))
    assert res.volume[net2.link_id == 1][0] == pytest.approx(500.0)


def _links2():
    import geopandas as gpd
    from shapely.geometry import LineString
    return gpd.GeoDataFrame({"link_id": [0, 1], "u": [0, 0], "v": [1, 1], "name": ["A", "B"], "ref": [None, None],
                             "river_crossing": [None, None], "road_class": ["primary"] * 2,
                             "free_flow_kmh": [50.0, 50.0], "speed_kmh": [50.0, 50.0], "lanes": [1.0, 2.0]},
                            geometry=[LineString([(0, 0), (1, 0)]), LineString([(0, 0), (1, 1)])], crs="EPSG:4326")


def test_bus_preload_pushes_cars_away():
    """Busser er fast last i BPR: flere busser på rute A gir færre biler der."""
    net = two_route_net()
    od = np.array([[0.0, 2000.0], [0.0, 0.0]])
    v0 = assign(net, od).volume[0]
    net_b = net.copy_with(preload=np.array([300.0, 0, 0, 0, 0, 0]))
    v1 = assign(net_b, od).volume[0]
    assert v1 < v0 - 50


def test_bus_lane_take_lane():
    """Kollektivfelt som tar et felt: ett felt -> stengt for bil, to felt -> halv kapasitet."""
    from scenarios.scenario import Change, Scenario, apply
    net = two_route_net()
    scen = Scenario("k", changes=[Change(action="bus_lane", links=[0, 1], both_directions=False)])
    net2, touched = apply(net, _links2(), scen)
    assert 0 not in set(net2.link_id)                         # A (ett felt) stengt for bil
    assert net2.cap[net2.link_id == 1][0] == pytest.approx(750.0)
    scen = Scenario("k", changes=[Change(action="bus_lane", links=[0, 1], take_lane=False, both_directions=False)])
    net3, _ = apply(net, _links2(), scen)
    assert np.array_equal(net3.cap, net.cap)                  # nytt felt: bilene beholder kapasiteten


def test_mode_choice_pivot():
    """Inkrementell logit: uendrede tider gir dagens bilturer; bedre kollektiv gir færre bilturer."""
    from model.modechoice import calibrate
    car0 = np.array([[0.0, 100.0], [80.0, 0.0]])
    tcar = np.array([[0.0, 10.0], [12.0, 0.0]])
    gpt = np.array([[0.0, 30.0], [35.0, 0.0]])
    mc = calibrate(car0, tcar, gpt, gpt / 2, np.array(["intern", "intern"]))
    pt0 = mc.pt0()
    assert pt0.sum() / (pt0.sum() + car0.sum()) == pytest.approx(0.20, abs=0.01)
    car, pt = mc.split(tcar, gpt)
    assert np.allclose(car, car0)
    car2, pt2 = mc.split(tcar, gpt - 10)
    assert car2.sum() < car0.sum() and (car2 + pt2).sum() == pytest.approx((car0 + pt0).sum())
    car3, _ = mc.split(tcar, gpt, fare_factor=0.5)
    assert car3.sum() < car0.sum()


def test_select_direction_and_lanes():
    """direction velger bare lenker som går den veien; lanes filtrerer på antall felt."""
    import geopandas as gpd
    from shapely.geometry import LineString
    from scenarios.scenario import Change, select_links
    links = gpd.GeoDataFrame({
        "link_id": [0, 1, 2], "u": [1, 2, 3], "v": [2, 1, 4], "name": ["Gata", "Gata", "Annen"],
        "ref": [None, None, None], "lanes": [1.0, 1.0, 2.0], "road_class": ["secondary"] * 3,
        "river_crossing": [None] * 3,
        "geometry": [LineString([(0, 0), (1, 0)]), LineString([(1, 0), (0, 0)]), LineString([(0, 0), (0, 1)])]})
    east = Change(action="close", select={"name_contains": "Gata", "direction": "east"}, both_directions=False)
    assert select_links(links, east) == [0]
    west = Change(action="close", select={"name_contains": "Gata", "direction": "west"}, both_directions=False)
    assert select_links(links, west) == [1]
    assert select_links(links, Change(action="capacity", select={"lanes": 2}, factor=2)) == [2]


def test_sanntid_incident_and_median_of_days():
    import pandas as pd
    from data.sanntid import _median_of_days, incidents
    # Én dag med mange passeringer skal ikke styre: median per dag, så over dagene
    df = pd.DataFrame({"a": ["x"] * 6, "b": ["y"] * 6, "day": ["d1"] * 5 + ["d2"],
                       "run": [10, 10, 10, 10, 10, 2]})
    assert _median_of_days(df, "run").iloc[0] == 6
    # Halvtime med median forsinkelse over grensen markeres
    r = pd.DataFrame({"day": ["d1"] * 40, "slot": [960] * 20 + [990] * 20,
                      "late": [12.0] * 20 + [3.0] * 20})
    bad = incidents(r)
    assert list(bad.slot) == [960]


def test_sanntid_parse_sx_matches_area():
    from data.sanntid import parse_sx
    xml = b"""<Siri xmlns="http://www.siri.org.uk/siri"><ServiceDelivery><SituationExchangeDelivery><Situations>
    <PtSituationElement><CreationTime>2026-12-15T07:34:00+01:00</CreationTime>
      <SituationNumber>RUT:SituationNumber:1</SituationNumber>
      <Summary xml:lang="EN">Delayed</Summary><Summary xml:lang="NO">Forsinket</Summary>
      <Description xml:lang="NO">Dette skyldes mye trafikk og k\xc3\xb8.</Description>
      <Affects><VehicleJourneys><AffectedVehicleJourney><VehicleJourneyRef>J1</VehicleJourneyRef>
      </AffectedVehicleJourney></VehicleJourneys></Affects></PtSituationElement>
    <PtSituationElement><CreationTime>2026-12-15T07:00:00+01:00</CreationTime>
      <SituationNumber>RUT:SituationNumber:2</SituationNumber>
      <Affects><Networks><AffectedNetwork><AffectedLine><LineRef>RUT:Line:999</LineRef></AffectedLine>
      </AffectedNetwork></Networks></Affects></PtSituationElement>
    </Situations></SituationExchangeDelivery></ServiceDelivery></Siri>"""
    out = parse_sx(xml, lines={"RUT:Line:100"}, places=set(), quays=set(), journeys={"J1"})
    assert [m["id"] for m in out] == ["RUT:SituationNumber:1"]
    assert out[0]["summary"] == "Forsinket" and out[0]["journeys"] == ["J1"]


def test_free_share_of_segment():
    from model.transit import free_share
    t0 = np.array([1.0, 3.0, 2.0])
    free = np.array([False, True, False])
    assert free_share([0, 1], free, t0) == 0.75
    assert free_share([0, 2], free, t0) == 0.0
