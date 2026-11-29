"""Lake Formation: ajustes de la cuenta, ubicación S3, LF-Tags, asociaciones y grants.

El rol de ejecución de CloudFormation (el del bootstrap de CDK) queda como
administrador del data lake para poder crear el resto. steward-grant-executor
no es administrador: sus grants de SELECT solo cubren capa silver y gold.
"""
from __future__ import annotations

import hashlib
import re

import aws_cdk as cdk
from aws_cdk import RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lakeformation as lf
from aws_cdk import aws_s3 as s3
from constructs import Construct

from model import DEFAULT_BOOTSTRAP_QUALIFIER, LF_TAG_KEYS, column_overrides, tag_values
from stacks.glue_catalog import StewardGlueCatalog


def _logical(prefix: str, *parts: str) -> str:
    raw = ".".join(parts)
    safe = re.sub(r"[^A-Za-z0-9]", "", raw)
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
    body = f"{prefix}{safe}"
    if len(body) > 48:
        body = body[:48]
    return f"{body}{digest}"


def _cfn_exec_role_arn(stack: Stack) -> str:
    """ARN del rol de ejecución de CloudFormation del sintetizador (calificador por defecto hnb659fds)."""
    synthesizer = stack.synthesizer
    # No se usa cloud_formation_execution_role_arn: trae el literal ${AWS::Partition}
    # sin sustituir y CloudFormation lo recibiría tal cual en el principal.
    qualifier = getattr(synthesizer, "bootstrap_qualifier", None) or DEFAULT_BOOTSTRAP_QUALIFIER
    return (
        f"arn:{stack.partition}:iam::{stack.account}:role/"
        f"cdk-{qualifier}-cfn-exec-role-{stack.account}-{stack.region}"
    )


class StewardLakeFormation(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        catalog: dict,
        bucket: s3.IBucket,
        glue: StewardGlueCatalog,
        reader_role: iam.IRole,
        executor_role: iam.IRole,
        admin_principal_arn: str | None,
        sampler_role: iam.IRole | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        account = Stack.of(self).account
        values = tag_values(catalog)
        silver_gold = ["silver", "gold"]

        admins = [
            lf.CfnDataLakeSettings.DataLakePrincipalProperty(
                data_lake_principal_identifier=_cfn_exec_role_arn(self),
            )
        ]
        if admin_principal_arn:
            admins.append(lf.CfnDataLakeSettings.DataLakePrincipalProperty(
                data_lake_principal_identifier=admin_principal_arn,
            ))

        # APPEND: la spec de CloudFormation agrega administradores a la lista
        # actual en vez de reemplazarla (REPLACE los pisaría). Las listas vacías
        # de permisos por defecto se fuerzan con override porque CDK las omite.
        settings = lf.CfnDataLakeSettings(
            self,
            "Settings",
            admins=admins,
            mutation_type="APPEND",
        )
        settings.add_property_override("CreateDatabaseDefaultPermissions", [])
        settings.add_property_override("CreateTableDefaultPermissions", [])
        # cdk destroy no debe revertir administradores ni reabrir IAM_ALLOWED_PRINCIPALS.
        # El efecto real de borrar este recurso singleton no está verificado: se retiene.
        settings.apply_removal_policy(RemovalPolicy.RETAIN)

        location = lf.CfnResource(
            self,
            "LakeLocation",
            resource_arn=bucket.bucket_arn,
            use_service_linked_role=True,
        )
        location.add_dependency(settings)

        self.tag_resources: dict[str, lf.CfnTag] = {}
        for key in LF_TAG_KEYS:
            tag = lf.CfnTag(
                self,
                f"Tag{key.replace('_', '')}",
                tag_key=key,
                tag_values=values[key],
                catalog_id=account,
            )
            tag.add_dependency(settings)
            self.tag_resources[key] = tag

        self.database_associations: dict[str, lf.CfnTagAssociation] = {}
        self.table_associations: dict[tuple[str, str], lf.CfnTagAssociation] = {}
        self.column_associations: dict[tuple[str, str, str], lf.CfnTagAssociation] = {}

        for database in catalog["databases"]:
            name = database["name"]
            assoc = self._associate(
                _logical("DbTags", name),
                [
                    ("capa", database["capa"].lower()),
                    ("dominio", database["dominio"].lower()),
                    ("pii", "no"),
                    ("fin_sensible", "no"),
                ],
                lf.CfnTagAssociation.ResourceProperty(
                    database=lf.CfnTagAssociation.DatabaseResourceProperty(
                        catalog_id=account,
                        name=glue.databases[name].ref,
                    ),
                ),
                account,
            )
            assoc.add_metadata("altamarDatabase", name)
            assoc.add_dependency(glue.databases[name])
            self.database_associations[name] = assoc

        for table in catalog["tables"]:
            key = (table["database"], table["name"])
            glue_table = glue.tables[key]
            assoc = self._associate(
                _logical("TblTags", table["database"], table["name"]),
                [("pais", table["pais"].lower()), ("owner", table["owner"].lower())],
                lf.CfnTagAssociation.ResourceProperty(
                    table=lf.CfnTagAssociation.TableResourceProperty(
                        catalog_id=account,
                        database_name=glue.databases[table["database"]].ref,
                        name=glue_table.ref,
                    ),
                ),
                account,
            )
            assoc.add_metadata("altamarDatabase", table["database"])
            assoc.add_metadata("altamarTable", table["name"])
            assoc.add_dependency(glue_table)
            self.table_associations[key] = assoc

            for tags, columns in column_overrides(table).items():
                col_assoc = self._associate(
                    _logical("ColTags", table["database"], table["name"], ",".join(columns)),
                    list(tags),
                    lf.CfnTagAssociation.ResourceProperty(
                        table_with_columns=lf.CfnTagAssociation.TableWithColumnsResourceProperty(
                            catalog_id=account,
                            database_name=glue.databases[table["database"]].ref,
                            name=glue_table.ref,
                            column_names=columns,
                        ),
                    ),
                    account,
                )
                col_assoc.add_metadata("altamarDatabase", table["database"])
                col_assoc.add_metadata("altamarTable", table["name"])
                col_assoc.add_metadata("altamarColumns", list(columns))
                col_assoc.add_dependency(glue_table)
                for column in columns:
                    self.column_associations[(table["database"], table["name"], column)] = col_assoc

        self._grants(account, values, silver_gold, reader_role, executor_role, settings)
        if sampler_role is not None:
            self._sampler_grants(account, silver_gold, sampler_role, settings)

    def _sampler_grants(self, account, silver_gold, sampler_role, settings) -> None:
        # SELECT sin grant option, solo silver/gold. Nunca bronze.
        for rtype, perms in (("TABLE", ["SELECT", "DESCRIBE"]), ("DATABASE", ["DESCRIBE"])):
            self._grant(
                f"Sampler{rtype.title()}SilverGold",
                sampler_role,
                lf.CfnPrincipalPermissions.ResourceProperty(
                    lf_tag_policy=lf.CfnPrincipalPermissions.LFTagPolicyResourceProperty(
                        catalog_id=account,
                        resource_type=rtype,
                        expression=[lf.CfnPrincipalPermissions.LFTagProperty(
                            tag_key="capa", tag_values=silver_gold)],
                    ),
                ),
                perms,
                None,
                settings,
                ["capa"],
            )

    def _associate(self, construct_id: str, pairs: list, resource, account: str) -> lf.CfnTagAssociation:
        assoc = lf.CfnTagAssociation(
            self,
            construct_id,
            lf_tags=[
                lf.CfnTagAssociation.LFTagPairProperty(
                    catalog_id=account, tag_key=key, tag_values=[value],
                )
                for key, value in pairs
            ],
            resource=resource,
        )
        for key, _value in pairs:
            assoc.add_dependency(self.tag_resources[key])
        return assoc

    def _grant(
        self,
        construct_id: str,
        principal: iam.IRole,
        resource: lf.CfnPrincipalPermissions.ResourceProperty,
        permissions: list[str],
        grant_option: list[str] | None,
        settings: lf.CfnDataLakeSettings,
        tag_keys: list[str],
    ) -> lf.CfnPrincipalPermissions:
        perm = lf.CfnPrincipalPermissions(
            self,
            construct_id,
            principal=lf.CfnPrincipalPermissions.DataLakePrincipalProperty(
                data_lake_principal_identifier=principal.role_arn,
            ),
            resource=resource,
            permissions=permissions,
            permissions_with_grant_option=grant_option or [],
        )
        perm.add_dependency(settings)
        perm.node.add_dependency(principal)
        for key in tag_keys:
            perm.add_dependency(self.tag_resources[key])
        return perm

    def _grants(self, account, values, silver_gold, reader_role, executor_role, settings) -> None:
        def lf_tag(key: str, tag_vals: list[str]) -> lf.CfnPrincipalPermissions.ResourceProperty:
            return lf.CfnPrincipalPermissions.ResourceProperty(
                lf_tag=lf.CfnPrincipalPermissions.LFTagKeyResourceProperty(
                    catalog_id=account, tag_key=key, tag_values=tag_vals,
                ),
            )

        def policy(resource_type: str, key: str, tag_vals: list[str]) -> lf.CfnPrincipalPermissions.ResourceProperty:
            return lf.CfnPrincipalPermissions.ResourceProperty(
                lf_tag_policy=lf.CfnPrincipalPermissions.LFTagPolicyResourceProperty(
                    catalog_id=account,
                    resource_type=resource_type,
                    expression=[
                        lf.CfnPrincipalPermissions.LFTagProperty(tag_key=key, tag_values=tag_vals),
                    ],
                ),
            )

        for key in LF_TAG_KEYS:
            self._grant(
                f"ReaderTag{key.replace('_', '')}",
                reader_role,
                lf_tag(key, values[key]),
                ["DESCRIBE"],
                None,
                settings,
                [key],
            )
        self._grant(
            "ReaderDbPolicy",
            reader_role,
            policy("DATABASE", "capa", values["capa"]),
            ["DESCRIBE"],
            None,
            settings,
            ["capa"],
        )
        self._grant(
            "ReaderTablePolicy",
            reader_role,
            policy("TABLE", "capa", values["capa"]),
            ["DESCRIBE"],
            None,
            settings,
            ["capa"],
        )

        # Asignar LF-Tags a columnas (aplicar_tags) exige, ademas de ASSOCIATE sobre el tag, DESCRIBE, ALTER,
        # DROP, INSERT, SELECT y DELETE con grant option sobre la tabla (docs: TBAC-assigning-tags). Solo
        # silver/gold. El riesgo queda acotado por IAM: el executor no tiene glue:UpdateTable/DeleteTable ni
        # lakeformation:GetDataAccess, asi que no puede alterar ni borrar tablas ni leer datos.
        self._grant(
            "ExecutorTableTagging",
            executor_role,
            policy("TABLE", "capa", silver_gold),
            ["ALTER", "DROP", "INSERT", "DELETE"],
            ["ALTER", "DROP", "INSERT", "DELETE"],
            settings,
            ["capa"],
        )

        # SELECT con grant option solo en silver/gold. Nunca bronze, y el ejecutor no es admin.
        self._grant(
            "ExecutorTableSilverGold",
            executor_role,
            policy("TABLE", "capa", silver_gold),
            ["SELECT", "DESCRIBE"],
            ["SELECT", "DESCRIBE"],
            settings,
            ["capa"],
        )
        self._grant(
            "ExecutorDbSilverGold",
            executor_role,
            policy("DATABASE", "capa", silver_gold),
            ["DESCRIBE"],
            ["DESCRIBE"],
            settings,
            ["capa"],
        )
        for key in ("pii", "fin_sensible"):
            self._grant(
                f"ExecutorTag{key.replace('_', '')}",
                executor_role,
                lf_tag(key, values[key]),
                ["ASSOCIATE", "DESCRIBE"],
                None,
                settings,
                [key],
            )
        # INCIERTO: DESCRIBE con grant option solo sobre silver/gold, para que el
        # ejecutor no cite capa=bronze. La barrera que sí es segura es la tag policy de arriba.
        self._grant(
            "ExecutorTagcapa",
            executor_role,
            lf_tag("capa", silver_gold),
            ["DESCRIBE"],
            ["DESCRIBE"],
            settings,
            ["capa"],
        )
