"""Versioned scoring-config loading (Spec §2.1 / ASSET 11).

Weights, caps and floors are CONFIGURATION, never code: they are loaded
from a version-controlled JSON file at engine startup, and the config
version + SHA-256 hash are stamped onto every scored cluster and logged
with every run.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "scoring_v1.json"
DEFAULT_FORMATION_PATH = Path(__file__).resolve().parent.parent / "config" / "formation_v1.json"


@dataclass(frozen=True)
class ScoringConfig:
    version: str
    city: str
    cohort: str
    # weights
    w_eph: float
    w_epm: float
    w_distance: float
    w_stop_count: float
    w_platform_diversity: float
    # caps
    eph_cap_cents: int
    epm_cap_cents: int
    # constraints
    min_stops: int
    max_stops: int
    max_detour_miles: float
    min_eph_cents: int                 # driver earnings floor ($/hr)
    platform_count_for_diversity: int
    # stop-count sub-scores
    stop_score_in_range: float
    stop_score_out_of_range: float
    # modelling assumptions
    avg_speed_mph: float
    service_minutes_per_stop: float
    overhead_minutes_per_additional_order: float
    # provenance
    source_path: str
    sha256: str

    @classmethod
    def load(cls, path: str | Path | None = None) -> "ScoringConfig":
        p = Path(path) if path is not None else DEFAULT_CONFIG_PATH
        raw = p.read_bytes()
        data = json.loads(raw.decode("utf-8"))
        w, caps, cons, asm = data["weights"], data["caps"], data["constraints"], data["assumptions"]
        weights_sum = w["eph"] + w["epm"] + w["distance"] + w["stop_count"] + w["platform_diversity"]
        if abs(weights_sum - 1.0) > 1e-9:
            raise ValueError(f"scoring weights must sum to 1.0, got {weights_sum}")
        return cls(
            version=data["config_version"],
            city=data.get("city", ""),
            cohort=data.get("cohort", ""),
            w_eph=w["eph"], w_epm=w["epm"], w_distance=w["distance"],
            w_stop_count=w["stop_count"], w_platform_diversity=w["platform_diversity"],
            eph_cap_cents=int(caps["eph_cap_cents"]),
            epm_cap_cents=int(caps["epm_cap_cents"]),
            min_stops=int(cons["min_stops"]),
            max_stops=int(cons["max_stops"]),
            max_detour_miles=float(cons["max_detour_miles"]),
            min_eph_cents=int(cons["min_earnings_per_hour_cents"]),
            platform_count_for_diversity=int(cons["platform_count_for_diversity"]),
            stop_score_in_range=float(data.get("stop_count_score_in_range", 1.0)),
            stop_score_out_of_range=float(data.get("stop_count_score_out_of_range", 0.6)),
            avg_speed_mph=float(asm["avg_speed_mph"]),
            service_minutes_per_stop=float(asm["service_minutes_per_stop"]),
            overhead_minutes_per_additional_order=float(
                asm["cluster_overhead_minutes_per_additional_order"]),
            source_path=str(p),
            sha256=hashlib.sha256(raw).hexdigest(),
        )


@dataclass(frozen=True)
class FormationConfig:
    """Cluster-FORMATION parameters (v0.1) — versioned config, never code.

    Deliberately separate from ScoringConfig: the ASSET 11 scoring
    formula (weights/caps/floor) is untouched by formation strategy.
    Formation decides WHICH feasible, scored clusters get offered and
    in what priority; scoring decides what a formed cluster is worth.

    Key parameters:
      * require_eph_advantage_over_singles / min_eph_advantage_ratio —
        a cluster is offered only if its EPH (from the ASSET 11 scorer)
        is >= ratio x the aggregate single-order EPH of its members
        (same bench baseline: each order driven alone from its own
        pickup origin). Ratio 1.0 = "clustering must not make the
        driver worse off per hour than the same orders driven singly."
      * selection_priority "size_then_score" — larger clusters are
        considered before pairs (v0 diagnosis: the ASSET 11 score is
        structurally size-averse, so score-first greedy selection
        locks orders into pairs before any 3-4 stop cluster can form).
    """
    version: str
    formation_version: str
    pool_cap: int
    selection_priority: str
    require_eph_advantage_over_singles: bool
    min_eph_advantage_ratio: float
    growth_enabled: bool
    growth_pool_cap: int
    merge_enabled: bool
    merge_max_centroid_distance_miles: float
    augmentation_enabled: bool
    source_path: str
    sha256: str

    @classmethod
    def load(cls, path: str | Path | None = None) -> "FormationConfig":
        p = Path(path) if path is not None else DEFAULT_FORMATION_PATH
        raw = p.read_bytes()
        data = json.loads(raw.decode("utf-8"))
        return cls(
            version=data["config_version"],
            formation_version=data.get("formation_version", ""),
            pool_cap=int(data.get("pool_cap", 14)),
            selection_priority=data.get("selection_priority", "size_then_score"),
            require_eph_advantage_over_singles=bool(
                data.get("require_eph_advantage_over_singles", True)),
            min_eph_advantage_ratio=float(data.get("min_eph_advantage_ratio", 1.0)),
            growth_enabled=bool(data.get("growth", {}).get("enabled", True)),
            growth_pool_cap=int(data.get("growth", {}).get("pool_cap", 20)),
            merge_enabled=bool(data.get("merge", {}).get("enabled", True)),
            merge_max_centroid_distance_miles=float(
                data.get("merge", {}).get("max_centroid_distance_miles", 3.0)),
            augmentation_enabled=bool(data.get("augmentation", {}).get("enabled", True)),
            source_path=str(p),
            sha256=hashlib.sha256(raw).hexdigest(),
        )
