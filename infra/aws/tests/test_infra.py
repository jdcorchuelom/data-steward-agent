import json
import os
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

import common
import deploy
import teardown

SNAP_DIR = Path(__file__).parent / "snapshots"
FLAGS = ["--suffix", "demo", "--google-aud", "123456789012345678901", "--dev-principal-arn", "arn:aws:iam::123456789012:user/dev"]


def _snapshot(name: str, text: str):
    f = SNAP_DIR / name
    if os.environ.get("UPDATE_SNAPSHOTS") or not f.exists():
        SNAP_DIR.mkdir(exist_ok=True)
        f.write_text(text, encoding="utf-8", newline="\n")
    assert text == f.read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _no_real_aws(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


def test_dry_run_snapshot_and_no_aws_calls(capsys, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("dry-run no debe crear sesiones/clientes de AWS")
    monkeypatch.setattr(boto3, "Session", boom)
    assert deploy.main(["--suffix", "demo"]) == 0
    out = capsys.readouterr().out
    assert "DRY-RUN" in out and "altamar-lakehouse-demo" in out
    _snapshot("deploy_plan.txt", out)


def test_teardown_dry_run_snapshot(capsys, monkeypatch):
    monkeypatch.setattr(boto3, "Session", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no AWS")))
    assert teardown.main(["--suffix", "demo"]) == 0
    _snapshot("teardown_plan.txt", capsys.readouterr().out)


def test_apply_requires_suffix():
    with pytest.raises(SystemExit):
        deploy.main(["--apply", "--google-aud", "x"])


def test_apply_requires_trust_principal():
    with pytest.raises(SystemExit):
        with mock_aws():
            deploy.main(["--apply", "--suffix", "demo"])


def test_trust_policies():
    ctx = common.Ctx(account_id="111111111111", google_aud="999", dev_principal_arn="arn:aws:iam::111111111111:user/me", apply=True)
    t = deploy.trust_for_service_role(ctx)
    fed = t["Statement"][0]
    assert fed["Principal"] == {"Federated": "accounts.google.com"}
    assert fed["Action"] == "sts:AssumeRoleWithWebIdentity"
    assert fed["Condition"]["StringEquals"] == {"accounts.google.com:aud": "999"}
    assert t["Statement"][1]["Principal"] == {"AWS": "arn:aws:iam::111111111111:user/me"}
    p = deploy.trust_for_persona(ctx)
    assert p["Statement"][0]["Principal"] == {"AWS": "arn:aws:iam::111111111111:role/steward-reader"}


def test_policies_do_not_leak_data_access():
    ctx = common.Ctx(account_id="111111111111", suffix="demo")
    for pol in (deploy.reader_policy(ctx), deploy.executor_policy(ctx)):
        acts = [a for s in pol["Statement"] for a in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])]
        assert "lakeformation:GetDataAccess" not in acts
        assert not any(a.startswith("s3:") and "Object" in a and a != "s3:GetObject" and a != "s3:PutObject" for a in acts)
    pol = deploy.persona_policy(ctx)
    s3_res = [s["Resource"] for s in pol["Statement"] if s["Sid"] == "S3ResultsObjects"]
    assert s3_res == ["arn:aws:s3:::altamar-lakehouse-demo/athena-results/*"]  # nada de acceso directo a datos


def test_column_overrides_only_non_default():
    cat = common.load_catalog()
    t = next(t for t in cat["tables"] if t["name"] == "cuentas_tarjeta")
    groups = deploy.column_overrides(t)
    flat = {c for cols in groups.values() for c in cols}
    assert "pan_token" in flat and "pais_iso" not in flat
    assert all(v != "no" for k in groups for _, v in k)


@pytest.fixture(scope="module")
def parquet_dir(tmp_path_factory):
    from data.seed import generate
    tmp = tmp_path_factory.mktemp("pq")
    generate.OUT_DIR = tmp / "output"
    generate.CATALOG_PATH = tmp / "c.json"
    generate.CSV_PATH = tmp / "c.csv"
    generate.main([])
    return tmp / "output"


@mock_aws
def test_apply_end_to_end_and_idempotent(parquet_dir, monkeypatch, capsys):
    monkeypatch.setattr(deploy, "OUTPUT_DIR", parquet_dir)
    args = ["--apply", *FLAGS]
    assert deploy.main(args) == 0
    assert deploy.main(args) == 0  # segunda vez: idempotente
    capsys.readouterr()

    s3 = boto3.client("s3", region_name="us-east-1")
    b = "altamar-lakehouse-demo"
    pab = s3.get_public_access_block(Bucket=b)["PublicAccessBlockConfiguration"]
    assert all(pab.values())
    enc = s3.get_bucket_encryption(Bucket=b)["ServerSideEncryptionConfiguration"]["Rules"][0]["ApplyServerSideEncryptionByDefault"]
    assert enc["SSEAlgorithm"] == "AES256"
    assert "Status" not in s3.get_bucket_versioning(Bucket=b)
    keys = [o["Key"] for o in s3.list_objects_v2(Bucket=b).get("Contents", [])]
    assert "silver/clientes/clientes/part-0000.parquet" in keys and "athena-results/" in keys

    cat = common.load_catalog()
    glue = boto3.client("glue", region_name="us-east-1")
    dbs = {d["Name"] for d in glue.get_databases()["DatabaseList"]}
    assert dbs == {d["name"] for d in cat["databases"]}
    tb = glue.get_table(DatabaseName="silver_credito", Name="cuentas_tarjeta")["Table"]
    assert tb["StorageDescriptor"]["Location"] == f"s3://{b}/silver/credito/cuentas_tarjeta/"
    comments = {c["Name"]: c.get("Comment") for c in tb["StorageDescriptor"]["Columns"]}
    assert comments["pan_token"].startswith("Token del PAN")

    lf = boto3.client("lakeformation", region_name="us-east-1")
    settings = lf.get_data_lake_settings()["DataLakeSettings"]
    assert settings["CreateDatabaseDefaultPermissions"] == [] and settings["CreateTableDefaultPermissions"] == []
    assert settings["DataLakeAdmins"]
    tags = {t["TagKey"]: t["TagValues"] for t in lf.list_lf_tags()["LFTags"]}
    assert set(tags) == set(common.LF_TAG_KEYS)
    assert set(tags["capa"]) == {"bronze", "silver", "gold"}

    ath = boto3.client("athena", region_name="us-east-1")
    wg = ath.get_work_group(WorkGroup="wg_governance")["WorkGroup"]["Configuration"]
    assert wg["EnforceWorkGroupConfiguration"] is True
    assert wg["BytesScannedCutoffPerQuery"] == common.BYTES_CUTOFF
    assert wg["ResultConfiguration"]["OutputLocation"] == f"s3://{b}/athena-results/"

    iam = boto3.client("iam", region_name="us-east-1")
    names = {r["RoleName"] for r in iam.list_roles()["Roles"]}
    personas = {f"persona-{u['id']}" for u in common.load_personas()}
    assert {"steward-reader", "steward-grant-executor"} | personas <= names
    tr = iam.get_role(RoleName="steward-reader")["Role"]["AssumeRolePolicyDocument"]
    assert tr["Statement"][0]["Principal"]["Federated"] == "accounts.google.com"
    assert tr["Statement"][0]["Condition"]["StringEquals"]["accounts.google.com:aud"] == "123456789012345678901"
    ptr = iam.get_role(RoleName="persona-valeria")["Role"]["AssumeRolePolicyDocument"]
    assert ptr["Statement"][0]["Principal"]["AWS"].endswith(":role/steward-reader")

    perms = lf.list_permissions()["PrincipalResourcePermissions"]
    ex = [p for p in perms if p["Principal"]["DataLakePrincipalIdentifier"].endswith(":role/steward-grant-executor")]
    sel = [p for p in ex if "SELECT" in p["Permissions"]]
    assert sel, "el ejecutor debe tener SELECT por tag policy"
    for p in sel:
        expr = p["Resource"]["LFTagPolicy"]["Expression"]
        assert expr == [{"TagKey": "capa", "TagValues": ["silver", "gold"]}]
        assert "SELECT" in p["PermissionsWithGrantOption"]
    rd = [p for p in perms if p["Principal"]["DataLakePrincipalIdentifier"].endswith(":role/steward-reader")]
    assert rd and not any("SELECT" in p["Permissions"] for p in rd)

    # teardown. moto 5.0.x tiene un bug en LakeFormation.revoke_permissions (KeyError al quitar un grant existente de
    # LFTagPolicy); se neutraliza solo en este test para verificar el resto del desmontaje.
    from moto.lakeformation.models import LakeFormationBackend
    monkeypatch.setattr(LakeFormationBackend, "revoke_permissions", lambda *a, **k: None)
    assert teardown.main(["--apply", "--suffix", "demo"]) == 0
    assert "altamar-lakehouse-demo" not in [x["Name"] for x in s3.list_buckets()["Buckets"]]
    assert not {r["RoleName"] for r in iam.list_roles()["Roles"]} & ({"steward-reader"} | personas)
    assert glue.get_databases()["DatabaseList"] == []
    assert teardown.main(["--apply", "--suffix", "demo"]) == 0  # idempotente
