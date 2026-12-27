"""Multi-driver assignment — the fleet-track view of clustered output.

The engine core is audience-neutral: it forms feasible, scored clusters
from any order pool. What differs by track is what happens next:

  * gig track   — ranked clusters are offered to ONE driver as Mega-Ping
                  cards (rank order is the assignment).
  * fleet track — the fleet owns the whole order batch, so the formed
                  clusters are distributed across N drivers, balanced by
                  estimated active time (greedy longest-first onto the
                  least-loaded driver).

This module implements the fleet view. It mutates each cluster's
`user_id` to the assigned driver and returns the assignment mapping.
"""
from __future__ import annotations

from .models import Cluster


def assign_clusters_to_drivers(clusters: list[Cluster], n_drivers: int,
                               driver_prefix: str = "driver") -> dict[str, list[Cluster]]:
    """Balance clusters across `n_drivers` by estimated duration.

    Greedy: longest cluster first, each onto the currently least-loaded
    driver (ties -> lowest driver index). Deterministic.
    """
    if n_drivers < 1:
        raise ValueError("n_drivers must be >= 1")
    drivers = {f"{driver_prefix}-{k + 1:02d}": [] for k in range(n_drivers)}
    loads = {d: 0.0 for d in drivers}
    for c in sorted(clusters, key=lambda c: (-c.time_estimated_min, c.cluster_id)):
        target = min(loads, key=lambda d: (loads[d], d))
        c.user_id = target
        drivers[target].append(c)
        loads[target] += c.time_estimated_min
    return drivers


def assignment_summary(assignment: dict[str, list[Cluster]]) -> dict:
    per_driver = {}
    for driver, clusters in assignment.items():
        per_driver[driver] = {
            "clusters": len(clusters),
            "stops": sum(len(c.deliveries) for c in clusters),
            "estimated_minutes": round(sum(c.time_estimated_min for c in clusters), 1),
            "earnings_cents": sum(c.total_earnings_cents for c in clusters),
        }
    minutes = [v["estimated_minutes"] for v in per_driver.values()] or [0.0]
    return {
        "drivers": per_driver,
        "n_drivers": len(per_driver),
        "busiest_minutes": max(minutes),
        "lightest_minutes": min(minutes),
        "imbalance_minutes": round(max(minutes) - min(minutes), 1),
    }
