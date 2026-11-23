"""Workgroup de Athena con resultados forzados y tope de bytes."""
from __future__ import annotations

import aws_cdk as cdk
from aws_cdk import Stack
from aws_cdk import aws_athena as athena
from aws_cdk import aws_s3 as s3
from constructs import Construct

from model import BYTES_CUTOFF, RESULTS_PREFIX, WORKGROUP


class StewardAthena(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        bucket: s3.IBucket,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        output = f"s3://{bucket.bucket_name}/{RESULTS_PREFIX}"

        self.workgroup = athena.CfnWorkGroup(
            self,
            "Governance",
            name=WORKGROUP,
            description="Gobierno de datos Altamar",
            recursive_delete_option=True,
            work_group_configuration=athena.CfnWorkGroup.WorkGroupConfigurationProperty(
                result_configuration=athena.CfnWorkGroup.ResultConfigurationProperty(
                    output_location=output,
                    encryption_configuration=athena.CfnWorkGroup.EncryptionConfigurationProperty(
                        encryption_option="SSE_S3",
                    ),
                ),
                enforce_work_group_configuration=True,
                publish_cloud_watch_metrics_enabled=False,
                bytes_scanned_cutoff_per_query=BYTES_CUTOFF,
                engine_version=athena.CfnWorkGroup.EngineVersionProperty(
                    selected_engine_version="Athena engine version 3",
                ),
            ),
        )

        cdk.CfnOutput(
            self,
            "AthenaResultsS3",
            value=output,
            description="Salida forzada del workgroup wg_governance. Variable ATHENA_RESULTS_S3.",
        )
        cdk.CfnOutput(
            self,
            "AthenaWorkgroup",
            value=WORKGROUP,
            description="Nombre del workgroup. Variable ATHENA_WORKGROUP.",
        )
