"""Revoca en AWS los grants del steward (data cell filters stw_*) de uno o varios usuarios. Util para
resetear la demo o limpiar despues de un smoke real.

    powershell -File scripts\\Invoke-WithEnv.ps1 services\\mcp_server\\.venv\\Scripts\\python.exe scripts\\cleanup_grants.py andres [sofia ...]
    ... cleanup_grants.py --todos     # todos los usuarios de config/personas.yaml
    ... cleanup_grants.py andres --dry-run
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "mcp_server" / "src"))
os.environ.setdefault("AWS_PROFILE", "default")
os.environ["AWS_AUTH_MODE"] = "sts"

import yaml  # noqa: E402

from steward_mcp.backends.aws import AwsLakehouse  # noqa: E402
from steward_mcp.catalog import Catalog  # noqa: E402
from steward_mcp.config import Settings  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("usuarios", nargs="*")
    ap.add_argument("--todos", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    s = Settings.from_env()
    usuarios = list(a.usuarios)
    if a.todos:
        usuarios = [u["id"] for u in yaml.safe_load(open(s.personas_path, encoding="utf-8"))["usuarios"]]
    if not usuarios:
        ap.error("indica usuarios o --todos")
    lh = AwsLakehouse(s, Catalog.load(s.catalog_path))
    total = 0
    for u in usuarios:
        for f in lh._filtros_tabla(u):
            sid = re.match(r"^stw_([A-Za-z0-9]{1,8})_", f["Name"]).group(1)
            tabla = f"{f['DatabaseName']}.{f['TableName']}"
            print(f"{'[dry-run] ' if a.dry_run else ''}revocar {u} {tabla} ({f['Name']})")
            if not a.dry_run:
                lh.revocar(id_solicitud=sid, usuario=u, tabla=tabla)
            total += 1
    print(f"{total} grant(s) {'encontrados' if a.dry_run else 'revocados'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
