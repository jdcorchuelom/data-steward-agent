"""Métricas de clasificación de columnas (PII y financiero sensible)."""

from __future__ import annotations

import csv
from pathlib import Path

PII_VALUES = {"no", "indirecta", "directa"}
FIN_VALUES = {"no", "confidencial", "restringido"}


def load_csv(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def prf(pairs: list[tuple[str, str]]) -> dict:
    """pairs = [(real, predicho)]. Positivo = valor != 'no'."""
    tp = sum(1 for r, p in pairs if r != "no" and p != "no")
    fp = sum(1 for r, p in pairs if r == "no" and p != "no")
    fn = sum(1 for r, p in pairs if r != "no" and p == "no")
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    exact = sum(1 for r, p in pairs if r == p) / len(pairs) if pairs else 1.0
    return {"tp": tp, "fp": fp, "fn": fn, "recall": round(recall, 4), "precision": round(precision, 4),
            "exactitud": round(exact, 4), "n": len(pairs)}


def evaluate(rows: list[dict], preds: list[dict]) -> dict:
    pii = prf([(r["pii"], p.get("pii", "no")) for r, p in zip(rows, preds, strict=True)])
    fin = prf([(r["fin_sensible"], p.get("fin_sensible", "no")) for r, p in zip(rows, preds, strict=True)])
    errores = sum(1 for p in preds if p.get("_error"))
    return {"pii": pii, "fin_sensible": fin, "errores_api": errores, "n": len(rows)}


def check_thresholds(m: dict, min_recall: float = 0.95, min_precision: float = 0.90) -> list[str]:
    fails = []
    for k in ("pii", "fin_sensible"):
        if m[k]["recall"] < min_recall:
            fails.append(f"{k}: recall {m[k]['recall']:.3f} < {min_recall}")
        if m[k]["precision"] < min_precision:
            fails.append(f"{k}: precision {m[k]['precision']:.3f} < {min_precision}")
    return fails
