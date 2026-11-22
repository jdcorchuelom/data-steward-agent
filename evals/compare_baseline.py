"""Compara reports/columnas.json con un baseline (Model CI). Falla si recall o precision caen más de --tol.

Uso: python compare_baseline.py --current reports/columnas.json --baseline baselines/columnas_baseline.json
"""

from __future__ import annotations

import argparse
import json
import sys


def compare(current: dict, baseline: dict, tol: float) -> tuple[list[str], list[str]]:
    regress, lines = [], []
    for k in ("pii", "fin_sensible"):
        for m in ("recall", "precision"):
            c, b = current[k][m], baseline[k][m]
            lines.append(f"| {k} | {m} | {b:.3f} | {c:.3f} | {c - b:+.3f} |")
            if c < b - tol:
                regress.append(f"{k}.{m}: {c:.3f} vs baseline {b:.3f} (tolerancia {tol})")
    return regress, lines


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--current", default="reports/columnas.json")
    ap.add_argument("--baseline", default="baselines/columnas_baseline.json")
    ap.add_argument("--tol", type=float, default=0.02)
    args = ap.parse_args()
    cur = json.load(open(args.current, encoding="utf-8"))
    try:
        base = json.load(open(args.baseline, encoding="utf-8"))
    except FileNotFoundError:
        print(f"Sin baseline en {args.baseline}: se crea a partir de la corrida actual.")
        return 0
    regress, lines = compare(cur, base, args.tol)
    print(f"Modelo actual: {cur.get('modelo')} | baseline: {base.get('modelo')}\n")
    print("| clase | métrica | baseline | actual | delta |\n|---|---|---|---|---|")
    print("\n".join(lines))
    if regress:
        print("\nREGRESIÓN:\n- " + "\n- ".join(regress))
        return 1
    print("\nSin regresión.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
