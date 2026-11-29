"""Catálogo, personas y reglas de contexto compartidas por la app CDK.

No llama a AWS ni lee `.env`. Replica las decisiones de los antiguos
`deploy.py` / `common.py`: mismos LF-Tags, mismos nombres de rol y el
mismo corte de Athena.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
CATALOG_PATH = REPO_ROOT / "data" / "catalog" / "catalog.json"
PERSONAS_PATH = REPO_ROOT / "config" / "personas.yaml"
OUTPUT_DIR = REPO_ROOT / "data" / "seed" / "output"

WORKGROUP = "wg_governance"
BYTES_CUTOFF = 10 * 1024 * 1024  # 10 MB: mínimo que acepta Athena
RESULTS_PREFIX = "athena-results/"
READER_ROLE = "steward-reader"
EXECUTOR_ROLE = "steward-grant-executor"
SAMPLER_ROLE = "steward-sampler"  # muestreo enmascarado para clasificar; lo asume steward-reader
PERSONA_PREFIX = "persona-"
BUCKET_PREFIX = "altamar-lakehouse-"

LF_TAG_KEYS = ["capa", "dominio", "pais", "owner", "pii", "fin_sensible"]

# Mismos conjuntos que deploy.py (no solo lo que aparece en una fila).
# `capa` conserva el orden bronze/silver/gold; el resto de las listas fijas
# también. Los valores extra del catálogo se agregan al final, en minúsculas.
CANONICAL_TAG_VALUES = {
    "capa": ["bronze", "silver", "gold"],
    "pais": ["multi", "co", "pe", "pa", "mx", "es"],
    "pii": ["no", "indirecta", "directa"],
    "fin_sensible": ["no", "confidencial", "restringido"],
}

GLUE_INPUT = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat"
GLUE_OUTPUT = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat"
GLUE_SERDE = "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"

GLUE_READ_ACTIONS = [
    "glue:GetDatabase",
    "glue:GetDatabases",
    "glue:GetTable",
    "glue:GetTables",
    "glue:GetPartition",
    "glue:GetPartitions",
    "glue:SearchTables",
]
LF_READ_ACTIONS = [
    "lakeformation:GetDataLakeSettings",
    "lakeformation:GetResourceLFTags",
    "lakeformation:GetLFTag",
    "lakeformation:ListLFTags",
    "lakeformation:ListPermissions",
    "lakeformation:ListDataCellsFilter",
    "lakeformation:GetDataCellsFilter",
    "lakeformation:SearchTablesByLFTags",
    "lakeformation:SearchDatabasesByLFTags",
    "lakeformation:GetEffectivePermissionsForPath",
    "lakeformation:ListResources",
    "lakeformation:DescribeResource",
]
ATHENA_ACTIONS = [
    "athena:StartQueryExecution",
    "athena:StopQueryExecution",
    "athena:GetQueryExecution",
    "athena:GetQueryResults",
    "athena:GetWorkGroup",
]
EXECUTOR_WRITE_ACTIONS = [
    "lakeformation:GrantPermissions",
    "lakeformation:RevokePermissions",
    "lakeformation:CreateDataCellsFilter",
    "lakeformation:DeleteDataCellsFilter",
    "lakeformation:AddLFTagsToResource",
    "lakeformation:RemoveLFTagsFromResource",
]

SUFFIX_RE = re.compile(r"[a-z0-9][a-z0-9-]{1,30}[a-z0-9]")
ACCOUNT_RE = re.compile(r"\d{12}")
DEFAULT_ACCOUNT = "111111111111"
DEFAULT_REGION = "us-east-1"

# El sintetizador por defecto de CDK usa este calificador en el rol de ejecución.
DEFAULT_BOOTSTRAP_QUALIFIER = "hnb659fds"


@dataclass(frozen=True)
class SynthContext:
    suffix: str
    account: str
    region: str
    google_aud: str | None
    dev_principal_arn: str | None
    admin_principal_arn: str | None
    allow_no_trust: bool
    omit_executor_table_grant: bool = False

    @property
    def bucket_name(self) -> str:
        return f"{BUCKET_PREFIX}{self.suffix}"


def load_catalog(path: Path = CATALOG_PATH) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_personas(path: Path = PERSONAS_PATH) -> list:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))["usuarios"]


def validate_suffix(suffix: str) -> None:
    if not SUFFIX_RE.fullmatch(suffix or ""):
        raise SystemExit(
            "contexto suffix invalido: minúsculas, números y guiones, 3-32 caracteres "
            "(p.ej. -c suffix=tst1). El bucket sera altamar-lakehouse-<suffix>."
        )


def _blank(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _truthy(value) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "y"}


def load_context(app) -> SynthContext:
    """Lee el contexto de CDK. Falla con SystemExit y un mensaje claro."""
    suffix = _blank(app.node.try_get_context("suffix"))
    if not suffix:
        raise SystemExit(
            "falta el contexto suffix (bucket altamar-lakehouse-<suffix>, minimo 3 caracteres). "
            "Ejemplo: -c suffix=tst1"
        )
    validate_suffix(suffix)

    account = _blank(app.node.try_get_context("account")) or DEFAULT_ACCOUNT
    region = _blank(app.node.try_get_context("region")) or DEFAULT_REGION
    if not ACCOUNT_RE.fullmatch(account):
        raise SystemExit(f"contexto account debe ser 12 digitos; recibido {account!r}")
    if not re.fullmatch(r"[a-z0-9-]+", region):
        raise SystemExit(f"contexto region invalido: {region!r}")

    google_aud = _blank(app.node.try_get_context("googleAud"))
    dev_principal = _blank(app.node.try_get_context("devPrincipalArn"))
    admin_principal = _blank(app.node.try_get_context("adminPrincipalArn"))
    allow_no_trust = _truthy(app.node.try_get_context("allowNoTrust"))
    # Paso 1 de una migracion: retirar el grant de tabla del executor para poder recrearlo con otros
    # permisos (CloudFormation identifica PrincipalPermissions por principal+recurso y no puede reemplazarlo).
    omit_executor_table_grant = _truthy(app.node.try_get_context("omitExecutorTableGrant"))

    if admin_principal and (
        admin_principal.endswith(f":role/{EXECUTOR_ROLE}")
        or admin_principal.endswith(f":role/{READER_ROLE}")
    ):
        raise SystemExit(
            "adminPrincipalArn no puede ser steward-grant-executor ni steward-reader: "
            "el ejecutor no debe ser administrador del data lake (podria otorgar bronze)."
        )

    if not google_aud and not dev_principal and not allow_no_trust:
        raise SystemExit(
            "Synth abortado: indica -c googleAud=<unique-id-sa-gcp> y/o "
            "-c devPrincipalArn=<arn> para la politica de confianza de "
            "steward-reader y steward-grant-executor. "
            "Para sintetizar sin una confianza usable: -c allowNoTrust=true"
        )

    return SynthContext(
        suffix=suffix,
        account=account,
        region=region,
        google_aud=google_aud,
        dev_principal_arn=dev_principal,
        admin_principal_arn=admin_principal,
        allow_no_trust=allow_no_trust,
        omit_executor_table_grant=omit_executor_table_grant,
    )


def tag_values(catalog: dict) -> dict:
    """Valores de cada LF-Tag. Siempre en minúsculas. Mismos conjuntos que deploy.py."""
    found = {
        "capa": {str(d["capa"]).lower() for d in catalog["databases"]},
        "dominio": {str(d["dominio"]).lower() for d in catalog["databases"]},
        "pais": {str(t["pais"]).lower() for t in catalog["tables"]},
        "owner": {str(t["owner"]).lower() for t in catalog["tables"]},
        "pii": {str(c["pii"]).lower() for t in catalog["tables"] for c in t["columns"]},
        "fin_sensible": {
            str(c["fin_sensible"]).lower() for t in catalog["tables"] for c in t["columns"]
        },
    }
    found["pii"].add("no")
    found["fin_sensible"].add("no")

    values = {}
    for key in LF_TAG_KEYS:
        canonical = CANONICAL_TAG_VALUES.get(key)
        if canonical:
            extra = sorted(found[key] - set(canonical))
            values[key] = list(canonical) + extra
        else:
            values[key] = sorted(found[key])
    return values


def column_overrides(table: dict) -> dict:
    """Agrupa columnas cuyo pii o fin_sensible no es `no` (el default de la base)."""
    groups: dict = {}
    for column in table["columns"]:
        key = tuple(
            (tag, str(column[tag]).lower())
            for tag in ("pii", "fin_sensible")
            if str(column[tag]).lower() != "no"
        )
        if key:
            groups.setdefault(key, []).append(column["name"])
    return groups


def parquet_prefixes_ready(output_dir: Path, tables: list) -> tuple[bool, str]:
    """True si cada tabla tiene al menos un Parquet. Si no, mensaje de aviso (no excepción)."""
    output_dir = Path(output_dir)
    if not output_dir.is_dir():
        return False, (
            f"No existe {output_dir}. Se omite el BucketDeployment de Parquet. "
            "Genera los datos con .\\.venv-data\\Scripts\\python.exe -m data.seed.generate"
        )
    missing = []
    for table in tables:
        folder = output_dir / table["s3_prefix"]
        if not any(folder.glob("*.parquet")):
            missing.append(table["s3_prefix"])
    if missing:
        sample = ", ".join(missing[:5])
        return False, (
            f"Faltan Parquet en {len(missing)} prefijos ({sample}). "
            "Se omite el BucketDeployment de datos para no publicar un lake a medias. "
            "Genera los datos con .\\.venv-data\\Scripts\\python.exe -m data.seed.generate"
        )
    return True, ""
