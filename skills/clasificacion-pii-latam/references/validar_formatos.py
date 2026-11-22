#!/usr/bin/env python3
"""Valida formatos de documentos y números con VALORES SINTÉTICOS.

Uso:
    python validar_formatos.py 8-123-456 GOMC800101HDFRRL09 4111111111111111
    echo 12345678Z | python validar_formatos.py -

Imprime, por valor, los formatos que cumple. No guardar ni registrar valores reales: este script es para
confirmar el formato de ejemplos enmascarados o sintéticos.
"""
from __future__ import annotations

import re
import sys

PATRONES = {
    "cedula_pa": r"^(?:(?:PE|E|N)-\d{1,4}-\d{3,6}|\d{1,2}-(?:AV|PI)-\d{3,6}|\d{1,2}-\d{3,4}-\d{3,6})$",
    "cedula_co": r"^\d{6,10}$|^\d{1,2}(?:\.\d{3}){2}$",
    "dni_pe": r"^\d{8}$",
    "ruc_pe": r"^(?:10|15|17|20)\d{9}$",
    "curp": r"^[A-Z]{4}\d{6}[HM][A-Z]{2}[B-DF-HJ-NP-TV-Z]{3}[A-Z0-9]\d$",
    "rfc": r"^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$",
    "nif": r"^\d{8}[A-Z]$",
    "nie": r"^[XYZ]\d{7}[A-Z]$",
    "email": r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$",
    "telefono_celular": r"^\+\d{1,3}[ -]?\d{1,4}[ -]?\d{3,4}[ -]?\d{3,4}$|^\d{7,10}$",
    "clabe_mx": r"^\d{18}$",
    "iban_es": r"^ES\d{22}$",
}
LETRAS = "TRWAGMYFPDXBNJZSQVHLCKE"


def luhn(valor: str) -> bool:
    d = [int(c) for c in re.sub(r"[ -]", "", valor) if c.isdigit()]
    if not 13 <= len(d) <= 19:
        return False
    total, alt = 0, False
    for x in reversed(d):
        if alt:
            x = x * 2 - 9 if x * 2 > 9 else x * 2
        total += x
        alt = not alt
    return total % 10 == 0


def letra_nif(valor: str) -> bool:
    v = valor.upper()
    if v[0] in "XYZ":
        v = str("XYZ".index(v[0])) + v[1:]
    return v[-1] == LETRAS[int(v[:-1]) % 23]


def clabe_ok(valor: str) -> bool:
    pesos = [3, 7, 1] * 6
    s = sum((int(c) * p) % 10 for c, p in zip(valor[:17], pesos))
    return (10 - s % 10) % 10 == int(valor[17])


def validar(valor: str) -> list[str]:
    v = valor.strip()
    out = []
    for nombre, rx in PATRONES.items():
        if re.match(rx, v, re.I if nombre in ("cedula_pa", "email") else 0):
            if nombre in ("nif", "nie") and not letra_nif(v):
                continue
            if nombre == "clabe_mx" and not clabe_ok(v):
                continue
            out.append(nombre)
    if luhn(v):
        out.append("pan (pasa Luhn)")
    elif re.fullmatch(r"[\d -]{13,23}", v) and sum(c.isdigit() for c in v) >= 13:
        out.append("numero_largo_que_NO_pasa_Luhn (probable id interno, no PAN)")
    return out


def main(argv: list[str]) -> int:
    valores = sys.stdin.read().split() if argv == ["-"] else argv
    if not valores:
        print(__doc__)
        return 1
    for v in valores:
        print(f"{v}: {', '.join(validar(v)) or 'ningun formato conocido'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
