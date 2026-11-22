"""Desmontaje del lakehouse de Altamar (inverso de deploy.py). Dry-run por defecto.

    py infra/aws/teardown.py --suffix <sufijo>                 # DRY-RUN
    py infra/aws/teardown.py --suffix <sufijo> --apply --profile sandbox

Pasos: lf_revoke, athena, glue, lf_tags, lf_deregister, s3, iam.
NO revierte DataLakeSettings (el llamador sigue como admin y los defaults siguen vacíos): es seguro y evita
dejar la cuenta con IAMAllowedPrincipals activo. Si quieres quitarlo, hazlo a mano en la consola de Lake Formation.
Destructivo: borra TODO el contenido del bucket altamar-lakehouse-<sufijo>.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from botocore.exceptions import ClientError  # noqa: E402

import common  # noqa: E402
from common import EXECUTOR_ROLE, LF_TAG_KEYS, READER_ROLE, WORKGROUP, Ctx, Op, Step, err_code  # noqa: E402


def _ignore(codes, fn):
    try:
        fn()
    except ClientError as e:
        if err_code(e) not in codes:
            raise


def step_lf_revoke(ctx: Ctx) -> Step:
    def run(c: Ctx):
        lf = c.client("lakeformation")
        mine = {c.reader_arn, c.executor_arn} | {c.arn_role(c.persona_role(u["id"])) for u in c.personas}
        for t in c.catalog["tables"]:  # filtros de celdas creados por el ejecutor en tiempo de ejecución
            try:
                flt = lf.list_data_cells_filter(Table={"DatabaseName": t["database"], "Name": t["name"]}).get("DataCellsFilters", [])
            except ClientError:
                flt = []
            for f in flt:
                _ignore(("EntityNotFoundException",), lambda f=f: lf.delete_data_cells_filter(
                    TableCatalogId=f["TableCatalogId"], DatabaseName=f["DatabaseName"], TableName=f["TableName"], Name=f["Name"]))
        paginator_token = None
        entries = []
        while True:
            kw = {"NextToken": paginator_token} if paginator_token else {}
            r = lf.list_permissions(**kw)
            entries += r.get("PrincipalResourcePermissions", [])
            paginator_token = r.get("NextToken")
            if not paginator_token:
                break
        for e in entries:
            if e["Principal"]["DataLakePrincipalIdentifier"] in mine:
                kw = {"Principal": e["Principal"], "Resource": e["Resource"], "Permissions": e["Permissions"]}
                if e.get("PermissionsWithGrantOption"):
                    kw["PermissionsWithGrantOption"] = e["PermissionsWithGrantOption"]
                _ignore(("EntityNotFoundException", "InvalidInputException"), lambda kw=kw: lf.revoke_permissions(**kw))

    return Step("lf_revoke", "Revocar permisos de LF de los roles del proyecto y borrar data cells filters", [
        Op("lakeformation.list_data_cells_filter por tabla -> delete_data_cells_filter; list_permissions -> revoke_permissions de steward-reader, "
           "steward-grant-executor y persona-*", run)])


def step_athena(ctx: Ctx) -> Step:
    return Step("athena", "Borrar workgroup", [
        Op(f"athena.delete_work_group {WORKGROUP} RecursiveDeleteOption=true",
           lambda c: _ignore(("InvalidRequestException",), lambda: c.client("athena").delete_work_group(WorkGroup=WORKGROUP, RecursiveDeleteOption=True)))])


def step_glue(ctx: Ctx) -> Step:
    def run(c: Ctx):
        g = c.client("glue")
        for t in c.catalog["tables"]:
            _ignore(("EntityNotFoundException",), lambda t=t: g.delete_table(DatabaseName=t["database"], Name=t["name"]))
        for d in c.catalog["databases"]:
            _ignore(("EntityNotFoundException",), lambda d=d: g.delete_database(Name=d["name"]))

    return Step("glue", "Borrar tablas y bases de Glue (esto elimina también las asociaciones de LF-Tags)", [
        Op(f"glue.delete_table x{len(ctx.catalog['tables'])}; glue.delete_database x{len(ctx.catalog['databases'])}", run)])


def step_lf_tags(ctx: Ctx) -> Step:
    def run(c: Ctx):
        lf = c.client("lakeformation")
        for k in LF_TAG_KEYS:
            _ignore(("EntityNotFoundException",), lambda k=k: lf.delete_lf_tag(TagKey=k))

    return Step("lf_tags", "Borrar LF-Tags", [Op("lakeformation.delete_lf_tag x6", run)])


def step_lf_deregister(ctx: Ctx) -> Step:
    return Step("lf_deregister", "Desregistrar ubicación S3 de Lake Formation", [
        Op(f"lakeformation.deregister_resource arn:aws:s3:::{ctx.bucket}",
           lambda c: _ignore(("EntityNotFoundException",), lambda: c.client("lakeformation").deregister_resource(ResourceArn=f"arn:aws:s3:::{c.bucket}")))])


def step_s3(ctx: Ctx) -> Step:
    def run(c: Ctx):
        s3 = c.client("s3")
        try:
            s3.head_bucket(Bucket=c.bucket)
        except ClientError:
            return
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=c.bucket):
            objs = [{"Key": o["Key"]} for o in page.get("Contents", [])]
            if objs:
                s3.delete_objects(Bucket=c.bucket, Delete={"Objects": objs})
        s3.delete_bucket(Bucket=c.bucket)

    return Step("s3", "Vaciar y borrar el bucket del lake", [Op(f"s3.delete_objects (todo) + s3.delete_bucket {ctx.bucket}", run)])


def step_iam(ctx: Ctx) -> Step:
    names = [READER_ROLE, EXECUTOR_ROLE] + [ctx.persona_role(u["id"]) for u in ctx.personas]

    def run(c: Ctx):
        iam = c.client("iam")
        for n in names:
            try:
                for p in iam.list_role_policies(RoleName=n)["PolicyNames"]:
                    iam.delete_role_policy(RoleName=n, PolicyName=p)
                for p in iam.list_attached_role_policies(RoleName=n)["AttachedPolicies"]:
                    iam.detach_role_policy(RoleName=n, PolicyArn=p["PolicyArn"])
                iam.delete_role(RoleName=n)
            except ClientError as e:
                if err_code(e) != "NoSuchEntity":
                    raise

    return Step("iam", "Borrar roles IAM", [Op("iam.delete_role (y políticas inline): " + ", ".join(names), run)])


BUILDERS = [step_lf_revoke, step_athena, step_glue, step_lf_tags, step_lf_deregister, step_s3, step_iam]


def build_plan(ctx: Ctx):
    return [b(ctx) for b in BUILDERS]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    common.add_common_args(ap)
    args = ap.parse_args(argv)
    if args.apply and not args.suffix:
        raise SystemExit("--suffix es obligatorio con --apply")
    return common.main_boilerplate(args, build_plan, "teardown")


if __name__ == "__main__":
    sys.exit(main())
