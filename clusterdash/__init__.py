"""ClusterDash / CLUSTXR — Phase 1 v0 prototype.

Maturity label: PROTOTYPE (portfolio review).

Cluster-formation engine on simulated order data, implementing the
reconciled spec in ~/workspace/clusterdash/research/SPEC-SYNTHESIS.md.
Core package depends on the Python standard library only; h3 / ortools
are optional accelerators guarded behind interfaces (see spatial.py and
routing.py).
"""

__version__ = "0.1.0-prototype"
