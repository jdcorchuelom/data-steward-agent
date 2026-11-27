"""Verificacion offline con botocore Stubber. No llama a AWS."""
from __future__ import annotations

from datetime import datetime, timezone

import botocore.session
from botocore.stub import Stubber

from infra.aws.verify import verify_deploy
from infra.aws.verify.verify_deploy import (
    BYTES_CUTOFF,
    EXECUTOR_ROLE,
    READER_ROLE,
    WORKGROUP,
    column_sample_targets,
    load_catalog,
    load_personas,
    main,
    run,
    tag_values,
)

SUFFIX = "jdc01"
BUCKET = f"altamar-lakehouse-{SUFFIX}"
ACCOUNT = "123456789012"
CREATED = datetime(2026, 1, 1, tzinfo=timezone.utc)
SERVICES = ("s3", "glue", "lakeformation", "athena", "iam")


def _arn(role_name: str) -> str:
    return f"arn:aws:iam::{ACCOUNT}:role/{role_name}"


class FakeSession:
    def __init__(self, clients: dict):
        self._clients = clients

    def client(self, name: str, **kwargs):
        if kwargs:
            raise AssertionError(kwargs)
        return self._clients[name]


def _clients():
    session = botocore.session.get_session()
    clients = {name: session.create_client(name, region_name="us-east-1") for name in SERVICES}
    stubbers = {name: Stubber(client) for name, client in clients.items()}
    return clients, stubbers


def _role_response(role_name: str) -> dict:
    return {
        "Role": {
            "Path": "/",
            "RoleName": role_name,
            "RoleId": "AROAEXAMPLE12345",
            "Arn": _arn(role_name),
            "CreateDate": CREATED,
        }
    }


def _permission(principal: str, expression: list[str], permissions: list[str], grant: list[str]) -> dict:
    return {
        "Principal": {"DataLakePrincipalIdentifier": principal},
        "Resource": {
            "LFTagPolicy": {
                "ResourceType": "TABLE",
                "Expression": [{"TagKey": "capa", "TagValues": list(expression)}],
            }
        },
        "Permissions": list(permissions),
        "PermissionsWithGrantOption": list(grant),
    }


def _column_response(column: str, tag_key: str, tag_value: str | None) -> dict:
    if tag_value is None:
        return {"LFTagsOnColumns": []}
    return {
        "LFTagsOnColumns": [{
            "Name": column,
            "LFTags": [{"TagKey": tag_key, "TagValues": [tag_value]}],
        }]
    }


def _table_response(pais: str, owner: str) -> dict:
    return {
        "LFTagsOnTable": [
            {"TagKey": "pais", "TagValues": [pais.lower()]},
            {"TagKey": "owner", "TagValues": [owner.lower()]},
        ]
    }


def stub_deploy(stubbers, catalog, personas, *, executor_capa, reader_select, pan_token_tagged, missing_roles):
    """Mismo orden que collect_checks."""
    s3 = stubbers["s3"]
    glue = stubbers["glue"]
    lf = stubbers["lakeformation"]
    iam = stubbers["iam"]
    athena = stubbers["athena"]

    s3.add_response("head_bucket", {}, {"Bucket": BUCKET})
    s3.add_response(
        "get_public_access_block",
        {
            "PublicAccessBlockConfiguration": {
                "BlockPublicAcls": True,
                "IgnorePublicAcls": True,
                "BlockPublicPolicy": True,
                "RestrictPublicBuckets": True,
            }
        },
        {"Bucket": BUCKET},
    )
    s3.add_response(
        "get_bucket_encryption",
        {
            "ServerSideEncryptionConfiguration": {
                "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
            }
        },
        {"Bucket": BUCKET},
    )
    for table in catalog["tables"]:
        prefix = table["s3_prefix"]
        s3.add_response(
            "list_objects_v2",
            {
                "IsTruncated": False,
                "Name": BUCKET,
                "Prefix": prefix,
                "KeyCount": 1,
                "Contents": [{
                    "Key": f"{prefix}part-0000.parquet",
                    "LastModified": CREATED,
                    "ETag": '"parquet"',
                    "Size": 128,
                    "StorageClass": "STANDARD",
                }],
            },
            {"Bucket": BUCKET, "Prefix": prefix},
        )

    for database in catalog["databases"]:
        glue.add_response("get_database", {"Database": {"Name": database["name"]}}, {"Name": database["name"]})
    for table in catalog["tables"]:
        glue.add_response(
            "get_table",
            {"Table": {"Name": table["name"], "DatabaseName": table["database"]}},
            {"DatabaseName": table["database"], "Name": table["name"]},
        )

    lf.add_response(
        "list_lf_tags",
        {"LFTags": [{"TagKey": key, "TagValues": values} for key, values in tag_values(catalog).items()]},
        {},
    )
    for database, table, column, tag_key, tag_value in column_sample_targets(catalog):
        value = None if (column == "pan_token" and not pan_token_tagged) else tag_value
        lf.add_response(
            "get_resource_lf_tags",
            _column_response(column, tag_key, value),
            {
                "Resource": {
                    "TableWithColumns": {
                        "DatabaseName": database,
                        "Name": table,
                        "ColumnNames": [column],
                    }
                },
                "ShowAssignedLFTags": True,
            },
        )
    for table in catalog["tables"]:
        lf.add_response(
            "get_resource_lf_tags",
            _table_response(table["pais"], table["owner"]),
            {
                "Resource": {"Table": {"DatabaseName": table["database"], "Name": table["name"]}},
                "ShowAssignedLFTags": True,
            },
        )

    role_names = [READER_ROLE, EXECUTOR_ROLE, "steward-sampler", *[f"persona-{user['id']}" for user in personas]]
    for role_name in role_names:
        if role_name in missing_roles:
            iam.add_client_error(
                "get_role",
                service_error_code="NoSuchEntity",
                service_message="not found",
                http_status_code=404,
                expected_params={"RoleName": role_name},
            )
        else:
            iam.add_response("get_role", _role_response(role_name), {"RoleName": role_name})

    reader_perms = ["SELECT", "DESCRIBE"] if reader_select else ["DESCRIBE"]
    reader_perm = _permission(_arn(READER_ROLE), ["bronze", "silver", "gold"], reader_perms, [])
    executor_perm = _permission(
        _arn(EXECUTOR_ROLE), list(executor_capa), ["SELECT", "DESCRIBE"], ["SELECT", "DESCRIBE"]
    )
    other_perm = _permission(_arn("otro-rol"), ["bronze"], ["SELECT"], ["SELECT"])
    # Llamada sin filtro (Principal sin Resource no esta permitido en ListPermissions).
    lf.add_response(
        "list_permissions",
        {"PrincipalResourcePermissions": [reader_perm, other_perm]},
        {},
    )
    lf.add_response(
        "list_permissions",
        {"PrincipalResourcePermissions": [executor_perm, reader_perm]},
        {"ResourceType": "LF_TAG_POLICY_TABLE"},
    )
    lf.add_client_error(
        "list_permissions",
        service_error_code="InvalidInputException",
        expected_params={"ResourceType": "LF_TAG_POLICY_DATABASE"},
    )
    for database in catalog["databases"]:
        lf.add_response(
            "list_permissions",
            {"PrincipalResourcePermissions": []},
            {"Resource": {"Database": {"Name": database["name"]}}},
        )

    athena.add_response(
        "get_work_group",
        {
            "WorkGroup": {
                "Name": WORKGROUP,
                "State": "ENABLED",
                "Configuration": {
                    "ResultConfiguration": {"OutputLocation": f"s3://{BUCKET}/athena-results/"},
                    "EnforceWorkGroupConfiguration": True,
                    "BytesScannedCutoffPerQuery": BYTES_CUTOFF,
                },
            }
        },
        {"WorkGroup": WORKGROUP},
    )
    for stubber in stubbers.values():
        stubber.activate()


def _case(**overrides):
    catalog = load_catalog()
    personas = load_personas()
    options = {
        "executor_capa": ("silver", "gold"),
        "reader_select": False,
        "pan_token_tagged": True,
        "missing_roles": frozenset(),
    }
    options.update(overrides)
    clients, stubbers = _clients()
    stub_deploy(stubbers, catalog, personas, **options)
    return FakeSession(clients), stubbers, catalog, personas


def _fails(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith("FAIL ")]


def test_all_checks_pass(capsys):
    session, stubbers, catalog, personas = _case()
    code = main(
        ["--profile", "default", "--region", "us-east-1", "--suffix", SUFFIX],
        session=session,
    )
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert code == 0
    assert captured.err == ""
    assert lines
    assert all(line.startswith("PASS ") for line in lines)
    samples = [target for target in column_sample_targets(catalog) if target[0] is not None]
    expected = (
        3
        + len(catalog["tables"])
        + len(catalog["databases"])
        + len(catalog["tables"])
        + 6
        + len(samples)
        + len(catalog["tables"])
        + 3  # roles reader, executor, sampler
        + len(personas)
        + 3  # lf-perm reader, executor, sampler
        + len(catalog["databases"])
        + 1
    )
    assert len(lines) == expected
    assert any(line.startswith("PASS s3 bucket:") and BUCKET in line for line in lines)
    assert any("pan_token" in line and "fin_sensible=restringido" in line for line in lines)
    assert any(line.startswith("PASS iam role: persona-valeria") for line in lines)
    assert any(line.startswith("PASS athena workgroup:") and str(BYTES_CUTOFF) in line for line in lines)
    for stubber in stubbers.values():
        stubber.assert_no_pending_responses()


def test_bronze_grantable_select_fails():
    session, stubbers, _catalog, _personas = _case(executor_capa=("bronze", "silver", "gold"))
    code, lines = run(session, suffix=SUFFIX)
    fails = _fails(lines)
    assert code == 1
    assert len(fails) == 1
    assert fails[0].startswith("FAIL lf-perm executor:")
    assert "bronze" in fails[0]
    for stubber in stubbers.values():
        stubber.assert_no_pending_responses()


def test_reader_with_select_fails():
    session, stubbers, _catalog, _personas = _case(reader_select=True)
    code, lines = run(session, suffix=SUFFIX)
    fails = _fails(lines)
    assert code == 1
    assert len(fails) == 1
    assert fails[0].startswith("FAIL lf-perm reader:")
    assert "SELECT" in fails[0]
    for stubber in stubbers.values():
        stubber.assert_no_pending_responses()


def test_missing_pan_token_tag_fails():
    session, stubbers, _catalog, _personas = _case(pan_token_tagged=False)
    code, lines = run(session, suffix=SUFFIX)
    fails = _fails(lines)
    assert code == 1
    assert fails
    assert all("pan_token" in line for line in fails)
    assert any("fin_sensible=restringido" in line for line in fails)
    assert any(line.startswith("PASS lf-assign column:") and "cedula_cliente" in line for line in lines)
    assert any(line.startswith("PASS lf-assign column:") and "cuenta_liquidacion" in line for line in lines)
    for stubber in stubbers.values():
        stubber.assert_no_pending_responses()


def test_missing_persona_role_fails():
    session, stubbers, _catalog, _personas = _case(missing_roles=frozenset({"persona-valeria"}))
    code, lines = run(session, suffix=SUFFIX)
    fails = _fails(lines)
    assert code == 1
    assert len(fails) == 1
    assert "persona-valeria" in fails[0]
    assert fails[0].startswith("FAIL iam role:")
    for stubber in stubbers.values():
        stubber.assert_no_pending_responses()


def test_aws_calls_are_read_only():
    text = open(verify_deploy.__file__, encoding="utf-8").read()
    required = (
        "s3.head_bucket",
        "s3.get_public_access_block",
        "s3.get_bucket_encryption",
        "s3.list_objects_v2",
        "glue.get_database",
        "glue.get_table",
        "lf.list_lf_tags",
        "lf.get_resource_lf_tags",
        "lf.list_permissions",
        "iam.get_role",
        "athena.get_work_group",
    )
    for call in required:
        assert call in text
    banned = (
        ".put_",
        ".create_",
        ".delete_",
        ".update_",
        ".grant_",
        ".revoke_",
        ".start_query",
        ".batch_",
    )
    for token in banned:
        assert token not in text
    assert ".env" not in text
