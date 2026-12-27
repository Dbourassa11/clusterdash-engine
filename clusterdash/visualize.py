"""Static HTML/SVG map visualization of formed clusters (v0).

No external map tiles, no JavaScript dependencies, no network: points
are projected equirectangularly over the dataset bounding box into an
inline SVG. Each cluster gets a deterministic colour; circles are
pickups, squares are dropoffs, thin lines connect the routed stop
sequence. Unclustered orders are faint grey dots. A fleet-assignment
table (dual-track: fleet view) is rendered below the map when provided.
"""
from __future__ import annotations

import html

from .models import Cluster, Delivery

_PALETTE = [
    "#7C3AED", "#059669", "#D97706", "#2563EB", "#DC2626", "#0891B2",
    "#9333EA", "#65A30D", "#DB2777", "#4F46E5", "#EA580C", "#0D9488",
    "#B45309", "#7C2D12", "#1D4ED8", "#15803D", "#A21CAF", "#B91C1C",
    "#0369A1", "#854D0E",
]


def _projector(points: list[tuple[float, float]], width: int, height: int, pad: int = 30):
    lats = [p[0] for p in points]
    lngs = [p[1] for p in points]
    min_lat, max_lat = min(lats), max(lats)
    min_lng, max_lng = min(lngs), max(lngs)
    span_lat = max(max_lat - min_lat, 1e-6)
    span_lng = max(max_lng - min_lng, 1e-6)

    def proj(lat: float, lng: float) -> tuple[float, float]:
        x = pad + (lng - min_lng) / span_lng * (width - 2 * pad)
        y = height - pad - (lat - min_lat) / span_lat * (height - 2 * pad)
        return x, y

    return proj


def render_map_html(clusters: list[Cluster], unclustered: list[Delivery],
                    title: str = "ClusterDash — cluster map (prototype)",
                    fleet_assignment: dict | None = None,
                    fleet_summary: dict | None = None) -> str:
    width, height = 1100, 800
    pts: list[tuple[float, float]] = []
    for c in clusters:
        for d in c.deliveries:
            pts.append((d.pickup.lat, d.pickup.lng))
            pts.append((d.dropoff.lat, d.dropoff.lng))
    for d in unclustered:
        pts.append((d.pickup.lat, d.pickup.lng))
    if not pts:
        pts = [(39.7392, -104.9903)]
    proj = _projector(pts, width, height)

    parts: list[str] = []
    for d in unclustered:
        x, y = proj(d.pickup.lat, d.pickup.lng)
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2" fill="#9CA3AF" opacity="0.5"/>')
    legend: list[str] = []
    for idx, c in enumerate(clusters):
        colour = _PALETTE[idx % len(_PALETTE)]
        coords = []
        if c.route is not None:
            for kind, d in c.route.stops:
                loc = d.pickup if kind == "pickup" else d.dropoff
                coords.append(proj(loc.lat, loc.lng))
        if len(coords) >= 2:
            poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
            parts.append(f'<polyline points="{poly}" fill="none" stroke="{colour}" stroke-width="1.4" opacity="0.65"/>')
        for d in c.deliveries:
            x, y = proj(d.pickup.lat, d.pickup.lng)
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{colour}" stroke="#111" stroke-width="0.6"><title>{html.escape(c.cluster_id)} pickup {html.escape(d.platform_order_id)}</title></circle>')
            x, y = proj(d.dropoff.lat, d.dropoff.lng)
            parts.append(f'<rect x="{x - 3.5:.1f}" y="{y - 3.5:.1f}" width="7" height="7" fill="{colour}" stroke="#111" stroke-width="0.6"><title>{html.escape(c.cluster_id)} dropoff {html.escape(d.platform_order_id)}</title></rect>')
        legend.append(
            f'<li><span style="color:{colour}">&#9632;</span> {html.escape(c.cluster_id)} — '
            f'{len(c.deliveries)} stops, score {c.score:.1f}, '
            f'${c.total_earnings_cents / 100:.2f}, EPH ${c.active_hour_rate_cents / 100:.2f}/hr</li>')

    fleet_html = ""
    if fleet_assignment and fleet_summary:
        rows = []
        for driver, info in fleet_summary["drivers"].items():
            ids = ", ".join(c.cluster_id for c in fleet_assignment[driver])
            rows.append(
                f"<tr><td>{html.escape(driver)}</td><td>{info['clusters']}</td>"
                f"<td>{info['stops']}</td><td>{info['estimated_minutes']:.1f}</td>"
                f"<td>${info['earnings_cents'] / 100:.2f}</td><td>{html.escape(ids)}</td></tr>")
        fleet_html = f"""
<h2>Fleet track — multi-driver assignment (balanced by estimated minutes)</h2>
<p>Imbalance between busiest and lightest driver: {fleet_summary['imbalance_minutes']:.1f} min
across {fleet_summary['n_drivers']} drivers.</p>
<table border="1" cellspacing="0" cellpadding="5">
<tr><th>Driver</th><th>Clusters</th><th>Stops</th><th>Est. minutes</th><th>Earnings</th><th>Cluster IDs</th></tr>
{''.join(rows)}
</table>"""

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>{html.escape(title)}</title></head>
<body style="font-family: Inter, system-ui, sans-serif; margin: 24px;">
<h1>{html.escape(title)}</h1>
<p>PROTOTYPE visualization — simulated Denver-metro orders. Circles = pickups,
squares = dropoffs, lines = routed stop sequence. Grey dots = unclustered pickups.
Dual-track build: gig clusters (Mega-Ping ranking) and fleet assignment share this engine.</p>
<svg width="{width}" height="{height}" style="background:#F9FAFB;border:1px solid #E5E7EB">
{''.join(parts)}
</svg>
<h2>Clusters ({len(clusters)})</h2>
<ul>{''.join(legend)}</ul>
{fleet_html}
</body></html>
"""
