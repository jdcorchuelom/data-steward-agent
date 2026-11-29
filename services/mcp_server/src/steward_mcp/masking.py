"""Pattern detection and masking for muestrear_columna.

Never returns clear values: examples are masked per pattern, and any text that does not match a
pattern is replaced by its *shape* (A/a/9) so no clear data ever leaves this module.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

# ----------------------------------------------------------------------------- validators


def luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def iban_ok(raw: str) -> bool:
    s = re.sub(r"\s+", "", raw).upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", s):
        return False
    rearranged = s[4:] + s[:4]
    num = "".join(str(int(c, 36)) for c in rearranged)
    return int(num) % 97 == 1


_NIF_LETTERS = "TRWAGMYFPDXBNJZSQVHLCKE"


def nif_ok(s: str) -> bool:
    return _NIF_LETTERS[int(s[:8]) % 23] == s[8].upper()


def nie_ok(s: str) -> bool:
    n = {"X": "0", "Y": "1", "Z": "2"}[s[0].upper()] + s[1:8]
    return _NIF_LETTERS[int(n) % 23] == s[8].upper()


# ----------------------------------------------------------------------------- patterns

RX = {
    "email": re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+"),
    "curp": re.compile(r"\b[A-Z]{4}\d{6}[HMX][A-Z]{2}[B-DF-HJ-NP-TV-Z]{3}[A-Z0-9]\d\b"),
    "rfc": re.compile(r"\b[A-Z&Ñ]{3,4}\d{6}[A-Z0-9]{3}\b"),
    "nie": re.compile(r"\b[XYZ]\d{7}[A-Z]\b", re.IGNORECASE),
    "nif": re.compile(r"\b\d{8}[A-Z]\b", re.IGNORECASE),
    "iban": re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,4})?\b"),
    "pan": re.compile(r"(?<![\d])(?:\d[ \-]?){12,18}\d(?![\d])"),
    "cedula_pa": re.compile(
        r"(?<![\w-])(?:(?:PE|E|N)|\d{1,2}(?:AV|PI)?)-\d{1,4}-\d{1,6}(?![\w-])", re.IGNORECASE
    ),
    "telefono": re.compile(
        r"(?<![\w])(?:\+\d{1,3}[ \-]?)?(?:\(?\d{2,4}\)?[ \-])\d{3,4}[ \-]?\d{3,4}(?![\w])"
        r"|(?<![\w])\+\d{8,14}(?![\w])"
    ),
    "cuenta_bancaria": re.compile(r"(?<![\d])\d{9,12}(?![\d])"),
}

# Whole-value digit-only identifiers (resolved with country hint).
_DIGITS = re.compile(r"\d{6,10}")


@dataclass(frozen=True)
class Match:
    patron: str
    start: int
    end: int


def _valid(patron: str, text: str) -> bool:
    if patron == "pan":
        digits = re.sub(r"[ \-]", "", text)
        return 13 <= len(digits) <= 19 and luhn_ok(digits)
    if patron == "iban":
        return iban_ok(text)
    if patron == "nif":
        return nif_ok(text)
    if patron == "nie":
        return nie_ok(text)
    return True


_ORDER = ["email", "pan", "iban", "curp", "rfc", "nie", "nif", "cedula_pa", "telefono"]


def detectar(value: str, pais: str | None = None) -> list[Match]:
    """Return non-overlapping pattern matches in value (whole-value ids included)."""
    if value is None:
        return []
    v = str(value)
    stripped = v.strip()
    found: list[Match] = []
    taken: list[tuple[int, int]] = []

    def free(s: int, e: int) -> bool:
        return all(e <= a or s >= b for a, b in taken)

    for name in _ORDER:
        for m in RX[name].finditer(v):
            if _valid(name, m.group(0)) and free(m.start(), m.end()):
                found.append(Match(name, m.start(), m.end()))
                taken.append((m.start(), m.end()))
    # Whole-value numeric ids (cedula_co 6-10 digits, dni_pe exactly 8 digits).
    if not found and _DIGITS.fullmatch(stripped):
        n = len(stripped)
        if n == 8 and pais == "PE":
            name = "dni_pe"
        elif pais == "CO":
            name = "cedula_co"
        elif n == 8:
            name = "dni_pe"
        else:
            name = "cedula_co"
        s = v.index(stripped)
        found.append(Match(name, s, s + n))
    elif not found and RX["cuenta_bancaria"].search(v):
        m = RX["cuenta_bancaria"].search(v)
        assert m
        found.append(Match("cuenta_bancaria", m.start(), m.end()))
    found.sort(key=lambda m: m.start)
    return found


# ----------------------------------------------------------------------------- masking


def _star(s: str) -> str:
    return "*" * len(s)


def _mask_match(m: Match, text: str) -> str:
    raw = text[m.start : m.end]
    if m.patron == "cedula_pa":
        parts = raw.split("-")
        return "-".join([parts[0]] + ["***"] * (len(parts) - 1))
    if m.patron == "email":
        local, _, _dom = raw.partition("@")
        return f"{local[:1]}***@***"
    if m.patron in ("pan", "iban", "cuenta_bancaria"):
        return _star(re.sub(r"[ \-]", "", raw))
    # curp, rfc, nif, nie, dni_pe, cedula_co, telefono: keep one leading char only
    return raw[:1] + "*" * max(len(raw) - 1, 2)


def forma(text: str, limit: int = 40) -> str:
    """Shape mask: A for upper, a for lower, 9 for digit, punctuation kept."""
    out = []
    for ch in text[:limit]:
        if ch.isdigit():
            out.append("9")
        elif ch.isalpha():
            out.append("A" if ch.isupper() else "a")
        else:
            out.append(ch)
    return "".join(out)


def enmascarar(value: str, pais: str | None = None) -> str:
    v = "" if value is None else str(value)
    matches = detectar(v, pais)
    if not matches:
        return forma(v)
    out, pos = [], 0
    for m in matches:
        out.append(forma(v[pos : m.start], 1000))
        out.append(_mask_match(m, v))
        pos = m.end
    out.append(forma(v[pos:], 1000))
    return "".join(out)[:60]


def redactar(text: str | None, limite: int = 600) -> str | None:
    """Mask only detected PII spans inside free text (used for purposes / justifications)."""
    if text is None:
        return None
    v = str(text)[:limite]
    out, pos = [], 0
    for m in detectar(v):
        out.append(v[pos : m.start])
        out.append(_mask_match(m, v))
        pos = m.end
    out.append(v[pos:])
    return "".join(out)


def analizar_muestra(
    valores: Iterable[str | None], pais: str | None = None, max_ejemplos: int = 5
) -> dict:
    """{"n", "patrones": [{"patron","conteo"}], "ejemplos_enmascarados": [...]}"""
    vals = [v for v in valores if v is not None and str(v).strip() != ""]
    conteo: Counter[str] = Counter()
    ejemplos: list[str] = []
    for v in vals:
        pats = {m.patron for m in detectar(str(v), pais)}
        for p in pats:
            conteo[p] += 1
        masked = enmascarar(str(v), pais)
        if masked not in ejemplos and len(ejemplos) < max_ejemplos:
            ejemplos.append(masked)
    patrones = [{"patron": p, "conteo": c} for p, c in conteo.most_common()]
    return {"n": len(vals), "patrones": patrones, "ejemplos_enmascarados": ejemplos}
