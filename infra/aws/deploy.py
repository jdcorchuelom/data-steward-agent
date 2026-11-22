"""Despliegue idempotente del lakehouse de Grupo Altamar en AWS (sandbox).

    py infra/aws/deploy.py --suffix <sufijo>                       # DRY-RUN (por defecto): imprime el plan
    py infra/aws/deploy.py --suffix <sufijo> --apply --profile sandbox \
        --google-aud <UNIQUE_ID_SA_GCP> [--dev-principal-arn arn:aws:iam::<cuenta>:user/<yo>]

Pasos (en orden): s3, lf_settings, lf_register, glue, lf_tags, athena, iam, lf_grants.
Todo es re-ejecutable: cada operación comprueba si ya existe.
Las dudas sobre permisos de Lake Formation están marcadas con "INCIERTO" y listadas en README.md.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from botocore.exceptions import ClientError  # noqa: E402

import common  # noqa: E402
from common import (BYTES_CUTOFF, EXECUTOR_ROLE, LF_TAG_KEYS, OUTPUT_DIR, READER_ROLE, RESULTS_PREFIX,  # noqa: E402
                    WORKGROUP, Ctx, Op, Step, aws_retry, err_code)

GLUE_FMT = {
    "InputFormat": "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat",
    "OutputFormat": "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat",
    "SerDe": "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe",
}


# ------------------------------------------------------------------ helpers de catálogo
def tag_values(catalog: dict) -> dict:
    """Valores de cada LF-Tag derivados del catálogo."""
    return {
        "capa": sorted({d["capa"] for d in catalog["databases"]}, key=["bronze", "silver", "gold"].index),
        "dominio": sorted({d["dominio"] for d in catalog["databases"]}),
        "pais": ["multi", "co", "pe", "pa", "mx", "es"],
        "owner": sorted({t["owner"] for t in catalog["tables"]}),
        "pii": ["no", "indirecta", "directa"],
        "fin_sensible": ["no", "confidencial", "restringido"],
    }


def column_overrides(table: dict) -> dict:
    """Agrupa columnas por el conjunto de LF-Tags de columna que difieren de `no` (default en la base)."""
    groups: dict = {}
    for c in table["columns"]:
        key = tuple((k, c[k]) for k in ("pii", "fin_sensible") if c[k] != "no")
        if key:
            groups.setdefault(key, []).append(c["name"])
    return groups


# ------------------------------------------------------------------ 1. S3
def step_s3(ctx: Ctx) -> Step:
    b = ctx.bucket

    def create(c: Ctx):
        s3 = c.client("s3")
        try:
            s3.head_bucket(Bucket=b)
        except ClientError as e:
            if err_code(e) not in ("404", "NoSuchBucket", "NotFound"):
                raise
            kw = {"Bucket": b}
            if c.region != "us-east-1":
                kw["CreateBucketConfiguration"] = {"LocationConstraint": c.region}
            s3.create_bucket(**kw)
        s3.put_public_access_block(Bucket=b, PublicAccessBlockConfiguration={
            "BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": True, "RestrictPublicBuckets": True})
        s3.put_bucket_encryption(Bucket=b, ServerSideEncryptionConfiguration={
            "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]})

    def marker(c: Ctx):
        c.client("s3").put_object(Bucket=b, Key=RESULTS_PREFIX, Body=b"")

    def upload(c: Ctx):
        s3 = c.client("s3")
        n = 0
        for t in c.catalog["tables"]:
            folder = OUTPUT_DIR / t["s3_prefix"]
            files = sorted(folder.glob("*.parquet")) if folder.exists() else []
            if not files:
                raise SystemExit(f"faltan parquet en {folder}: ejecuta `py -m data.seed.generate` primero")
            for f in files:
                key = t["s3_prefix"] + f.name
                try:
                    if s3.head_object(Bucket=b, Key=key)["ContentLength"] == f.stat().st_size:
                        continue
                except ClientError as e:
                    if err_code(e) not in ("404", "NoSuchKey", "NotFound"):
                        raise
                s3.upload_file(str(f), b, key)
                n += 1
        c.log(f"    subidos {n} archivos nuevos/cambiados")

    return Step("s3", "Bucket del lake (BPA, SSE-S3, sin versionado) + datos Parquet + prefijo de resultados de Athena", [
        Op(f"s3.create_bucket {b} (si no existe); put_public_access_block (4 en true); put_bucket_encryption AES256; versionado: no se activa", create),
        Op(f"s3.put_object {RESULTS_PREFIX} (marcador del prefijo de resultados)", marker),
        Op(f"s3.upload_file: {len(ctx.catalog['tables'])} tablas Parquet desde data/seed/output a s3://{b}/<s3_prefix> (omite si ya existe con igual tamaño)", upload),
    ])


# ------------------------------------------------------------------ 2. Lake Formation settings
def step_lf_settings(ctx: Ctx) -> Step:
    def put(c: Ctx):
        lf = c.client("lakeformation")
        cur = lf.get_data_lake_settings().get("DataLakeSettings", {})
        admins = list(cur.get("DataLakeAdmins", []))
        if not any(a["DataLakePrincipalIdentifier"] == c.caller_arn for a in admins):
            admins.append({"DataLakePrincipalIdentifier": c.caller_arn})
        new = dict(cur)  # conserva otros ajustes (TrustedResourceOwners, Parameters, ReadOnlyAdmins...)
        new.update({"DataLakeAdmins": admins, "CreateDatabaseDefaultPermissions": [], "CreateTableDefaultPermissions": []})
        lf.put_data_lake_settings(DataLakeSettings=new)

    return Step("lf_settings", "Lake Formation: el llamador es admin del data lake; sin permisos por defecto (IAMAllowedPrincipals no puentea LF)", [
        Op("lakeformation.get_data_lake_settings + put_data_lake_settings (merge, no pisa admins existentes): DataLakeAdmins += <llamador>; "
           "CreateDatabaseDefaultPermissions=[]; CreateTableDefaultPermissions=[]", put),
    ])


def step_lf_register(ctx: Ctx) -> Step:
    def reg(c: Ctx):
        arn = f"arn:aws:s3:::{c.bucket}"
        try:
            c.client("lakeformation").register_resource(ResourceArn=arn, UseServiceLinkedRole=True)
        except ClientError as e:
            if err_code(e) != "AlreadyExistsException":
                raise

    return Step("lf_register", "Registrar la ubicación S3 en Lake Formation con el rol vinculado al servicio", [
        Op(f"lakeformation.register_resource arn:aws:s3:::{ctx.bucket} UseServiceLinkedRole=true (ya registrada -> se omite)", reg),
    ])


# ------------------------------------------------------------------ 3. Glue
def glue_table_input(t: dict, bucket: str) -> dict:
    return {
        "Name": t["name"],
        "Description": t["descripcion"][:2048],
        "TableType": "EXTERNAL_TABLE",
        "Parameters": {"EXTERNAL": "TRUE", "classification": "parquet", "parquet.compression": "SNAPPY"},
        "StorageDescriptor": {
            "Columns": [{"Name": c["name"], "Type": c["type"], "Comment": c["descripcion"][:255]} for c in t["columns"]],
            "Location": f"s3://{bucket}/{t['s3_prefix']}",
            "InputFormat": GLUE_FMT["InputFormat"],
            "OutputFormat": GLUE_FMT["OutputFormat"],
            "SerdeInfo": {"SerializationLibrary": GLUE_FMT["SerDe"], "Parameters": {"serialization.format": "1"}},
            "Compressed": True,
        },
    }


def step_glue(ctx: Ctx) -> Step:
    cat = ctx.catalog

    def dbs(c: Ctx):
        g = c.client("glue")
        for d in cat["databases"]:
            inp = {"Name": d["name"], "Description": f"Altamar {d['capa']} / {d['dominio']}", "CreateTableDefaultPermissions": []}
            try:
                g.create_database(DatabaseInput=inp)
            except ClientError as e:
                if err_code(e) != "AlreadyExistsException":
                    raise
                g.update_database(Name=d["name"], DatabaseInput=inp)

    def tables(c: Ctx):
        g = c.client("glue")
        for t in cat["tables"]:
            inp = glue_table_input(t, c.bucket)
            try:
                g.create_table(DatabaseName=t["database"], TableInput=inp)
            except ClientError as e:
                if err_code(e) != "AlreadyExistsException":
                    raise
                g.update_table(DatabaseName=t["database"], TableInput=inp)

    def revoke_iam_allowed(c: Ctx):
        """Cinturón y tirantes: si alguna base/tabla quedó con IAMAllowedPrincipals, se le quita."""
        lf = c.client("lakeformation")
        res = [{"Database": {"Name": d["name"]}} for d in cat["databases"]]
        res += [{"Table": {"DatabaseName": t["database"], "Name": t["name"]}} for t in cat["tables"]]
        for r in res:
            try:
                perms = lf.list_permissions(Resource=r).get("PrincipalResourcePermissions", [])
            except ClientError:
                continue
            for p in perms:
                if p["Principal"]["DataLakePrincipalIdentifier"] == "IAM_ALLOWED_PRINCIPALS":
                    lf.revoke_permissions(Principal=p["Principal"], Resource=r, Permissions=p["Permissions"])

    return Step("glue", "Glue: bases y tablas externas Parquet desde catalog.json (comentario de columna = descripcion)", [
        Op(f"glue.create_database x{len(cat['databases'])} (CreateTableDefaultPermissions=[]; si existe -> update_database)", dbs),
        Op(f"glue.create_table x{len(cat['tables'])} EXTERNAL_TABLE parquet en s3://{ctx.bucket}/<s3_prefix> (si existe -> update_table)", tables),
        Op("lakeformation.list_permissions + revoke_permissions de IAM_ALLOWED_PRINCIPALS si aparece en alguna base/tabla", revoke_iam_allowed),
    ])


# ------------------------------------------------------------------ 4. LF-Tags
def step_lf_tags(ctx: Ctx) -> Step:
    cat = ctx.catalog
    values = tag_values(cat)

    def create(c: Ctx):
        lf = c.client("lakeformation")
        for k in LF_TAG_KEYS:
            try:
                have = lf.get_lf_tag(TagKey=k).get("TagValues", [])
            except ClientError as e:
                if err_code(e) != "EntityNotFoundException":
                    raise
                have = []
            if not have:  # (moto devuelve lista vacía en vez de EntityNotFoundException)
                lf.create_lf_tag(TagKey=k, TagValues=values[k])
                continue
            missing = [v for v in values[k] if v not in have]
            if missing:
                lf.update_lf_tag(TagKey=k, TagValuesToAdd=missing)

    def _add(c: Ctx, resource: dict, tags: list):
        r = c.client("lakeformation").add_lf_tags_to_resource(
            Resource=resource, LFTags=[{"TagKey": k, "TagValues": [v]} for k, v in tags])
        if r.get("Failures"):
            raise RuntimeError(f"add_lf_tags_to_resource falló: {r['Failures']}")

    def assign_dbs(c: Ctx):
        for d in cat["databases"]:  # pii/fin_sensible = no por defecto en la base; las columnas heredan
            _add(c, {"Database": {"Name": d["name"]}},
                 [("capa", d["capa"]), ("dominio", d["dominio"]), ("pii", "no"), ("fin_sensible", "no")])

    def assign_tables(c: Ctx):
        for t in cat["tables"]:
            _add(c, {"Table": {"DatabaseName": t["database"], "Name": t["name"]}},
                 [("pais", t["pais"]), ("owner", t["owner"])])

    def assign_cols(c: Ctx):
        for t in cat["tables"]:
            for tags, cols in column_overrides(t).items():
                _add(c, {"TableWithColumns": {"DatabaseName": t["database"], "Name": t["name"], "ColumnNames": cols}}, list(tags))

    n_over = sum(len(column_overrides(t)) for t in cat["tables"])
    return Step("lf_tags", "LF-Tags: capa, dominio, pais, owner, pii, fin_sensible y su asignación", [
        Op("lakeformation.create_lf_tag x6 (capa, dominio, pais, owner, pii, fin_sensible) con sus valores; si existe, agrega valores faltantes", create),
        Op(f"lakeformation.add_lf_tags_to_resource en {len(cat['databases'])} bases: capa, dominio, pii=no, fin_sensible=no", assign_dbs),
        Op(f"lakeformation.add_lf_tags_to_resource en {len(cat['tables'])} tablas: pais, owner", assign_tables),
        Op(f"lakeformation.add_lf_tags_to_resource en columnas (solo overrides pii/fin_sensible != no; {n_over} grupos)", assign_cols),
    ])


# ------------------------------------------------------------------ 5. Athena
def step_athena(ctx: Ctx) -> Step:
    def wg(c: Ctx):
        a = c.client("athena")
        conf = {
            "ResultConfiguration": {"OutputLocation": f"s3://{c.bucket}/{RESULTS_PREFIX}",
                                    "EncryptionConfiguration": {"EncryptionOption": "SSE_S3"}},
            "EnforceWorkGroupConfiguration": True,
            "PublishCloudWatchMetricsEnabled": False,
            "BytesScannedCutoffPerQuery": BYTES_CUTOFF,
            "EngineVersion": {"SelectedEngineVersion": "Athena engine version 3"},
        }
        try:
            # (moto devuelve 200 sin 'WorkGroup' cuando no existe; AWS real lanza InvalidRequestException)
            cur = a.get_work_group(WorkGroup=WORKGROUP).get("WorkGroup", {}).get("Configuration")
            if cur is None:
                raise ClientError({"Error": {"Code": "InvalidRequestException"}}, "GetWorkGroup")
        except ClientError as e:
            if err_code(e) not in ("InvalidRequestException", "ResourceNotFoundException"):
                raise
            a.create_work_group(Name=WORKGROUP, Configuration=conf, Description="Gobierno de datos Altamar")
            return
        same = (cur.get("EnforceWorkGroupConfiguration") is True
                and cur.get("BytesScannedCutoffPerQuery") == BYTES_CUTOFF
                and cur.get("ResultConfiguration", {}).get("OutputLocation") == conf["ResultConfiguration"]["OutputLocation"])
        if not same:
            a.update_work_group(WorkGroup=WORKGROUP, ConfigurationUpdates={
                "EnforceWorkGroupConfiguration": True, "BytesScannedCutoffPerQuery": BYTES_CUTOFF,
                "ResultConfigurationUpdates": conf["ResultConfiguration"], "EngineVersion": conf["EngineVersion"]})

    return Step("athena", f"Workgroup {WORKGROUP} con resultados forzados y tope de bytes por consulta", [
        Op(f"athena.create_work_group {WORKGROUP}: OutputLocation s3://{ctx.bucket}/{RESULTS_PREFIX} (SSE_S3), Enforce=true, "
           f"BytesScannedCutoffPerQuery={BYTES_CUTOFF}, engine v3 (si existe -> update_work_group)", wg),
    ])


# ------------------------------------------------------------------ 6. IAM
def trust_for_service_role(ctx: Ctx) -> dict:
    stm = []
    aud = ctx.google_aud or "<GCP_SA_UNIQUE_ID>"
    if ctx.google_aud or not ctx.apply:
        stm.append({
            "Effect": "Allow",
            "Principal": {"Federated": "accounts.google.com"},
            "Action": "sts:AssumeRoleWithWebIdentity",
            # INCIERTO: para Google, AWS mapea la clave `accounts.google.com:aud` al claim `azp` del ID token
            # (el unique id / client id de la service account) y `accounts.google.com:oaud` al claim `aud`.
            # Verificar con un token real antes de depender de esto.
            "Condition": {"StringEquals": {"accounts.google.com:aud": aud}},
        })
    if ctx.dev_principal_arn:
        stm.append({"Effect": "Allow", "Principal": {"AWS": ctx.dev_principal_arn}, "Action": "sts:AssumeRole"})
    if not stm:
        raise SystemExit("indica --google-aud y/o --dev-principal-arn para la política de confianza")
    return {"Version": "2012-10-17", "Statement": stm}


def trust_for_persona(ctx: Ctx) -> dict:
    return {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"AWS": ctx.reader_arn}, "Action": "sts:AssumeRole"}]}


def _glue_read() -> dict:
    return {"Effect": "Allow", "Sid": "GlueRead", "Action": [
        "glue:GetDatabase", "glue:GetDatabases", "glue:GetTable", "glue:GetTables", "glue:GetPartition",
        "glue:GetPartitions", "glue:SearchTables"], "Resource": "*"}


def _athena(ctx: Ctx) -> dict:
    return {"Effect": "Allow", "Sid": "AthenaWorkgroup", "Action": [
        "athena:StartQueryExecution", "athena:StopQueryExecution", "athena:GetQueryExecution", "athena:GetQueryResults",
        "athena:GetWorkGroup"], "Resource": ctx.workgroup_arn}


def _s3_results(ctx: Ctx) -> list:
    return [
        {"Effect": "Allow", "Sid": "S3ResultsBucket", "Action": ["s3:GetBucketLocation", "s3:ListBucket"],
         "Resource": f"arn:aws:s3:::{ctx.bucket}", "Condition": {"StringLike": {"s3:prefix": [f"{RESULTS_PREFIX}*", RESULTS_PREFIX]}}},
        {"Effect": "Allow", "Sid": "S3ResultsObjects", "Action": ["s3:GetObject", "s3:PutObject", "s3:AbortMultipartUpload"],
         "Resource": f"arn:aws:s3:::{ctx.bucket}/{RESULTS_PREFIX}*"},
    ]


# Lista explícita (no `lakeformation:Get*`) para NO incluir lakeformation:GetDataAccess, que entrega credenciales a datos.
LF_READS = [
    "lakeformation:GetDataLakeSettings", "lakeformation:GetResourceLFTags", "lakeformation:GetLFTag",
    "lakeformation:ListLFTags", "lakeformation:ListPermissions", "lakeformation:ListDataCellsFilter",
    "lakeformation:GetDataCellsFilter", "lakeformation:SearchTablesByLFTags", "lakeformation:SearchDatabasesByLFTags",
    "lakeformation:GetEffectivePermissionsForPath", "lakeformation:ListResources", "lakeformation:DescribeResource",
]


def reader_policy(ctx: Ctx) -> dict:
    return {"Version": "2012-10-17", "Statement": [
        _glue_read(),
        {"Effect": "Allow", "Sid": "LakeFormationRead", "Action": LF_READS, "Resource": "*"},
        _athena(ctx), *_s3_results(ctx),
        {"Effect": "Allow", "Sid": "AssumePersonas", "Action": "sts:AssumeRole",
         "Resource": f"arn:aws:iam::{ctx.account_id}:role/{common.PERSONA_PREFIX}*"},
    ]}


def executor_policy(ctx: Ctx) -> dict:
    return {"Version": "2012-10-17", "Statement": [
        _glue_read(),
        {"Effect": "Allow", "Sid": "LakeFormationRead", "Action": LF_READS, "Resource": "*"},
        # Estas acciones IAM no admiten restricción por recurso; la restricción real (solo silver/gold) está en
        # los permisos de Lake Formation concedidos a este rol (ver lf_grants).
        {"Effect": "Allow", "Sid": "LakeFormationWrite", "Action": [
            "lakeformation:GrantPermissions", "lakeformation:RevokePermissions", "lakeformation:CreateDataCellsFilter",
            "lakeformation:DeleteDataCellsFilter", "lakeformation:AddLFTagsToResource"], "Resource": "*"},
    ]}


def persona_policy(ctx: Ctx) -> dict:
    return {"Version": "2012-10-17", "Statement": [
        _glue_read(),
        # Necesario para que Athena obtenga credenciales vendidas por LF; sin grants de LF no hay datos.
        {"Effect": "Allow", "Sid": "LfDataAccess", "Action": "lakeformation:GetDataAccess", "Resource": "*"},
        _athena(ctx), *_s3_results(ctx),
    ]}


def _upsert_role(c: Ctx, name: str, trust: dict, policy_name: str, policy: dict, desc: str):
    iam = c.client("iam")
    try:
        iam.create_role(RoleName=name, AssumeRolePolicyDocument=json.dumps(trust), Description=desc, MaxSessionDuration=3600,
                        Tags=[{"Key": "proyecto", "Value": "data-steward-agent"}])
    except ClientError as e:
        if err_code(e) != "EntityAlreadyExists":
            raise
        iam.update_assume_role_policy(RoleName=name, PolicyDocument=json.dumps(trust))
    iam.put_role_policy(RoleName=name, PolicyName=policy_name, PolicyDocument=json.dumps(policy))


def step_iam(ctx: Ctx) -> Step:
    ops = [
        Op(f"iam.create_role {READER_ROLE} (confianza: Google web identity [aud=<--google-aud>] y/o --dev-principal-arn) + política inline: "
           "Glue read, LF lecturas, Athena en wg_governance, S3 resultados, sts:AssumeRole persona-*",
           lambda c: _upsert_role(c, READER_ROLE, trust_for_service_role(c), "steward-reader", reader_policy(c),
                                  "Data Steward: lectura de catalogo y verificacion de acceso")),
        Op(f"iam.create_role {EXECUTOR_ROLE} (misma confianza) + política inline: Glue read, LF lecturas, "
           "GrantPermissions/RevokePermissions/CreateDataCellsFilter/DeleteDataCellsFilter/AddLFTagsToResource",
           lambda c: _upsert_role(c, EXECUTOR_ROLE, trust_for_service_role(c), "steward-grant-executor", executor_policy(c),
                                  "Data Steward: ejecuta grants aprobados (solo silver/gold via LF)")),
    ]
    for u in ctx.personas:
        name = ctx.persona_role(u["id"])
        ops.append(Op(f"iam.create_role {name} (confía en {READER_ROLE}) + política inline: Athena wg_governance, S3 resultados, Glue read, lakeformation:GetDataAccess (los datos solo llegan por grants de LF)",
                      lambda c, name=name, u=u: _upsert_role(c, name, trust_for_persona(c), "persona-athena", persona_policy(c),
                                                             f"Usuario de prueba {u['id']} ({u['rol']})")))
    return Step("iam", "Roles IAM: steward-reader, steward-grant-executor y persona-<id>", ops)


# ------------------------------------------------------------------ 7. Permisos de Lake Formation
def _grant(c: Ctx, principal_arn: str, resource: dict, perms: list, grant_option: list = None):
    lf = c.client("lakeformation")
    kw = {"Principal": {"DataLakePrincipalIdentifier": principal_arn}, "Resource": resource, "Permissions": perms}
    if grant_option:
        kw["PermissionsWithGrantOption"] = grant_option
    aws_retry(c, lambda: lf.grant_permissions(**kw))


def _expr(key: str, values: list) -> list:
    return [{"TagKey": key, "TagValues": values}]


def step_lf_grants(ctx: Ctx) -> Step:
    values = tag_values(ctx.catalog)
    sg = ["silver", "gold"]

    def reader(c: Ctx):
        for k in LF_TAG_KEYS:
            _grant(c, c.reader_arn, {"LFTag": {"TagKey": k, "TagValues": values[k]}}, ["DESCRIBE"])
        _grant(c, c.reader_arn, {"LFTagPolicy": {"ResourceType": "DATABASE", "Expression": _expr("capa", values["capa"])}}, ["DESCRIBE"])
        _grant(c, c.reader_arn, {"LFTagPolicy": {"ResourceType": "TABLE", "Expression": _expr("capa", values["capa"])}}, ["DESCRIBE"])

    def executor(c: Ctx):
        # SELECT+DESCRIBE con grant option SOLO sobre capa IN (silver, gold): nunca bronze.
        _grant(c, c.executor_arn, {"LFTagPolicy": {"ResourceType": "TABLE", "Expression": _expr("capa", sg)}},
               ["SELECT", "DESCRIBE"], ["SELECT", "DESCRIBE"])
        # DESCRIBE en las bases silver/gold (con grant option) para poder darlo a las personas.
        _grant(c, c.executor_arn, {"LFTagPolicy": {"ResourceType": "DATABASE", "Expression": _expr("capa", sg)}},
               ["DESCRIBE"], ["DESCRIBE"])
        # ASSOCIATE (+DESCRIBE) en los LF-Tags pii y fin_sensible para aplicar tags aprobados por el steward.
        for k in ("pii", "fin_sensible"):
            _grant(c, c.executor_arn, {"LFTag": {"TagKey": k, "TagValues": values[k]}}, ["ASSOCIATE", "DESCRIBE"])
        # INCIERTO: DESCRIBE (con grant option) sobre el LF-Tag capa restringido a los valores silver/gold. La idea es que el
        # ejecutor ni siquiera pueda citar capa=bronze en una expresión; no he confirmado que LF lo exija ni que lo aplique así.
        _grant(c, c.executor_arn, {"LFTag": {"TagKey": "capa", "TagValues": sg}}, ["DESCRIBE"], ["DESCRIBE"])

    return Step("lf_grants", "Permisos de Lake Formation para steward-reader (solo DESCRIBE) y steward-grant-executor (solo silver/gold)", [
        Op("lakeformation.grant_permissions steward-reader: DESCRIBE en los 6 LF-Tags (todos los valores) + DESCRIBE en LFTagPolicy DATABASE y TABLE (capa IN bronze,silver,gold). SIN SELECT", reader),
        Op("lakeformation.grant_permissions steward-grant-executor: SELECT+DESCRIBE WITH GRANT OPTION en LFTagPolicy TABLE (capa IN silver,gold); DESCRIBE w/ grant en DATABASE (silver,gold); ASSOCIATE+DESCRIBE en LF-Tags pii y fin_sensible; DESCRIBE en LF-Tag capa {silver,gold}", executor),
    ])


BUILDERS = [step_s3, step_lf_settings, step_lf_register, step_glue, step_lf_tags, step_athena, step_iam, step_lf_grants]


def build_plan(ctx: Ctx):
    trust_for_service_role(ctx)  # falla pronto (antes de tocar AWS) si faltan --google-aud / --dev-principal-arn
    return [b(ctx) for b in BUILDERS]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    common.add_common_args(ap)
    ap.add_argument("--google-aud", default=None, help="unique id de la service account de GCP (condición accounts.google.com:aud)")
    ap.add_argument("--dev-principal-arn", default=None, help="ARN IAM local autorizado a asumir los roles (solo desarrollo)")
    ap.add_argument("--lf-admin-arn", default=None, help="ARN IAM a registrar como admin del data lake (por defecto: el llamador)")
    args = ap.parse_args(argv)
    return common.main_boilerplate(args, build_plan, "deploy")


if __name__ == "__main__":
    sys.exit(main())
