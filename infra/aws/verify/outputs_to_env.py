"""Lee los outputs de los stacks Steward y los imprime como lineas de entorno.

No abre ni escribe ningun archivo. La region no es un output de CloudFormation:
se imprime con el valor de --region (la misma con la que se consulta la API).

Uso (desde la raiz del repositorio):

    py -m infra.aws.verify.outputs_to_env --profile default --region us-east-1
"""
from __future__ import annotations

import argparse
import sys

from botocore.exceptions import ClientError

# Unico mapeo stack -> OutputKey de CloudFormation -> variable.
# El OutputKey es el id del CfnOutput (CDK quita lo que no sea alfanumerico).
# Ids leidos de stacks/storage.py, stacks/athena.py y stacks/iam.py.
# Si el CDK los renombra, actualizar solo esta tabla.
STACK_OUTPUTS = (
    ("StewardLakeStorage", "BucketName", "LAKE_BUCKET"),
    ("StewardAthena", "AthenaResultsS3", "ATHENA_RESULTS_S3"),
    ("StewardIam", "ReaderRoleArn", "AWS_READER_ROLE_ARN"),
    ("StewardIam", "ExecutorRoleArn", "AWS_EXECUTOR_ROLE_ARN"),
    ("StewardIam", "PersonaRolePrefix", "AWS_PERSONA_ROLE_PREFIX"),
)


def _parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="py -m infra.aws.verify.outputs_to_env",
        description="Imprime las variables de entorno del lakehouse a partir de los outputs CloudFormation.",
    )
    parser.add_argument("--profile", required=True, help="Perfil de AWS CLI, por ejemplo default.")
    parser.add_argument("--region", required=True, help="Region del deploy. Se imprime como AWS_REGION.")
    return parser.parse_args(argv)


def _error_code(err: ClientError) -> str:
    info = err.response.get("Error") or {}
    return str(info.get("Code") or err)


def collect_env(session, region: str) -> tuple[list[str], list[str]]:
    """Devuelve (lineas KEY=VALUE, errores). No imprime ni toca el disco."""
    cfn = session.client("cloudformation")
    cache: dict[str, dict[str, str] | None] = {}
    errors: list[str] = []
    values: dict[str, str] = {}

    for stack_name, output_key, env_name in STACK_OUTPUTS:
        if stack_name not in cache:
            try:
                response = cfn.describe_stacks(StackName=stack_name)
            except ClientError as err:
                cache[stack_name] = None
                errors.append(f"{stack_name}: describe_stacks {_error_code(err)}")
            else:
                stacks = response.get("Stacks") or []
                outputs = (stacks[0].get("Outputs") if stacks else None) or []
                cache[stack_name] = {
                    item["OutputKey"]: item["OutputValue"]
                    for item in outputs
                    if "OutputKey" in item and "OutputValue" in item
                }
        found = cache[stack_name]
        if not found or output_key not in found:
            errors.append(f"falta el output {output_key} en el stack {stack_name}")
            continue
        values[env_name] = found[output_key]

    if errors:
        return [], errors

    lines = [f"{env_name}={values[env_name]}" for _stack, _key, env_name in STACK_OUTPUTS]
    lines.append(f"AWS_REGION={region}")
    return lines, []


def main(argv: list[str] | None = None, session=None) -> int:
    args = _parse(argv)
    if session is None:
        import boto3

        session = boto3.Session(profile_name=args.profile, region_name=args.region)
    lines, errors = collect_env(session, args.region)
    if errors:
        for message in errors:
            print(message, file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
