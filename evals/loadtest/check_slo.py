"""Verifica los SLO (slo.yaml) contra el CSV de estadísticas de Locust. Sale con 1 si se incumple."""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).parent


def check(rows: list[dict], slo: dict) -> list[str]:
    fails = []
    by_name = {r["Name"]: r for r in rows}
    agg = by_name.get("Aggregated")
    target = by_name.get(slo["request_name"])
    if not agg or not target:
        return [f"faltan filas en el CSV (Aggregated / {slo['request_name']})"]
    n = int(agg["Request Count"])
    if n < slo.get("min_requests", 1):
        fails.append(f"solo {n} peticiones (< {slo['min_requests']})")
    err = int(agg["Failure Count"]) / n if n else 1.0
    if err > slo["max_error_rate"]:
        fails.append(f"tasa de errores {err:.2%} > {slo['max_error_rate']:.2%}")
    p95 = float(target["95%"])
    if p95 >= slo["p95_ms"]:
        fails.append(f"p95 {p95:.0f} ms >= {slo['p95_ms']} ms")
    return fails


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=str(HERE.parent / "reports" / "load_stats.csv"))
    ap.add_argument("--slo", default=str(HERE / "slo.yaml"))
    args = ap.parse_args()
    slo = yaml.safe_load(Path(args.slo).read_text(encoding="utf-8"))
    with open(args.csv, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    fails = check(rows, slo)
    if fails:
        print("SLO INCUMPLIDO:\n- " + "\n- ".join(fails))
        return 1
    print("SLO cumplido (p95 < %d ms, errores < %.0f%%)" % (slo["p95_ms"], slo["max_error_rate"] * 100))
    return 0


if __name__ == "__main__":
    sys.exit(main())
