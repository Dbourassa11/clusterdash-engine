"""Scorer edge cases: floor, caps, components — against the shipped
versioned config (ASSET 11 v1.0.0), never against re-typed literals."""
import pytest

from clusterdash.config import ScoringConfig
from clusterdash.models import Route


@pytest.fixture(scope="module")
def cfg():
    return ScoringConfig.load()


def _route(miles: float, duration_min: float) -> Route:
    return Route(stops=[], legs=[], total_distance_miles=miles,
                 total_duration_min=duration_min)


def test_config_is_the_asset11_spec(cfg):
    assert cfg.version == "1.0.0"
    assert cfg.w_eph == 0.40 and cfg.w_epm == 0.25 and cfg.w_distance == 0.20
    assert cfg.w_stop_count == 0.10 and cfg.w_platform_diversity == 0.05
    assert cfg.eph_cap_cents == 6000 and cfg.epm_cap_cents == 300
    assert cfg.min_eph_cents == 2000
    assert cfg.min_stops == 2 and cfg.max_stops == 4 and cfg.max_detour_miles == 8.0
    assert len(cfg.sha256) == 64


def test_below_floor_scores_zero(cfg):
    from clusterdash.scoring import score_cluster
    # $10 of earnings over ~1 hour of route time => EPH ~$10/hr < $20 floor.
    sb = score_cluster(1000, _route(5.0, 57.0), n_orders=2, n_platforms=1, cfg=cfg)
    assert sb.below_floor
    assert sb.score == 0.0


def test_exactly_at_floor_is_not_below(cfg):
    from clusterdash.scoring import score_cluster
    # Duration 57 + 3 min overhead (2 orders) = 60 min => EPH exactly 2000c.
    sb = score_cluster(2000, _route(5.0, 57.0), n_orders=2, n_platforms=1, cfg=cfg)
    assert sb.eph_cents == 2000
    assert not sb.below_floor
    assert sb.score > 0


def test_eph_and_epm_caps_applied(cfg):
    from clusterdash.scoring import score_cluster
    # Enormous earnings: EPH and EPM both far above caps -> components 1.0.
    sb = score_cluster(1_000_000, _route(1.0, 10.0), n_orders=2, n_platforms=3, cfg=cfg)
    assert sb.eph_component == 1.0
    assert sb.epm_component == 1.0
    # distance component: 1 - 1/8 = 0.875; stops 1.0; diversity 1.0
    expected = 100 * (0.40 + 0.25 + 0.20 * 0.875 + 0.10 + 0.05)
    assert sb.score == pytest.approx(expected)


def test_distance_component_floors_at_zero(cfg):
    from clusterdash.scoring import score_cluster
    sb = score_cluster(6000, _route(40.0, 60.0), n_orders=2, n_platforms=1, cfg=cfg)
    assert sb.distance_component == 0.0


def test_stop_count_out_of_range_component(cfg):
    from clusterdash.scoring import score_cluster
    sb = score_cluster(6000, _route(4.0, 60.0), n_orders=5, n_platforms=1, cfg=cfg)
    assert sb.stop_count_component == 0.6


def test_diversity_component(cfg):
    from clusterdash.scoring import score_cluster
    sb = score_cluster(6000, _route(4.0, 60.0), n_orders=3, n_platforms=2, cfg=cfg)
    assert sb.diversity_component == pytest.approx(2 / 3)
