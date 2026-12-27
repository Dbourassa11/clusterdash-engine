# ClusterDash

**AI delivery-logistics optimization: cluster nearby orders into one trip,
sequence the stops, and only offer a bundle when it beats driving those
orders singly — maximizing driver earnings per active hour and per mile.**

By David Charles Bourassa, Quantum Concepts LLC (Santa Fe, New Mexico).
Original ideas by David Charles Bourassa; AI used as a production tool under
his direction.

## Why

A gig driver accepting one order at a time re-drives the same trunk miles
for every delivery. If nearby orders — even from different marketplaces —
are bundled into a single routed trip, the driver shares those miles across
several payouts. The catch, which this prototype measures rather than
assumes: every added order also adds service and overhead minutes, so a
bundle can save miles while *losing* money per hour. ClusterDash exists to
find the bundles that genuinely pay better, and to prove it against an
honest single-order baseline.

One audience-neutral engine serves two tracks:

- **Gig track** — orders pooled across marketplaces (simulated Grubhub /
  DoorDash / Uber Eats), formed into ranked "Mega-Ping" cluster cards a
  driver could accept as one offer.
- **Fleet track** — a local fleet's own order batch, formed into the same
  clusters and then balanced across N drivers by estimated active minutes.

## What it does

1. **Generates** a seeded synthetic order wave (Denver anchor
   neighbourhoods, payouts/tips/boosts in integer cents, pickup-ready and
   hard-deadline time windows).
2. **Bins** pickups spatially (H3 hex index when the optional `h3` package
   is present; a stdlib lat/lng grid otherwise — same interface).
3. **Forms clusters** of 2–4 orders from each bin + neighbours under hard
   constraints: detour cap, time-window feasibility on a simulated route
   clock, pickup-before-dropoff precedence, and a $20/hr earnings floor.
4. **Routes** each candidate with nearest-neighbour + precedence-safe
   2-opt, modelling *real inter-stop travel* (every leg, not just each
   order's own pickup→dropoff).
5. **Scores** with a versioned, hash-stamped config (earnings/hour,
   earnings/mile, distance, stop count, platform diversity) — weights are
   configuration, never code.
6. **Selects** greedily, size-first, under an *offerability rule*: a
   cluster is offered only if its earnings/hour beats the same orders
   driven singly. Merge and augmentation passes follow.
7. **Benchmarks** the clustered plan against driving every order singly —
   same orders, same origins, same travel model — and writes a report,
   cluster cards (JSON), and a static SVG map.

## Architecture

Python 3.11+, **standard library only** for the core pipeline (optional
`h3` / OR-Tools are accelerators, never requirements). No network calls,
no external services, no API keys.

```
clusterdash/
  generator.py   seeded synthetic orders (gig: 3 marketplaces · fleet: own-flow)
  models.py      dataclasses; all money integer cents
  spatial.py     binning behind one interface: H3 (primary) | lat/lng grid
  engine.py      candidates → hard constraints → score → formation
                 (growth, EPH-advantage offerability, size-first disjoint
                 selection, merge + augmentation passes)
  routing.py     nearest-neighbour + precedence-safe 2-opt, inter-stop travel
  scoring.py     Mega-Ping score from versioned config
  assignment.py  fleet track: balance clusters across drivers by est. minutes
  bench.py       clustered vs single-order baseline; full-plan metrics
  visualize.py   static HTML/SVG map + fleet assignment table (no JS, no tiles)
  cli.py         python -m clusterdash run
config/
  scoring_v1.json    weights/caps/floors/assumptions, versioned + SHA-256 stamped
  formation_v1.json  formation parameters, versioned + SHA-256 stamped
tests/               pytest suite (34 tests)
```

## Design decisions

- **Offerability before coverage.** An earlier iteration clustered 84.9%
  of orders but *lowered* earnings/hour (−5.4%): the score was
  structurally size-averse and locked orders into pairs. Formation now
  requires every offered cluster to beat its own orders driven singly,
  and selects larger clusters first. Coverage drops (51.5% at full scale);
  every offered bundle genuinely pays better per hour. The bench reports
  both the clustered subset and the full plan (unclustered orders driven
  singly) so the trade is priced, not hidden.
- **Weights are configuration.** Scoring weights, caps, the earnings
  floor, and modelling assumptions live in `config/scoring_v1.json`;
  every cluster card carries the config version + SHA-256, so any result
  is reproducible and auditable.
- **NN + 2-opt, not a solver dependency.** At 2–4 orders (≤8 stops,
  precedence-constrained) it is effectively optimal, deterministic, and
  dependency-free. `sequence_route()` is the seam where an OR-Tools
  VRPTW sequencer drops in at larger scale.
- **Hard constraints are enforced, not scored around:** 2–4 orders per
  cluster, ≤8 mi detour, hard deadlines respected (waiting for
  pickup-ready allowed and counted), below-floor earnings score 0 and
  are never offered.
- **Integer cents everywhere; seeded determinism.** Same seed + same
  config hash → identical dataset, clusters, and bench numbers.

## Quickstart

```bash
# Demo (stdlib only, ~1 second): 200 gig + 100 fleet simulated orders
python3 -m clusterdash run --orders 200 --fleet-orders 100 \
    --fleet-drivers 4 --seed 42 --spatial grid --out output

# Full bench (1,000 gig + 300 fleet orders, ~90 seconds)
python3 -m clusterdash run --orders 1000 --fleet-orders 300 \
    --fleet-drivers 6 --seed 42 --spatial grid --out output

# Tests (34)
python3 -m venv .venv && .venv/bin/pip install pytest
.venv/bin/python -m pytest -q
```

Outputs in `output/`: `bench_report.json` / `bench_report.md` (clustered
plan vs single-order baseline), `cluster_cards.json` (every offered
cluster: score, earnings, duration, pickup/dropoff sequences, config
hash), `map.html` (static SVG map + fleet assignment table).

## Demo output (real run, seed 42, grid backend)

```
=== ClusterDash v0.1 prototype bench (seed 42) ===
Gig:   15 clusters, 21.5% of 200 orders clustered, avg 2.867 stops/cluster {'2': 5, '3': 7, '4': 3}
       distance -33.65% · EPH 3.34% · EPM 50.72% vs single-order baseline · +20% EPH target: NOT MET
       full-plan EPH 0.76% (all orders, unclustered driven singly)
Fleet: 4 clusters, 10.0% of 100 orders clustered, avg 2.5 stops/cluster {'2': 2, '3': 2}, assigned across 4 drivers (imbalance 16.7 min)
       distance -34.89% · EPH 4.99% · EPM 53.61% vs baseline · full-plan EPH 0.55%
```

Full-scale run (1,000 gig + 300 fleet orders, same seed/backend, 84 s):

```
Gig:   146 clusters, 51.5% of 1000 orders clustered, avg 3.527 stops/cluster {'2': 21, '3': 27, '4': 98}
       distance -38.51% · EPH 3.26% · EPM 62.64% vs single-order baseline · +20% EPH target: NOT MET
       full-plan EPH 1.77% (all orders, unclustered driven singly)
Fleet: 26 clusters, 27.0% of 300 orders clustered, avg 3.115 stops/cluster {'2': 5, '3': 13, '4': 8}, assigned across 6 drivers (imbalance 29.6 min)
       distance -35.56% · EPH 3.27% · EPM 55.18% vs baseline · full-plan EPH 0.93%
```

(EPH = earnings per active hour, EPM = earnings per mile, vs driving the
same orders singly.) A sample cluster card: score 86.3, $37.57 for an
estimated 41.1 min ($54.78/hr), 3 orders across 3 marketplaces, routed
pickup sequence `GR-1043 → DO-1034 → UB-1077`.

Tests: **34 passed** (`pytest -q`, ~10 s) — scorer edge cases (floor,
caps), hard constraints (stop bounds, detour cap, time windows, disjoint
clusters, precedence), generator determinism, dual-backend spatial
interface, fleet assignment, formation behaviour (growth to 3–4 stops,
offerability rule), and a CLI end-to-end smoke test.

## Honest stage

**Working prototype on simulated data — not a product, not deployed.**
What is real: the cluster-formation engine, constraint enforcement,
routing, scoring, fleet assignment, and the bench methodology. What is
simulated: every order, payout, and time window; Denver geography is
plausible anchor neighbourhoods, not surveyed data; travel is haversine
at a constant assumed speed (no road network, traffic, or live ETAs).

Known limits, stated plainly:

- **The +20% earnings/hour target is NOT met** (+3.3% clustered subset,
  +1.8% full plan at full scale). Under the duration model (service time
  per stop + overhead per added order) at these order densities, the
  arithmetic caps clustering gains in the low single digits per hour —
  while distance (−38.5%) and earnings/mile (+62.6%) improve strongly.
  The bench is the instrument that surfaced this; reaching +20% would
  need denser order waves, a different duration model, or higher-payout
  order selection.
- **Coverage is the trade:** only orders with an earnings-positive bundle
  are clustered (51.5% gig / 27.0% fleet at full scale).
- **No live platform integration.** Gig-marketplace APIs are closed to
  this use; a real gig path would be driver-entered/relayed jobs, and the
  fleet track needs only orders a fleet already owns (CSV/batch ingest —
  not built). No driver app, dispatcher console, payments, or database.
- **Runtime** (~90 s for 1,300 orders, pure Python) suits a bench, not
  live dispatch.

## Licence

© 2026 David Charles Bourassa and Quantum Concepts LLC. All rights
reserved. Published for portfolio review only; no licence to use, copy,
modify, or distribute is granted. See [LICENSE](LICENSE).

> **Authorship and AI Use** — This is an original work by David Charles
> Bourassa. Every idea, concept, story, composition, and creative
> decision in it is his original idea. Artificial intelligence was used
> only as a production tool to bring his original ideas to life, under
> his direction. © 2026 David Charles Bourassa and Quantum Concepts LLC.
> All rights reserved.
