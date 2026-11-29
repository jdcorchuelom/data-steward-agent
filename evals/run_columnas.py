"""Evalúa el clasificador de columnas contra evals/data/columnas_etiquetadas.csv vía POST /v1/clasificar.

Umbrales: recall >= 0.95 y precision >= 0.90 para pii != no y para fin_sensible != no.
Salidas: evals/reports/columnas.json y columnas.md. Código de salida 1 si no se cumplen.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from steward_evals import EVALS_DIR, REPORTS_DIR
from steward_evals.client import AgentClient
from steward_evals.columnas import check_thresholds, evaluate, load_csv


def muestra_estratificada(rows: list[dict], n: int, seed: int = 7) -> list[dict]:
    """Muestra reproducible que conserva la mezcla de etiquetas (pii x fin_sensible) del set completo."""
    import random
    from collections import defaultdict

    if n <= 0 or n >= len(rows):
        return rows
    grupos: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        grupos[(r["pii"], r["fin_sensible"])].append(r)
    rnd = random.Random(seed)
    out: list[dict] = []
    for _k, g in sorted(grupos.items()):
        cupo = max(1, round(n * len(g) / len(rows)))
        out.extend(rnd.sample(g, min(cupo, len(g))))
    rnd.shuffle(out)
    return out[:n]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.getenv("AGENT_API_URL", "http://localhost:8080"))
    ap.add_argument("--csv", default=str(EVALS_DIR / "data" / "columnas_etiquetadas.csv"))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--muestra", type=int, default=40, help="columnas a evaluar (estratificada, semilla fija)")
    ap.add_argument("--todas", action="store_true", help="evaluar todas las columnas (cuesta ~US$2 con LLM real)")
    ap.add_argument("--max-usd", type=float, default=0.50, help="tope de gasto: se detiene al alcanzarlo")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--min-recall", type=float, default=0.95)
    ap.add_argument("--min-precision", type=float, default=0.90)
    ap.add_argument("--out", default=str(REPORTS_DIR / "columnas"))
    ap.add_argument("--label", default=os.getenv("MODEL_FAST", "default"), help="etiqueta del modelo evaluado")
    args = ap.parse_args(argv)

    if not Path(args.csv).exists():
        print(f"No existe {args.csv} (lo genera data/seed)", file=sys.stderr)
        return 2
    rows = load_csv(Path(args.csv))
    # CONTRACTS: las 64 filas de eval_lab son tablas que no existen en el catalogo; /v1/clasificar no
    # puede muestrearlas, asi que no miden al clasificador sino un error de "tabla_no_existe".
    rows = [r for r in rows if r.get("database") != "eval_lab"]
    if not args.todas:
        rows = muestra_estratificada(rows, args.muestra)
    if args.limit:
        rows = rows[: args.limit]
    client = AgentClient(args.url)
    gasto = {"usd": 0.0, "omitidas": 0}
    lock = threading.Lock()

    def one(row: dict) -> dict:
        with lock:
            if gasto["usd"] >= args.max_usd:
                gasto["omitidas"] += 1
                return {"_omitida": True}
        try:
            out = client.clasificar(f"{row['database']}.{row['table']}", row["column"])
            with lock:
                gasto["usd"] += float(out.get("_costo_usd") or 0)
            return out
        except Exception as exc:  # noqa: BLE001 - un fallo cuenta como predicción 'no'
            return {"pii": "no", "fin_sensible": "no", "_error": f"{type(exc).__name__}: {exc}"}

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        preds = list(ex.map(one, rows))
    # las omitidas por el tope de gasto no se cuentan (ni como acierto ni como error)
    pares = [(r, p) for r, p in zip(rows, preds, strict=False) if not p.get("_omitida")]
    rows, preds = [r for r, _ in pares], [p for _, p in pares]
    print(f"gasto US$ {gasto['usd']:.4f} (tope {args.max_usd}) | evaluadas {len(rows)} | omitidas por tope {gasto['omitidas']}")

    metrics = evaluate(rows, preds)
    fails = check_thresholds(metrics, args.min_recall, args.min_precision)
    metrics.update({"fecha": datetime.now(UTC).isoformat(), "modelo": args.label,
                    "umbrales": {"recall": args.min_recall, "precision": args.min_precision},
                    "ok": not fails, "fallas": fails})
    errs = [
        {"columna": f"{r['database']}.{r['table']}.{r['column']}", "real": [r["pii"], r["fin_sensible"]],
         "pred": [p.get("pii"), p.get("fin_sensible")], "confianza": p.get("confianza")}
        for r, p in zip(rows, preds, strict=True)
        if (r["pii"], r["fin_sensible"]) != (p.get("pii"), p.get("fin_sensible"))
    ]
    metrics["errores"] = errs[:50]

    REPORTS_DIR.mkdir(exist_ok=True)
    Path(args.out + ".json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    md = [f"# Clasificación de columnas ({metrics['modelo']})\n", f"Filas: {metrics['n']}  |  errores API: "
          f"{metrics['errores_api']}\n", "| Métrica | recall | precision | exactitud | FN | FP |", "|---|---|---|---|---|---|"]
    for k in ("pii", "fin_sensible"):
        m = metrics[k]
        md.append(f"| {k} != no | {m['recall']:.3f} | {m['precision']:.3f} | {m['exactitud']:.3f} | {m['fn']} | {m['fp']} |")
    md.append(f"\nResultado: **{'OK' if not fails else 'FALLA'}**" + ("".join(f"\n- {f}" for f in fails)))
    if errs:
        md.append("\n## Primeros errores\n")
        md += [f"- {e['columna']}: real {e['real']} vs pred {e['pred']} (conf {e['confianza']})" for e in errs[:20]]
    Path(args.out + ".md").write_text("\n".join(md) + "\n", encoding="utf-8")

    print("\n".join(md))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
