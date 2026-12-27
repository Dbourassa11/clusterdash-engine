"""Synthetic Denver-metro order generator — seeded and deterministic.

Same seed -> byte-identical dataset (tested). Geography: demand is drawn
from a fixed set of named Denver-metro anchor points (downtown, Cherry
Creek, DIA corridor, etc.) with tight local scatter for restaurant /
merchant pickups, so realistic spatial clustering exists for the engine
to find; dropoffs scatter around their pickup with a distance profile
typical of food delivery (0.5-4.5 mi).

Time model (deliberate, and stated honestly): all orders belong to ONE
dispatch wave anchored at `wave_start` (default 2026-10-31 17:00 local-
naive). pickup_ready_at spreads across a 45-minute window; soft deadline
= ready + 45 min; hard deadline = ready + 75 min. This is the unit the
prototype bench measures — a peak dinner wave for a driver pool, which
is the shape the spec's Phase-0 task describes ("1000 synthetic orders
across Denver metro"). It is NOT a full-day simulation; see README
limitations.

Money: base pay / tip / boost all INTEGER CENTS, drawn from ranges
typical of the documented offer fields (spec §2.1).
"""
from __future__ import annotations

import math
import random
from datetime import datetime, timedelta

from .models import Delivery, Location, PLATFORMS

# (name, lat, lng, weight) — Denver metro demand anchors (approx. centres).
ANCHORS = [
    ("Downtown Denver", 39.7475, -104.9877, 18),
    ("LoDo / Union Station", 39.7525, -105.0000, 10),
    ("Cherry Creek", 39.7195, -104.9530, 9),
    ("Capitol Hill", 39.7285, -104.9825, 8),
    ("Highlands", 39.7620, -105.0380, 7),
    ("Washington Park", 39.6980, -104.9720, 6),
    ("Stapleton / Central Park", 39.7550, -104.8880, 6),
    ("University / DU", 39.6780, -104.9650, 5),
    ("Lakewood", 39.7050, -105.0830, 6),
    ("Aurora", 39.7080, -104.8120, 6),
    ("Arvada", 39.8020, -105.0870, 4),
    ("Englewood", 39.6460, -104.9880, 4),
    ("DIA corridor", 39.8300, -104.7600, 3),
    ("DTC / Greenwood Village", 39.6170, -104.8950, 5),
    ("Westminster", 39.8770, -105.0380, 3),
]

DENVER_CENTER = Location(39.7392, -104.9903, "Denver metro centre", "origin")

DEFAULT_WAVE_START = datetime(2026, 10, 31, 17, 0, 0)


def _scatter(rng: random.Random, lat: float, lng: float, sigma_deg: float) -> tuple[float, float]:
    return (lat + rng.gauss(0, sigma_deg), lng + rng.gauss(0, sigma_deg))


#: Fleet-mode platform tag: orders owned by one local fleet's own flow
#: (David's dual-track decision, 2026-10-31). Not a gig marketplace.
FLEET_PLATFORM = "fleet"


def generate_orders(n: int = 1000, seed: int = 42,
                    wave_start: datetime = DEFAULT_WAVE_START,
                    mode: str = "gig") -> list[Delivery]:
    """Generate `n` synthetic orders. Deterministic for a given seed.

    mode="gig"   — orders pooled across Grubhub/DoorDash/Uber Eats for a
                   single driver (the documented Mega-Ping scenario).
    mode="fleet" — orders owned by ONE local fleet (platform tag
                   "fleet"), to be split into balanced clusters across
                   multiple drivers. Same geography/time/money model;
                   only the order source differs — the engine core is
                   audience-neutral (dual-track design, README).
    """
    if mode not in ("gig", "fleet"):
        raise ValueError(f"unknown generator mode: {mode!r}")
    rng = random.Random(seed)
    weights = [a[3] for a in ANCHORS]
    orders: list[Delivery] = []
    for i in range(n):
        anchor = ANCHORS[rng.choices(range(len(ANCHORS)), weights=weights)[0]]
        plat = FLEET_PLATFORM if mode == "fleet" else rng.choice(PLATFORMS)
        p_lat, p_lng = _scatter(rng, anchor[1], anchor[2], 0.011)
        # Dropoff: random bearing, 0.5-4.5 mi from pickup.
        dist_mi = 0.5 + 4.0 * rng.random() ** 1.4
        bearing = rng.uniform(0, 2 * math.pi)
        d_lat = p_lat + (dist_mi / 69.0) * math.cos(bearing)
        d_lng = p_lng + (dist_mi / 53.0) * math.sin(bearing)
        ready = wave_start + timedelta(minutes=rng.uniform(0, 45))
        base = rng.randint(300, 750)                    # $3.00-$7.50
        tip = rng.randint(150, 700)                     # $1.50-$7.00
        boost = rng.choice([0, 0, 0, 50, 100, 150])     # promos/boosts
        density = min(100, max(5, int(anchor[3] * 4 + rng.uniform(-15, 25))))
        parking = min(100, max(5, int(density * 0.8 + rng.uniform(-10, 20))))
        oid = f"{'FLT' if mode == 'fleet' else plat[:2].upper()}-{1000 + i}"
        orders.append(Delivery(
            delivery_id=f"{'flt' if mode == 'fleet' else 'del'}-{i:04d}",
            platform=plat,
            platform_order_id=oid,
            pickup=Location(p_lat, p_lng, f"{anchor[0]} merchant {i % 37}", anchor[0]),
            dropoff=Location(d_lat, d_lng, f"Dropoff near {anchor[0]}", ""),
            payout_cents=base,
            tip_cents=tip,
            promo_cents=boost,
            pickup_ready_at=ready,
            soft_deadline_at=ready + timedelta(minutes=45),
            hard_deadline_at=ready + timedelta(minutes=75),
            pickup_minutes=rng.uniform(3.0, 7.0),
            delivery_minutes=rng.uniform(2.0, 5.0),
            parking_score=parking,
            walking_loop_meters=int(rng.uniform(50, 600)),
            prep_confidence=round(rng.uniform(0.6, 0.99), 3),
            on_time_probability=round(rng.uniform(0.65, 0.99), 3),
            zone_density_score=density,
            driver_fit_score=int(rng.uniform(30, 100)),
            bailout_cost_cents=int((base + tip) * 0.35),
        ))
    return orders
