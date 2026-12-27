"""Route sequencing — nearest-neighbour + 2-opt over REAL inter-stop travel.

Solver choice (v0): deterministic nearest-neighbour construction with
2-opt improvement, stdlib only. The market research (§3.2) names Google
OR-Tools as the production solver; OR-Tools is installed in the dev venv
but is intentionally NOT required by the core — at 2-4 orders per cluster
(<= 8 stops, precedence-constrained) NN+2-opt is effectively optimal and
keeps the prototype dependency-free and byte-for-byte reproducible.
The function signature `sequence_route(...)` is the seam where an
OR-Tools VRPTW sequencer drops in later without engine changes.

Precedence is a hard rule: an order's pickup always precedes its own
dropoff. Every candidate order produced by NN or by a 2-opt move is
checked with `respects_precedence` — infeasible sequences are rejected,
never repaired silently.

Distances/times model EVERY leg between successive stops, starting from
the route origin, using haversine distance at a constant assumed speed
(config), plus per-stop service time. This fixes the spec §9.10 gap:
the original docs' estimator summed per-order pickup->dropoff legs only.
"""
from __future__ import annotations

from .geo import haversine_miles, travel_minutes
from .models import Delivery, Location, Route, RouteLeg


def _stop_point(kind: str, d: Delivery) -> Location:
    return d.pickup if kind == "pickup" else d.dropoff


def respects_precedence(stops: list) -> bool:
    seen_pickups = set()
    for kind, d in stops:
        if kind == "pickup":
            seen_pickups.add(d.delivery_id)
        elif d.delivery_id not in seen_pickups:
            return False
    return True


def build_route(stops: list, origin: Location, avg_speed_mph: float,
                service_minutes_per_stop: float) -> Route:
    """Materialise a stop sequence into legs + totals (inter-stop travel)."""
    legs: list[RouteLeg] = []
    total_miles = 0.0
    cur, cur_label = origin, "origin"
    for kind, d in stops:
        pt = _stop_point(kind, d)
        miles = haversine_miles(cur.lat, cur.lng, pt.lat, pt.lng)
        legs.append(RouteLeg(
            from_label=cur_label,
            to_label=f"{kind}:{d.platform_order_id}",
            distance_miles=miles,
            duration_min=travel_minutes(miles, avg_speed_mph),
        ))
        total_miles += miles
        cur, cur_label = pt, legs[-1].to_label
    travel_min = sum(leg.duration_min for leg in legs)
    service_min = service_minutes_per_stop * len(stops)
    return Route(
        stops=list(stops),
        legs=legs,
        total_distance_miles=total_miles,
        total_duration_min=travel_min + service_min,
    )


def _all_stops(deliveries: list) -> list:
    stops = []
    for d in deliveries:
        stops.append(("pickup", d))
        stops.append(("dropoff", d))
    return stops


def sequence_route(deliveries: list, origin: Location, avg_speed_mph: float,
                   service_minutes_per_stop: float) -> Route:
    """Nearest-neighbour + precedence-safe 2-opt. Returns the best Route."""
    remaining = _all_stops(deliveries)
    picked: set = set()
    sequence: list = []
    cur = origin
    while remaining:
        best, best_miles = None, None
        for stop in remaining:
            kind, d = stop
            if kind == "dropoff" and d.delivery_id not in picked:
                continue  # precedence: pickup first
            pt = _stop_point(kind, d)
            miles = haversine_miles(cur.lat, cur.lng, pt.lat, pt.lng)
            if best_miles is None or miles < best_miles:
                best, best_miles = stop, miles
        sequence.append(best)
        if best[0] == "pickup":
            picked.add(best[1].delivery_id)
        remaining.remove(best)
        cur = _stop_point(*best)

    def total_miles(stops: list) -> float:
        return build_route(stops, origin, avg_speed_mph,
                           service_minutes_per_stop).total_distance_miles

    # 2-opt on stop order (segment reversals), precedence-checked.
    improved = True
    while improved:
        improved = False
        current = total_miles(sequence)
        n = len(sequence)
        for i in range(n - 1):
            for j in range(i + 1, n):
                candidate = sequence[:i] + sequence[i:j + 1][::-1] + sequence[j + 1:]
                if not respects_precedence(candidate):
                    continue
                if total_miles(candidate) < current - 1e-9:
                    sequence, current = candidate, total_miles(candidate)
                    improved = True
                    break
            if improved:
                break

    return build_route(sequence, origin, avg_speed_mph, service_minutes_per_stop)


def single_order_route(delivery: Delivery, origin: Location, avg_speed_mph: float,
                       service_minutes_per_stop: float) -> Route:
    """Baseline route for one order driven alone from the same origin."""
    stops = [("pickup", delivery), ("dropoff", delivery)]
    return build_route(stops, origin, avg_speed_mph, service_minutes_per_stop)
