"""Plantillas CDK (aws_cdk.assertions). No llama a AWS."""
from __future__ import annotations

import json

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Annotations, Match, Template

from app import build
from model import (
    BYTES_CUTOFF,
    CANONICAL_TAG_VALUES,
    CATALOG_PATH,
    LF_TAG_KEYS,
    WORKGROUP,
    column_overrides,
    load_catalog,
    load_context,
    load_personas,
    parquet_prefixes_ready,
    tag_values,
    validate_suffix,
)

CONTEXT = {
    "suffix": "tst1",
    "devPrincipalArn": "arn:aws:iam::111111111111:user/dev",
    "account": "111111111111",
    "region": "us-east-1",
}
DEV_ARN = CONTEXT["devPrincipalArn"]


@pytest.fixture(scope="module")
def stacks():
    app = cdk.App(context=CONTEXT)
    return build(app)


@pytest.fixture(scope="module")
def templates(stacks):
    return {name: Template.from_stack(stack) for name, stack in stacks.items()}


def _resources(template: Template, type_name: str) -> dict:
    return template.find_resources(type_name)


def _perms(templates):
    return _resources(templates["lf"], "AWS::LakeFormation::PrincipalPermissions")


def test_resource_counts_match_catalog(templates):
    catalog = load_catalog()
    assert len(_resources(templates["glue"], "AWS::Glue::Database")) == len(catalog["databases"])
    assert len(_resources(templates["glue"], "AWS::Glue::Table")) == len(catalog["tables"])
    assert len(_resources(templates["storage"], "AWS::S3::Bucket")) == 1
    assert len(_resources(templates["lf"], "AWS::LakeFormation::Tag")) == len(LF_TAG_KEYS)
    assert len(_resources(templates["lf"], "AWS::LakeFormation::DataLakeSettings")) == 1
    assert len(_resources(templates["lf"], "AWS::LakeFormation::Resource")) == 1
    assert len(_resources(templates["athena"], "AWS::Athena::WorkGroup")) == 1

    n_cols = sum(len(column_overrides(table)) for table in catalog["tables"])
    associations = _resources(templates["lf"], "AWS::LakeFormation::TagAssociation")
    assert len(associations) == len(catalog["databases"]) + len(catalog["tables"]) + n_cols


def test_bucket_encryption_block_public_access_and_ssl(templates):
    buckets = _resources(templates["storage"], "AWS::S3::Bucket")
    assert len(buckets) == 1
    logical, bucket = next(iter(buckets.items()))
    props = bucket["Properties"]
    assert props["BucketName"] == "altamar-lakehouse-tst1"
    pab = props["PublicAccessBlockConfiguration"]
    for flag in ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets"):
        assert pab[flag] is True
    algo = props["BucketEncryption"]["ServerSideEncryptionConfiguration"][0]["ServerSideEncryptionByDefault"]["SSEAlgorithm"]
    assert algo == "AES256"
    assert props.get("VersioningConfiguration", {}).get("Status") != "Enabled"
    assert bucket["DeletionPolicy"] == "Delete"

    policies = _resources(templates["storage"], "AWS::S3::BucketPolicy")
    blob = json.dumps(policies)
    assert "aws:SecureTransport" in blob
    assert "Deny" in blob
    assert "Custom::S3AutoDeleteObjects" in json.dumps(templates["storage"].to_json()["Resources"]) or any(
        r["Type"] == "Custom::S3AutoDeleteObjects"
        for r in templates["storage"].to_json()["Resources"].values()
    )
    assert logical


def test_parquet_deployment_when_data_exists_and_warning_when_missing(templates, tmp_path):
    deployments = _resources(templates["storage"], "Custom::CDKBucketDeployment")
    assert any(name.startswith("LakeParquet") for name in deployments)
    assert any(name.startswith("AthenaResultsPrefix") for name in deployments)

    from model import load_context
    from stacks.storage import StewardLakeStorage

    app = cdk.App(context=CONTEXT)
    ctx = load_context(app)
    storage = StewardLakeStorage(
        app, "StewardLakeStorageMissing",
        env=cdk.Environment(account=ctx.account, region=ctx.region),
        suffix=ctx.suffix,
        catalog=load_catalog(),
        data_dir=tmp_path / "no-existe",
    )
    missing = Template.from_stack(storage)
    names = list(_resources(missing, "Custom::CDKBucketDeployment"))
    assert any(name.startswith("AthenaResultsPrefix") for name in names)
    assert not any(name.startswith("LakeParquet") for name in names)
    Annotations.from_stack(storage).has_warning("*", Match.string_like_regexp(".*Parquet.*"))


def test_glue_database_has_empty_default_permissions_and_column_comment(templates):
    databases = _resources(templates["glue"], "AWS::Glue::Database")
    for database in databases.values():
        assert database["Properties"]["DatabaseInput"]["CreateTableDefaultPermissions"] == []

    tables = _resources(templates["glue"], "AWS::Glue::Table")
    found = False
    for table in tables.values():
        table_input = table["Properties"]["TableInput"]
        if table_input["Name"] != "cuentas_tarjeta":
            continue
        found = True
        assert table_input["TableType"] == "EXTERNAL_TABLE"
        sd = table_input["StorageDescriptor"]
        assert sd["InputFormat"].endswith("MapredParquetInputFormat")
        assert sd["SerdeInfo"]["SerializationLibrary"].endswith("ParquetHiveSerDe")
        columns = {c["Name"]: c for c in sd["Columns"]}
        assert "Cédula/documento del titular" in columns["cedula_cliente"]["Comment"]
        assert "s3://" in json.dumps(sd["Location"])
        assert "cuentas_tarjeta/" in json.dumps(sd["Location"])
    assert found


def test_data_lake_settings_append_and_cfn_exec_admin(templates):
    settings = _resources(templates["lf"], "AWS::LakeFormation::DataLakeSettings")
    assert len(settings) == 1
    resource = next(iter(settings.values()))
    props = resource["Properties"]
    assert props["MutationType"] == "APPEND"
    assert props["CreateDatabaseDefaultPermissions"] == []
    assert props["CreateTableDefaultPermissions"] == []
    assert resource["DeletionPolicy"] == "Retain"
    blob = json.dumps(props["Admins"])
    assert "cdk-hnb659fds-cfn-exec-role-111111111111-us-east-1" in blob
    assert "steward-grant-executor" not in blob
    assert "steward-reader" not in blob


def test_admin_principal_is_added_when_requested():
    app = cdk.App(context={
        **CONTEXT,
        "adminPrincipalArn": "arn:aws:iam::111111111111:user/dev",
    })
    built = build(app)
    template = Template.from_stack(built["lf"])
    settings = next(iter(_resources(template, "AWS::LakeFormation::DataLakeSettings").values()))
    blob = json.dumps(settings["Properties"]["Admins"])
    assert "arn:aws:iam::111111111111:user/dev" in blob
    assert "steward-grant-executor" not in blob


def test_reader_has_no_select_and_executor_never_grants_bronze(templates):
    perms = _perms(templates)
    readers = {k: v for k, v in perms.items() if k.startswith("Reader")}
    executors = {k: v for k, v in perms.items() if k.startswith("Executor")}
    assert len(readers) == 6 + 2
    assert len(executors) == 5

    for resource in readers.values():
        props = resource["Properties"]
        assert props["Permissions"] == ["DESCRIBE"]
        assert "SELECT" not in props["Permissions"]
        assert "SELECT" not in props.get("PermissionsWithGrantOption", [])

    reader_table = next(v for k, v in readers.items() if k.startswith("ReaderTablePolicy"))
    assert "bronze" in json.dumps(reader_table)

    for resource in executors.values():
        blob = json.dumps(resource["Properties"])
        assert "bronze" not in blob

    table_grant = next(v for k, v in executors.items() if k.startswith("ExecutorTableSilverGold"))
    # SELECT/DESCRIBE para otorgar accesos + ALTER/DROP/INSERT/DELETE que Lake Formation exige para asignar
    # LF-Tags a columnas; todo con grant option y solo silver/gold.
    tabla = ["SELECT", "DESCRIBE", "ALTER", "DROP", "INSERT", "DELETE"]
    assert table_grant["Properties"]["Permissions"] == tabla
    assert table_grant["Properties"]["PermissionsWithGrantOption"] == tabla
    expression = table_grant["Properties"]["Resource"]["LFTagPolicy"]["Expression"]
    assert expression[0]["TagKey"] == "capa"
    assert expression[0]["TagValues"] == ["silver", "gold"]

    pii = next(v for k, v in executors.items() if k.startswith("ExecutorTagpii"))
    assert pii["Properties"]["Permissions"] == ["ASSOCIATE", "DESCRIBE"]
    assert "PermissionsWithGrantOption" not in pii["Properties"] or pii["Properties"]["PermissionsWithGrantOption"] in (None, [])

    capa = next(v for k, v in executors.items() if k.startswith("ExecutorTagcapa"))
    assert capa["Properties"]["Resource"]["LFTag"]["TagValues"] == ["silver", "gold"]
    assert "bronze" not in json.dumps(capa)


def test_sampler_selects_only_silver_gold_without_grant(templates):
    samplers = {k: v for k, v in _perms(templates).items() if k.startswith("Sampler")}
    assert len(samplers) == 2
    for resource in samplers.values():
        props = resource["Properties"]
        assert "bronze" not in json.dumps(props)
        assert not props.get("PermissionsWithGrantOption")
        assert props["Resource"]["LFTagPolicy"]["Expression"][0]["TagValues"] == ["silver", "gold"]
    table = next(v for k, v in samplers.items() if k.startswith("SamplerTable"))
    assert table["Properties"]["Permissions"] == ["SELECT", "DESCRIBE"]


def test_s3_bucket_location_has_no_prefix_condition(templates):
    roles = _resources(templates["iam"], "AWS::IAM::Role")
    seen = 0
    for role in roles.values():
        for pol in role["Properties"].get("Policies", []):
            for st in pol["PolicyDocument"]["Statement"]:
                actions = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
                if "s3:GetBucketLocation" in actions:
                    seen += 1
                    assert "Condition" not in st
    assert seen >= 1


def test_trap_column_tag_associations(stacks, templates):
    expected = {
        ("silver_credito", "cuentas_tarjeta", "pan_token"): ("fin_sensible", "restringido"),
        ("silver_pagos", "comercios", "cuenta_liquidacion"): ("fin_sensible", "restringido"),
        ("silver_credito", "cuentas_tarjeta", "cedula_cliente"): ("pii", "directa"),
    }
    resources = templates["lf"].to_json()["Resources"]
    for (database, table, column), (tag_key, tag_value) in expected.items():
        assoc = stacks["lf"].column_associations[(database, table, column)]
        resource = resources[stacks["lf"].get_logical_id(assoc.node.default_child or assoc)]
        meta = resource["Metadata"]
        assert meta["altamarDatabase"] == database
        assert meta["altamarTable"] == table
        assert column in meta["altamarColumns"]
        twc = resource["Properties"]["Resource"]["TableWithColumns"]
        assert column in twc["ColumnNames"]
        pairs = resource["Properties"]["LFTags"]
        assert any(p["TagKey"] == tag_key and p["TagValues"] == [tag_value] for p in pairs)
        deps = resource.get("DependsOn", [])
        if isinstance(deps, str):
            deps = [deps]
        tag_id = stacks["lf"].get_logical_id(stacks["lf"].tag_resources[tag_key])
        assert tag_id in deps
        assert "Fn::ImportValue" in json.dumps(twc["Name"]) or "Ref" in json.dumps(twc["Name"])


def test_database_association_depends_on_tags_and_glue_stack(stacks, templates):
    resources = templates["lf"].to_json()["Resources"]
    assoc = stacks["lf"].database_associations["bronze_clientes"]
    resource = resources[stacks["lf"].get_logical_id(assoc.node.default_child or assoc)]
    deps = resource.get("DependsOn", [])
    if isinstance(deps, str):
        deps = [deps]
    for key in ("capa", "dominio", "pii", "fin_sensible"):
        assert stacks["lf"].get_logical_id(stacks["lf"].tag_resources[key]) in deps
    pairs = {(p["TagKey"], tuple(p["TagValues"])) for p in resource["Properties"]["LFTags"]}
    assert ("capa", ("bronze",)) in pairs
    assert ("pii", ("no",)) in pairs
    assert ("fin_sensible", ("no",)) in pairs

    dep_names = {item.stack_name for item in stacks["lf"].dependencies}
    assert {"StewardGlueCatalog", "StewardIam", "StewardLakeStorage", "StewardAthena"} <= dep_names


def test_trust_and_one_persona_role_per_user(templates):
    users = load_personas()
    roles = _resources(templates["iam"], "AWS::IAM::Role")
    named = {props["Properties"].get("RoleName"): (logical, props) for logical, props in roles.items()}
    assert "steward-reader" in named
    assert "steward-grant-executor" in named
    persona_names = [f"persona-{u['id']}" for u in users]
    for name in persona_names:
        assert name in named
    assert len(persona_names) == len(users) >= 7

    reader_logical, reader = named["steward-reader"]
    statements = reader["Properties"]["AssumeRolePolicyDocument"]["Statement"]
    assert len(statements) == 1
    assert statements[0]["Principal"]["AWS"] == DEV_ARN
    assert statements[0]["Action"] in ("sts:AssumeRole", ["sts:AssumeRole"])
    assert "accounts.google.com" not in json.dumps(statements)

    for name in persona_names:
        logical, props = named[name]
        statement = props["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]
        assert statement["Action"] in ("sts:AssumeRole", ["sts:AssumeRole"])
        principal = statement["Principal"]["AWS"]
        assert principal["Fn::GetAtt"][0] == reader_logical

    by_name = {
        pol["PolicyName"]: pol
        for role in roles.values()
        for pol in role["Properties"].get("Policies", [])
    }
    reader_blob = json.dumps(by_name["steward-reader"])
    executor_blob = json.dumps(by_name["steward-grant-executor"])
    assert "lakeformation:GetDataAccess" not in reader_blob
    assert "lakeformation:GetDataAccess" not in executor_blob
    assert "lakeformation:GrantPermissions" in executor_blob
    assert "sts:AssumeRole" in reader_blob
    assert "role/persona-*" in reader_blob
    persona_blob = json.dumps(by_name["persona-athena"])
    assert "lakeformation:GetDataAccess" in persona_blob
    assert "athena-results" in persona_blob
    assert "bronze/" not in persona_blob
    assert WORKGROUP in reader_blob


def test_google_and_dev_trust_together():
    app = cdk.App(context={
        **CONTEXT,
        "googleAud": "123456789012345678901",
    })
    built = build(app)
    template = Template.from_stack(built["iam"])
    roles = _resources(template, "AWS::IAM::Role")
    reader = next(v for v in roles.values() if v["Properties"].get("RoleName") == "steward-reader")
    statements = reader["Properties"]["AssumeRolePolicyDocument"]["Statement"]
    federated = next(s for s in statements if "Federated" in s["Principal"])
    assert federated["Principal"]["Federated"] == "accounts.google.com"
    assert federated["Action"] in ("sts:AssumeRoleWithWebIdentity", ["sts:AssumeRoleWithWebIdentity"])
    assert federated["Condition"]["StringEquals"]["accounts.google.com:aud"] == "123456789012345678901"
    assert any(s["Principal"].get("AWS") == DEV_ARN for s in statements)


def test_allow_no_trust_synthesizes():
    app = cdk.App(context={"suffix": "tst1", "allowNoTrust": "true", "account": "111111111111", "region": "us-east-1"})
    built = build(app)
    template = Template.from_stack(built["iam"])
    roles = _resources(template, "AWS::IAM::Role")
    reader = next(v for v in roles.values() if v["Properties"].get("RoleName") == "steward-reader")
    blob = json.dumps(reader["Properties"]["AssumeRolePolicyDocument"])
    assert "trust-not-configured" in blob


def test_missing_trust_fails():
    app = cdk.App(context={"suffix": "tst1", "account": "111111111111", "region": "us-east-1"})
    with pytest.raises(SystemExit, match="googleAud"):
        build(app)


def test_athena_workgroup_and_outputs(templates):
    groups = _resources(templates["athena"], "AWS::Athena::WorkGroup")
    assert len(groups) == 1
    props = next(iter(groups.values()))["Properties"]
    assert props["Name"] == WORKGROUP
    assert props["RecursiveDeleteOption"] is True
    conf = props["WorkGroupConfiguration"]
    assert conf["EnforceWorkGroupConfiguration"] is True
    assert conf["BytesScannedCutoffPerQuery"] == BYTES_CUTOFF
    assert conf["EngineVersion"]["SelectedEngineVersion"] == "Athena engine version 3"
    result = conf["ResultConfiguration"]
    assert result["EncryptionConfiguration"]["EncryptionOption"] == "SSE_S3"
    assert "athena-results/" in json.dumps(result["OutputLocation"])

    athena_outs = templates["athena"].to_json()["Outputs"]
    iam_outs = templates["iam"].to_json()["Outputs"]
    storage_outs = templates["storage"].to_json()["Outputs"]
    assert "AthenaResultsS3" in athena_outs
    assert "AthenaWorkgroup" in athena_outs
    assert "ReaderRoleArn" in iam_outs
    assert "ExecutorRoleArn" in iam_outs
    assert "PersonaRolePrefix" in iam_outs
    assert "BucketName" in storage_outs
    prefix = json.dumps(iam_outs["PersonaRolePrefix"])
    assert "role/persona-" in prefix


def test_lf_tags_include_catalog_values(templates):
    tags = _resources(templates["lf"], "AWS::LakeFormation::Tag")
    by_key = {v["Properties"]["TagKey"]: v["Properties"]["TagValues"] for v in tags.values()}
    assert set(by_key) == set(LF_TAG_KEYS)
    catalog = load_catalog()
    for database in catalog["databases"]:
        assert database["capa"] in by_key["capa"]
        assert database["dominio"] in by_key["dominio"]
    for table in catalog["tables"]:
        assert table["pais"] in by_key["pais"]
        assert table["owner"] in by_key["owner"]
    assert "restringido" in by_key["fin_sensible"]
    assert "directa" in by_key["pii"]
    assert all(v == v.lower() for vals in by_key.values() for v in vals)


def test_location_uses_service_linked_role(templates):
    location = next(iter(_resources(templates["lf"], "AWS::LakeFormation::Resource").values()))
    assert location["Properties"]["UseServiceLinkedRole"] is True
    assert "Fn::ImportValue" in json.dumps(location["Properties"]["ResourceArn"])


def test_suffix_rules():
    validate_suffix("tst1")
    validate_suffix("abc")
    with pytest.raises(SystemExit):
        validate_suffix("ab")
    with pytest.raises(SystemExit):
        validate_suffix("Bad")
    with pytest.raises(SystemExit):
        validate_suffix("-abc")


def test_tag_values_cover_catalog_and_canonical_sets():
    catalog = load_catalog()
    values = tag_values(catalog)
    assert list(values) == LF_TAG_KEYS
    for key, canonical in CANONICAL_TAG_VALUES.items():
        assert values[key][: len(canonical)] == canonical
    for database in catalog["databases"]:
        assert database["capa"] in values["capa"]
        assert database["dominio"] in values["dominio"]
    for table in catalog["tables"]:
        assert table["pais"] in values["pais"]
        assert table["owner"] in values["owner"]
        for column in table["columns"]:
            assert column["pii"] in values["pii"]
            assert column["fin_sensible"] in values["fin_sensible"]
    assert all(value == value.lower() for vals in values.values() for value in vals)


def test_column_overrides_skip_defaults():
    catalog = load_catalog()
    table = next(t for t in catalog["tables"] if t["name"] == "cuentas_tarjeta")
    groups = column_overrides(table)
    flat = {name: dict(tags) for tags, cols in groups.items() for name in cols}
    assert flat["pan_token"] == {"fin_sensible": "restringido"}
    assert flat["cedula_cliente"] == {"pii": "directa"}
    assert "id_cuenta" not in flat


def test_missing_parquet_dir_is_a_warning_not_an_error(tmp_path):
    ready, message = parquet_prefixes_ready(tmp_path / "no-existe", [{"s3_prefix": "bronze/x/"}])
    assert ready is False
    assert "omite" in message.lower() or "Omite" in message or "omite" in message


def test_catalog_file_is_the_repo_catalog():
    raw = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    assert len(raw["databases"]) == 19
    assert len(raw["tables"]) == 34


def test_context_requires_trust(monkeypatch):
    app = cdk.App(context={"suffix": "tst1"})
    with pytest.raises(SystemExit, match="googleAud"):
        load_context(app)


def test_context_rejects_executor_as_admin():
    app = cdk.App(context={
        "suffix": "tst1",
        "devPrincipalArn": "arn:aws:iam::111111111111:user/dev",
        "adminPrincipalArn": "arn:aws:iam::111111111111:role/steward-grant-executor",
    })
    with pytest.raises(SystemExit, match="steward-grant-executor"):
        load_context(app)


def test_migration_flag_omits_only_executor_table_grant():
    built = build(cdk.App(context={**CONTEXT, "omitExecutorTableGrant": "true"}))
    perms = _resources(Template.from_stack(built["lf"]), "AWS::LakeFormation::PrincipalPermissions")
    assert not any(k.startswith("ExecutorTableSilverGold") for k in perms)
    assert any(k.startswith("ExecutorDbSilverGold") for k in perms)
    assert any(k.startswith("ReaderTablePolicy") for k in perms)
