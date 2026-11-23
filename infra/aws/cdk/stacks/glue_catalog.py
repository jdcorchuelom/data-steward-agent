"""Bases y tablas externas Parquet del catálogo."""
from __future__ import annotations

import hashlib
import re

import aws_cdk as cdk
from aws_cdk import Stack
from aws_cdk import aws_glue as glue
from aws_cdk import aws_s3 as s3
from constructs import Construct

from model import GLUE_INPUT, GLUE_OUTPUT, GLUE_SERDE


def _logical(prefix: str, *parts: str) -> str:
    raw = ".".join(parts)
    safe = re.sub(r"[^A-Za-z0-9]", "", raw)
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
    body = f"{prefix}{safe}"
    if len(body) > 48:
        body = body[:48]
    return f"{body}{digest}"


class StewardGlueCatalog(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        catalog: dict,
        bucket: s3.IBucket,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        account = Stack.of(self).account
        self.databases: dict[str, glue.CfnDatabase] = {}
        self.tables: dict[tuple[str, str], glue.CfnTable] = {}

        for database in catalog["databases"]:
            name = database["name"]
            cfn_db = glue.CfnDatabase(
                self,
                _logical("Db", name),
                catalog_id=account,
                database_input=glue.CfnDatabase.DatabaseInputProperty(
                    name=name,
                    description=f"Altamar {database['capa']} / {database['dominio']}",
                ),
            )
            # Lista vacía a propósito: sin esto Glue deja IAM_ALLOWED_PRINCIPALS.
            # CDK omite las listas vacías del constructor; el override las conserva.
            cfn_db.add_property_override("DatabaseInput.CreateTableDefaultPermissions", [])
            self.databases[name] = cfn_db

        for table in catalog["tables"]:
            db_name = table["database"]
            cfn_table = glue.CfnTable(
                self,
                _logical("Tbl", db_name, table["name"]),
                catalog_id=account,
                database_name=self.databases[db_name].ref,
                table_input=glue.CfnTable.TableInputProperty(
                    name=table["name"],
                    description=table["descripcion"][:2048],
                    table_type="EXTERNAL_TABLE",
                    parameters={
                        "EXTERNAL": "TRUE",
                        "classification": "parquet",
                        "parquet.compression": "SNAPPY",
                    },
                    storage_descriptor=glue.CfnTable.StorageDescriptorProperty(
                        columns=[
                            glue.CfnTable.ColumnProperty(
                                name=column["name"],
                                type=column["type"],
                                comment=column["descripcion"][:255],
                            )
                            for column in table["columns"]
                        ],
                        location=f"s3://{bucket.bucket_name}/{table['s3_prefix']}",
                        input_format=GLUE_INPUT,
                        output_format=GLUE_OUTPUT,
                        serde_info=glue.CfnTable.SerdeInfoProperty(
                            serialization_library=GLUE_SERDE,
                            parameters={"serialization.format": "1"},
                        ),
                        compressed=True,
                    ),
                ),
            )
            cfn_table.add_dependency(self.databases[db_name])
            self.tables[(db_name, table["name"])] = cfn_table

        cdk.CfnOutput(
            self,
            "GlueDatabaseCount",
            value=str(len(self.databases)),
            description="Cantidad de bases Glue creadas desde catalog.json.",
        )
