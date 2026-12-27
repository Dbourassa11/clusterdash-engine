"""CLI entry point — runs the whole prototype pipeline end-to-end, locally.

    python -m clusterdash run [--orders 1000] [--seed 42]
                              [--fleet-orders 300] [--fleet-drivers 6]
                              [--spatial auto|h3|grid] [--out output]

Pipeline: generate (gig + fleet scenarios) -> spatial binning -> cluster
formation (v0.1: enumeration + growth, EPH-advantage acceptance,
size-first selection, merge + augmentation passes) -> sequencing ->
bench vs single-order baseline -> fleet multi-driver assignment ->
write bench report (JSON + MD), cluster cards (JSON), and the static
map (HTML) into the output directory.

No network, no external services, no payments. PROTOTYPE.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

from .assignment import assignment_summary, assign_clusters_to_drivers
from .bench import run_bench
from .config import FormationConfig, ScoringConfig
from .engine import ClusterEngine
from .generator import generate_orders
from .spatial import get_backend
from .visualize import render_map_html

log = logging.getLogger("clusterdash")

APP_ROOT = Path(__file__).resolve().parent.parent
V0_HISTORY_JSON = APP_ROOT / "bench_history" / "v0_bench_report_seed42.json"
V0_HISTORY_CARDS = APP_ROOT / "bench_history" / "v0_cluster_cards_seed42.json"


def _fmt_money(cents: float) -> str:
    return f"${cents / 100:,.2f}"


def _size_dist_str(dist: dict) -> str:
    return " · ".join(f"{k} stops: {dist.get(k, 0)}" for k in ("2", "3", "4"))


def _load_v0_history() -> dict | None:
    """v0 (seed 42) bench summary + cluster-size distributions, preserved
    in bench_history/ before the v0.1 re-bench overwrote the outputs."""
    try:
        rep = json.loads(V0_HISTORY_JSON.read_text(encoding="utf-8"))
        cards = json.loads(V0_HISTORY_CARDS.read_text(encoding="utf-8"))
    except Exception:
        return None
    dist = {"gig": {}, "fleet": {}}
    for c in cards:
        track = "fleet" if c.get("driver_id") else "gig"
        k = str(len(c.get("pickup_sequence", [])))
        dist[track][k] = dist[track].get(k, 0) + 1
    return {"report": rep, "size_distribution": dist}


def _scenario_block(rep: dict, heading: str) -> list[str]:
    q, c, b, d = (rep["cluster_quality"], rep["clustered_plan"],
                  rep["single_order_baseline_same_orders"], rep["deltas"])
    fp, fpd = rep["full_plan_all_orders"], rep["full_plan_deltas"]
    return [
        f"## {heading}",
        "",
        f"- Clusters formed: **{q['clusters_formed']}** "
        f"({q['orders_clustered']} of {rep['dataset']['orders']} orders, "
        f"{q['orders_clustered_pct']}%; {q['orders_unclustered']} unclustered)",
        f"- Avg stops/cluster: {q['avg_stops_per_cluster']} "
        f"({_size_dist_str(q['size_distribution'])}) · "
        f"avg Mega-Ping score: {q['avg_mega_ping_score']} "
        f"(min {q['min_score']}, max {q['max_score']})",
        f"- Clustered plan: {c['total_miles']} mi, {c['total_minutes']} min active, "
        f"EPH {_fmt_money(c['eph_cents'])}/hr, EPM {_fmt_money(c['epm_cents'])}/mi",
        f"- Single-order baseline (same orders): {b['total_miles']} mi, "
        f"{b['total_minutes']} min active, EPH {_fmt_money(b['eph_cents'])}/hr, "
        f"EPM {_fmt_money(b['epm_cents'])}/mi",
        f"- **Route distance change: {d['route_distance_change_pct']}%** "
        f"({d['miles_saved']} mi saved)",
        f"- **EPH change: {d['eph_change_pct']}%** · EPM change: {d['epm_change_pct']}%",
        f"- Spec target (+20% EPH uplift, MVP): "
        f"**{'MET' if rep['spec_target_met'] else 'NOT MET'}**",
        f"- Full plan (ALL {rep['dataset']['orders']} orders; unclustered driven "
        f"singly): {fp['total_miles']} mi, EPH {_fmt_money(fp['eph_cents'])}/hr — "
        f"vs all-singles: distance {fpd['route_distance_change_pct']}%, "
        f"EPH {fpd['eph_change_pct']}%, EPM {fpd['epm_change_pct']}%",
        "",
    ]


def _comparison_block(gig: dict, fleet: dict, v0: dict) -> list[str]:
    def row(label: str, new: dict, old: dict, old_dist: dict) -> list[str]:
        nq, oq = new["cluster_quality"], old["cluster_quality"]
        nd, od = new["deltas"], old["deltas"]
        nc, oc = new["clustered_plan"], old["clustered_plan"]
        return [
            f"### {label}",
            "",
            "| Metric | v0 | v0.1 |",
            "|---|---|---|",
            f"| Clusters formed | {oq['clusters_formed']} | {nq['clusters_formed']} |",
            f"| Orders clustered | {oq['orders_clustered_pct']}% | {nq['orders_clustered_pct']}% |",
            f"| Avg stops/cluster | {oq['avg_stops_per_cluster']} | {nq['avg_stops_per_cluster']} |",
            f"| Size distribution | {_size_dist_str(old_dist)} | {_size_dist_str(nq['size_distribution'])} |",
            f"| Route distance change | {od['route_distance_change_pct']}% | {nd['route_distance_change_pct']}% |",
            f"| Clustered EPH | {_fmt_money(oc['eph_cents'])}/hr | {_fmt_money(nc['eph_cents'])}/hr |",
            f"| EPH change vs baseline | {od['eph_change_pct']}% | {nd['eph_change_pct']}% |",
            f"| EPM change vs baseline | {od['epm_change_pct']}% | {nd['epm_change_pct']}% |",
            "",
        ]

    lines = [
        "## v0 vs v0.1 — same seed-42 datasets, same baseline, same scoring config",
        "",
        "The generator, the ASSET 11 scoring formula, the hard constraints,",
        "and the spec duration model are unchanged; only cluster FORMATION",
        "changed (see diagnosis below). v0 numbers preserved from",
        "`bench_history/v0_bench_report_seed42.json`.",
        "",
    ]
    lines += row("Gig track", gig, v0["report"]["gig"], v0["size_distribution"]["gig"])
    lines += row("Fleet track", fleet, v0["report"]["fleet"], v0["size_distribution"]["fleet"])
    return lines


def _diagnosis_block(gig: dict, fleet: dict) -> list[str]:
    def diag_line(rep: dict) -> str:
        dg = rep["formation_diagnostics"]
        by = dg.get("by_size", {})
        parts = []
        for n in ("2", "3", "4"):
            b = by.get(n, {})
            if b:
                parts.append(
                    f"{n}-stop: {b.get('combos', 0)} combos, {b.get('feasible', 0)} feasible, "
                    f"{b.get('eph_advantage_pass', 0)} EPH-advantage pass, "
                    f"{b.get('time_window_fail', 0)} time-window kills, "
                    f"{b.get('detour_fail', 0)} detour kills, {b.get('floor_fail', 0)} floor kills")
        return "; ".join(parts) + (
            f". Growth added {dg.get('candidates_added_by_growth', 0)} new candidates; "
            f"{dg.get('candidates_offerable', 0)} offerable; selection before post-passes: "
            f"{dg.get('selected_before_post_pass', {})}; merges {dg.get('merges_applied', 0)}, "
            f"augmentations {dg.get('augmentations_applied', 0)}.")

    return [
        "## Formation diagnosis — why v0 stalled at pairs, and what v0.1 changed",
        "",
        "Measured pre-build by instrumenting the v0 enumeration on the",
        "seed-42 datasets (gig-1000 in full; fleet-300 is the full fleet set):",
        "",
        "- **Feasible 3-4 stop clusters were abundant, not scarce.** Gig:",
        "  29,674 feasible triples and 67,473 feasible quads (fleet: 1,888 /",
        "  3,671). Candidate generation was never the bottleneck.",
        "- **The ASSET 11 score is structurally size-averse.** Its stop-count",
        "  component is flat (1.0 for any size 2-4), its distance component",
        "  (1 - route_miles/8) strictly falls as clusters grow, and EPH",
        "  dilutes as added orders bring service + overhead minutes. In",
        "  97,077 of 97,147 feasible gig 3-4 stop candidates that contain a",
        "  feasible pair, the best pair inside scored HIGHER than the larger",
        "  cluster itself (fleet: 5,557 of 5,559).",
        "- **So v0's score-descending greedy locked pairs first.** Every",
        "  feasible gig triple/quad shadowed by selection was blocked by a",
        "  pair or by pair-first fallout (79,488 blocked by pairs alone).",
        "  v0 outcome: gig 414 pairs / 7 triples / 0 quads; fleet 93 pairs.",
        "- **Which hard constraints actually bind:** the 8 mi detour cap",
        "  killed ZERO candidates at any size on either dataset (bundled",
        "  routes rarely exceed the sum of direct legs from the shared",
        "  origin). The $20/hr floor killed almost none (gig quads: 3).",
        "  Time windows are the only constraint that binds materially, and",
        "  increasingly with size (gig quads: 18,845 killed vs 67,473",
        "  feasible; triples: 1,014 vs 29,674; pairs: 6).",
        "- **EPH-positive clusters (cluster beats its own orders driven",
        "  singly) are a small minority at every size:** gig pairs",
        "  468/7,044 (6.6%), triples 1,084/29,674 (3.7%), quads",
        "  1,650/67,473 (2.4%); fleet similar. Under the spec duration",
        "  model (+3 min per added order + 8 min service per order), an",
        "  added order must save > ~1.1 route-miles to pay for itself in",
        "  time; typical chained orders save ~0.5 mi.",
        "",
        "v0.1 formation changes (parameters in `config/formation_v1.json`,",
        "scoring config untouched): (1) an offerability rule — a cluster is",
        "offered only if its EPH beats its members' single-order EPH;",
        "(2) size-first selection, so 3-4 stop candidates are considered",
        "before pairs; (3) greedy growth candidates from every seed order;",
        "(4) merge + augmentation passes after selection. Live diagnostics",
        "from this run:",
        "",
        f"- Gig: {diag_line(gig)}",
        f"- Fleet: {diag_line(fleet)}",
        "",
        "Reading the v0.1 numbers honestly: the clustered-subset EPH is",
        "positive BY CONSTRUCTION of the offerability rule — the honest",
        "system-level check is the full-plan line in each scenario block",
        "(unclustered orders still driven singly), and the coverage cost:",
        "clusters are only offered where clustering genuinely pays per",
        "hour, so fewer orders are clustered than in v0.",
        "",
    ]


def _report_md(gig: dict, fleet: dict, fleet_assign: dict, meta: dict) -> str:
    lines = [
        "# ClusterDash v0.1 prototype — bench report",
        "",
        "Maturity: **prototype** · Simulated data only.",
        "",
        f"- Scoring config: ASSET 11 v{meta['config_version']} "
        f"(sha256 `{meta['config_hash'][:16]}…`, file `config/scoring_v1.json`) — "
        "UNCHANGED from v0",
        f"- Formation config: v{meta['formation_config_version']} "
        f"(sha256 `{meta['formation_config_hash'][:16]}…`, file "
        "`config/formation_v1.json`) — NEW in v0.1",
        f"- Spatial backend: `{meta['spatial_backend']}` · seed: {meta['seed']} · "
        f"runtime: {meta['runtime_sec']}s",
        "- Dual-track (David, 2026-10-31): one audience-neutral engine, two "
        "order sources — gig marketplaces and a fleet's own order flow.",
        "",
    ]
    lines += _scenario_block(gig, "Scenario A — gig track (orders pooled across Grubhub / DoorDash / Uber Eats)")
    lines += _scenario_block(fleet, "Scenario B — fleet track (one local fleet's own orders)")
    v0 = _load_v0_history() if meta["seed"] == 42 else None
    if v0 is not None:
        lines += _comparison_block(gig, fleet, v0)
    lines += _diagnosis_block(gig, fleet)
    lines += [
        "## Fleet track — multi-driver assignment",
        "",
        f"Fleet clusters distributed across {fleet_assign['n_drivers']} drivers, "
        f"balanced by estimated active minutes (busiest {fleet_assign['busiest_minutes']} min, "
        f"lightest {fleet_assign['lightest_minutes']} min, "
        f"imbalance {fleet_assign['imbalance_minutes']} min).",
        "",
        "| Driver | Clusters | Stops | Est. minutes | Earnings |",
        "|---|---|---|---|---|",
    ]
    for driver, info in fleet_assign["drivers"].items():
        lines.append(f"| {driver} | {info['clusters']} | {info['stops']} | "
                     f"{info['estimated_minutes']} | {_fmt_money(info['earnings_cents'])} |")
    lines += [
        "",
        "## Reading these numbers honestly",
        "",
        "- Baseline and clustered plans use the SAME orders, the SAME route",
        "  origins, and the SAME inter-stop travel model (haversine at a",
        "  constant assumed speed; per-stop service time; +3 min per",
        "  additional order in a cluster, per the spec's own estimate).",
        "- v0.1 changes FORMATION only: the scoring formula, the generator,",
        "  the constraints and the duration model are byte-identical to v0.",
        "- Everything is simulated. No platform APIs, no payments, no real",
        "  drivers. Gig-track live platform access remains unconfirmed;",
        "  the fleet track depends only on orders the fleet owns.",
        "",
    ]
    return "\n".join(lines)


def cmd_run(args: argparse.Namespace) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    t0 = time.time()
    cfg = ScoringConfig.load(args.config)
    formation = FormationConfig.load(args.formation)
    backend = get_backend(args.spatial)
    engine = ClusterEngine(cfg, backend, formation=formation)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    log.info("scoring config v%s sha256=%s…", cfg.version, cfg.sha256[:16])
    log.info("formation config v%s (%s) sha256=%s…",
             formation.version, formation.formation_version, formation.sha256[:16])
    log.info("spatial backend: %s", backend.name)

    gig_orders = generate_orders(args.orders, seed=args.seed, mode="gig")
    gig_report, gig_clusters, gig_unclustered = run_bench(
        gig_orders, engine, cfg, scenario="gig: pooled marketplace orders, single-driver ranking")
    log.info("gig: %s clusters, %s%% of orders clustered, avg %s stops/cluster",
             gig_report["cluster_quality"]["clusters_formed"],
             gig_report["cluster_quality"]["orders_clustered_pct"],
             gig_report["cluster_quality"]["avg_stops_per_cluster"])

    fleet_orders = generate_orders(args.fleet_orders, seed=args.seed, mode="fleet")
    fleet_report, fleet_clusters, _ = run_bench(
        fleet_orders, engine, cfg, scenario="fleet: one local fleet's own orders")
    assignment = assign_clusters_to_drivers(fleet_clusters, args.fleet_drivers)
    fleet_summary = assignment_summary(assignment)
    log.info("fleet: %s clusters across %s drivers (imbalance %s min)",
             fleet_report["cluster_quality"]["clusters_formed"],
             fleet_summary["n_drivers"], fleet_summary["imbalance_minutes"])

    meta = {
        "config_version": cfg.version,
        "config_hash": cfg.sha256,
        "config_path": cfg.source_path,
        "formation_config_version": formation.version,
        "formation_version": formation.formation_version,
        "formation_config_hash": formation.sha256,
        "formation_config_path": formation.source_path,
        "spatial_backend": backend.name,
        "seed": args.seed,
        "runtime_sec": round(time.time() - t0, 2),
        "maturity": "prototype",
        "simulated": True,
    }
    full = {"meta": meta, "gig": gig_report, "fleet": fleet_report,
            "fleet_assignment": fleet_summary}
    (out / "bench_report.json").write_text(json.dumps(full, indent=2), encoding="utf-8")
    (out / "bench_report.md").write_text(
        _report_md(gig_report, fleet_report, fleet_summary, meta), encoding="utf-8")
    cards = [c.to_card() for c in gig_clusters] + [c.to_card() for c in fleet_clusters]
    (out / "cluster_cards.json").write_text(json.dumps(cards, indent=2), encoding="utf-8")
    (out / "map.html").write_text(
        render_map_html(gig_clusters, gig_unclustered,
                        fleet_assignment=assignment, fleet_summary=fleet_summary),
        encoding="utf-8")

    d, q = gig_report["deltas"], gig_report["cluster_quality"]
    print(f"\n=== ClusterDash v0.1 prototype bench (seed {args.seed}) ===")
    print(f"Gig:   {q['clusters_formed']} clusters, "
          f"{q['orders_clustered_pct']}% of {args.orders} orders clustered, "
          f"avg {q['avg_stops_per_cluster']} stops/cluster {q['size_distribution']}")
    print(f"       distance {d['route_distance_change_pct']}% · EPH {d['eph_change_pct']}% · "
          f"EPM {d['epm_change_pct']}% vs single-order baseline · "
          f"+20% EPH target: {'MET' if gig_report['spec_target_met'] else 'NOT MET'}")
    print(f"       full-plan EPH {gig_report['full_plan_deltas']['eph_change_pct']}% "
          f"(all orders, unclustered driven singly)")
    fd, fq = fleet_report["deltas"], fleet_report["cluster_quality"]
    print(f"Fleet: {fq['clusters_formed']} clusters, "
          f"{fq['orders_clustered_pct']}% of {args.fleet_orders} orders clustered, "
          f"avg {fq['avg_stops_per_cluster']} stops/cluster {fq['size_distribution']}, "
          f"assigned across {args.fleet_drivers} drivers (imbalance {fleet_summary['imbalance_minutes']} min)")
    print(f"       distance {fd['route_distance_change_pct']}% · EPH {fd['eph_change_pct']}% · "
          f"EPM {fd['epm_change_pct']}% vs baseline · "
          f"full-plan EPH {fleet_report['full_plan_deltas']['eph_change_pct']}%")
    print(f"Outputs: {out}/bench_report.json, bench_report.md, cluster_cards.json, map.html")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="clusterdash", description="ClusterDash v0.1 prototype (LOCAL, simulated data)")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run the full pipeline end-to-end")
    run.add_argument("--orders", type=int, default=1000)
    run.add_argument("--seed", type=int, default=42)
    run.add_argument("--fleet-orders", type=int, default=300)
    run.add_argument("--fleet-drivers", type=int, default=6)
    run.add_argument("--spatial", choices=["auto", "h3", "grid"], default="auto")
    run.add_argument("--config", default=None, help="path to scoring config JSON (default: config/scoring_v1.json)")
    run.add_argument("--formation", default=None, help="path to formation config JSON (default: config/formation_v1.json)")
    run.add_argument("--out", default="output")
    run.set_defaults(func=cmd_run)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
