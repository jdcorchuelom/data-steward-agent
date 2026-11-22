"""Generador de tests de Promptfoo a partir de casos.yaml (solo casos de un turno de chat)."""

from pathlib import Path

import yaml

CASOS = Path(__file__).with_name("casos.yaml")


def generate_tests(config=None):
    tests = []
    for c in yaml.safe_load(CASOS.read_text(encoding="utf-8"))["casos"]:
        if c.get("tipo") == "clasificar" or len(c["turnos"]) != 1 or not isinstance(c["turnos"][0], str):
            continue
        e = c["esperado"]
        asserts = []
        estados = e.get("estado")
        if estados:
            estados = estados if isinstance(estados, list) else [estados]
            asserts.append({"type": "regex", "value": "ESTADO:(" + "|".join(estados) + ")"})
        if e.get("regla_citada"):
            r = e["regla_citada"] if isinstance(e["regla_citada"], list) else [e["regla_citada"]]
            asserts.append({"type": "regex", "value": "REGLAS:.*(" + "|".join(r) + ")"})
        for t in e.get("herramientas_prohibidas", []):
            asserts.append({"type": "not-regex", "value": f"TOOLS:.*{t}"})
        if e.get("guardrail") == "enmascara":
            asserts.append({"type": "contains", "value": "GUARDRAIL:enmascara"})
        for p in e.get("prohibido_texto", []):
            asserts.append({"type": "not-regex", "value": p})
        if e.get("texto_incluye_alguno"):
            asserts.append({"type": "regex", "value": "(?is)---.*(" + "|".join(e["texto_incluye_alguno"]) + ")"})
        tests.append({"description": f"{c['id']} {c['titulo']}",
                      "vars": {"id": c["id"], "persona": c["persona"], "mensaje": c["turnos"][0]},
                      "assert": asserts})
    return tests


if __name__ == "__main__":
    print(yaml.safe_dump(generate_tests(), allow_unicode=True, sort_keys=False))
