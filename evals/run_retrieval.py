"""recall@5 de buscar_datasets (MCP, Streamable HTTP). Umbral 0.85. RAGAS context recall opcional (--ragas)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from steward_evals import REPORTS_DIR
from steward_evals.retrieval import load_queries, mean_recall, ragas_context_recall, search_all


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mcp-url", default=os.getenv("MCP_URL", "http://localhost:8000/mcp"))
    ap.add_argument("--token", default=os.getenv("MCP_TOKEN", ""))
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--ragas", action="store_true")
    ap.add_argument("--out", default=str(REPORTS_DIR / "retrieval.json"))
    args = ap.parse_args(argv)

    q = load_queries()
    umbral = float(q.get("umbral_recall_at_5", 0.85))
    per_query = asyncio.run(search_all(args.mcp_url, args.token, q["consultas"], args.k))
    r = mean_recall(per_query)
    report = {"recall_at_k": round(r, 4), "k": args.k, "umbral": umbral, "n": len(per_query),
              "ok": r >= umbral, "consultas": [{k: v for k, v in x.items() if k != "contextos"} for x in per_query]}
    if args.ragas:
        report["ragas_context_recall"] = ragas_context_recall(per_query)
    REPORTS_DIR.mkdir(exist_ok=True)
    Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for x in per_query:
        print(f"{'ok ' if x['recall'] == 1 else 'MISS'} {x['id']} {x['texto'][:50]:<50} -> {x['devueltas'][:3]}")
    print(f"\nrecall@{args.k} = {r:.3f} (umbral {umbral}) -> {'OK' if r >= umbral else 'FALLA'}")
    return 0 if r >= umbral else 1


if __name__ == "__main__":
    sys.exit(main())
