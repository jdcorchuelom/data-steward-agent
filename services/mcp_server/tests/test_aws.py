"""AwsLakehouse against botocore Stubber (no network, no AWS). Stubber also validates params
against the real service models, so these tests check the API shapes we send."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import boto3
import pytest
from botocore.stub import Stubber

from steward_mcp.backends.aws import AwsLakehouse
from steward_mcp.backends.base import nombre_filtro
from steward_mcp.config import Settings
from steward_mcp.errors import StewardError

ACCT = "123456789012"
TABLA = "silver_credito.cuentas_tarjeta"


def mk(service):
    c = boto3.client(service, region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="y")
    return c, Stubber(c)


@pytest.fixture()
def env(catalog):
    s = Settings()
    s.backend_mode = "aws"
    s.reader_role_arn = f"arn:aws:iam::{ACCT}:role/steward-reader"
    s.executor_role_arn = f"arn:aws:iam::{ACCT}:role/steward-grant-executor"
    s.persona_role_prefix = f"arn:aws:iam::{ACCT}:role/persona-"
    s.athena_results_s3 = "s3://bucket/athena-results/"
    stubs = {}
    clients = {}
    for key in [
        ("glue", "reader"), ("lakeformation", "reader"), ("athena", "reader"),
        ("lakeformation", "executor"), ("athena", "persona-andres"), ("athena", "sampler"),
    ]:
        c, st = mk(key[0])
        clients[key] = c
        stubs[key] = st
    lh = AwsLakehouse(s, catalog, clients=clients, sleep=lambda _x: None)
    yield lh, stubs
    for st in stubs.values():
        st.deactivate()


def activate(stubs, key):
    stubs[key].activate()
    return stubs[key]


def athena_ok(st, sql_contains, columns, rows, db="silver_credito", qid="q1"):
    st.add_response(
        "start_query_execution",
        {"QueryExecutionId": qid},
        {
            "QueryString": sql_contains,
            "WorkGroup": "wg_governance",
            "QueryExecutionContext": {"Database": db},
            "ResultConfiguration": {"OutputLocation": "s3://bucket/athena-results/"},
        },
    )
    st.add_response("get_query_execution", {"QueryExecution": {"QueryExecutionId": qid, "Status": {"State": "SUCCEEDED"}}},
                    {"QueryExecutionId": qid})
    st.add_response(
        "get_query_results",
        {
            "ResultSet": {
                "Rows": [{"Data": [{"VarCharValue": c} for c in columns]}]
                + [{"Data": [{"VarCharValue": v} for v in r]} for r in rows],
                "ResultSetMetadata": {"ColumnInfo": [{"Name": c, "Type": "varchar"} for c in columns]},
            }
        },
        {"QueryExecutionId": qid},
    )


def test_otorgar_creates_filter_and_grants(env):
    lh, stubs = env
    lf = activate(stubs, ("lakeformation", "executor"))
    fname = nombre_filtro("abcd1234-0000", TABLA, "andres")
    lf.add_response(
        "create_data_cells_filter",
        {},
        {
            "TableData": {
                "TableCatalogId": ACCT,
                "DatabaseName": "silver_credito",
                "TableName": "cuentas_tarjeta",
                "Name": fname,
                "RowFilter": {"FilterExpression": "pais_iso = 'PA'"},
                "ColumnWildcard": {"ExcludedColumnNames": ["pan_token"]},
            }
        },
    )
    principal = {"DataLakePrincipalIdentifier": f"arn:aws:iam::{ACCT}:role/persona-andres"}
    lf.add_response(
        "grant_permissions",
        {},
        {
            "Principal": principal,
            "Resource": {
                "DataCellsFilter": {
                    "TableCatalogId": ACCT, "DatabaseName": "silver_credito",
                    "TableName": "cuentas_tarjeta", "Name": fname,
                }
            },
            "Permissions": ["SELECT"],
        },
    )
    lf.add_response(
        "grant_permissions",
        {},
        {
            "Principal": principal,
            "Resource": {"Table": {"CatalogId": ACCT, "DatabaseName": "silver_credito", "Name": "cuentas_tarjeta"}},
            "Permissions": ["DESCRIBE"],
        },
    )
    out = lh.otorgar(
        id_solicitud="abcd1234-0000", usuario="andres", tabla=TABLA, filtro_pais="PA",
        columnas_excluidas=["pan_token"], expira_en=datetime.now(UTC) + timedelta(days=30),
    )
    assert out == fname
    lf.assert_no_pending_responses()


def test_otorgar_all_rows_no_exclusions_uses_wildcards_and_is_idempotent(env):
    lh, stubs = env
    lf = activate(stubs, ("lakeformation", "executor"))
    fname = nombre_filtro("abcd1234-0000", "gold_riesgo.cartera_mensual_pa", "andres")
    lf.add_client_error("create_data_cells_filter", "AlreadyExistsException")
    lf.add_response("grant_permissions", {})
    lf.add_response("grant_permissions", {})
    out = lh.otorgar(
        id_solicitud="abcd1234-0000", usuario="andres", tabla="gold_riesgo.cartera_mensual_pa",
        filtro_pais=None, columnas_excluidas=[], expira_en=datetime.now(UTC),
    )
    assert out == fname
    lf.assert_no_pending_responses()


def test_otorgar_error_maps_to_steward_error(env):
    lh, stubs = env
    lf = activate(stubs, ("lakeformation", "executor"))
    lf.add_client_error("create_data_cells_filter", "AccessDeniedException")
    with pytest.raises(StewardError) as e:
        lh.otorgar(id_solicitud="abcd1234", usuario="andres", tabla=TABLA, filtro_pais="PA",
                   columnas_excluidas=[], expira_en=datetime.now(UTC))
    assert e.value.code == "backend_error"


def test_revocar_deletes_filter_and_describe(env):
    lh, stubs = env
    lf = activate(stubs, ("lakeformation", "executor"))
    lf.add_response("revoke_permissions", {})
    lf.add_response("delete_data_cells_filter", {})
    lf.add_response("list_data_cells_filter", {"DataCellsFilters": []})
    lf.add_response("revoke_permissions", {})  # DESCRIBE, no other filters remain
    lh.revocar(id_solicitud="abcd1234-0000", usuario="andres", tabla=TABLA)
    lf.assert_no_pending_responses()


def test_verificar_acceso_allowed_masks_values(env):
    lh, stubs = env
    at = activate(stubs, ("athena", "persona-andres"))
    lfr = activate(stubs, ("lakeformation", "executor"))
    athena_ok(at, 'SELECT * FROM "silver_credito"."cuentas_tarjeta" LIMIT 5',
              ["id_cuenta", "pais_iso", "id_cliente", "saldo"],
              [["c1", "PA", "cli-1", "10.5"], ["c2", "PA", "ana@x.com", "7"]])
    fn = nombre_filtro("abcd1234-0000", TABLA, "andres")
    ref = {"TableCatalogId": ACCT, "DatabaseName": "silver_credito", "TableName": "cuentas_tarjeta", "Name": fn}
    otro = nombre_filtro("abcd1234-0000", TABLA, "sofia")  # filtro de otra persona: se ignora
    lfr.add_response("list_data_cells_filter", {"DataCellsFilters": [
        dict(ref), {**ref, "Name": otro}, {**ref, "Name": "filtro_no_steward"}]}, {})
    lfr.add_response("get_data_cells_filter", {"DataCellsFilter": {
        "TableCatalogId": ACCT, "DatabaseName": "silver_credito", "TableName": "cuentas_tarjeta", "Name": fn,
        "RowFilter": {"FilterExpression": "pais_iso = 'PA'"},
        "ColumnWildcard": {"ExcludedColumnNames": ["pan_token"]}}})
    r = lh.verificar_acceso("andres", TABLA)
    assert r["permitido"] is True
    assert "pan_token" not in r["columnas_visibles"]
    assert r["paises_visibles"] == ["PA"]
    assert r["muestra"][0]["id_cliente"] == "***"  # catalog says pii=indirecta -> masked
    assert all(row["pais_iso"] == "PA" for row in r["muestra"])


def test_verificar_acceso_denied_from_lake_formation_message(env):
    lh, stubs = env
    at = activate(stubs, ("athena", "persona-andres"))
    at.add_response("start_query_execution", {"QueryExecutionId": "q9"})
    at.add_response("get_query_execution", {"QueryExecution": {"QueryExecutionId": "q9", "Status": {
        "State": "FAILED", "StateChangeReason": "Insufficient Lake Formation permission(s) on cuentas_tarjeta"}}})
    r = lh.verificar_acceso("andres", TABLA)
    assert r["permitido"] is False and "AccessDenied" in r["error"]
    assert r["columnas_visibles"] == []


def test_verificar_acceso_denied_from_client_error(env):
    lh, stubs = env
    at = activate(stubs, ("athena", "persona-andres"))
    at.add_client_error("start_query_execution", "AccessDeniedException")
    r = lh.verificar_acceso("andres", TABLA)
    assert r["permitido"] is False


def test_muestrear_columna_uses_sampler_and_validates_identifier(env):
    lh, stubs = env
    at = activate(stubs, ("athena", "sampler"))
    athena_ok(at, 'SELECT "id_cliente" FROM "silver_credito"."cuentas_tarjeta" LIMIT 50',
              ["id_cliente"], [["a"], ["b"]])
    assert lh.muestrear_columna(TABLA, "id_cliente", 50) == ["a", "b"]
    with pytest.raises(StewardError):
        lh.muestrear_columna(TABLA, 'x"; DROP TABLE y; --', 50)


def test_obtener_tabla_merges_glue_and_lf_tags(env):
    lh, stubs = env
    g = activate(stubs, ("glue", "reader"))
    lf = activate(stubs, ("lakeformation", "reader"))
    g.add_response("get_table", {"Table": {"Name": "cuentas_tarjeta", "StorageDescriptor": {"Columns": [
        {"Name": "pan_token", "Type": "string", "Comment": "token"}, {"Name": "pais_iso", "Type": "string"}]}}},
        {"DatabaseName": "silver_credito", "Name": "cuentas_tarjeta"})
    lf.add_response("get_resource_lf_tags", {
        "LFTagOnDatabase": [{"TagKey": "capa", "TagValues": ["silver"]}],
        "LFTagsOnTable": [{"TagKey": "pais", "TagValues": ["multi"]}, {"TagKey": "owner", "TagValues": ["ow_riesgo"]}],
        "LFTagsOnColumns": [{"Name": "pan_token", "LFTags": [{"TagKey": "fin_sensible", "TagValues": ["restringido"]}]}],
    }, {"Resource": {"Table": {"DatabaseName": "silver_credito", "Name": "cuentas_tarjeta"}}, "ShowAssignedLFTags": True})
    t = lh.obtener_tabla(TABLA)
    cols = {c["name"]: c for c in t["columnas"]}
    assert cols["pan_token"]["fin_sensible"] == "restringido" and cols["pais_iso"]["pii"] == "no"
    assert t["owner"] == "ow_riesgo" and t["capa"] == "silver"


def test_aplicar_tags(env):
    lh, stubs = env
    lf = activate(stubs, ("lakeformation", "executor"))
    lf.add_response("remove_lf_tags_from_resource", {"Failures": []})
    lf.add_response("add_lf_tags_to_resource", {"Failures": []}, {
        "Resource": {"TableWithColumns": {"CatalogId": ACCT, "DatabaseName": "silver_credito",
                                          "Name": "cuentas_tarjeta", "ColumnNames": ["id_cliente"]}},
        "LFTags": [{"TagKey": "pii", "TagValues": ["directa"]}, {"TagKey": "fin_sensible", "TagValues": ["no"]}]})
    lh.aplicar_tags(TABLA, "id_cliente", "directa", "no")
    lf.assert_no_pending_responses()


def test_aplicar_tags_failure_is_reported(env):
    lh, stubs = env
    lf = activate(stubs, ("lakeformation", "executor"))
    lf.add_response("remove_lf_tags_from_resource", {"Failures": []})
    lf.add_response("add_lf_tags_to_resource", {"Failures": [{"LFTag": {"CatalogId": ACCT, "TagKey": "pii", "TagValues": ["directa"]},
                                                              "Error": {"ErrorCode": "AccessDenied"}}]})
    with pytest.raises(StewardError):
        lh.aplicar_tags(TABLA, "id_cliente", "directa", "no")


def _sts_creds():
    return {"Credentials": {"AccessKeyId": "AKIAEXAMPLE1234567", "SecretAccessKey": "SK", "SessionToken": "TOKEN-EXAMPLE-0123456789",
                            "Expiration": datetime.now(UTC) + timedelta(hours=1)}}


def test_assume_role_path(catalog):
    s = Settings()
    s.reader_role_arn = f"arn:aws:iam::{ACCT}:role/steward-reader"
    sts, st = mk("sts")
    st.add_response("assume_role", _sts_creds(), {
        "RoleArn": s.reader_role_arn, "RoleSessionName": "steward-reader", "DurationSeconds": 3600})
    lh = AwsLakehouse(s, catalog, clients={("sts", None): sts})
    with st:
        creds = lh._assume(s.reader_role_arn, "steward-reader")
        assert creds["aws_session_token"] == "TOKEN-EXAMPLE-0123456789"
        lh._assume(s.reader_role_arn, "steward-reader")  # cached: no second STS call
    st.assert_no_pending_responses()


def test_assume_role_with_web_identity_path(catalog):
    s = Settings()
    s.aws_auth_mode = "web_identity"
    s.reader_role_arn = f"arn:aws:iam::{ACCT}:role/steward-reader"
    sts, st = mk("sts")
    st.add_response("assume_role_with_web_identity", _sts_creds(), {
        "RoleArn": s.reader_role_arn, "RoleSessionName": "steward-reader",
        "WebIdentityToken": "google-id-token", "DurationSeconds": 3600})
    lh = AwsLakehouse(s, catalog, clients={("sts", None): sts}, id_token_provider=lambda: "google-id-token")
    with st:
        assert lh._assume(s.reader_role_arn, "steward-reader")["aws_access_key_id"] == "AKIAEXAMPLE1234567"
    st.assert_no_pending_responses()


def test_assume_persona_denied_maps_to_not_permitted(catalog):
    s = Settings()
    s.reader_role_arn = f"arn:aws:iam::{ACCT}:role/steward-reader"
    s.persona_role_prefix = f"arn:aws:iam::{ACCT}:role/persona-"
    sts, st = mk("sts")
    sts_r, st_r = mk("sts")
    st.add_response("assume_role", _sts_creds(), {
        "RoleArn": s.reader_role_arn, "RoleSessionName": "steward-reader", "DurationSeconds": 3600})
    st_r.add_client_error("assume_role", "AccessDenied")
    lh = AwsLakehouse(s, catalog, clients={("sts", None): sts, ("sts", "reader"): sts_r})
    with st, st_r:
        r = lh.verificar_acceso("andres", TABLA)
    assert r["permitido"] is False


def test_persona_and_sampler_are_assumed_through_reader(catalog):
    s = Settings()
    s.reader_role_arn = f"arn:aws:iam::{ACCT}:role/steward-reader"
    s.persona_role_prefix = f"arn:aws:iam::{ACCT}:role/persona-"
    sts, st = mk("sts")
    sts_r, st_r = mk("sts")
    st.add_response("assume_role", _sts_creds(), {
        "RoleArn": s.reader_role_arn, "RoleSessionName": "steward-reader", "DurationSeconds": 3600})
    st_r.add_response("assume_role", _sts_creds(), {
        "RoleArn": f"arn:aws:iam::{ACCT}:role/persona-andres", "RoleSessionName": "steward-persona-andres",
        "DurationSeconds": 3600})
    st_r.add_response("assume_role", _sts_creds(), {
        "RoleArn": f"arn:aws:iam::{ACCT}:role/steward-sampler", "RoleSessionName": "steward-sampler",
        "DurationSeconds": 3600})
    lh = AwsLakehouse(s, catalog, clients={("sts", None): sts, ("sts", "reader"): sts_r})
    with st, st_r:
        lh._client("athena", "persona-andres")
        lh._client("athena", "sampler")  # ARN derivado de la cuenta del reader
    st.assert_no_pending_responses()
    st_r.assert_no_pending_responses()


def test_describe_without_select_counts_as_denied(env):
    lh, stubs = env
    at = activate(stubs, ("athena", "persona-andres"))
    at.add_response("start_query_execution", {"QueryExecutionId": "q8"})
    at.add_response("get_query_execution", {"QueryExecution": {"QueryExecutionId": "q8", "Status": {
        "State": "FAILED", "StateChangeReason": "COLUMN_NOT_FOUND: line 1:8: Relation contains no accessible columns"}}})
    r = lh.verificar_acceso("andres", TABLA)
    assert r["permitido"] is False and "AccessDenied" in r["error"]


def test_filter_name_carries_user():
    from steward_mcp.backends.base import es_filtro_de
    n = nombre_filtro("abcd1234-0000", TABLA, "andres")
    assert n == "stw_abcd1234_andres_silver_credito_cuentas_tarjeta"
    assert es_filtro_de(n, "andres") and not es_filtro_de(n, "sofia") and not es_filtro_de(n, "andre")


SQL_PERFIL = ('SELECT count(*), count(DISTINCT "$path"), max("$file_modified_time") '
              'FROM "silver_credito"."cuentas_tarjeta"')


def test_perfilar_lee_filas_ultima_carga_y_mide_cada_consulta(env):
    lh, stubs = env
    medidas = []
    lh.on_query = medidas.append
    at = activate(stubs, ("athena", "sampler"))
    athena_ok(at, SQL_PERFIL, ["a", "b", "c"], [["2000", "1", "2026-12-01 00:15:20.000 UTC"]])
    athena_ok(at, 'SELECT * FROM "silver_credito"."cuentas_tarjeta" LIMIT 5', ["id_cuenta"], [["x1"]], qid="q2")
    p = lh.perfilar(TABLA, 5, "carlos")
    assert (p["filas"], p["archivos"], p["datos_en"]) == (2000, 1, "2026-12-01T00:15:20+00:00")
    assert p["muestra"] == [["x1"]]
    assert [m["operacion"] for m in medidas] == ["perfil", "perfil"] and medidas[0]["usuario"] == "carlos"


def test_perfilar_sin_columnas_ocultas_sigue_con_el_conteo(env):
    lh, stubs = env
    at = activate(stubs, ("athena", "sampler"))
    at.add_response("start_query_execution", {"QueryExecutionId": "q7"})
    at.add_response("get_query_execution", {"QueryExecution": {"QueryExecutionId": "q7", "Status": {
        "State": "FAILED", "StateChangeReason": "COLUMN_NOT_FOUND: $file_modified_time"}}})
    athena_ok(at, 'SELECT count(*) FROM "silver_credito"."cuentas_tarjeta"', ["a"], [["2000"]])
    athena_ok(at, 'SELECT * FROM "silver_credito"."cuentas_tarjeta" LIMIT 5', ["id_cuenta"], [["x1"]], qid="q2")
    p = lh.perfilar(TABLA, 5)
    assert p["filas"] == 2000 and p["datos_en"] is None
