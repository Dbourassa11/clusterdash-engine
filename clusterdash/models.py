"""Data model — mirrors SPEC-SYNTHESIS.md §3 (reconciled Architecture model).

All money is INTEGER CENTS everywhere (conflict C1 resolved in favour of
integer cents, per Blueprint/Architecture recommendation).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

PLATFORMS = ("grubhub", "doordash", "ubereats")

DELIVERY_STATUSES = (
    "available", "claimed", "in_transit", "completed", "expired", "canceled",
)
CLUSTER_STATUSES = (
    "offered", "accepted", "active", "completed", "abandoned", "expired",
)
SUBSCRIPTION_STATUSES = (
    "active", "inactive", "trialing", "past_due", "canceled",
)
TRANSACTION_TYPES = ("subscription", "cluster_fee", "refund")
TRANSACTION_STATUSES = ("pending", "completed", "failed", "refunded")
VEHICLE_TYPES = ("car", "bike", "scooter", "ebike", "walk")


@dataclass(frozen=True)
class Location:
    lat: float
    lng: float
    address: str = ""
    place_name: str = ""


@dataclass
class User:
    """Spec §3.1 `users` (drivers). Prototype scope: fields the engine uses."""
    user_id: str
    name: str = ""
    email: str = ""
    phone: str = ""
    subscription_status: str = "inactive"
    stripe_customer_id: Optional[str] = None
    vehicle_type: str = "car"
    home_zone_lat: Optional[float] = None
    home_zone_lng: Optional[float] = None
    preferences: dict = field(default_factory=dict)


@dataclass
class Delivery:
    """Spec §3.2 `deliveries` (raw platform offers) + §2.1 enrichment fields.

    Money fields are integer cents: payout_cents / tip_cents / promo_cents.
    estimated pickup/delivery minutes come from the Consumer RawOrder shape.
    """
    delivery_id: str
    platform: str                       # one of PLATFORMS
    platform_order_id: str              # dedup key with platform
    pickup: Location
    dropoff: Location
    payout_cents: int                   # base pay
    tip_cents: int = 0
    promo_cents: int = 0                # boosts / promos
    pickup_ready_at: Optional[datetime] = None
    soft_deadline_at: Optional[datetime] = None
    hard_deadline_at: Optional[datetime] = None
    pickup_minutes: float = 5.0         # est. time at pickup (handoff etc.)
    delivery_minutes: float = 3.0       # est. time at dropoff (handoff etc.)
    status: str = "available"
    # Enrichment fields (Spec §2.1 / §3.2)
    parking_score: int = 50             # 0-100, higher = harder to park
    walking_loop_meters: int = 0
    prep_confidence: float = 0.9        # 0-1
    on_time_probability: float = 0.9    # 0-1
    zone_density_score: int = 50        # 0-100
    driver_fit_score: int = 50          # 0-100
    bailout_cost_cents: int = 0
    incentive_multiplier: float = 1.0

    @property
    def gross_earnings_cents(self) -> int:
        """Net earnings per spec profit model: base + tips + promos.

        Fees/risk are undefined in the source docs (spec §9 open question 3);
        v0 applies no fee/risk deduction and says so in the README.
        """
        return self.payout_cents + self.tip_cents + self.promo_cents


@dataclass
class RouteLeg:
    from_label: str
    to_label: str
    distance_miles: float
    duration_min: float


@dataclass
class Route:
    """An ordered sequence of stops with REAL inter-stop travel modelled.

    stops is a list of (kind, delivery) where kind is 'pickup' or 'dropoff'.
    total_distance_miles / total_duration_min include every leg between
    successive stops, starting from the route origin — this fixes the
    spec §9.10 gap (the docs' estimator summed pickup->dropoff legs only
    and ignored inter-stop travel).
    """
    stops: list                         # list[tuple[str, Delivery]]
    legs: list                          # list[RouteLeg], len == len(stops)
    total_distance_miles: float
    total_duration_min: float           # travel time + service time

    @property
    def stop_labels(self) -> list:
        return [f"{kind}:{d.platform_order_id}" for kind, d in self.stops]


@dataclass
class Cluster:
    """Spec §3.3 `clusters` (formed bundles)."""
    cluster_id: str
    deliveries: list                    # list[Delivery], 2..max_stops members
    route: Optional[Route] = None
    user_id: Optional[str] = None
    rank: int = 0
    score: float = 0.0                  # Mega-Ping score 0-100
    total_earnings_cents: int = 0
    active_hour_rate_cents: int = 0     # EPH, integer cents/hr
    earnings_per_mile_cents: float = 0.0
    gas_savings_cents: int = 0
    time_estimated_min: float = 0.0
    parking_base: Optional[dict] = None
    bailout_trigger: str = ""
    status: str = "offered"
    grid_cell: str = ""                 # spatial bin the cluster was seeded from
    config_version: str = ""
    config_hash: str = ""

    @property
    def delivery_ids(self) -> list:
        return [d.delivery_id for d in self.deliveries]

    @property
    def platforms(self) -> set:
        return {d.platform for d in self.deliveries}

    def to_card(self) -> dict:
        """Cluster-card payload shape (Spec §2.1 outputs / Blueprint §9)."""
        pickups, dropoffs = [], []
        if self.route is not None:
            for kind, d in self.route.stops:
                (pickups if kind == "pickup" else dropoffs).append(d.platform_order_id)
        return {
            "cluster_id": self.cluster_id,
            "driver_id": self.user_id,
            "rank": self.rank,
            "mega_ping_score": round(self.score, 2),
            "total_earnings_cents": self.total_earnings_cents,
            "estimated_duration_min": round(self.time_estimated_min, 1),
            "active_hour_rate_cents": self.active_hour_rate_cents,
            "pickup_sequence": pickups,
            "dropoff_sequence": dropoffs,
            "parking_base": self.parking_base,
            "bailout_trigger": self.bailout_trigger,
            "status": self.status,
            "scoring_config_version": self.config_version,
            "scoring_config_hash": self.config_hash,
        }


@dataclass
class Transaction:
    """Spec §3.4 `transactions` (Stripe charges). Modelled, not executed —
    the prototype makes no payments (charter gate)."""
    transaction_id: str
    user_id: str
    type: str                           # TRANSACTION_TYPES
    amount_cents: int
    cluster_id: Optional[str] = None    # NULL for subscriptions
    stripe_charge_id: Optional[str] = None
    status: str = "pending"
