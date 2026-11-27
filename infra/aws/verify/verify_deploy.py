"""Comprobaciones de solo lectura despues del deploy CDK del lakehouse.

Solo usa Head/Get/List/Describe. Codigo de salida 0 unicamente si todo pasa.

Uso (desde la raiz del repositorio):

    py -m infra.aws.verify.verify_deploy --profile default --region us-east-1 --suffix jdc01
"""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path

import yaml
from botocore.exceptions import ClientError

REPO_ROOT = Path(__file__).resolve().parents[3]
CATALOG_PATH = REPO_ROOT / "data" / "catalog" / "catalog.json"
PERSONAS_PATH = REPO_ROOT / "config" / "personas.yaml"

BUCKET_PREFIX = "altamar-lakehouse-"
RESULTS_PREFIX = "athena-results/"
WORKGROUP = "wg_governance"
BYTES_CUTOFF = 10 * 1024 * 1024  # mismo corte que infra/aws/cdk/model.py
READER_ROLE = "steward-reader"
EXECUTOR_ROLE = "steward-grant-executor"
SAMPLER_ROLE = "steward-sampler"
PERSONA_PREFIX = "persona-"
IAM_ALLOWED = "IAM_ALLOWED_PRINCIPALS"

# Misma regla que infra/aws/cdk/model.py (LF_TAG_KEYS y tag_values).
LF_TAG_KEYS = ["capa", "dominio", "pais", "owner", "pii", "fin_sensible"]
CANONICAL_TAG_VALUES = {
    "capa": ["bronze", "silver", "gold"],
    "pais": ["multi", "co", "pe", "pa", "mx", "es"],
    "pii": ["no", "indirecta", "directa"],
    "fin_sensible": ["no", "confidencial", "restringido"],
}

# Muestras de asignacion. Se comprueba cada columna del catalogo con ese nombre.
COLUMN_SAMPLES = (
    ("pan_token", "fin_sensible", "restringido"),
    ("cuenta_liquidacion", "fin_sensible", "restringido"),
    ("cedula_cliente", "pii", "directa"),
)

PUBLIC_ACCESS_FLAGS = (
    "BlockPublicAcls",
    "IgnorePublicAcls",
    "BlockPublicPolicy",
    "RestrictPublicBuckets",
)


@dataclass(frozen=True)
class Check:
    ok: bool
    name: str
    detail: str

    def line(self) -> str:
        status = "PASS" if self.ok else "FAIL"
        return f"{status} {self.name}: {self.detail}"


def load_catalog(path: Path = CATALOG_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_personas(path: Path = PERSONAS_PATH) -> list[dict]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return list(data["usuarios"])


def tag_values(catalog: dict) -> dict[str, list[str]]:
    """Valores esperados de cada LF-Tag, en minusculas. Igual que el CDK."""
    found = {
        "capa": {str(db["capa"]).lower() for db in catalog["databases"]},
        "dominio": {str(db["dominio"]).lower() for db in catalog["databases"]},
        "pais": {str(table["pais"]).lower() for table in catalog["tables"]},
        "owner": {str(table["owner"]).lower() for table in catalog["tables"]},
        "pii": {str(col["pii"]).lower() for table in catalog["tables"] for col in table["columns"]},
        "fin_sensible": {
            str(col["fin_sensible"]).lower()
            for table in catalog["tables"]
            for col in table["columns"]
        },
    }
    found["pii"].add("no")
    found["fin_sensible"].add("no")
    values: dict[str, list[str]] = {}
    for key in LF_TAG_KEYS:
        canonical = CANONICAL_TAG_VALUES.get(key)
        if canonical:
            extra = sorted(found[key] - set(canonical))
            values[key] = list(canonical) + extra
        else:
            values[key] = sorted(found[key])
    return values


def column_sample_targets(catalog: dict) -> list[tuple[str | None, str | None, str, str, str]]:
    """(database, table, columna, tag, valor) en el orden en que se consulta AWS."""
    targets = []
    for column_name, tag_key, tag_value in COLUMN_SAMPLES:
        found = False
        for table in catalog["tables"]:
            if any(column["name"] == column_name for column in table["columns"]):
                found = True
                targets.append((table["database"], table["name"], column_name, tag_key, tag_value))
        if not found:
            targets.append((None, None, column_name, tag_key, tag_value))
    return targets


def _parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="py -m infra.aws.verify.verify_deploy",
        description="Comprueba el lakehouse desplegado. Solo lectura. Exit 0 si todo pasa.",
    )
    parser.add_argument("--profile", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--suffix", required=True, help="Sufijo del bucket altamar-lakehouse-<suffix>.")
    return parser.parse_args(argv)


def _error_code(err: ClientError) -> str:
    info = err.response.get("Error") or {}
    return str(info.get("Code") or err)


def _call(fn, **kwargs):
    try:
        return fn(**kwargs), None
    except ClientError as err:
        return None, err


def _permission_names(perm: dict, field: str) -> set[str]:
    return {str(name).upper() for name in (perm.get(field) or [])}


def _selects(names: set[str]) -> bool:
    return "SELECT" in names or "ALL" in names


def _resource_label(resource: dict | None) -> str:
    resource = resource or {}
    policy = resource.get("LFTagPolicy")
    if policy:
        parts = []
        for item in policy.get("Expression") or []:
            parts.append(f"{item.get('TagKey')}={item.get('TagValues')}")
        joined = ", ".join(parts) if parts else "sin expresion"
        return f"LFTagPolicy {policy.get('ResourceType')} {joined}"
    if "Table" in resource:
        table = resource["Table"]
        return f"Table {table.get('DatabaseName')}.{table.get('Name')}"
    if "Database" in resource:
        return f"Database {resource['Database'].get('Name')}"
    if resource:
        return ",".join(resource.keys())
    return "recurso vacio"


def _expression_has_bronze(resource: dict) -> bool:
    policy = resource.get("LFTagPolicy") or {}
    for item in policy.get("Expression") or []:
        for value in item.get("TagValues") or []:
            if str(value).lower() == "bronze":
                return True
    return False


def _is_lf_tag_expression(resource: dict) -> bool:
    policy = resource.get("LFTagPolicy") or {}
    return bool(policy.get("Expression"))


def _list_object_keys(s3, bucket: str, prefix: str) -> tuple[list[str] | None, str | None]:
    keys: list[str] = []
    token = None
    for _page in range(50):
        params = {"Bucket": bucket, "Prefix": prefix}
        if token:
            params["ContinuationToken"] = token
        response, err = _call(s3.list_objects_v2, **params)
        if err is not None:
            return None, _error_code(err)
        for obj in response.get("Contents") or []:
            key = obj.get("Key")
            if key:
                keys.append(key)
        if not response.get("IsTruncated"):
            return keys, None
        token = response.get("NextContinuationToken")
        if not token:
            return keys, None
    return None, "paginacion incompleta"


def _list_lf_tags(lf) -> tuple[dict[str, list[str]] | None, str | None]:
    found: dict[str, list[str]] = {}
    token = None
    for _page in range(20):
        params = {}
        if token:
            params["NextToken"] = token
        response, err = _call(lf.list_lf_tags, **params)
        if err is not None:
            return None, _error_code(err)
        for item in response.get("LFTags") or []:
            key = item.get("TagKey")
            if not key:
                continue
            found.setdefault(key, []).extend(item.get("TagValues") or [])
        token = response.get("NextToken")
        if not token:
            return found, None
    return None, "paginacion incompleta"


def _list_permissions(lf, **kwargs) -> tuple[list[dict] | None, str | None]:
    items: list[dict] = []
    token = None
    for _page in range(50):
        params = dict(kwargs)
        if token:
            params["NextToken"] = token
        response, err = _call(lf.list_permissions, **params)
        if err is not None:
            return None, _error_code(err)
        items.extend(response.get("PrincipalResourcePermissions") or [])
        token = response.get("NextToken")
        if not token:
            return items, None
    return None, "paginacion incompleta"


# ListPermissions no acepta Principal sin Resource (InvalidInputException), asi que
# se listan todos los permisos (el caller es data lake admin) y se filtra aqui.
# Las concesiones sobre expresiones LF-Tag se piden tambien por ResourceType por si
# la llamada sin filtro no las incluye.
LF_TAG_POLICY_TYPES = ("LF_TAG_POLICY_TABLE", "LF_TAG_POLICY_DATABASE")


def _all_permissions(lf) -> tuple[list[dict] | None, str | None]:
    items, err = _list_permissions(lf)
    if err is not None or items is None:
        return None, err
    for resource_type in LF_TAG_POLICY_TYPES:
        extra, extra_err = _list_permissions(lf, ResourceType=resource_type)
        if extra_err is None and extra:
            items.extend(extra)
    unique: dict[str, dict] = {}
    for perm in items:
        unique.setdefault(json.dumps(perm, sort_keys=True, default=str), perm)
    return list(unique.values()), None


def _for_principal(items: list[dict], arn: str) -> list[dict]:
    target = arn.lower()
    return [
        perm for perm in items
        if str((perm.get("Principal") or {}).get("DataLakePrincipalIdentifier") or "").lower() == target
    ]


def _column_tag_values(response: dict, column: str, tag_key: str) -> set[str] | None:
    for entry in response.get("LFTagsOnColumns") or []:
        if entry.get("Name") != column:
            continue
        for tag in entry.get("LFTags") or []:
            if tag.get("TagKey") == tag_key:
                return {str(value).lower() for value in (tag.get("TagValues") or [])}
        return set()
    return None


def _table_tag_values(response: dict, tag_key: str) -> set[str] | None:
    for tag in response.get("LFTagsOnTable") or []:
        if tag.get("TagKey") == tag_key:
            return {str(value).lower() for value in (tag.get("TagValues") or [])}
    return None


def check_bucket(s3, bucket: str) -> list[Check]:
    checks: list[Check] = []
    _response, err = _call(s3.head_bucket, Bucket=bucket)
    checks.append(Check(
        err is None,
        "s3 bucket",
        bucket if err is None else f"{bucket} no existe ({_error_code(err)})",
    ))

    response, err = _call(s3.get_public_access_block, Bucket=bucket)
    if err is not None:
        checks.append(Check(False, "s3 public-access", f"{bucket} {_error_code(err)}"))
    else:
        config = response.get("PublicAccessBlockConfiguration") or {}
        missing = [flag for flag in PUBLIC_ACCESS_FLAGS if config.get(flag) is not True]
        checks.append(Check(
            not missing,
            "s3 public-access",
            "block public access completo" if not missing else f"faltan {', '.join(missing)}",
        ))

    response, err = _call(s3.get_bucket_encryption, Bucket=bucket)
    if err is not None:
        checks.append(Check(False, "s3 encryption", f"{bucket} {_error_code(err)}"))
    else:
        rules = (response.get("ServerSideEncryptionConfiguration") or {}).get("Rules") or []
        algorithms = []
        for rule in rules:
            default = rule.get("ApplyServerSideEncryptionByDefault") or {}
            algorithm = default.get("SSEAlgorithm")
            if algorithm:
                algorithms.append(str(algorithm))
        checks.append(Check(
            bool(algorithms),
            "s3 encryption",
            ",".join(algorithms) if algorithms else f"{bucket} sin cifrado por defecto",
        ))
    return checks


def check_parquet(s3, bucket: str, catalog: dict) -> list[Check]:
    checks = []
    for table in catalog["tables"]:
        prefix = table["s3_prefix"]
        if prefix and not prefix.endswith("/"):
            prefix = prefix + "/"
        label = f"{table['database']}.{table['name']} {prefix}"
        keys, err = _list_object_keys(s3, bucket, prefix)
        if err is not None:
            checks.append(Check(False, "s3 parquet", f"{label} {err}"))
            continue
        if any(key.lower().endswith(".parquet") for key in keys or []):
            checks.append(Check(True, "s3 parquet", label))
        else:
            checks.append(Check(False, "s3 parquet", f"{label} sin objetos .parquet"))
    return checks


def check_glue(glue, catalog: dict) -> list[Check]:
    checks = []
    for database in catalog["databases"]:
        name = database["name"]
        _response, err = _call(glue.get_database, Name=name)
        checks.append(Check(
            err is None,
            "glue database",
            name if err is None else f"{name} {_error_code(err)}",
        ))
    for table in catalog["tables"]:
        label = f"{table['database']}.{table['name']}"
        _response, err = _call(glue.get_table, DatabaseName=table["database"], Name=table["name"])
        checks.append(Check(
            err is None,
            "glue table",
            label if err is None else f"{label} {_error_code(err)}",
        ))
    return checks


def check_lf_tags(lf, catalog: dict) -> list[Check]:
    found, err = _list_lf_tags(lf)
    if err is not None or found is None:
        return [Check(False, "lf-tag", f"{key} {err}") for key in LF_TAG_KEYS]
    expected = tag_values(catalog)
    checks = []
    for key in LF_TAG_KEYS:
        if key not in found:
            checks.append(Check(False, "lf-tag", f"{key} no existe"))
            continue
        got = {str(value).lower() for value in found[key]}
        want = {str(value).lower() for value in expected[key]}
        if got != want:
            missing = sorted(want - got)
            extra = sorted(got - want)
            checks.append(Check(False, "lf-tag", f"{key} missing={missing} extra={extra}"))
        else:
            checks.append(Check(True, "lf-tag", f"{key}={sorted(want)}"))
    return checks


def check_column_tags(lf, catalog: dict) -> list[Check]:
    checks = []
    for database, table, column, tag_key, tag_value in column_sample_targets(catalog):
        label = column if database is None else f"{database}.{table}.{column}"
        if database is None or table is None:
            checks.append(Check(False, "lf-assign column", f"{column} no esta en catalog.json"))
            continue
        response, err = _call(
            lf.get_resource_lf_tags,
            Resource={
                "TableWithColumns": {
                    "DatabaseName": database,
                    "Name": table,
                    "ColumnNames": [column],
                }
            },
            ShowAssignedLFTags=True,
        )
        if err is not None:
            checks.append(Check(False, "lf-assign column", f"{label} {_error_code(err)}"))
            continue
        values = _column_tag_values(response, column, tag_key)
        if values == {tag_value}:
            checks.append(Check(True, "lf-assign column", f"{label} {tag_key}={tag_value}"))
        else:
            checks.append(Check(
                False,
                "lf-assign column",
                f"{label} sin {tag_key}={tag_value} (tiene {values})",
            ))
    return checks


def check_table_tags(lf, catalog: dict) -> list[Check]:
    checks = []
    for table in catalog["tables"]:
        label = f"{table['database']}.{table['name']}"
        response, err = _call(
            lf.get_resource_lf_tags,
            Resource={"Table": {"DatabaseName": table["database"], "Name": table["name"]}},
            ShowAssignedLFTags=True,
        )
        if err is not None:
            checks.append(Check(False, "lf-assign table", f"{label} {_error_code(err)}"))
            continue
        pais = _table_tag_values(response, "pais")
        owner = _table_tag_values(response, "owner")
        want_pais = {str(table["pais"]).lower()}
        want_owner = {str(table["owner"]).lower()}
        if pais == want_pais and owner == want_owner:
            checks.append(Check(
                True,
                "lf-assign table",
                f"{label} pais={table['pais'].lower()} owner={table['owner'].lower()}",
            ))
        else:
            checks.append(Check(
                False,
                "lf-assign table",
                f"{label} pais={pais} owner={owner}",
            ))
    return checks


def check_roles(iam, personas: list[dict]) -> tuple[list[Check], dict[str, str | None]]:
    names = [READER_ROLE, EXECUTOR_ROLE, SAMPLER_ROLE]
    names.extend(f"{PERSONA_PREFIX}{user['id']}" for user in personas)
    checks = []
    arns: dict[str, str | None] = {}
    for role_name in names:
        response, err = _call(iam.get_role, RoleName=role_name)
        if err is not None:
            checks.append(Check(False, "iam role", f"{role_name} no existe ({_error_code(err)})"))
            arns[role_name] = None
            continue
        arns[role_name] = (response.get("Role") or {}).get("Arn")
        checks.append(Check(True, "iam role", role_name))
    return checks, arns


def check_reader_permissions(items: list[dict]) -> Check:
    hits = [perm for perm in items if _selects(_permission_names(perm, "Permissions") | _permission_names(perm, "PermissionsWithGrantOption"))]
    if hits:
        where = "; ".join(_resource_label(perm.get("Resource")) for perm in hits)
        return Check(False, "lf-perm reader", f"tiene SELECT en {where}")
    return Check(True, "lf-perm reader", "sin SELECT")


def check_executor_permissions(items: list[dict]) -> Check:
    grantable = [perm for perm in items if _selects(_permission_names(perm, "PermissionsWithGrantOption"))]
    if not grantable:
        return Check(False, "lf-perm executor", "no hay SELECT con grant option")
    problems = []
    for perm in grantable:
        resource = perm.get("Resource") or {}
        if not _is_lf_tag_expression(resource):
            problems.append(f"no es expresion LF-Tag ({_resource_label(resource)})")
        elif _expression_has_bronze(resource):
            problems.append(f"incluye bronze ({_resource_label(resource)})")
    if problems:
        return Check(False, "lf-perm executor", "; ".join(problems))
    return Check(True, "lf-perm executor", "SELECT con grant option solo en expresion LF-Tag sin bronze")


def check_sampler_permissions(items: list[dict]) -> Check:
    problems = []
    for perm in items:
        resource = perm.get("Resource") or {}
        if _selects(_permission_names(perm, "PermissionsWithGrantOption")):
            problems.append(f"SELECT con grant option ({_resource_label(resource)})")
        if _selects(_permission_names(perm, "Permissions")) and (
                not _is_lf_tag_expression(resource) or _expression_has_bronze(resource)):
            problems.append(f"SELECT fuera de silver/gold ({_resource_label(resource)})")
    if problems:
        return Check(False, "lf-perm sampler", "; ".join(problems))
    return Check(True, "lf-perm sampler", "SELECT sin grant option solo en expresion LF-Tag sin bronze")


def check_permissions(lf, catalog: dict, arns: dict[str, str | None]) -> list[Check]:
    checks = []
    all_items, all_err = _all_permissions(lf)
    for role, label, checker in (
        (READER_ROLE, "lf-perm reader", check_reader_permissions),
        (EXECUTOR_ROLE, "lf-perm executor", check_executor_permissions),
        (SAMPLER_ROLE, "lf-perm sampler", check_sampler_permissions),
    ):
        arn = arns.get(role)
        if not arn:
            checks.append(Check(False, label, "rol sin ARN, no se puede listar permisos"))
        elif all_err is not None or all_items is None:
            checks.append(Check(False, label, f"list_permissions {all_err}"))
        else:
            checks.append(checker(_for_principal(all_items, arn)))

    for database in catalog["databases"]:
        name = database["name"]
        items, err = _list_permissions(lf, Resource={"Database": {"Name": name}})
        if err is not None or items is None:
            checks.append(Check(False, "lf-perm iam-allowed", f"{name} {err}"))
            continue
        allowed = []
        for perm in items:
            principal = (perm.get("Principal") or {}).get("DataLakePrincipalIdentifier") or ""
            if str(principal).upper() == IAM_ALLOWED:
                allowed.append(principal)
        checks.append(Check(
            not allowed,
            "lf-perm iam-allowed",
            name if not allowed else f"{name} tiene {IAM_ALLOWED}",
        ))
    return checks


def check_workgroup(athena, bucket: str) -> list[Check]:
    response, err = _call(athena.get_work_group, WorkGroup=WORKGROUP)
    if err is not None:
        return [Check(False, "athena workgroup", f"{WORKGROUP} {_error_code(err)}")]
    group = response.get("WorkGroup") or {}
    config = group.get("Configuration") or {}
    result = config.get("ResultConfiguration") or {}
    location = str(result.get("OutputLocation") or "")
    normalized = location.rstrip("/") + "/" if location else ""
    expected = f"s3://{bucket}/{RESULTS_PREFIX}"
    enforced = config.get("EnforceWorkGroupConfiguration") is True and normalized == expected
    cutoff = config.get("BytesScannedCutoffPerQuery")
    cutoff_ok = cutoff == BYTES_CUTOFF
    if enforced and cutoff_ok:
        return [Check(True, "athena workgroup", f"{WORKGROUP} output forzado {expected} cutoff {cutoff}")]
    problems = []
    if config.get("EnforceWorkGroupConfiguration") is not True:
        problems.append("EnforceWorkGroupConfiguration no es true")
    if normalized != expected:
        problems.append(f"output {location or '(vacio)'} != {expected}")
    if not cutoff_ok:
        problems.append(f"BytesScannedCutoffPerQuery={cutoff} != {BYTES_CUTOFF}")
    return [Check(False, "athena workgroup", "; ".join(problems))]


def collect_checks(session, suffix: str, catalog: dict, personas: list[dict]) -> list[Check]:
    """Orden fijo de llamadas: bucket, parquet, glue, tags, columnas, tablas, roles, permisos, workgroup."""
    s3 = session.client("s3")
    glue = session.client("glue")
    lf = session.client("lakeformation")
    iam = session.client("iam")
    athena = session.client("athena")
    bucket = f"{BUCKET_PREFIX}{suffix}"
    checks: list[Check] = []
    checks.extend(check_bucket(s3, bucket))
    checks.extend(check_parquet(s3, bucket, catalog))
    checks.extend(check_glue(glue, catalog))
    checks.extend(check_lf_tags(lf, catalog))
    checks.extend(check_column_tags(lf, catalog))
    checks.extend(check_table_tags(lf, catalog))
    role_checks, arns = check_roles(iam, personas)
    checks.extend(role_checks)
    checks.extend(check_permissions(lf, catalog, arns))
    checks.extend(check_workgroup(athena, bucket))
    return checks


def run(session, *, suffix: str, catalog: dict | None = None, personas: list[dict] | None = None) -> tuple[int, list[str]]:
    catalog = catalog if catalog is not None else load_catalog()
    personas = personas if personas is not None else load_personas()
    checks = collect_checks(session, suffix, catalog, personas)
    lines = [check.line() for check in checks]
    return (0 if all(check.ok for check in checks) else 1), lines


def main(argv: list[str] | None = None, session=None) -> int:
    args = _parse(argv)
    if session is None:
        import boto3

        session = boto3.Session(profile_name=args.profile, region_name=args.region)
    code, lines = run(session, suffix=args.suffix)
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
