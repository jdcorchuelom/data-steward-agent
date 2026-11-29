"""App CDK del lakehouse de Grupo Altamar. Synth 100 % offline: no hay lookups ni llamadas a AWS.

Ejemplo (desde este directorio):

    npx --yes aws-cdk@2 synth --all -c suffix=tst1 ^
        -c devPrincipalArn=arn:aws:iam::111111111111:user/dev ^
        -c account=111111111111 -c region=us-east-1
"""
from __future__ import annotations

import aws_cdk as cdk

from model import load_catalog, load_context, load_personas
from stacks.athena import StewardAthena
from stacks.glue_catalog import StewardGlueCatalog
from stacks.iam import StewardIam
from stacks.lakeformation import StewardLakeFormation
from stacks.storage import StewardLakeStorage


def build(app: cdk.App) -> dict:
    ctx = load_context(app)
    catalog = load_catalog()
    personas = load_personas()
    env = cdk.Environment(account=ctx.account, region=ctx.region)

    storage = StewardLakeStorage(
        app, "StewardLakeStorage", env=env, suffix=ctx.suffix, catalog=catalog,
    )
    glue = StewardGlueCatalog(
        app, "StewardGlueCatalog", env=env, catalog=catalog, bucket=storage.bucket,
    )
    athena = StewardAthena(
        app, "StewardAthena", env=env, bucket=storage.bucket,
    )
    iam = StewardIam(
        app, "StewardIam", env=env, bucket=storage.bucket, personas=personas,
        google_aud=ctx.google_aud, dev_principal_arn=ctx.dev_principal_arn,
        allow_no_trust=ctx.allow_no_trust,
    )
    lake = StewardLakeFormation(
        app, "StewardLakeFormation", env=env, catalog=catalog, bucket=storage.bucket,
        glue=glue, reader_role=iam.reader, executor_role=iam.executor, sampler_role=iam.sampler,
        admin_principal_arn=ctx.admin_principal_arn,
        omit_executor_table_grant=ctx.omit_executor_table_grant,
    )

    # El orden de despliegue sigue las referencias cruzadas. Se declara igual
    # de forma explícita: storage -> glue/athena -> iam -> lake formation.
    glue.add_dependency(storage)
    athena.add_dependency(storage)
    iam.add_dependency(storage)
    iam.add_dependency(athena)
    lake.add_dependency(storage)
    lake.add_dependency(glue)
    lake.add_dependency(iam)
    lake.add_dependency(athena)

    return {
        "storage": storage,
        "glue": glue,
        "athena": athena,
        "iam": iam,
        "lf": lake,
    }


def main() -> None:
    app = cdk.App()
    build(app)
    app.synth()


if __name__ == "__main__":
    main()
