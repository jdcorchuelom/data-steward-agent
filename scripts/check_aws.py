"""Chequeo del backend AWS real del MCP (Glue, Athena, Lake Formation), sin LLM.

Usa las credenciales del perfil local (AWS_PROFILE, por defecto `default`) y los ARNs de .env:

    powershell -File scripts\\Invoke-WithEnv.ps1 services\\mcp_server\\.venv\\Scripts\\python.exe scripts\\check_aws.py

Flujo (deja AWS como estaba: el grant de prueba se revoca al final):
  1. obtener_tabla (Glue, rol reader)
  2. muestrear_columna (Athena, rol reader)
  3. verificar_acceso andres -> debe estar DENEGADO
  4. otorgar a andres con filtro PA y sin pan_token (rol executor)
  5. verificar_acceso andres -> permitido, solo PA, sin pan_token
  6. listar_permisos andres
  7. revocar y verificar que vuelve a DENEGADO
"""
from __future__ import annotations

import os
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "mcp_server" / "src"))
os.environ.setdefault("AWS_PROFILE", "default")
os.environ["AWS_AUTH_MODE"] = "sts"

from steward_mcp.backends.aws import AwsLakehouse  # noqa: E402
from steward_mcp.catalog import Catalog  # noqa: E402
from steward_mcp.config import Settings  # noqa: E402

TABLA = "silver_credito.cuentas_tarjeta"
USUARIO = "andres"
ID_SOL = "SMOKE001"
results: list[tuple[bool, str]] = []


def step(name, fn):
    t0 = time.time()
    try:
        ok, detail = fn()
    except Exception as e:  # noqa: BLE001
        ok, detail = False, f"{type(e).__name__}: {str(e)[:400]}"
        traceback.print_exc(limit=2)
    results.append((ok, name))
    print(f"{'PASS' if ok else 'FAIL'} {name} ({time.time() - t0:.1f}s): {detail}", flush=True)
    return ok


def main() -> int:
    s = Settings.from_env()
    s.backend_mode = "aws"
    lh = AwsLakehouse(s, Catalog.load(s.catalog_path))

    def t_tabla():
        t = lh.obtener_tabla(TABLA)
        cols = {c["name"]: c for c in t["columnas"]}
        pan = cols.get("pan_token", {})
        return ("pan_token" in cols, f"{len(cols)} columnas, pan_token fin_sensible={pan.get('fin_sensible')}")

    def t_muestra():
        vals = lh.muestrear_columna(TABLA, "pais_iso", 5)
        return (len(vals) > 0, f"valores={vals}")

    def t_denegado():
        r = lh.verificar_acceso(USUARIO, TABLA)
        return (r["permitido"] is False, f"permitido={r['permitido']} error={str(r.get('error'))[:160]}")

    def t_otorgar():
        f = lh.otorgar(id_solicitud=ID_SOL, usuario=USUARIO, tabla=TABLA, filtro_pais="PA",
                       columnas_excluidas=["pan_token"], expira_en=datetime.now(timezone.utc) + timedelta(days=1))
        return (True, f"filtro={f}")

    def t_permitido():
        last = None
        for _ in range(6):  # Lake Formation puede tardar unos segundos en propagar
            r = lh.verificar_acceso(USUARIO, TABLA)
            last = r
            if r["permitido"]:
                break
            time.sleep(10)
        r = last
        ok = r["permitido"] and "pan_token" not in r["columnas_visibles"] and r["paises_visibles"] == ["PA"]
        return (ok, f"permitido={r['permitido']} paises={r['paises_visibles']} filas={r['filas_muestra']} "
                    f"pan_token_visible={'pan_token' in r['columnas_visibles']} error={str(r.get('error'))[:120]}")

    def t_listar():
        p = lh.listar_permisos(USUARIO)
        return (any(x["tabla"] == TABLA for x in p), f"{p}")

    def t_revocar():
        lh.revocar(id_solicitud=ID_SOL, usuario=USUARIO, tabla=TABLA)
        time.sleep(5)
        r = lh.verificar_acceso(USUARIO, TABLA)
        return (r["permitido"] is False, f"permitido tras revocar={r['permitido']}")

    step("1 glue obtener_tabla", t_tabla)
    step("2 athena muestrear (reader)", t_muestra)
    step("3 andres denegado antes del grant", t_denegado)
    granted = step("4 otorgar PA sin pan_token (executor)", t_otorgar)
    if granted:
        step("5 andres ve solo PA sin pan_token", t_permitido)
        step("6 listar_permisos", t_listar)
    step("7 revocar y volver a denegado", t_revocar)
    fails = [n for ok, n in results if not ok]
    print("RESULTADO:", "OK" if not fails else f"FALLO en {fails}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
