"""Constraint enforcement + end-to-end behaviour of the engine."""
import pytest

from clusterdash.assignment import assignment_summary, assign_clusters_to_drivers
from clusterdash.bench import run_bench
from clusterdash.config import ScoringConfig
from clusterdash.engine import ClusterEngine, detour_miles, route_origin, time_window_feasible
from clusterdash.generator import generate_orders
from clusterdash.routing import respects_precedence, sequence_route
from clusterdash.spatial import GridBackend, get_backend


@pytest.fixture(scope="module")
def cfg():
    return ScoringConfig.load()


@pytest.fixture(scope="module")
def engine(cfg):
    # Grid backend keeps these tests independent of the optional h3 lib;
    # the interface is identical (spatial.py).
    return ClusterEngine(cfg, GridBackend())


@pytest.fixture(scope="module")
def gig_run(engine, cfg):
    orders = generate_orders(300, seed=42, mode="gig")
    report, clusters, unclustered = run_bench(orders, engine, cfg, scenario="test-gig")
    return orders, clusters, unclustered, report


def test_no_cluster_outside_stop_bounds(gig_run, cfg):
    _, clusters, _, _ = gig_run
    assert clusters, "expected at least one cluster from 300 seeded orders"
    for c in clusters:
        assert cfg.min_stops <= len(c.deliveries) <= cfg.max_stops


def test_clusters_are_disjoint(gig_run):
    _, clusters, _, _ = gig_run
    ids = [d.delivery_id for c in clusters for d in c.deliveries]
    assert len(ids) == len(set(ids))


def test_detour_cap_respected(gig_run, cfg):
    _, clusters, _, _ = gig_run
    for c in clusters:
        assert detour_miles(c.route, c.deliveries, route_origin(c.deliveries), cfg) \
            <= cfg.max_detour_miles + 1e-9


def test_time_windows_feasible(gig_run):
    _, clusters, _, _ = gig_run
    for c in clusters:
        assert time_window_feasible(c.deliveries, c.route)


def test_eph_floor_on_every_offered_cluster(gig_run, cfg):
    _, clusters, _, _ = gig_run
    for c in clusters:
        assert c.active_hour_rate_cents >= cfg.min_eph_cents
        assert c.score > 0


def test_route_precedence_pickup_before_dropoff(gig_run):
    _, clusters, _, _ = gig_run
    for c in clusters:
        assert respects_precedence(c.route.stops)


def test_inter_stop_travel_is_modelled(cfg):
    # Two orders whose pickups/dropoffs are far apart: the route must
    # include the leg BETWEEN the two orders, not just each order's own
    # pickup->dropoff leg (the spec §9.10 gap).
    from clusterdash.geo import haversine_miles
    orders = generate_orders(60, seed=11)[:2]
    origin = route_origin(orders)
    route = sequence_route(orders, origin, cfg.avg_speed_mph, cfg.service_minutes_per_stop)
    own_legs = sum(
        haversine_miles(d.pickup.lat, d.pickup.lng, d.dropoff.lat, d.dropoff.lng)
        for d in orders)
    assert route.total_distance_miles > own_legs  # origin + inter-stop legs add distance
    assert len(route.legs) == 4  # one leg per stop, from origin onwards


def test_oversize_group_rejected(engine):
    orders = generate_orders(10, seed=5)
    assert engine.evaluate(orders[:5]) is None  # 5 > max_stops=4
    assert engine.evaluate(orders[:1]) is None  # 1 < min_stops=2


def test_bench_report_shape(gig_run):
    _, _, _, report = gig_run
    q = report["cluster_quality"]
    assert q["clusters_formed"] > 0
    assert q["orders_clustered"] + q["orders_unclustered"] == 300
    assert "eph_change_pct" in report["deltas"]
    assert "route_distance_change_pct" in report["deltas"]
    assert report["single_order_baseline_same_orders"]["orders"] == q["orders_clustered"]


def test_fleet_mode_end_to_end(engine, cfg):
    orders = generate_orders(300, seed=42, mode="fleet")
    report, clusters, _ = run_bench(orders, engine, cfg, scenario="test-fleet")
    assert report["cluster_quality"]["clusters_formed"] > 0
    assignment = assign_clusters_to_drivers(clusters, 6)
    summary = assignment_summary(assignment)
    assigned = [c for cs in assignment.values() for c in cs]
    assert len(assigned) == len(clusters)  # every cluster assigned exactly once
    assert all(c.user_id for c in assigned)
    assert summary["n_drivers"] == 6


def test_spatial_backends_share_interface():
    for backend in (get_backend("grid"), get_backend("auto")):
        cell = backend.cell_for(39.7475, -104.9877)
        assert cell in backend.neighbors(cell)
        # Ring size is backend geometry, not interface: hexagons have 6
        # neighbours (7 with self), the square grid has 8 (9 with self).
        expected = 7 if backend.name == "h3" else 9
        assert len(backend.neighbors(cell)) == expected
        assert backend.distance_miles(cell, cell) == 0.0
        lat, lng = backend.cell_center(cell)
        assert abs(lat - 39.7475) < 0.01 and abs(lng + 104.9877) < 0.01
