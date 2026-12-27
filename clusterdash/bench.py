"""Benchmark bench — PC-1 / PC-2 proof bench (Spec §7, §10).

Clustered plan vs. single-order baseline on the SAME orders and the
SAME per-order route origin (the pickup centroid of the group being
measured — for a baseline order, its own pickup point group is just
itself, i.e. the driver starts at that order's pickup area; for a
cluster, the shared centroid). Both sides model real inter-stop travel
through routing.py, so the comparison is apples-to-apples.

Honesty note: if clustering does not beat the baseline on EPH under
these stated assumptions, the bench reports that — numbers are never
tuned post-hoc. The spec target is >= +20% $/hr uplift (MVP target,
Architecture §2.3); the bench reports pass/fail against it plainly.
"""
from __future__ import annotations

from .config import ScoringConfig
from .engine import ClusterEngine, route_origin
from .models import Delivery
from .routing import single_order_route
from .scoring import cluster_duration_min


def _pct_change(new: float, old: float) -> float:
    return round((new - old) / old * 100.0, 2) if old else 0.0


def plan_metrics(groups: list, cfg: ScoringConfig) -> dict:
    """Aggregate earnings / miles / minutes over a set of order groups,
    each group driven as one route (a cluster, or a single order)."""
    total_earnings = 0
    total_miles = 0.0
    total_minutes = 0.0
    for orders, route in groups:
        total_earnings += sum(d.gross_earnings_cents for d in orders)
        total_miles += route.total_distance_miles
        total_minutes += cluster_duration_min(route, len(orders), cfg)
    hours = total_minutes / 60.0
    return {
        "orders": sum(len(o) for o, _ in groups),
        "routes": len(groups),
        "total_earnings_cents": total_earnings,
        "total_miles": round(total_miles, 2),
        "total_minutes": round(total_minutes, 2),
        "eph_cents": round(total_earnings / hours, 2) if hours else 0.0,
        "epm_cents": round(total_earnings / total_miles, 2) if total_miles else 0.0,
    }


def run_bench(orders: list[Delivery], engine: ClusterEngine, cfg: ScoringConfig,
              scenario: str) -> tuple[dict, list, list]:
    """Returns (report_dict, clusters, unclustered)."""
    clusters, unclustered = engine.form_clusters(orders)

    clustered_groups = [([*c.deliveries], c.route) for c in clusters]
    baseline_groups = []
    for c in clusters:
        for d in c.deliveries:
            origin = route_origin([d])
            baseline_groups.append(([d], single_order_route(
                d, origin, cfg.avg_speed_mph, cfg.service_minutes_per_stop)))

    clustered = plan_metrics(clustered_groups, cfg)
    baseline = plan_metrics(baseline_groups, cfg)
    # Gas savings vs baseline miles, at the configured operating-cost
    # rate (0 in v1 config -> reported as miles saved; see README).
    miles_saved = baseline["total_miles"] - clustered["total_miles"]

    # Supplementary FULL-PLAN metrics (v0.1): every order in the dataset
    # — clustered orders driven as clusters, unclustered orders driven
    # singly — vs. ALL orders driven singly. The v0.1 formation only
    # offers clusters that beat their members' single-order EPH, which
    # flatters the clustered-subset comparison by construction; the
    # full-plan numbers are the system-level check that the advantage
    # survives once the unclustered remainder is counted too.
    full_groups = list(clustered_groups)
    all_baseline_groups = list(baseline_groups)
    for d in unclustered:
        origin = route_origin([d])
        route = single_order_route(d, origin, cfg.avg_speed_mph,
                                   cfg.service_minutes_per_stop)
        full_groups.append(([d], route))
        all_baseline_groups.append(([d], route))
    full_plan = plan_metrics(full_groups, cfg)
    full_baseline = plan_metrics(all_baseline_groups, cfg)

    scores = [c.score for c in clusters]
    size_distribution: dict[str, int] = {}
    for c in clusters:
        k = str(len(c.deliveries))
        size_distribution[k] = size_distribution.get(k, 0) + 1
    report = {
        "scenario": scenario,
        "dataset": {
            "orders": len(orders),
            "order_ids_sample": [d.delivery_id for d in orders[:5]],
        },
        "cluster_quality": {
            "clusters_formed": len(clusters),
            "orders_clustered": clustered["orders"],
            "orders_clustered_pct": round(100.0 * clustered["orders"] / len(orders), 2) if orders else 0.0,
            "orders_unclustered": len(unclustered),
            "avg_stops_per_cluster": round(clustered["orders"] / len(clusters), 3) if clusters else 0.0,
            "size_distribution": dict(sorted(size_distribution.items())),
            "avg_mega_ping_score": round(sum(scores) / len(scores), 2) if scores else 0.0,
            "min_score": round(min(scores), 2) if scores else 0.0,
            "max_score": round(max(scores), 2) if scores else 0.0,
        },
        "full_plan_all_orders": full_plan,
        "full_plan_baseline_all_singles": full_baseline,
        "full_plan_deltas": {
            "route_distance_change_pct": _pct_change(full_plan["total_miles"], full_baseline["total_miles"]),
            "eph_change_pct": _pct_change(full_plan["eph_cents"], full_baseline["eph_cents"]),
            "epm_change_pct": _pct_change(full_plan["epm_cents"], full_baseline["epm_cents"]),
        },
        "formation_diagnostics": getattr(engine, "last_diagnostics", {}),
        "clustered_plan": clustered,
        "single_order_baseline_same_orders": baseline,
        "deltas": {
            "route_distance_change_pct": _pct_change(clustered["total_miles"], baseline["total_miles"]),
            "miles_saved": round(miles_saved, 2),
            "eph_change_pct": _pct_change(clustered["eph_cents"], baseline["eph_cents"]),
            "epm_change_pct": _pct_change(clustered["epm_cents"], baseline["epm_cents"]),
        },
        "spec_target_eph_uplift_pct": 20.0,
        "spec_target_met": _pct_change(clustered["eph_cents"], baseline["eph_cents"]) >= 20.0,
    }
    return report, clusters, unclustered
