"""Generator determinism + dual-track order sources."""
from clusterdash.generator import FLEET_PLATFORM, generate_orders
from clusterdash.models import PLATFORMS


def _fingerprint(orders):
    return [
        (d.delivery_id, d.platform, d.platform_order_id, d.pickup.lat, d.pickup.lng,
         d.dropoff.lat, d.dropoff.lng, d.payout_cents, d.tip_cents, d.promo_cents,
         d.pickup_ready_at.isoformat(), d.hard_deadline_at.isoformat())
        for d in orders
    ]


def test_determinism_same_seed():
    a = generate_orders(200, seed=42)
    b = generate_orders(200, seed=42)
    assert _fingerprint(a) == _fingerprint(b)


def test_different_seed_differs():
    a = generate_orders(50, seed=1)
    b = generate_orders(50, seed=2)
    assert _fingerprint(a) != _fingerprint(b)


def test_count_and_money_are_integer_cents():
    orders = generate_orders(1000, seed=42)
    assert len(orders) == 1000
    for d in orders:
        assert isinstance(d.payout_cents, int)
        assert isinstance(d.tip_cents, int)
        assert isinstance(d.promo_cents, int)
        assert d.gross_earnings_cents == d.payout_cents + d.tip_cents + d.promo_cents
        assert d.hard_deadline_at > d.pickup_ready_at


def test_gig_mode_platforms():
    orders = generate_orders(300, seed=7, mode="gig")
    assert {d.platform for d in orders} <= set(PLATFORMS)
    assert len({d.platform for d in orders}) == 3  # all three marketplaces appear


def test_fleet_mode_single_own_flow_source():
    orders = generate_orders(300, seed=7, mode="fleet")
    assert {d.platform for d in orders} == {FLEET_PLATFORM}
    assert all(d.platform_order_id.startswith("FLT-") for d in orders)


def test_fleet_mode_deterministic():
    assert _fingerprint(generate_orders(100, seed=9, mode="fleet")) == \
        _fingerprint(generate_orders(100, seed=9, mode="fleet"))


def test_denver_metro_bounds():
    for d in generate_orders(500, seed=3):
        for loc in (d.pickup, d.dropoff):
            assert 39.3 < loc.lat < 40.2
            assert -105.4 < loc.lng < -104.4
