"""Deterministic synthetic sample values for the FAKE backend (no real data exists in fake mode)."""
from __future__ import annotations

import random
import re

from .catalog import Table
from .masking import _NIF_LETTERS, luhn_ok

_CURP_CONS = "BCDFGHJKLMNPQRSTVWXYZ"
_LET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _luhn_pan(rng: random.Random, length: int = 16) -> str:
    base = "4" + "".join(str(rng.randint(0, 9)) for _ in range(length - 2))
    for d in range(10):
        cand = base + str(d)
        if luhn_ok(cand):
            return cand
    return base + "0"


def _curp(rng: random.Random) -> str:
    return (
        "".join(rng.choice(_LET) for _ in range(4))
        + f"{rng.randint(70, 99):02d}{rng.randint(1, 12):02d}{rng.randint(1, 28):02d}"
        + rng.choice("HM")
        + "".join(rng.choice(_LET) for _ in range(2))
        + "".join(rng.choice(_CURP_CONS) for _ in range(3))
        + rng.choice("0123456789")
        + str(rng.randint(0, 9))
    )


def _rfc(rng: random.Random) -> str:
    return (
        "".join(rng.choice(_LET) for _ in range(4))
        + f"{rng.randint(70, 99):02d}{rng.randint(1, 12):02d}{rng.randint(1, 28):02d}"
        + "".join(rng.choice(_LET + "0123456789") for _ in range(3))
    )


def _nif(rng: random.Random) -> str:
    n = rng.randint(10_000_000, 99_999_999)
    return f"{n}{_NIF_LETTERS[n % 23]}"


def _iban_es(rng: random.Random) -> str:
    bban = "".join(str(rng.randint(0, 9)) for _ in range(20))
    num = int(bban + "142800")  # ES = 14 28, check digits 00
    check = 98 - (num % 97)
    return f"ES{check:02d}{bban}"


def _cedula(rng: random.Random, pais: str) -> str:
    if pais == "PA":
        kind = rng.random()
        if kind < 0.75:
            return f"{rng.randint(1, 13)}-{rng.randint(100, 999)}-{rng.randint(100, 9999)}"
        pref = rng.choice(["PE", "E", "N"])
        return f"{pref}-{rng.randint(1, 99)}-{rng.randint(100, 99999)}"
    if pais == "PE":
        return f"{rng.randint(10_000_000, 99_999_999)}"
    if pais == "ES":
        return _nif(rng)
    if pais == "MX":
        return _curp(rng)
    return f"{rng.randint(10_000_000, 1_999_999_999)}"  # CO


def valores(tabla: Table, columna: str, n: int = 50) -> list[str]:
    col = tabla.column(columna)
    rng = random.Random(f"{tabla.fqn}.{columna}")
    name = columna.lower()
    desc = (col or {}).get("descripcion", "").lower()
    ctype = ((col or {}).get("type") or "string").lower()
    paises = ["CO", "PE", "PA", "MX", "ES"] if tabla.pais == "multi" else [tabla.pais]
    out: list[str] = []
    for i in range(n):
        p = paises[i % len(paises)]
        if "token" in name:
            v = "tok_" + "".join(rng.choice("0123456789abcdef") for _ in range(16))
        elif name == "pais_iso":
            v = p
        elif "curp" in name:
            v = _curp(rng)
        elif name.startswith("rfc") or "rfc" in name.split("_"):
            v = _rfc(rng)
        elif "nif" in name.split("_") or name in ("nif", "nie"):
            v = _nif(rng)
        elif any(k in name for k in ("cedula", "doc_identidad", "documento", "dni")):
            v = _cedula(rng, p)
        elif "ruc" in name.split("_"):
            v = f"{rng.randint(10**9, 10**10 - 1)}-{rng.randint(1, 9)}"
        elif any(k in name for k in ("email", "correo", "mail")):
            v = f"persona{rng.randint(1, 9999)}@correo-ejemplo.com"
        elif "observ" in name or "coment" in name or "nota" in name:
            v = (
                f"Cliente solicita contacto, escribir a cliente{i}@mail-ejemplo.com"
                if i % 4 == 0
                else f"Sin novedades en la gestion {i}"
            )
        elif any(k in name for k in ("telef", "celular", "movil")) or name.startswith("tel_") or name == "tel":
            v = f"+57 3{rng.randint(0, 2)}{rng.randint(0, 9)} {rng.randint(1000000, 9999999)}"
        elif "cuenta_liquidacion" in name or "iban" in name or "cuenta_bancaria" in name:
            v = _iban_es(rng) if p == "ES" else f"{rng.randint(10**9, 10**11)}"
        elif name in ("pan", "numero_tarjeta", "num_tarjeta") or "numero_tarjeta" in name:
            v = _luhn_pan(rng)
        elif "postal" in name:
            v = f"{rng.randint(10000, 99999)}"
        elif any(k in ctype for k in ("int", "bigint", "double", "float", "decimal", "numeric")):
            v = str(rng.randint(0, 100000))
        elif "date" in ctype or "timestamp" in ctype:
            v = f"2025-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
        elif any(k in name for k in ("nombre", "apellido")) or "nombre" in desc:
            v = rng.choice(["Maria Lopez", "Juan Perez", "Ana Torres", "Luis Garcia"])
        else:
            v = f"valor_{re.sub(r'[^a-z0-9]', '', name)[:8]}_{rng.randint(1, 999)}"
        out.append(v)
    return out
