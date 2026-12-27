"""Spatial binning behind ONE interface, two backends.

Interface (identical for both backends):
    backend_name                     -> str
    cell_for(lat, lng)               -> str   (bin id for a point)
    neighbors(cell_id)               -> list[str]  (adjacent bins, incl. self)
    distance_miles(cell_a, cell_b)   -> float (centre-to-centre)
    cell_center(cell_id)             -> (lat, lng)

Primary backend: Uber H3 (if the `h3` package is importable). H3 is the
production-standard hex index for this problem family (MARKET-AND-TECH-
RESEARCH §3.1); we use resolution 9 (~0.105 km^2 cells, ~0.2 mi across).

Fallback backend: a rectangular lat/lng grid with the SAME cell size
(~0.2 mi). Hexagons have six equidistant neighbours and near-uniform
area; a square grid does not — its diagonal neighbours are ~1.41x
farther than its edge neighbours, so density math is slightly biased.
That trade-off is accepted for v0 portability and documented here and in
the README, per the build order. The engine only ever calls the
interface above, so swapping backends changes no engine code.

Note on the H3 backend: neighbour rings are addressed by *cell index*,
so `neighbors()` decodes the centre of the given cell, takes its
grid-disk, and re-keys each neighbour by the synthetic id scheme below.
Cell ids are therefore of the form "h3:<hex-index-of-cell-centre-bin>"
in both backends' id spaces — ids from different backends are never
mixed in one run.
"""
from __future__ import annotations

import math

from .geo import haversine_miles

try:  # optional accelerator — core must run stdlib-only
    import h3 as _h3
    _HAS_H3 = True
except Exception:  # pragma: no cover - exercised only without h3 installed
    _h3 = None
    _HAS_H3 = False

H3_RESOLUTION = 9
GRID_STEP_DEG = 0.0032  # ~0.22 mi latitude; longitude scaled by cos(lat)


class H3Backend:
    name = "h3"

    def cell_for(self, lat: float, lng: float) -> str:
        return "h3:" + _h3.latlng_to_cell(lat, lng, H3_RESOLUTION)

    def _index_of(self, cell_id: str) -> str:
        return cell_id.split(":", 1)[1]

    def cell_center(self, cell_id: str) -> tuple[float, float]:
        return _h3.cell_to_latlng(self._index_of(cell_id))

    def neighbors(self, cell_id: str) -> list[str]:
        # All cells whose centres fall within one ring, re-keyed by the
        # bin each neighbour centre itself belongs to (identity for H3,
        # since centres of disk cells are those cells).
        disk = _h3.grid_disk(self._index_of(cell_id), 1)
        return sorted("h3:" + c for c in disk)

    def distance_miles(self, a: str, b: str) -> float:
        la, ln = self.cell_center(a)
        lb, lnb = self.cell_center(b)
        return haversine_miles(la, ln, lb, lnb)


class GridBackend:
    """Documented fallback: uniform lat/lng grid, same public interface."""

    name = "latlng-grid"

    def __init__(self, ref_lat: float = 39.75):
        self._lat_step = GRID_STEP_DEG
        self._lng_step = GRID_STEP_DEG / max(math.cos(math.radians(ref_lat)), 0.1)

    def _ij(self, cell_id: str) -> tuple[int, int]:
        _, i, j = cell_id.split(":")
        return int(i), int(j)

    def cell_for(self, lat: float, lng: float) -> str:
        i = math.floor(lat / self._lat_step)
        j = math.floor(lng / self._lng_step)
        return f"grid:{i}:{j}"

    def cell_center(self, cell_id: str) -> tuple[float, float]:
        i, j = self._ij(cell_id)
        return (i + 0.5) * self._lat_step, (j + 0.5) * self._lng_step

    def neighbors(self, cell_id: str) -> list[str]:
        i, j = self._ij(cell_id)
        return sorted(
            f"grid:{i + di}:{j + dj}"
            for di in (-1, 0, 1) for dj in (-1, 0, 1)
        )

    def distance_miles(self, a: str, b: str) -> float:
        la, ln = self.cell_center(a)
        lb, lnb = self.cell_center(b)
        return haversine_miles(la, ln, lb, lnb)


def get_backend(prefer: str = "auto"):
    """Return the spatial backend. prefer: 'auto' | 'h3' | 'grid'."""
    if prefer == "grid":
        return GridBackend()
    if prefer == "h3" and not _HAS_H3:
        raise RuntimeError("h3 requested but the h3 package is not installed")
    if _HAS_H3:
        return H3Backend()
    return GridBackend()


def backend_available() -> dict:
    return {"h3": _HAS_H3}
