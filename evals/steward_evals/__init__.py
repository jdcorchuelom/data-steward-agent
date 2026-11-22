"""Utilidades compartidas por los scripts de evals."""

from pathlib import Path

EVALS_DIR = Path(__file__).resolve().parents[1]
REPORTS_DIR = EVALS_DIR / "reports"
