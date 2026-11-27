"""Roles steward-reader, steward-grant-executor y persona-<id>."""
from __future__ import annotations

import aws_cdk as cdk
from aws_cdk import Duration, Stack, Tags
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from constructs import Construct

from model import (
    ATHENA_ACTIONS,
    EXECUTOR_ROLE,
    EXECUTOR_WRITE_ACTIONS,
    GLUE_READ_ACTIONS,
    LF_READ_ACTIONS,
    PERSONA_PREFIX,
    READER_ROLE,
    RESULTS_PREFIX,
    SAMPLER_ROLE,
    WORKGROUP,
)


def _glue_read() -> iam.PolicyStatement:
    return iam.PolicyStatement(sid="GlueRead", actions=GLUE_READ_ACTIONS, resources=["*"])


def _lf_read() -> iam.PolicyStatement:
    # Lista explícita: no incluye lakeformation:GetDataAccess.
    return iam.PolicyStatement(sid="LakeFormationRead", actions=LF_READ_ACTIONS, resources=["*"])


def _athena(scope: Construct) -> iam.PolicyStatement:
    workgroup_arn = Stack.of(scope).format_arn(
        service="athena", resource="workgroup", resource_name=WORKGROUP,
    )
    return iam.PolicyStatement(sid="AthenaWorkgroup", actions=ATHENA_ACTIONS, resources=[workgroup_arn])


def _s3_results(scope: Construct, bucket: s3.IBucket) -> list[iam.PolicyStatement]:
    return [
        # GetBucketLocation no admite la clave s3:prefix: con la condición, Athena falla con
        # "Unable to verify/create output bucket".
        iam.PolicyStatement(
            sid="S3ResultsBucketLocation",
            actions=["s3:GetBucketLocation"],
            resources=[bucket.bucket_arn],
        ),
        iam.PolicyStatement(
            sid="S3ResultsBucket",
            actions=["s3:ListBucket"],
            resources=[bucket.bucket_arn],
            conditions={"StringLike": {"s3:prefix": [f"{RESULTS_PREFIX}*", RESULTS_PREFIX]}},
        ),
        iam.PolicyStatement(
            sid="S3ResultsObjects",
            actions=["s3:GetObject", "s3:PutObject", "s3:AbortMultipartUpload"],
            resources=[bucket.arn_for_objects(f"{RESULTS_PREFIX}*")],
        ),
    ]


def _service_trust(scope: Construct, google_aud: str | None, dev_principal_arn: str | None, allow_no_trust: bool) -> iam.IPrincipal:
    principals: list[iam.IPrincipal] = []
    if google_aud:
        # INCIERTO: para Google, `accounts.google.com:aud` se evalúa contra el claim `azp`
        # y `accounts.google.com:oaud` contra `aud`. Igual que el script boto3.
        principals.append(iam.WebIdentityPrincipal(
            "accounts.google.com",
            conditions={"StringEquals": {"accounts.google.com:aud": google_aud}},
        ))
    if dev_principal_arn:
        principals.append(iam.ArnPrincipal(dev_principal_arn))
    if not principals:
        if not allow_no_trust:
            raise SystemExit(
                "Synth abortado: indica -c googleAud=<id> y/o -c devPrincipalArn=<arn> "
                "(o -c allowNoTrust=true para sintetizar sin una confianza usable)."
            )
        # Confianza que no se puede asumir. Solo permite que el template sintetice.
        principals.append(iam.AccountRootPrincipal().with_conditions({
            "StringEquals": {"aws:PrincipalArn": "arn:aws:iam::000000000000:role/trust-not-configured"},
        }))
    if len(principals) == 1:
        return principals[0]
    return iam.CompositePrincipal(*principals)


class StewardIam(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        bucket: s3.IBucket,
        personas: list,
        google_aud: str | None,
        dev_principal_arn: str | None,
        allow_no_trust: bool,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        persona_resource = Stack.of(self).format_arn(
            service="iam", region="", resource="role", resource_name=f"{PERSONA_PREFIX}*",
        )
        sampler_resource = Stack.of(self).format_arn(
            service="iam", region="", resource="role", resource_name=SAMPLER_ROLE,
        )

        self.reader = iam.Role(
            self,
            "Reader",
            role_name=READER_ROLE,
            assumed_by=_service_trust(self, google_aud, dev_principal_arn, allow_no_trust),
            description="Data Steward: lectura de catalogo y verificacion de acceso",
            max_session_duration=Duration.hours(1),
            inline_policies={
                READER_ROLE: iam.PolicyDocument(statements=[
                    _glue_read(),
                    _lf_read(),
                    _athena(self),
                    *_s3_results(self, bucket),
                    iam.PolicyStatement(
                        sid="AssumePersonas",
                        actions=["sts:AssumeRole"],
                        resources=[persona_resource, sampler_resource],
                    ),
                ]),
            },
        )
        self.executor = iam.Role(
            self,
            "Executor",
            role_name=EXECUTOR_ROLE,
            assumed_by=_service_trust(self, google_aud, dev_principal_arn, allow_no_trust),
            description="Data Steward: ejecuta grants aprobados (solo silver/gold via LF)",
            max_session_duration=Duration.hours(1),
            inline_policies={
                EXECUTOR_ROLE: iam.PolicyDocument(statements=[
                    _glue_read(),
                    _lf_read(),
                    iam.PolicyStatement(
                        sid="LakeFormationWrite",
                        actions=EXECUTOR_WRITE_ACTIONS,
                        resources=["*"],
                    ),
                ]),
            },
        )

        # Muestreo para clasificar columnas: SELECT solo silver/gold (en Lake Formation),
        # sin grant option. Lo asume steward-reader; el MCP enmascara todo lo que devuelve.
        self.sampler = iam.Role(
            self,
            "Sampler",
            role_name=SAMPLER_ROLE,
            assumed_by=self.reader,
            description="Data Steward: muestreo enmascarado para clasificar columnas (silver/gold)",
            max_session_duration=Duration.hours(1),
            inline_policies={
                "sampler-athena": iam.PolicyDocument(statements=[
                    _glue_read(),
                    iam.PolicyStatement(
                        sid="LfDataAccess",
                        actions=["lakeformation:GetDataAccess"],
                        resources=["*"],
                    ),
                    _athena(self),
                    *_s3_results(self, bucket),
                ]),
            },
        )

        self.persona_roles: dict[str, iam.Role] = {}
        for user in personas:
            uid = user["id"]
            role_name = f"{PERSONA_PREFIX}{uid}"
            role = iam.Role(
                self,
                f"Persona{uid}",
                role_name=role_name,
                assumed_by=self.reader,
                description=f"Usuario de prueba {uid} ({user['rol']})",
                max_session_duration=Duration.hours(1),
                inline_policies={
                    "persona-athena": iam.PolicyDocument(statements=[
                        _glue_read(),
                        iam.PolicyStatement(
                            sid="LfDataAccess",
                            actions=["lakeformation:GetDataAccess"],
                            resources=["*"],
                        ),
                        _athena(self),
                        *_s3_results(self, bucket),
                    ]),
                },
            )
            self.persona_roles[uid] = role

        for role in (self.reader, self.executor, self.sampler, *self.persona_roles.values()):
            Tags.of(role).add("proyecto", "data-steward-agent")

        account = Stack.of(self).account
        cdk.CfnOutput(
            self, "ReaderRoleArn", value=self.reader.role_arn,
            description="ARN de steward-reader. Variable AWS_READER_ROLE_ARN.",
        )
        cdk.CfnOutput(
            self, "ExecutorRoleArn", value=self.executor.role_arn,
            description="ARN de steward-grant-executor. Variable AWS_EXECUTOR_ROLE_ARN.",
        )
        cdk.CfnOutput(
            self, "SamplerRoleArn", value=self.sampler.role_arn,
            description="ARN de steward-sampler. Variable AWS_SAMPLER_ROLE_ARN (opcional).",
        )
        cdk.CfnOutput(
            self, "PersonaRolePrefix",
            value=f"arn:aws:iam::{account}:role/{PERSONA_PREFIX}",
            description="Prefijo de los roles persona-<id>. Variable AWS_PERSONA_ROLE_PREFIX.",
        )
