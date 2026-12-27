"""Cluster-formation engine.

Pipeline (Spec §2.1 / §10): spatial binning (pickup points) -> candidate
generation inside each bin + its neighbour bins -> hard-constraint filter
-> sequencing (real inter-stop travel) -> Mega-Ping scoring (ASSET 11
config weights; EPH floor is a hard zero) -> formation (v0.1, below).

HARD constraints — enforced structurally, not scored around:
  * 2 <= stops (orders) per cluster <= max_stops (scoring config, 4)
  * route distance ("detour") <= max_detour_miles (scoring config, 8.0)
  * time-window feasibility: simulating the routed stop times, every
    pickup happens at/after its ready time (waiting is allowed and
    counts toward active time) and every dropoff at/before its hard
    deadline
  * cluster EPH >= driver floor, else score = 0 and the candidate is
    never offered (scoring.hard floor)

FORMATION (v0.1 — parameters in config/formation_v1.json, versioned;
the ASSET 11 scoring formula itself is UNCHANGED):

The v0 formation was: enumerate all feasible candidates, sort by score
descending, greedily pick disjoint clusters. The v0.1 diagnosis (bench
report, "Formation diagnosis") measured why that stalls at pairs: the
ASSET 11 score is structurally size-averse (stop-count component is
flat 1.0 for 2-4 stops; distance component falls as routes lengthen;
EPH dilutes as orders are added), so in 97,077 of 97,147 feasible
3-4 stop candidates on the seed-42 gig dataset, a pair inside the
candidate scored HIGHER than the candidate itself — score-first greedy
selection therefore consumed the orders into pairs first (v0 result:
414 pairs, 7 triples, 0 quads on gig; 93 pairs on fleet) even though
feasible triples/quads were abundant (29,674 / 67,473 on gig).

v0.1 formation, in order:
  1. Enumerate candidates exactly as v0 (same pools, same sizes).
  2. Greedy GROWTH candidates: from each seed order, repeatedly add
     the feasible addition that maximises the resulting cluster EPH,
     while the result stays offerable (step 3's rule) and size < 4.
  3. OFFERABILITY (acceptance rule): a candidate is offerable only if
     its EPH beats driving its member orders singly — cluster EPH >=
     min_eph_advantage_ratio x aggregate single-order EPH of members
     (single-order EPH computed exactly as the bench baseline: each
     order driven alone from its own pickup origin, same duration
     model). This encodes the product's stated objective — maximise
     $/active-hour — as an acceptance rule rather than a hope.
  4. SELECTION: greedy disjoint pick over offerable candidates,
     larger clusters first (size, then score), so pairs can no longer
     lock orders before 3-4 stop clusters are considered.
  5. MERGE pass: repeatedly merge two selected clusters (combined
     size <= 4, pickup centroids within the configured distance) when
     the merged cluster is feasible and offerable.
  6. AUGMENTATION pass: repeatedly add the best still-unclustered
     order to a selected cluster when the augmented cluster is
     feasible and offerable.

Every evaluation in a run goes through one cache keyed by member set,
and the engine records per-size diagnostics (combos seen, rejection
reasons, feasible, EPH-advantage pass) in `last_diagnostics`.

The route origin for every candidate is the centroid of its member
pickups (a driver already in the area — the only origin assumption that
keeps the clustered-vs-baseline bench apples-to-apples; the baseline
uses the exact same origin per order).
"""
from __future__ import annotations

import itertools
from collections import Counter
from datetime import timedelta

from .config import FormationConfig, ScoringConfig
from .geo import haversine_miles
from .models import Cluster, Delivery, Location, Route
from .routing import sequence_route, single_order_route
from .scoring import cluster_duration_min, score_cluster


def route_origin(deliveries: list[Delivery]) -> Location:
    lat = sum(d.pickup.lat for d in deliveries) / len(deliveries)
    lng = sum(d.pickup.lng for d in deliveries) / len(deliveries)
    return Location(lat, lng, "pickup centroid", "origin")


def time_window_feasible(deliveries: list[Delivery], route: Route) -> bool:
    """Simulate the route clock; True iff no hard deadline is missed.

    The clock starts at the earliest pickup_ready_at among members.
    Travel legs use the route's real per-leg durations; service time is
    spread evenly across stops (route totals already include it).
    """
    if route is None or not deliveries:
        return False
    start = min(d.pickup_ready_at for d in deliveries)
    n_stops = len(route.stops)
    service_per_stop = 0.0
    travel_total = sum(leg.duration_min for leg in route.legs)
    if n_stops:
        service_total = route.total_duration_min - travel_total
        service_per_stop = service_total / n_stops
    clock = start
    for (kind, d), leg in zip(route.stops, route.legs):
        clock = clock + timedelta(minutes=leg.duration_min)
        if kind == "pickup":
            if clock < d.pickup_ready_at:
                clock = d.pickup_ready_at  # waiting for the order to be ready
        else:  # dropoff
            if clock > d.hard_deadline_at:
                return False
        clock = clock + timedelta(minutes=service_per_stop)
    return True


def detour_miles(route: Route, deliveries: list[Delivery], origin: Location,
                 cfg: ScoringConfig) -> float:
    """Route miles beyond the direct single-order legs from the origin.

    This is the quantity the max-detour constraint applies to: how much
    extra driving the bundling itself adds, vs. driving each order's own
    pickup->dropoff leg straight from the same origin.
    """
    direct = 0.0
    for d in deliveries:
        direct += haversine_miles(origin.lat, origin.lng, d.pickup.lat, d.pickup.lng)
        direct += haversine_miles(d.pickup.lat, d.pickup.lng, d.dropoff.lat, d.dropoff.lng)
    return route.total_distance_miles - direct


class ClusterEngine:
    def __init__(self, cfg: ScoringConfig, spatial_backend,
                 formation: FormationConfig | None = None):
        self.cfg = cfg
        self.spatial = spatial_backend
        self.formation = formation if formation is not None else FormationConfig.load()
        self.last_diagnostics: dict = {}
        # Per-run state (initialised in form_clusters).
        self._cache: dict = {}
        self._singles: dict = {}
        self._diag: dict = {}
        self._collect = False

    # -- single-order baseline (identical to the bench baseline) -------
    def _single_duration_min(self, d: Delivery) -> float:
        key = (d.delivery_id, d.pickup.lat, d.pickup.lng, d.dropoff.lat, d.dropoff.lng)
        if key not in self._singles:
            origin = route_origin([d])
            route = single_order_route(d, origin, self.cfg.avg_speed_mph,
                                       self.cfg.service_minutes_per_stop)
            self._singles[key] = cluster_duration_min(route, 1, self.cfg)
        return self._singles[key]

    def singles_eph_cents(self, deliveries: list[Delivery]) -> float:
        """Aggregate EPH of driving these orders one-by-one (baseline)."""
        earn = sum(d.gross_earnings_cents for d in deliveries)
        minutes = sum(self._single_duration_min(d) for d in deliveries)
        return earn / (minutes / 60.0) if minutes > 0 else 0.0

    def is_offerable(self, cluster: Cluster) -> bool:
        """v0.1 acceptance rule (formation config): cluster EPH must
        beat the same orders driven singly, by the configured ratio."""
        if not self.formation.require_eph_advantage_over_singles:
            return True
        threshold = self.formation.min_eph_advantage_ratio * self.singles_eph_cents(
            cluster.deliveries)
        return cluster.active_hour_rate_cents >= threshold

    # -- candidate evaluation -------------------------------------------
    def _evaluate(self, deliveries: list[Delivery], cell: str = ""):
        """Return (Cluster|None, reason). reason is one of:
        'size' | 'detour' | 'time_window' | 'floor' | 'feasible'.
        Checks run in the same order as v0 (detour -> time window ->
        score/floor), so diagnostics attribute each rejection once."""
        cfg = self.cfg
        n = len(deliveries)
        if n < cfg.min_stops or n > cfg.max_stops:
            return None, "size"
        origin = route_origin(deliveries)
        route = sequence_route(deliveries, origin, cfg.avg_speed_mph,
                               cfg.service_minutes_per_stop)
        if detour_miles(route, deliveries, origin, cfg) > cfg.max_detour_miles:
            return None, "detour"
        if not time_window_feasible(deliveries, route):
            return None, "time_window"
        total_earnings = sum(d.gross_earnings_cents for d in deliveries)
        sb = score_cluster(total_earnings, route, n, len({d.platform for d in deliveries}), cfg)
        if sb.below_floor or sb.score <= 0:
            return None, "floor"
        parking_delivery = max(deliveries, key=lambda d: d.parking_score)
        cluster = Cluster(
            cluster_id="",  # assigned after formation completes
            deliveries=list(deliveries),
            route=route,
            score=sb.score,
            total_earnings_cents=total_earnings,
            active_hour_rate_cents=sb.eph_cents,
            earnings_per_mile_cents=sb.epm_cents,
            time_estimated_min=round(sb.duration_min, 2),
            parking_base={
                "label": parking_delivery.pickup.place_name or "Highest-friction pickup",
                "lat": parking_delivery.pickup.lat,
                "lng": parking_delivery.pickup.lng,
                "reason": "anchor at highest parking-friction pickup in cluster",
            },
            bailout_trigger=(
                "Drop weakest stop if ETA slip > 8 min, parking score > 85, "
                "or net earnings drop > 20% (Spec §2.2)."
            ),
            grid_cell=cell,
            config_version=cfg.version,
            config_hash=cfg.sha256,
        )
        return cluster, "feasible"

    def evaluate(self, deliveries: list[Delivery], cell: str = "") -> Cluster | None:
        """Return a feasible, scored Cluster, or None if any hard
        constraint fails. Pure function of (deliveries, config).
        (Feasibility + ASSET 11 score only — the v0.1 offerability /
        EPH-advantage rule is a formation-layer decision, applied in
        form_clusters, not here.)"""
        cluster, _ = self._evaluate(deliveries, cell=cell)
        return cluster

    def _eval_cached(self, deliveries: list[Delivery], cell: str = ""):
        """Cached evaluation used inside a form_clusters run; also feeds
        the per-size diagnostics counters (once per unique member set)."""
        key = frozenset(d.delivery_id for d in deliveries)
        if key in self._cache:
            return self._cache[key]
        cluster, reason = self._evaluate(deliveries, cell=cell)
        offerable = bool(cluster is not None and self.is_offerable(cluster))
        self._cache[key] = (cluster, reason, offerable)
        if self._collect:
            n = len(deliveries)
            bucket = self._diag.setdefault(n, Counter())
            bucket["combos"] += 1
            if reason == "feasible":
                bucket["feasible"] += 1
                if offerable:
                    bucket["eph_advantage_pass"] += 1
            else:
                bucket[f"{reason}_fail"] += 1
        return self._cache[key]

    # -- spatial pools ---------------------------------------------------
    def _build_bins(self, orders: list[Delivery]) -> dict[str, list[Delivery]]:
        bins: dict[str, list[Delivery]] = {}
        for d in orders:
            cell = self.spatial.cell_for(d.pickup.lat, d.pickup.lng)
            bins.setdefault(cell, []).append(d)
        return bins

    def _pool_for_cell(self, cell: str, bins: dict, cap: int) -> list[Delivery]:
        """Bin + neighbour bins, capped at the `cap` nearest pickups to
        the bin centre (v0 candidate-pool construction)."""
        pool: list[Delivery] = list(bins.get(cell, []))
        pooled_ids = {d.delivery_id for d in pool}
        for nb in self.spatial.neighbors(cell):
            for d in bins.get(nb, []):
                if d.delivery_id not in pooled_ids:
                    pool.append(d)
                    pooled_ids.add(d.delivery_id)
        centre = self.spatial.cell_center(cell)
        pool.sort(key=lambda d: haversine_miles(centre[0], centre[1],
                                                d.pickup.lat, d.pickup.lng))
        return pool[:cap]

    # -- greedy growth ---------------------------------------------------
    def grow_cluster(self, seed: Delivery, pool: list[Delivery]) -> Cluster | None:
        """Greedy growth from one seed order: repeatedly add the pool
        order whose addition gives the highest resulting cluster EPH,
        while the result is feasible + offerable and size < max_stops.
        Returns the grown Cluster (size >= 2) or None."""
        current: list[Delivery] = [seed]
        remaining = [d for d in pool if d.delivery_id != seed.delivery_id]
        best_cluster: Cluster | None = None
        while len(current) < self.cfg.max_stops:
            best = None  # (rank_key, cluster, added)
            for cand in remaining:
                cluster, _, offerable = self._eval_cached(current + [cand])
                if cluster is None or not offerable:
                    continue
                rank = (cluster.active_hour_rate_cents, cluster.score, cand.delivery_id)
                if best is None or rank > best[0]:
                    best = (rank, cluster, cand)
            if best is None:
                break
            best_cluster = best[1]
            current = list(best[1].deliveries)
            remaining.remove(best[2])
        return best_cluster

    # -- post-selection passes -------------------------------------------
    def _merge_pass(self, selected: list[Cluster]) -> tuple[list[Cluster], int]:
        """Merge two selected clusters when the merged cluster is
        feasible + offerable (combined size <= max_stops, pickup
        centroids within the configured merge distance). Best merge
        (largest, then highest EPH) first, repeated until none apply."""
        selected = list(selected)
        applied = 0
        improved = True
        while improved:
            improved = False
            best = None  # (rank_key, merged, i, j)
            for i in range(len(selected)):
                for j in range(i + 1, len(selected)):
                    a, b = selected[i], selected[j]
                    if len(a.deliveries) + len(b.deliveries) > self.cfg.max_stops:
                        continue
                    oa, ob = route_origin(a.deliveries), route_origin(b.deliveries)
                    if haversine_miles(oa.lat, oa.lng, ob.lat, ob.lng) > \
                            self.formation.merge_max_centroid_distance_miles:
                        continue
                    merged, _, offerable = self._eval_cached(a.deliveries + b.deliveries)
                    if merged is None or not offerable:
                        continue
                    rank = (len(merged.deliveries), merged.active_hour_rate_cents,
                            merged.score, tuple(sorted(merged.delivery_ids)))
                    if best is None or rank > best[0]:
                        best = (rank, merged, i, j)
            if best is not None:
                _, merged, i, j = best
                selected = [c for k, c in enumerate(selected) if k not in (i, j)]
                selected.append(merged)
                applied += 1
                improved = True
        return selected, applied

    def _augment_pass(self, selected: list[Cluster], orders: list[Delivery],
                      bins: dict) -> tuple[list[Cluster], int]:
        """Add still-unclustered orders to selected clusters while the
        augmented cluster is feasible + offerable. The addition chosen
        maximises the augmented cluster's EPH."""
        selected = list(selected)
        applied = 0
        used = {d.delivery_id for c in selected for d in c.deliveries}
        for idx in range(len(selected)):
            cluster = selected[idx]
            while len(cluster.deliveries) < self.cfg.max_stops:
                cell = self.spatial.cell_for(cluster.deliveries[0].pickup.lat,
                                             cluster.deliveries[0].pickup.lng)
                pool = self._pool_for_cell(cell, bins, self.formation.growth_pool_cap)
                centroid = route_origin(cluster.deliveries)
                pool = [d for d in pool if d.delivery_id not in used]
                pool.sort(key=lambda d: haversine_miles(centroid.lat, centroid.lng,
                                                        d.pickup.lat, d.pickup.lng))
                best = None
                for cand in pool:
                    trial, _, offerable = self._eval_cached(cluster.deliveries + [cand])
                    if trial is None or not offerable:
                        continue
                    rank = (trial.active_hour_rate_cents, trial.score, cand.delivery_id)
                    if best is None or rank > best[0]:
                        best = (rank, trial, cand)
                if best is None:
                    break
                cluster = best[1]
                used.add(best[2].delivery_id)
                applied += 1
            selected[idx] = cluster
        return selected, applied

    # -- full run ---------------------------------------------------------
    def form_clusters(self, orders: list[Delivery]) -> tuple[list[Cluster], list[Delivery]]:
        """v0.1 formation. Returns (clusters, unclustered)."""
        cfg, fc = self.cfg, self.formation
        self._cache = {}
        self._singles = {}
        self._diag = {}
        self._collect = True
        bins = self._build_bins(orders)

        # 1) Enumerate candidates exactly as v0.
        candidates: dict[frozenset, Cluster] = {}
        for cell in bins:
            pool = self._pool_for_cell(cell, bins, fc.pool_cap)
            sizes = range(min(cfg.max_stops, len(pool)), cfg.min_stops - 1, -1)
            for r in sizes:
                for combo in itertools.combinations(pool, r):
                    cluster, _, _ = self._eval_cached(list(combo), cell=cell)
                    if cluster is not None:
                        candidates[frozenset(cluster.delivery_ids)] = cluster
        enumerated = len(candidates)

        # 2) Greedy growth candidates (new member sets only).
        grown_new = 0
        if fc.growth_enabled:
            for seed in orders:
                cell = self.spatial.cell_for(seed.pickup.lat, seed.pickup.lng)
                pool = self._pool_for_cell(cell, bins, fc.growth_pool_cap)
                pool.sort(key=lambda d: haversine_miles(seed.pickup.lat, seed.pickup.lng,
                                                        d.pickup.lat, d.pickup.lng))
                grown = self.grow_cluster(seed, pool)
                if grown is not None:
                    key = frozenset(grown.delivery_ids)
                    if key not in candidates:
                        candidates[key] = grown
                        grown_new += 1

        # 3+4) Offerable filter + greedy disjoint selection.
        offerable = [c for c in candidates.values() if self.is_offerable(c)]
        if fc.selection_priority == "size_then_score":
            offerable.sort(key=lambda c: (-len(c.deliveries), -c.score,
                                          -c.active_hour_rate_cents,
                                          tuple(sorted(c.delivery_ids))))
        else:  # "score" — the v0 ordering, kept for comparison runs
            offerable.sort(key=lambda c: (-c.score, tuple(sorted(c.delivery_ids))))
        used: set[str] = set()
        selected: list[Cluster] = []
        for c in offerable:
            ids = set(c.delivery_ids)
            if ids & used:
                continue
            used |= ids
            selected.append(c)
        selected_before = Counter(len(c.deliveries) for c in selected)

        # 5) Merge pass, 6) augmentation pass.
        merges = augmentations = 0
        if fc.merge_enabled:
            selected, merges = self._merge_pass(selected)
        if fc.augmentation_enabled:
            selected, augmentations = self._augment_pass(selected, orders, bins)

        # Final presentation order: rank/id by score (Mega-Ping ranking).
        selected.sort(key=lambda c: (-c.score, -len(c.deliveries),
                                     tuple(sorted(c.delivery_ids))))
        for i, c in enumerate(selected):
            c.cluster_id = f"clu-{i + 1:04d}"
            c.rank = i + 1
        used = {d.delivery_id for c in selected for d in c.deliveries}
        unclustered = [d for d in orders if d.delivery_id not in used]

        self._collect = False
        self.last_diagnostics = {
            "by_size": {str(n): dict(sorted(counts.items()))
                        for n, counts in sorted(self._diag.items())},
            "candidates_feasible_enumerated": enumerated,
            "candidates_added_by_growth": grown_new,
            "candidates_feasible_total": len(candidates),
            "candidates_offerable": len(offerable),
            "selected_before_post_pass": {str(n): k for n, k in sorted(selected_before.items())},
            "merges_applied": merges,
            "augmentations_applied": augmentations,
            "formation_config_version": fc.version,
            "formation_config_hash": fc.sha256,
        }
        return selected, unclustered
