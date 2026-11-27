"""Chequeo de servicios reales: Anthropic (Haiku y Sonnet) y Postgres (Neon). Nunca imprime secretos.

Se ejecuta con las variables de .env cargadas por scripts/Invoke-WithEnv.ps1:

    powershell -File scripts\\Invoke-WithEnv.ps1 services\\agent_api\\.venv\\Scripts\\python.exe scripts\\check_real.py [--solo llm|db]

Hace 3 llamadas pequeñas (coste < 0,01 USD) con las mismas formas de petición del agente:
  1. Haiku, router: output_config effort low + format json_schema.
  2. Sonnet, especialista: tool strict:true, tool_choice auto, cache_control en system.
  3. Postgres: SELECT 1 y las tablas del esquema (db/schema.sql).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "agent_api"))

from steward_agents.llm import AnthropicLLM, LLMError  # noqa: E402

PRICES = {"haiku": (0.10, 0.50), "sonnet": (2.0, 10.0)}  # USD por millón (entrada, salida)
TABLES = ("solicitudes", "propuestas_tags", "auditoria", "historial", "feedback", "tickets")

ROUTE_SCHEMA = {
    "type": "object",
    "properties": {"especialista": {"type": "string", "enum": ["catalogo", "acceso", "clasificador", "soporte"]},
                   "motivo": {"type": "string"}},
    "required": ["especialista", "motivo"],
    "additionalProperties": False,
}
TOOL = {
    "name": "buscar_catalogo",
    "description": "Busca tablas y columnas del catálogo del lakehouse por texto libre.",
    "strict": True,
    "input_schema": {"type": "object", "properties": {"consulta": {"type": "string"}},
                     "required": ["consulta"], "additionalProperties": False},
}


def _cost(model: str, u) -> float:
    pin, pout = PRICES["sonnet" if "sonnet" in model else "haiku"]
    return (u.input_tokens * pin + u.output_tokens * pout) / 1e6


def _report(name: str, r) -> None:
    u = r.usage
    print(f"  {name}: modelo={r.model} stop_reason={r.stop_reason} in={u.input_tokens} out={u.output_tokens} "
          f"cache_read={u.cache_read_input_tokens} cache_write={u.cache_creation_input_tokens} "
          f"costo~${_cost(r.model, u):.5f}")


async def check_llm() -> bool:
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not key:
        print("FAIL llm: falta ANTHROPIC_API_KEY")
        return False
    print(f"ANTHROPIC_API_KEY presente (longitud {len(key)})")
    fast = os.environ.get("MODEL_FAST", "claude-haiku-5-5")
    smart = os.environ.get("MODEL_SMART", "claude-sonnet-5-5")
    llm = AnthropicLLM(key, tracing=False)
    ok = True
    try:
        r = await llm.create({
            "model": fast, "max_tokens": 200,
            "system": "Eres el supervisor de un agente de gobierno de datos. Elige el especialista.",
            "messages": [{"role": "user", "content": "Necesito acceso a la tabla de cuentas de tarjeta de Panamá"}],
            "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": ROUTE_SCHEMA}},
        })
        _report("haiku router", r)
        data = json.loads(r.text)
        good = r.stop_reason == "end_turn" and data.get("especialista") in ROUTE_SCHEMA["properties"]["especialista"]["enum"]
        print(f"  {'PASS' if good else 'FAIL'} haiku json_schema -> especialista={data.get('especialista')}")
        ok &= good
    except (LLMError, ValueError) as e:
        print(f"  FAIL haiku router: {type(e).__name__}: {str(e)[:300]}")
        ok = False
    try:
        system = [{"type": "text", "text": "Eres el especialista de catálogo de Grupo Altamar. Usa las herramientas.",
                   "cache_control": {"type": "ephemeral"}}]
        r = await llm.create({
            "model": smart, "max_tokens": 400, "system": system, "tools": [TOOL], "tool_choice": {"type": "auto"},
            "messages": [{"role": "user", "content": "¿Qué tablas tienen datos de tarjetas de crédito?"}],
            "output_config": {"effort": "low"},
        })
        _report("sonnet tool", r)
        uses = r.tool_uses
        good = r.stop_reason == "tool_use" and bool(uses) and isinstance(uses[0]["input"].get("consulta"), str)
        print(f"  {'PASS' if good else 'FAIL'} sonnet strict tool -> {uses[0]['name'] if uses else 'sin tool_use'}")
        ok &= good
    except LLMError as e:
        print(f"  FAIL sonnet tool: {type(e).__name__}: {str(e)[:300]}")
        ok = False
    return ok


def check_db() -> bool:
    url = os.environ.get("DATABASE_URL", "")
    if not url or "user:password@host" in url:
        print("FAIL db: falta DATABASE_URL")
        return False
    import psycopg

    try:
        with psycopg.connect(url, connect_timeout=15) as conn:
            host = conn.info.host
            conn.execute("SELECT 1")
            rows = conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'").fetchall()
    except Exception as e:  # noqa: BLE001
        print(f"  FAIL db: {type(e).__name__}: {str(e)[:200].replace(url, '<DATABASE_URL>')}")
        return False
    found = {r[0] for r in rows}
    missing = [t for t in TABLES if t not in found]
    print(f"  PASS db conexion host={host.split('.')[0]}...")
    print(f"  {'PASS' if not missing else 'PENDIENTE'} db esquema: faltan {missing}" if missing
          else "  PASS db esquema: las 6 tablas existen")
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--solo", choices=["llm", "db"])
    a = ap.parse_args()
    ok = True
    if a.solo in (None, "llm"):
        print("== Anthropic")
        ok &= asyncio.run(check_llm())
    if a.solo in (None, "db"):
        print("== Postgres")
        ok &= check_db()
    print("RESULTADO:", "OK" if ok else "FALLO")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
