# Task for Grok CLI: deploy the Data Steward lakehouse to AWS with CDK

Copy everything below the line into Grok CLI. Run it ONLY after the human has approved the deployment.

---

## Role and rules

You are a deployment operator on **Windows PowerShell 5.1**. Project root: `D:\MSI_D\Cursos\AI Solutions Architect\data-steward-agent`.
AWS profile: `default`. Region: `us-east-1`. Bucket suffix: `jdc01` (bucket `altamar-lakehouse-jdc01`).

Hard rules:
1. **Do not modify any code or config** in the repository. The only thing you may add is a missing value (for example a CDK context value on the command line). Do not edit files under `infra/`, `data/`, `config/`, `docs/`.
2. **Never read or print `.env`.** Do not print AWS credentials or `~/.aws/credentials`.
3. **Never delete anything**, and never run `cdk destroy`, `aws ... delete-*`, `aws s3 rm`, `aws lakeformation revoke-*` unless the human explicitly asks in chat. Only the verification commands in step 5 are allowed against AWS besides `cdk bootstrap`/`cdk deploy`.
4. **Do not retry blindly.** If any step fails, follow step 6 and stop.
5. Report every command output and every error **verbatim** (no paraphrasing, no summarising errors).
6. Do not commit anything to git and do not change git config.

If `node`/`npx` are not found, run first in every PowerShell session:
`$env:Path = "C:\Program Files\nodejs;" + $env:Path`  and use `npx` (or `& "C:\Program Files\nodejs\npx.cmd"`).

Set these variables once per session:

```powershell
$ROOT = "D:\MSI_D\Cursos\AI Solutions Architect\data-steward-agent"
$SUF  = "jdc01"
$REGION = "us-east-1"
$PROFILE_NAME = "default"
$env:AWS_PROFILE = $PROFILE_NAME
$env:AWS_REGION = $REGION
$env:AWS_DEFAULT_REGION = $REGION
$env:Path = "C:\Program Files\nodejs;" + $env:Path
Set-Location $ROOT
```

## Step 0: identity check (stop on failure)

```powershell
aws sts get-caller-identity --profile default --region us-east-1
```

* If this command fails for any reason (no credentials, expired, access denied): **STOP**, print the error verbatim, do nothing else.
* Otherwise capture the values:

```powershell
$ident   = aws sts get-caller-identity --profile default --region us-east-1 | ConvertFrom-Json
$ACCOUNT = $ident.Account
$CALLER  = $ident.Arn
"ACCOUNT=$ACCOUNT  CALLER=$CALLER"
```

* If `$CALLER` contains `:assumed-role/` (SSO or role session): **STOP** and report. Lake Formation needs the IAM user/role ARN, not the session ARN; ask the human for the IAM principal ARN to use as `devPrincipalArn`/`adminPrincipalArn`. Do not guess it.
* Print `$ACCOUNT` and `$CALLER` and confirm with the human in chat that this is the intended sandbox account before continuing to step 2.

## Step 1: virtual environments and data

```powershell
py -m venv infra\aws\cdk\.venv
.\infra\aws\cdk\.venv\Scripts\python.exe -m pip install -r infra\aws\cdk\requirements.txt
py -m venv .venv-data
.\.venv-data\Scripts\python.exe -m pip install -r data\seed\requirements-data.txt
.\.venv-data\Scripts\python.exe -m data.seed.generate
(Get-ChildItem data\seed\output -Recurse -Filter *.parquet | Measure-Object).Count    # must print 34
```

If a venv already exists, reuse it (do not delete it). The parquet count must be 34; if not, stop and report.
Optional sanity check (offline): `cd infra\aws\cdk; .\.venv\Scripts\python.exe -m pytest -q; cd $ROOT` (expect `23 passed`).

## Step 2: CDK bootstrap (first time per account/region)

```powershell
Set-Location "$ROOT\infra\aws\cdk"
$CTX = @(
  "-c", "suffix=$SUF",
  "-c", "account=$ACCOUNT",
  "-c", "region=us-east-1",
  "-c", "devPrincipalArn=$CALLER",
  "-c", "adminPrincipalArn=$CALLER"
)
npx aws-cdk@2 bootstrap "aws://$ACCOUNT/us-east-1" @CTX --profile default
```

After the GCP deploy, add `"-c", "googleAud=<uniqueId of steward-runtime>"` to `$CTX` (keep `devPrincipalArn`): the reader and executor roles then trust both the local caller and Cloud Run.

`$CTX` is defined here, not in step 3, because `cdk bootstrap` run inside `infra\aws\cdk` also executes `app.py`, which fails without the `suffix` context.

This creates the `CDKToolkit` stack (bootstrap bucket, roles, ECR repo). If the stack already exists, the command is a no-op update; that is fine. On error: step 6.

## Step 3: synth and diff

```powershell
# $CTX comes from step 2
npx aws-cdk@2 synth @CTX --profile default -q
npx aws-cdk@2 diff --all @CTX --profile default
```

Print the full diff output verbatim. A first deployment shows all resources as `[+]`. Expected stacks, in order:
`StewardLakeStorage`, `StewardGlueCatalog`, `StewardAthena`, `StewardIam`, `StewardLakeFormation` (5 stacks; CDK orders them by dependencies).
If synth prints a warning that Parquet files are missing, stop (step 1 was not completed).
If the diff shows anything unexpected on an already deployed account (for example `[-]` deletions or role replacements), stop and ask the human before deploying.

## Step 4: deploy

```powershell
npx aws-cdk@2 deploy --all --require-approval never @CTX --profile default
```

(The `$CTX` variable from step 2 contains suffix, account, region, `devPrincipalArn` and `adminPrincipalArn`, both set to the caller ARN from step 0.)
Do not pass `--force`, `--rollback false`, or `--hotswap`. If the command exits with a non-zero `$LASTEXITCODE` or prints any error, go to step 6 immediately (no retry). Print the stack outputs that CDK prints at the end of each stack.

## Step 5: verification (read-only) and outputs

```powershell
foreach ($s in "StewardLakeStorage","StewardAthena","StewardIam") {
  "== $s"
  aws cloudformation describe-stacks --stack-name $s --profile default --region us-east-1 --query "Stacks[0].Outputs" --output json
}
aws cloudformation describe-stacks --stack-name StewardIam --profile default --region us-east-1 --query "Stacks[0].StackStatus"
aws s3api get-public-access-block --bucket altamar-lakehouse-$SUF --profile default
aws s3api get-bucket-encryption   --bucket altamar-lakehouse-$SUF --profile default
aws s3 ls s3://altamar-lakehouse-$SUF/ --recursive --profile default | Select-Object -First 45
aws lakeformation get-data-lake-settings --profile default --region us-east-1
aws lakeformation list-resources --profile default --region us-east-1
aws glue get-databases --profile default --region us-east-1 --query "DatabaseList[].Name"
aws lakeformation list-lf-tags --profile default --region us-east-1
aws athena get-work-group --work-group wg_governance --profile default --region us-east-1
aws iam get-role --role-name steward-reader --profile default
aws iam get-role --role-name steward-grant-executor --profile default
aws iam get-role --role-name persona-valeria --profile default
```

(Reader/executor Lake Formation permissions are checked by `verify_deploy.py`: `list-permissions --principal` alone is rejected by the API, which requires `--resource` with it.)

Then check that `IAMAllowedPrincipals` has NO permissions on the new databases (read-only; use files to avoid quoting problems):

```powershell
$tmp = Join-Path $env:TEMP "res_db.json"
'{"Database":{"Name":"silver_credito"}}' | Set-Content $tmp -Encoding ascii
aws lakeformation list-permissions --resource file://$tmp --profile default --region us-east-1
'{"Database":{"Name":"bronze_clientes"}}' | Set-Content $tmp -Encoding ascii
aws lakeformation list-permissions --resource file://$tmp --profile default --region us-east-1
'{"TableWithColumns":{"DatabaseName":"silver_credito","Name":"cuentas_tarjeta","ColumnNames":["pan_token","cedula_cliente"]}}' | Set-Content $tmp -Encoding ascii
aws lakeformation get-resource-lf-tags --resource file://$tmp --show-assigned-lf-tags --profile default --region us-east-1
```

Report verbatim:
* the outputs `ReaderRoleArn`, `ExecutorRoleArn`, `PersonaRolePrefix` (StewardIam) and `BucketName` (StewardLakeStorage) and `AthenaResultsS3`, `AthenaWorkgroup` (StewardAthena);
* whether any `IAM_ALLOWED_PRINCIPALS` entry appears in the `list-permissions` output for the databases. **If it does, do NOT fix it yourself**: report it (known uncertainty about `MutationType=APPEND` in `infra/aws/README.md`, "Puntos INCIERTOS", point 1) and let the human decide;
* the mapping for `.env.example` (print only, do not edit any file):
  `AWS_READER_ROLE_ARN=<ReaderRoleArn>`, `AWS_EXECUTOR_ROLE_ARN=<ExecutorRoleArn>`, `AWS_PERSONA_ROLE_PREFIX=<PersonaRolePrefix>`, `ATHENA_RESULTS_S3=<AthenaResultsS3>`, `AWS_REGION=us-east-1`, `ATHENA_WORKGROUP=<AthenaWorkgroup>` (`wg_governance`).

## Step 6: on any failure

**STOP at the first failing command of ANY step (non-zero exit code, an `Error`, or a stack in a `*_FAILED`/`ROLLBACK_*` state).** Do **not** retry and do **not** change code. Run (read-only) and print verbatim the CloudFormation events of every stack (stacks not created yet simply print nothing):

```powershell
foreach ($s in "StewardLakeStorage","StewardGlueCatalog","StewardAthena","StewardIam","StewardLakeFormation") {
  "== $s"
  aws cloudformation describe-stacks --stack-name $s --profile default --region us-east-1 --query "Stacks[0].StackStatus" 2>$null
  aws cloudformation describe-stack-events --stack-name $s --profile default --region us-east-1 `
    --query "StackEvents[?contains(ResourceStatus,'FAILED')].[Timestamp,LogicalResourceId,ResourceType,ResourceStatus,ResourceStatusReason]" --output table 2>$null
}
```

Then **stop** and report: the failing command, its full output, and the failed CloudFormation events. Typical known causes (report them, do not act on them): LF `InvalidInputException`/`AccessDeniedException` right after role creation (IAM eventual consistency),
LF `ConcurrentModificationException`/throttling on tag associations, bucket name already taken (`altamar-lakehouse-jdc01`). Wait for the human's instruction. Never run `cdk destroy` or delete resources unless the human explicitly asks for it in chat; when asked, the only allowed way is
`npx aws-cdk@2 destroy --all @CTX --profile default` from `infra\aws\cdk`.
