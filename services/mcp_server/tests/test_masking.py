from __future__ import annotations

import json

import pytest

from steward_mcp.masking import (
    analizar_muestra,
    detectar,
    enmascarar,
    iban_ok,
    luhn_ok,
    redactar,
)


def pats(value, pais=None):
    return {m.patron for m in detectar(value, pais)}


@pytest.mark.parametrize("v", ["8-123-456", "PE-1-234", "E-8-12345", "N-12-345", "4-715-1234"])
def test_cedula_pa(v):
    assert pats(v) == {"cedula_pa"}


def test_cedula_pa_mask_keeps_first_group():
    assert enmascarar("8-123-456") == "8-***-***"


def test_dni_vs_cedula_co_by_country_hint():
    assert pats("12345678", "PE") == {"dni_pe"}
    assert pats("12345678", "CO") == {"cedula_co"}
    assert pats("1020304050", None) == {"cedula_co"}


def test_curp_rfc():
    assert pats("GOMC850612HDFRRL09") == {"curp"}
    assert pats("GOMC850612AB3") == {"rfc"}


def test_nif_nie_check_letters():
    assert pats("12345678Z") == {"nif"}
    assert "nif" not in pats("12345678A")  # wrong control letter
    assert pats("X1234567L") == {"nie"}


def test_email_and_phone():
    assert pats("juan.perez@example.com") == {"email"}
    assert pats("+57 300 1234567") == {"telefono"}


def test_pan_luhn():
    assert luhn_ok("4111111111111111")
    assert pats("4111 1111 1111 1111") == {"pan"}
    assert "pan" not in pats("4111 1111 1111 1112")


def test_iban():
    assert iban_ok("ES9121000418450200051332")
    assert pats("ES91 2100 0418 4502 0005 1332") == {"iban"}


def test_embedded_email_in_free_text():
    v = "Llamar a juan.perez@example.com despues de las 5"
    assert pats(v) == {"email"}
    assert "juan.perez" not in enmascarar(v)


def test_analizar_muestra_counts_and_never_clear():
    vals = ["8-123-456"] * 3 + ["PE-1-234", "E-8-12345", "texto libre Pedro Gomez", None, ""]
    r = analizar_muestra(vals)
    assert r["n"] == 6
    assert r["patrones"][0] == {"patron": "cedula_pa", "conteo": 5}
    blob = json.dumps(r)
    for clear in ["123-456", "Pedro", "Gomez", "12345", "PE-1-234"]:
        assert clear not in blob
    assert "8-***-***" in r["ejemplos_enmascarados"]


def test_non_pattern_text_is_shape_masked():
    out = enmascarar("Maria Lopez")
    assert out == "Aaaaa Aaaaa"


def test_pan_and_account_fully_starred():
    assert set(enmascarar("4111 1111 1111 1111")) == {"*"}
    assert "9121" not in enmascarar("ES91 2100 0418 4502 0005 1332")


def test_redactar_masks_only_pii_spans():
    out = redactar("Para campana, contactar a ana@x.com del equipo")
    assert "ana@x.com" not in out and "Para campana" in out
