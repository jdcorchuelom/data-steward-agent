"""Bucket del lake, datos Parquet y prefijo de resultados de Athena."""
from __future__ import annotations

from pathlib import Path

import aws_cdk as cdk
from aws_cdk import Annotations, RemovalPolicy, Stack
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_deployment as s3deploy
from constructs import Construct

from model import OUTPUT_DIR, RESULTS_PREFIX, parquet_prefixes_ready


class StewardLakeStorage(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        suffix: str,
        catalog: dict,
        data_dir: Path | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        bucket_name = f"altamar-lakehouse-{suffix}"

        self.bucket = s3.Bucket(
            self,
            "LakeBucket",
            bucket_name=bucket_name,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            versioned=False,
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )

        # Marcador del prefijo. El objeto queda en athena-results/marker.
        # prune=False para que no borre los Parquet del otro deployment.
        s3deploy.BucketDeployment(
            self,
            "AthenaResultsPrefix",
            sources=[s3deploy.Source.data("marker", "athena-results\n")],
            destination_bucket=self.bucket,
            destination_key_prefix=RESULTS_PREFIX.rstrip("/"),
            prune=False,
            retain_on_delete=False,
        )

        source = Path(data_dir) if data_dir is not None else OUTPUT_DIR
        ready, warning = parquet_prefixes_ready(source, catalog["tables"])
        if not ready:
            Annotations.of(self).add_warning_v2("altamar:missing-parquet", warning)
        else:
            # Los objetos quedan en s3://<bucket>/<s3_prefix><archivo> porque
            # data/seed/output/ ya está organizado como el s3_prefix del catálogo.
            s3deploy.BucketDeployment(
                self,
                "LakeParquet",
                sources=[s3deploy.Source.asset(str(source))],
                destination_bucket=self.bucket,
                prune=False,
                retain_on_delete=False,
            )

        cdk.CfnOutput(
            self,
            "BucketName",
            value=self.bucket.bucket_name,
            description="Nombre del bucket del lake. Variable de entorno LAKE_BUCKET.",
        )
