"""Indexer CLI: py -m steward_mcp.indexer  -> indexes tables and columns into Qdrant collection `catalogo`.

Requires QDRANT_URL (and QDRANT_API_KEY for Qdrant Cloud). Use --dry-run to only count documents.
"""
from __future__ import annotations

import argparse
import sys

from .catalog import Catalog
from .config import Settings
from .search import QdrantBuscador, construir_documentos


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Index the catalog into Qdrant (hybrid dense+BM25).")
    ap.add_argument("--catalog", help="Path to catalog.json (default CATALOG_PATH or data/catalog/catalog.json)")
    ap.add_argument("--dry-run", action="store_true", help="Count documents without touching Qdrant")
    args = ap.parse_args(argv)

    s = Settings.from_env()
    cat = Catalog.load(args.catalog or s.catalog_path)
    docs = construir_documentos(cat)
    if args.dry_run:
        print(f"{len(docs)} documents ({len(cat.tables())} tables) would be indexed.")
        return 0
    if not s.qdrant_url:
        print("QDRANT_URL is not set; nothing to index (the server falls back to in-memory BM25).", file=sys.stderr)
        return 2
    n = QdrantBuscador(s).indexar(cat)
    print(f"Indexed {n} points into collection '{s.qdrant_collection}' at {s.qdrant_url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
