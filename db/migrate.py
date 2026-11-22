"""Aplica db/schema.sql a DATABASE_URL (psycopg 3). Idempotente: el esquema usa IF NOT EXISTS.

    py db/migrate.py              # usa la variable de entorno DATABASE_URL
    py db/migrate.py --dry-run    # solo muestra las sentencias
    py db/migrate.py --url postgresql://...

No lee archivos .env: exporta DATABASE_URL en tu shell (o usa --url).
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

SCHEMA = Path(__file__).resolve().parent / "schema.sql"
LOCK_KEY = 7_340_021  # pg_advisory_xact_lock: evita migraciones concurrentes


def split_statements(sql: str) -> list[str]:
    """Separa por ';' ignorando comentarios de línea. Válido para este esquema (sin cuerpos $$)."""
    no_comments = "\n".join(re.sub(r"--.*$", "", line) for line in sql.splitlines())
    return [s.strip() for s in no_comments.split(";") if s.strip()]


def migrate(url: str, sql: str, connect=None) -> int:
    stmts = split_statements(sql)
    if connect is None:
        import psycopg
        connect = psycopg.connect
    with connect(url) as conn:  # una transacción: todo o nada
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        for s in stmts:
            conn.execute(s)
    return len(stmts)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=None)
    ap.add_argument("--schema", default=str(SCHEMA))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    sql = Path(args.schema).read_text(encoding="utf-8")
    if args.dry_run:
        for s in split_statements(sql):
            print(s.split("\n")[0][:100] + " ...;")
        return 0
    url = args.url or os.environ.get("DATABASE_URL")
    if not url:
        print("Falta DATABASE_URL (variable de entorno) o --url", file=sys.stderr)
        return 2
    n = migrate(url, sql)
    print(f"OK: {n} sentencias aplicadas")
    return 0


if __name__ == "__main__":
    sys.exit(main())
