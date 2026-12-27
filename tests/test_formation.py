"""v0.1 formation behaviour: growth, size-first selection, merge pass,
and the EPH-advantage offerability rule (config/formation_v1.json).

The crafted scenarios use co-located pickups with long, same-direction
dropoff legs — the geometry where clustering genuinely pays per hour:
singles each drive a ~3.5-4 mi leg alone, while a chained cluster
drives the shared trunk once. Short-leg scenarios are the opposite
case and must NOT be offered under the v0.1 rule.
"""
from datetime import datetime, timedelta

import pytest

from clusterdash.bench import run_bench
from clusterdash.config import FormationConfig, ScoringConfig
from clusterdash.engine import ClusterEngine
from clusterdash.generator import generate_orders
from clusterdash.models import Delivery, Location
from clusterdash.spatial import GridBackend

T0 = datetime(2026, 10, 31, 17, 0, 0)
MI_LNG = 0.01883  # ~1 mile of longitude at lat 39.75


def _order(idx: int, pickup_lat: float, pickup_lng: float, leg_miles: float,
           earnings_cents: int = 1200) -> Delivery:
    return Delivery(
        delivery_id=f"t-{idx:03d}",
        platform="grubhub",
        platform_order_id=f"T-{idx}",
        pickup=Location(pickup_lat, pickup_lng, f"merchant {idx}", "test"),
        dropoff=Location(pickup_lat, pickup_lng + leg_miles * MI_LNG,
                         f"dropoff {idx}", ""),
        payout_cents=earnings_cents,
        pickup_ready_at=T0,
        soft_deadline_at=T0 + timedelta(minutes=45),
        hard_deadline_at=T0 + timedelta(minutes=75),
    )


def aligned_orders(n: int = 4, base_lat: float = 39.7500,
                   base_lng: float = -104.9900, start_idx: int = 0) -> list[Delivery]:
    """n orders: pickups within ~0.2 mi, dropoffs 3.5-4.1 mi east in a line."""
    return [
        _order(start_idx + i, base_lat + i * 0.001, base_lng + i * 0.001,
               3.5 + 0.2 * i)
        for i in range(n)
    ]


@pytest.fixture()
def cfg():
    return ScoringConfig.load()


@pytest.fixture()
def engine(cfg):
    return ClusterEngine(cfg, GridBackend())


def test_formation_config_is_versioned_and_separate_from_scoring(cfg):
    fc = FormationConfig.load()
    assert fc.version == "1.0.0"
    assert fc.formation_version == "v0.1"
    assert len(fc.sha256) == 64
    assert fc.min_eph_advantage_ratio == 1.0
    assert fc.selection_priority == "size_then_score"
    # Scoring (ASSET 11) untouched by the formation iteration.
    assert cfg.version == "1.0.0"
    assert cfg.w_eph == 0.40 and cfg.w_epm == 0.25


def test_growth_produces_large_cluster_when_feasible(engine):
    orders = aligned_orders(4)
    grown = engine.grow_cluster(orders[0], orders[1:])
    assert grown is not None
    assert len(grown.deliveries) >= 3
    assert engine.is_offerable(grown)


def test_engine_forms_3_4_stop_clusters_when_feasible(engine):
    orders = aligned_orders(4)
    clusters, unclustered = engine.form_clusters(orders)
    assert clusters, "expected the aligned orders to be offered as a cluster"
    assert max(len(c.deliveries) for c in clusters) == 4
    assert not unclustered
    # Every offered cluster must beat its own orders driven singly.
    for c in clusters:
        assert c.active_hour_rate_cents >= engine.singles_eph_cents(c.deliveries)


def test_offerability_rule_blocks_cluster_that_beats_floor_but_not_singles(engine):
    # Short own legs (0.6 mi): singles are already very efficient per
    # hour, so bundling (which adds overhead minutes) loses on EPH —
    # even though the pair clears the $20/hr scoring floor easily.
    orders = [_order(0, 39.7500, -104.9900, 0.6, earnings_cents=900),
              _order(1, 39.7501, -104.9899, 0.6, earnings_cents=900)]
    raw = engine.evaluate(orders)
    assert raw is not None                       # feasible + scored (v0 layer)
    assert raw.active_hour_rate_cents >= 2000    # above the ASSET 11 floor
    assert not engine.is_offerable(raw)          # but worse than singles
    clusters, unclustered = engine.form_clusters(orders)
    assert clusters == []
    assert len(unclustered) == 2


def test_merge_pass_merges_two_pairs_into_a_quad(engine):
    a = aligned_orders(2, start_idx=0)
    b = aligned_orders(2, base_lng=-104.9900 + MI_LNG, start_idx=2)  # ~1 mi east
    ca, cb = engine.evaluate(a), engine.evaluate(b)
    assert ca is not None and cb is not None
    merged, applied = engine._merge_pass([ca, cb])
    assert applied == 1
    assert len(merged) == 1
    assert len(merged[0].deliveries) == 4
    assert engine.is_offerable(merged[0])


def test_merge_pass_respects_max_stops(engine):
    a = aligned_orders(3, start_idx=0)
    b = aligned_orders(3, base_lng=-104.9900 + MI_LNG, start_idx=3)
    ca, cb = engine.evaluate(a), engine.evaluate(b)
    assert ca is not None and cb is not None
    merged, applied = engine._merge_pass([ca, cb])  # 3 + 3 = 6 > max_stops 4
    assert applied == 0
    assert len(merged) == 2


def test_bench_reports_size_distribution_and_full_plan(engine, cfg):
    orders = (aligned_orders(4)
              + aligned_orders(4, base_lat=39.6500, base_lng=-104.9000, start_idx=10))
    report, clusters, _ = run_bench(orders, engine, cfg, scenario="test-formation")
    q = report["cluster_quality"]
    assert sum(q["size_distribution"].values()) == q["clusters_formed"]
    assert q["size_distribution"].get("4", 0) >= 1
    assert report["full_plan_all_orders"]["orders"] == 8
    assert report["full_plan_baseline_all_singles"]["orders"] == 8
    assert "eph_change_pct" in report["full_plan_deltas"]
    dg = report["formation_diagnostics"]
    assert dg["candidates_feasible_total"] > 0
    assert "by_size" in dg


def test_formation_is_deterministic(engine):
    orders = generate_orders(120, seed=7, mode="gig")
    first, _ = engine.form_clusters(orders)
    second, _ = engine.form_clusters(orders)
    assert [tuple(sorted(c.delivery_ids)) for c in first] == \
           [tuple(sorted(c.delivery_ids)) for c in second]
