"""End-to-end smoke test: the CLI runs the whole pipeline and writes
all four outputs, on a small order count to keep the suite fast."""
import json
import subprocess
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent


def test_cli_end_to_end(tmp_path):
    out = tmp_path / "out"
    proc = subprocess.run(
        [sys.executable, "-m", "clusterdash", "run",
         "--orders", "120", "--fleet-orders", "90", "--fleet-drivers", "4",
         "--spatial", "grid", "--seed", "42", "--out", str(out)],
        cwd=APP_DIR, capture_output=True, text=True, timeout=600,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    for name in ("bench_report.json", "bench_report.md", "cluster_cards.json", "map.html"):
        assert (out / name).exists(), f"missing output {name}"
    report = json.loads((out / "bench_report.json").read_text())
    assert report["meta"]["maturity"] == "prototype"
    assert report["meta"]["spatial_backend"] == "latlng-grid"
    assert report["gig"]["cluster_quality"]["clusters_formed"] > 0
    assert report["fleet"]["cluster_quality"]["clusters_formed"] > 0
    assert report["fleet_assignment"]["n_drivers"] == 4
    cards = json.loads((out / "cluster_cards.json").read_text())
    assert cards and all("mega_ping_score" in c for c in cards)
    assert "Fleet track" in (out / "map.html").read_text()
