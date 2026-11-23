"""outputs_to_env offline: describe_stacks y stdout, sin archivos."""
from __future__ import annotations

from datetime import datetime, timezone

import botocore.session
from botocore.stub import Stubber

from infra.aws.verify import outputs_to_env
from infra.aws.verify.outputs_to_env import STACK_OUTPUTS, main

ACCOUNT = "123456789012"
CREATED = datetime(2026, 1, 1, tzinfo=timezone.utc)
VALUES = {
    "LAKE_BUCKET": "altamar-lakehouse-jdc01",
    "ATHENA_RESULTS_S3": "s3://altamar-lakehouse-jdc01/athena-results/",
    "AWS_READER_ROLE_ARN": f"arn:aws:iam::{ACCOUNT}:role/steward-reader",
    "AWS_EXECUTOR_ROLE_ARN": f"arn:aws:iam::{ACCOUNT}:role/steward-grant-executor",
    "AWS_PERSONA_ROLE_PREFIX": f"arn:aws:iam::{ACCOUNT}:role/persona-",
}


class FakeSession:
    def __init__(self, client):
        self._client = client

    def client(self, name: str, **kwargs):
        assert name == "cloudformation"
        assert not kwargs
        return self._client


def _stack_response(stack_name: str, outputs: list[tuple[str, str]]) -> dict:
    return {
        "Stacks": [{
            "StackId": f"arn:aws:cloudformation:us-east-1:{ACCOUNT}:stack/{stack_name}/00000000-0000-0000-0000-000000000000",
            "StackName": stack_name,
            "CreationTime": CREATED,
            "StackStatus": "CREATE_COMPLETE",
            "Outputs": [{"OutputKey": key, "OutputValue": value} for key, value in outputs],
        }]
    }


def test_output_mapping_matches_cfn_output_ids():
    assert STACK_OUTPUTS == (
        ("StewardLakeStorage", "BucketName", "LAKE_BUCKET"),
        ("StewardAthena", "AthenaResultsS3", "ATHENA_RESULTS_S3"),
        ("StewardIam", "ReaderRoleArn", "AWS_READER_ROLE_ARN"),
        ("StewardIam", "ExecutorRoleArn", "AWS_EXECUTOR_ROLE_ARN"),
        ("StewardIam", "PersonaRolePrefix", "AWS_PERSONA_ROLE_PREFIX"),
    )


def test_outputs_to_env(capsys):
    session = botocore.session.get_session()
    client = session.create_client("cloudformation", region_name="us-east-1")
    stubber = Stubber(client)
    by_stack: dict[str, list[tuple[str, str]]] = {}
    for stack_name, output_key, env_name in STACK_OUTPUTS:
        by_stack.setdefault(stack_name, []).append((output_key, VALUES[env_name]))
    # Un export de CDK no debe colarse en las variables.
    by_stack["StewardIam"].append(("ExportsOutputFnGetAttReaderArn", VALUES["AWS_READER_ROLE_ARN"]))
    seen = set()
    for stack_name, _key, _env in STACK_OUTPUTS:
        if stack_name in seen:
            continue
        seen.add(stack_name)
        stubber.add_response(
            "describe_stacks",
            _stack_response(stack_name, by_stack[stack_name]),
            {"StackName": stack_name},
        )
    stubber.activate()

    code = main(["--profile", "default", "--region", "us-east-1"], session=FakeSession(client))
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    assert captured.out.splitlines() == [
        f"LAKE_BUCKET={VALUES['LAKE_BUCKET']}",
        f"ATHENA_RESULTS_S3={VALUES['ATHENA_RESULTS_S3']}",
        f"AWS_READER_ROLE_ARN={VALUES['AWS_READER_ROLE_ARN']}",
        f"AWS_EXECUTOR_ROLE_ARN={VALUES['AWS_EXECUTOR_ROLE_ARN']}",
        f"AWS_PERSONA_ROLE_PREFIX={VALUES['AWS_PERSONA_ROLE_PREFIX']}",
        "AWS_REGION=us-east-1",
    ]
    stubber.assert_no_pending_responses()


def test_outputs_module_does_not_touch_dotenv():
    text = open(outputs_to_env.__file__, encoding="utf-8").read()
    assert ".env" not in text
    assert "open(" not in text
    assert "cfn.describe_stacks" in text
    for token in (".put_", ".create_", ".delete_", ".update_", ".grant_", ".revoke_"):
        assert token not in text
