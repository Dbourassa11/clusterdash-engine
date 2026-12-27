"""Mega-Ping scoring — SPEC §2.1 / ASSET 11, implemented exactly.

    eph_component  = min(EPH_cents / eph_cap_cents, 1.0)          (cap $60/hr)
    epm_component  = min(EPM_cents / epm_cap_cents, 1.0)          (cap $3/mi)
    dist_component = max(0, 1 - route_miles / max_detour_miles)
    stop_component = 1.0 if min_stops <= stops <= max_stops else 0.6
    diversity      = distinct platforms / platform_count_for_diversity
    score = 100 * (0.40*eph + 0.25*epm + 0.20*dist + 0.10*stop + 0.05*div)

HARD FLOOR: if cluster EPH < min_earnings_per_hour_cents (default $20/hr),
the score is 0 — no exceptions. Weights/caps/floors come from the
versioned ScoringConfig, never from literals in this module.

Duration model (spec §2.1 profit model, Consumer implementation, with
the §9.10 fix): route travel+service time from the real inter-stop
route, plus `overhead_minutes_per_additional_order` for each order
beyond the first (the spec's "+3 min per additional order").
"""
from __future__ import annotations

from dataclasses import dataclass

from .config import ScoringConfig
from .models import Route


@dataclass
class ScoreBreakdown:
    score: float
    eph_cents: int
    epm_cents: float
    route_miles: float
    duration_min: float
    total_earnings_cents: int
    eph_component: float
    epm_component: float
    distance_component: float
    stop_count_component: float
    diversity_component: float
    below_floor: bool


def cluster_duration_min(route: Route, n_orders: int, cfg: ScoringConfig) -> float:
    return route.total_duration_min + cfg.overhead_minutes_per_additional_order * max(n_orders - 1, 0)


def score_cluster(total_earnings_cents: int, route: Route, n_orders: int,
                  n_platforms: int, cfg: ScoringConfig) -> ScoreBreakdown:
    duration = cluster_duration_min(route, n_orders, cfg)
    miles = route.total_distance_miles
    eph_cents = int(round(total_earnings_cents / (duration / 60.0))) if duration > 0 else 0
    epm_cents = (total_earnings_cents / miles) if miles > 0 else 0.0

    below_floor = eph_cents < cfg.min_eph_cents
    eph_c = min(eph_cents / cfg.eph_cap_cents, 1.0)
    epm_c = min(epm_cents / cfg.epm_cap_cents, 1.0)
    dist_c = max(0.0, 1.0 - miles / cfg.max_detour_miles)
    in_range = cfg.min_stops <= n_orders <= cfg.max_stops
    stop_c = cfg.stop_score_in_range if in_range else cfg.stop_score_out_of_range
    div_c = n_platforms / cfg.platform_count_for_diversity

    if below_floor:
        composite = 0.0
    else:
        composite = (
            cfg.w_eph * eph_c
            + cfg.w_epm * epm_c
            + cfg.w_distance * dist_c
            + cfg.w_stop_count * stop_c
            + cfg.w_platform_diversity * div_c
        )
    return ScoreBreakdown(
        score=round(100.0 * composite, 4),
        eph_cents=eph_cents,
        epm_cents=epm_cents,
        route_miles=miles,
        duration_min=duration,
        total_earnings_cents=total_earnings_cents,
        eph_component=eph_c,
        epm_component=epm_c,
        distance_component=dist_c,
        stop_count_component=stop_c,
        diversity_component=div_c,
        below_floor=below_floor,
    )
