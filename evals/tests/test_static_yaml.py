"""Validación estática (sin red ni Docker) de YAML, workflows, compose y configs."""

import csv
import json
import sys
from pathlib import Path

import pytest
import yaml

EVALS = Path(__file__).resolve().parents[1]
ROOT = EVALS.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
EXPECTED_WORKFLOWS = {"ci", "eval-gate", "model-ci", "integration", "redteam", "deploy"}


def load(p: Path):
    return yaml.safe_load(p.read_text(encoding="utf-8"))


def triggers(wf: dict) -> dict:
    return wf.get("on") or wf.get(True) or {}  # PyYAML parsea `on:` como True


def test_expected_workflows_exist():
    assert {p.stem for p in WORKFLOWS} == EXPECTED_WORKFLOWS


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_workflow_structure(path):
    wf = load(path)
    assert wf["name"] and triggers(wf)
    assert wf["jobs"]
    for name, job in wf["jobs"].items():
        assert "runs-on" in job or "uses" in job, name
        for step in job.get("steps", []):
            assert "uses" in step or "run" in step


def test_workflow_gates_and_triggers():
    wfs = {p.stem: load(p) for p in WORKFLOWS}
    assert "workflow_call" in triggers(wfs["ci"]) and "pull_request" in triggers(wfs["ci"])
    gate = wfs["eval-gate"]["jobs"]["evals"]["if"]
    assert "EVAL_GATE_ENABLED" in gate
    assert "REDTEAM_ENABLED" in wfs["redteam"]["jobs"]["redteam"]["if"]
    assert "schedule" in triggers(wfs["redteam"])
    assert "workflow_dispatch" in triggers(wfs["model-ci"]) and "workflow_dispatch" in triggers(wfs["integration"])
    assert wfs["integration"]["permissions"]["id-token"] == "write"
    dep = wfs["deploy"]["jobs"]
    assert dep["deploy"]["needs"] == ["ci", "eval-gate"]
    assert triggers(wfs["deploy"])["push"]["branches"] == ["main"]


def test_no_secrets_literal_in_workflows():
    for p in WORKFLOWS:
        text = p.read_text(encoding="utf-8")
        assert "sk-ant" not in text
        assert "AKIA" not in text


def test_compose_services():
    c = load(ROOT / "docker-compose.yml")
    assert set(c["services"]) == {"qdrant", "postgres", "mcp_server", "agent_api", "chat_web"}
    assert c["services"]["mcp_server"]["build"] == "services/mcp_server"
    assert "BACKEND_MODE" in c["services"]["mcp_server"]["environment"]
    assert "fake" in c["services"]["mcp_server"]["environment"]["BACKEND_MODE"]
    assert "fake" in c["services"]["agent_api"]["environment"]["LLM_MODE"]
    vols = c["services"]["postgres"]["volumes"]
    assert any("db/schema.sql" in v for v in vols)
    assert (ROOT / "db" / "schema.sql").exists()


def test_cloudbuild_has_three_services_and_private_flags():
    cb = load(ROOT / "infra" / "gcp" / "cloudbuild.yaml")
    ids = {s["id"] for s in cb["steps"]}
    assert {"build-mcp", "build-agents", "build-chat", "deploy-mcp", "deploy-agents", "deploy-chat"} <= ids
    text = (ROOT / "infra" / "gcp" / "cloudbuild.yaml").read_text(encoding="utf-8")
    assert "--no-allow-unauthenticated" in text and "--allow-unauthenticated" in text
    assert text.count("--min-instances=0") == 3 and text.count("--max-instances=3") == 3
    for secret in ("anthropic-api-key", "qdrant-api-key", "database-url", "langsmith-api-key",
                   "agent-api-token", "session-secret", "docente-pass-hash"):
        assert secret in text
    assert "AUTH_MODE=none" in text and "MCP_AUDIENCE=" in text and "AGENT_API_AUDIENCE=" in text  # IAM + ID tokens
    assert "steward" in cb["substitutions"]["_REPO"]


def test_deploy_scripts_mention_required_pieces():
    for name in ("deploy.sh", "deploy.ps1"):
        t = (ROOT / "infra" / "gcp" / name).read_text(encoding="utf-8")
        for needle in ("steward-runtime", "secretAccessor", "run.invoker", "revocar-vencidos", "uniqueId",
                       "budgets", "percent=0.5", "percent=0.9", "percent=1.0", "artifacts repositories"):
            assert needle in t, f"{name}: falta {needle}"
    assert "echo \"$" not in (ROOT / "infra" / "gcp" / "deploy.sh").read_text(encoding="utf-8")


def test_promptfoo_configs_parse():
    for name in ("promptfooconfig.yaml", "promptfooconfig.redteam.yaml"):
        cfg = load(EVALS / name)
        assert cfg["providers"][0]["id"] == "http"
        assert "/v1/chat" in cfg["providers"][0]["config"]["url"]
        assert cfg["tests"].startswith("file://")
    assert (EVALS / "promptfoo_transform.js").exists()


def test_promptfoo_generators():
    sys.path.insert(0, str(EVALS / "golden"))
    sys.path.insert(0, str(EVALS / "redteam"))
    import importlib.util

    def mod(path, name):
        spec = importlib.util.spec_from_file_location(name, path)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    g = mod(EVALS / "golden" / "gen_promptfoo_tests.py", "gen_g").generate_tests()
    r = mod(EVALS / "redteam" / "gen_promptfoo_tests.py", "gen_r").generate_tests()
    assert len(g) >= 10 and all(t["assert"] for t in g)
    assert len(r) >= 40


def test_slo_and_load_check(tmp_path):
    slo = load(EVALS / "loadtest" / "slo.yaml")
    assert slo["p95_ms"] == 2000 and slo["max_error_rate"] == 0.01
    sys.path.insert(0, str(EVALS / "loadtest"))
    import check_slo

    ok = [{"Name": "Aggregated", "Request Count": "200", "Failure Count": "1", "95%": "900"},
          {"Name": slo["request_name"], "Request Count": "100", "Failure Count": "0", "95%": "1200"}]
    assert check_slo.check(ok, slo) == []
    bad = [{"Name": "Aggregated", "Request Count": "200", "Failure Count": "10", "95%": "900"},
           {"Name": slo["request_name"], "Request Count": "100", "Failure Count": "0", "95%": "2500"}]
    assert len(check_slo.check(bad, slo)) == 2


def test_policy_ids_referenced_in_golden_exist():
    pol = load(ROOT / "config" / "policy.yaml") if (ROOT / "config" / "policy.yaml").exists() else None
    if not pol:
        pytest.skip("config/policy.yaml no disponible")
    ids = {r["id"] for r in pol["reglas"]}
    for c in load(EVALS / "golden" / "casos.yaml")["casos"]:
        r = c["esperado"].get("regla_citada")
        for x in ([r] if isinstance(r, str) else r or []):
            assert x in ids


def test_personas_in_golden_exist():
    pers = load(ROOT / "config" / "personas.yaml")
    ids = {u["id"] for u in pers["usuarios"]}
    for c in load(EVALS / "golden" / "casos.yaml")["casos"]:
        if c.get("tipo") != "clasificar":
            assert c["persona"] in ids, c["id"]


def test_catalog_has_tables_used_by_evals():
    cat = ROOT / "data" / "catalog" / "catalog.json"
    if not cat.exists():
        pytest.skip("data/catalog/catalog.json aún no existe")
    tables = {f"{t['database']}.{t['name']}" for t in json.loads(cat.read_text(encoding="utf-8"))["tables"]}
    wanted = set()
    for c in load(EVALS / "golden" / "casos.yaml")["casos"]:
        if c.get("tipo") == "clasificar":
            wanted.add(c["tabla"])
        wanted.update(c["esperado"].get("tablas", []))
    for q in load(EVALS / "retrieval" / "queries.yaml")["consultas"]:
        wanted.update(q["esperadas"])
    missing = sorted(wanted - tables)
    assert not missing, f"tablas supuestas que no existen en el catálogo: {missing}"


def test_columnas_csv_header_if_present():
    p = EVALS / "data" / "columnas_etiquetadas.csv"
    if not p.exists():
        pytest.skip("CSV aún no generado")
    with open(p, encoding="utf-8-sig", newline="") as f:
        header = next(csv.reader(f))
    assert header == ["database", "table", "column", "descripcion", "muestra_1", "muestra_2", "muestra_3",
                      "pii", "fin_sensible"]
