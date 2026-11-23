# infra/aws: lakehouse de Grupo Altamar con AWS CDK v2 (Python)

Sustituye a los antiguos `deploy.py` / `teardown.py` / `common.py` (boto3) y a `infra/aws/tests/` (tests con moto), que ya no existen.
La app CDK vive en `infra/aws/cdk/` y define el mismo estado final: S3 + Glue + Lake Formation + Athena + IAM. Todo es **sandbox**
(bucket y datos se destruyen con `cdk destroy`).

```
infra/aws/cdk/
  app.py  model.py  cdk.json  pytest.ini  requirements.txt
  stacks/   storage.py glue_catalog.py lakeformation.py athena.py iam.py
  tests/    conftest.py test_cdk.py   (aws_cdk.assertions, sin AWS)
```

`synth` y los tests son 100 % offline (sin lookups). No ejecutes `deploy`/`bootstrap`/`diff`/`destroy` sin aprobacion humana.

## Prerrequisitos

1. Windows PowerShell 5.1, Python 3.12 (`py`), Node.js LTS (si `npx` no esta en el PATH: `C:\Program Files\nodejs\npx.cmd`).
2. Cuenta AWS sandbox y un perfil de AWS CLI (`default`) con permisos de administrador (IAM, S3, Glue, Lake Formation, Athena, CloudFormation).
   El principal debe ser un **usuario o rol IAM** (no una sesion `assumed-role/...`: Lake Formation necesita el ARN del rol IAM).
3. Bootstrap de CDK, una sola vez por cuenta/region (con aprobacion humana):
   `npx aws-cdk@2 bootstrap aws://<cuenta>/us-east-1 --profile default`
4. Entornos Python:
   ```powershell
   cd "D:\MSI_D\Cursos\AI Solutions Architect\data-steward-agent"
   py -m venv infra\aws\cdk\.venv
   .\infra\aws\cdk\.venv\Scripts\python.exe -m pip install -r infra\aws\cdk\requirements.txt
   py -m venv .venv-data                                   # solo para generar los datos
   .\.venv-data\Scripts\python.exe -m pip install -r data\seed\requirements-data.txt
   ```
5. **Datos Parquet generados antes** (no se versionan): `.\.venv-data\Scripts\python.exe -m data.seed.generate`
   (crea `data/seed/output/<capa>/<dominio>/<tabla>/part-0000.parquet`, igual que `s3_prefix` de `catalog.json`; 34 archivos).
   Si faltan, `cdk synth` NO falla: emite un aviso (annotation `altamar:missing-parquet`) y omite el `BucketDeployment` de datos.
   Hay que generar los datos y volver a desplegar `StewardLakeStorage`.

## Contexto (parametros `-c`)

| Contexto | Obligatorio | Descripcion |
| --- | --- | --- |
| `suffix` | si | Sufijo del bucket `altamar-lakehouse-<suffix>` (minusculas/numeros/guiones, 3-32) |
| `devPrincipalArn` | uno de los dos | ARN IAM local autorizado a asumir `steward-reader` y `steward-grant-executor` |
| `googleAud` | uno de los dos | unique id de la service account de GCP; confianza web identity `accounts.google.com` |
| `adminPrincipalArn` | no | Principal IAM (el humano) que ademas sera admin del data lake. No puede ser `steward-reader` ni `steward-grant-executor` |
| `account`, `region` | no | Defecto `111111111111` / `us-east-1`. Para desplegar pasa la cuenta real |
| `allowNoTrust=true` | solo tests | Permite sintetizar sin `googleAud`/`devPrincipalArn` (confianza ficticia que nadie puede asumir). Sin esto, `synth` **falla** con un mensaje claro |

```powershell
cd infra\aws\cdk
npx aws-cdk@2 synth --all -c suffix=tst1 -c devPrincipalArn=arn:aws:iam::111111111111:user/dev -c account=111111111111 -c region=us-east-1   # offline
.\.venv\Scripts\python.exe -m pytest -q                                                                                                      # 23 tests, offline
```

Este CLI ignora `--all` en `synth` con un aviso, pero igual sintetiza los 5 stacks (`deploy`/`destroy` si usan `--all`).
Para correr tests y `synth` sin riesgo de tocar AWS, apunta `AWS_SHARED_CREDENTIALS_FILE` y `AWS_CONFIG_FILE` a archivos vacios.

Suite de datos y base de datos (sin cambios): `.\.venv-data\Scripts\python.exe -m pytest data/seed/tests db -q` (17 tests).
La ruta `infra/aws/tests` del comando antiguo ya no existe; los tests de infra son `infra/aws/cdk/tests`.

## Stacks (orden de despliegue por dependencias)

| # | Stack | Crea |
| --- | --- | --- |
| 1 | `StewardLakeStorage` | Bucket `altamar-lakehouse-<suffix>` (BPA completo, SSE-S3, enforceSSL, `DESTROY` + `autoDeleteObjects`), `BucketDeployment` de `data/seed/output` (si hay Parquet) y marcador `athena-results/marker`. Output: `BucketName` |
| 2 | `StewardGlueCatalog` | 19 `CfnDatabase` (con `CreateTableDefaultPermissions=[]`) y 34 `CfnTable` EXTERNAL_TABLE Parquet; comentario de columna = `descripcion`. Output: `GlueDatabaseCount` |
| 3 | `StewardAthena` | Workgroup `wg_governance`: resultados forzados a `s3://<bucket>/athena-results/` (SSE_S3), 10 MB por consulta, engine v3, `RecursiveDeleteOption`. Outputs: `AthenaResultsS3`, `AthenaWorkgroup` |
| 4 | `StewardIam` | `steward-reader`, `steward-grant-executor`, `persona-<id>` para los 7 usuarios de `config/personas.yaml`. Outputs: `ReaderRoleArn`, `ExecutorRoleArn`, `PersonaRolePrefix` |
| 5 | `StewardLakeFormation` | `DataLakeSettings` (admins = rol de ejecucion de CloudFormation + `adminPrincipalArn`; defaults de bases y tablas **vacios**; `MutationType=APPEND`), registro del bucket (rol vinculado al servicio), 6 `CfnTag`, 93 `CfnTagAssociation` (19 bases, 34 tablas, 40 grupos de columnas con override) y 13 `CfnPrincipalPermissions` |

Dependencias explicitas: Glue, Athena, Iam -> Storage; LakeFormation -> Storage, Glue, Iam, Athena. Las referencias entre stacks usan exports de CloudFormation.
LF-Tags (minusculas): `capa`, `dominio`, `pais`, `owner`, `pii`, `fin_sensible`. Cada asociacion depende de sus tags y de la base/tabla Glue.

Mapeo de outputs a `.env.example`: `ReaderRoleArn` -> `AWS_READER_ROLE_ARN`; `ExecutorRoleArn` -> `AWS_EXECUTOR_ROLE_ARN`;
`PersonaRolePrefix` -> `AWS_PERSONA_ROLE_PREFIX` (`arn:aws:iam::<cuenta>:role/persona-`); `AthenaResultsS3` -> `ATHENA_RESULTS_S3`;
`AthenaWorkgroup` -> `ATHENA_WORKGROUP`; `BucketName` -> `LAKE_BUCKET`.

### Confianza y politicas de los roles
* `steward-reader` y `steward-grant-executor`: (1) `Federated: accounts.google.com`, `sts:AssumeRoleWithWebIdentity`, condicion
  `StringEquals accounts.google.com:aud = <googleAud>` (solo si se pasa); (2) `AWS: <devPrincipalArn>`, `sts:AssumeRole` (solo si se pasa).
* `persona-<id>`: confian solo en `steward-reader`. Solo traen Athena + S3 de resultados + Glue read + `lakeformation:GetDataAccess`;
  **los datos llegan unicamente por grants de Lake Formation**.
* `steward-reader` no incluye `lakeformation:GetDataAccess` y puede asumir `role/persona-*`. `steward-grant-executor` tiene `GrantPermissions`/`RevokePermissions`/
  `CreateDataCellsFilter`/`DeleteDataCellsFilter`/`AddLFTagsToResource` (sin restriccion por recurso en IAM; la barrera real son sus permisos de LF).
* Permisos LF: reader = solo DESCRIBE (6 LF-Tags + tag policy DATABASE y TABLE `capa IN bronze,silver,gold`, sin SELECT).
  Executor = SELECT+DESCRIBE WITH GRANT OPTION en tag policy TABLE `capa IN (silver, gold)`, DESCRIBE con grant en DATABASE `capa IN (silver, gold)`,
  ASSOCIATE+DESCRIBE en los tags `pii` y `fin_sensible`, DESCRIBE con grant en el tag `capa` (valores silver/gold). Nunca bronze, y el ejecutor no es admin.

## Costo estimado

Practicamente cero: S3 ~3.4 MB; Glue Data Catalog gratis bajo 1 M de objetos; Lake Formation, IAM y CloudFormation sin costo; las Lambdas de los custom
resources (BucketDeployment, autoDelete) cuestan centavos o nada; Athena USD 5/TB con tope de 10 MB por consulta. Total esperado < USD 0.10 al mes. Destruye el entorno al terminar.

## Verificacion (solo lectura)

Sustituye `<SUFIJO>` y `<CUENTA>`. Ninguno de estos comandos modifica nada.

```powershell
aws cloudformation describe-stacks --stack-name StewardIam --profile default --region us-east-1 --query "Stacks[0].Outputs"
aws cloudformation describe-stacks --stack-name StewardLakeStorage --profile default --region us-east-1 --query "Stacks[0].Outputs"
aws s3api get-public-access-block --bucket altamar-lakehouse-<SUFIJO> --profile default
aws s3api get-bucket-encryption   --bucket altamar-lakehouse-<SUFIJO> --profile default
aws s3 ls s3://altamar-lakehouse-<SUFIJO>/ --recursive --profile default | Select-Object -First 40
aws lakeformation get-data-lake-settings --profile default --region us-east-1        # defaults [] y admins (rol cfn-exec + el humano)
aws lakeformation list-resources --profile default --region us-east-1
aws glue get-databases --profile default --region us-east-1 --query "DatabaseList[].Name"
aws lakeformation list-lf-tags --profile default --region us-east-1
aws lakeformation get-resource-lf-tags --resource file://res_db.json --profile default --region us-east-1   # {"Database":{"Name":"silver_credito"}}
aws lakeformation get-resource-lf-tags --resource file://res_col.json --show-assigned-lf-tags --profile default --region us-east-1
   # res_col.json: {"TableWithColumns":{"DatabaseName":"silver_credito","Name":"cuentas_tarjeta","ColumnNames":["pan_token"]}}
aws athena get-work-group --work-group wg_governance --profile default --region us-east-1
aws iam get-role --role-name steward-reader --profile default
aws iam get-role --role-name steward-grant-executor --profile default
aws lakeformation list-permissions --principal DataLakePrincipalIdentifier=arn:aws:iam::<CUENTA>:role/steward-grant-executor --profile default --region us-east-1
aws lakeformation list-permissions --principal DataLakePrincipalIdentifier=arn:aws:iam::<CUENTA>:role/steward-reader --profile default --region us-east-1
# IAMAllowedPrincipals no debe aparecer sobre las bases/tablas nuevas:
aws lakeformation list-permissions --resource file://res_db.json --profile default --region us-east-1
```

(JSON en archivo con `file://` evita los problemas de comillas de PowerShell.)

## Destruir

```powershell
cd infra\aws\cdk
npx aws-cdk@2 destroy --all -c suffix=<SUFIJO> -c account=<CUENTA> -c region=us-east-1 -c devPrincipalArn=<ARN> --profile default
```
Destruye los 5 stacks en orden inverso: vacia y borra el bucket (autoDeleteObjects), borra tablas/bases, LF-Tags, el registro de la ubicacion, el
workgroup (con sus consultas) y los roles. `DataLakeSettings` tiene `DeletionPolicy: Retain`: el rol de ejecucion de CDK y
`adminPrincipalArn` siguen como admins y los defaults siguen vacios (igual que hacia el `teardown.py` anterior). Hay que pasar los mismos `-c`.

## Puntos INCIERTOS (no validados contra una cuenta real)

### Nuevos con CDK / CloudFormation
1. **`DataLakeSettings` y `MutationType=APPEND`**: la spec de CloudFormation incluye `MutationType` (`APPEND` | `REPLACE`); se usa `APPEND` para no pisar a los admins
   existentes. No esta claro si `APPEND` aplica tambien a `CreateDatabaseDefaultPermissions` / `CreateTableDefaultPermissions` (una lista vacia "agregada" podria dejar
   `IAMAllowedPrincipals ALL` intacto en una cuenta que ya lo tenia). Si tras desplegar `list-permissions` muestra `IAM_ALLOWED_PRINCIPALS` en las bases, el humano decide:
   cambiar `mutation_type` a `REPLACE` en `stacks/lakeformation.py` (incluyendo `adminPrincipalArn`, o se pierden admins previos) o revocarlo a mano.
2. **Orden de creacion**: `StewardLakeFormation` se despliega al final (necesita roles y tablas), de modo que las bases Glue nacen antes de que los defaults vacios de la cuenta esten aplicados.
   Se confia en `CreateTableDefaultPermissions=[]` por base y en los defaults de la cuenta; verificar que no aparezca `IAM_ALLOWED_PRINCIPALS`.
3. **Admin = rol de ejecucion de CloudFormation** (`cdk-hnb659fds-cfn-exec-role-<cuenta>-<region>`, qualifier por defecto del bootstrap moderno; el ARN se arma en
   `stacks/lakeformation.py` con `DEFAULT_BOOTSTRAP_QUALIFIER` de `model.py`). Con otro qualifier hay que cambiarlo. No se concede `DATA_LOCATION_ACCESS` aparte: se asume que un admin del data lake basta.
4. **Delete de `DataLakeSettings`**: se retiene (`Retain`). Su comportamiento real al borrarse (reiniciar ajustes) no esta verificado.
5. **Consistencia eventual de IAM**: `CfnPrincipalPermissions` sobre roles recien creados puede fallar con `InvalidInputException` si LF aun no ve el rol. Si falla, relanzar `cdk deploy`.
6. **Throttling / concurrencia de LF**: ~93 asociaciones de tags y 13 grants se crean en paralelo; si CloudFormation reporta `ConcurrentModificationException`/throttling, relanzar (es idempotente).
7. **`BucketDeployment` y datos**: copia con `aws s3 sync` desde una Lambda. Con `prune=False` no borra nada ajeno.
8. **Resultados de Athena compartidos entre personas**: `EnforceWorkGroupConfiguration=true` anula cualquier `OutputLocation` por consulta, asi que no hay prefijo `athena-results/<persona>/`.
   Todas las personas leen/escriben el mismo prefijo (una podria leer resultados de otra). Mitigacion posible (no implementada): un workgroup por persona.
9. **Cross-stack**: los exports de CloudFormation impiden borrar `StewardLakeStorage` mientras otros stacks lo usen (por eso `destroy --all` va en orden inverso).

### Heredados del README anterior (siguen aplicando)
10. **`CreateDataCellsFilter`**: la accion IAM esta concedida al ejecutor, pero no se sabe que permiso de LF exige crear el filtro (puede no bastar `SELECT WITH GRANT OPTION` heredado por tag policy; puede exigir `ALTER`/`CREATE_TABLE` o ser admin). Probar asumiendo `steward-grant-executor`.
11. **Grant sobre un `DataCellsFilter`**: no se confirma si el grantor necesita grant option sobre la tabla completa por nombre en vez de la heredada por tag policy.
12. **DESCRIBE en LF-Tags (`capa` solo silver/gold)**: no se confirma que LF lo exija ni lo aplique asi. La barrera real es que el grant option por tag policy solo cubre `capa IN (silver, gold)`.
13. **DESCRIBE en bases para las personas**: probablemente necesario ademas de SELECT en el filtro; el ejecutor tiene DESCRIBE con grant option sobre bases silver/gold por tag policy. Sin confirmar.
14. **Condicion web identity de Google**: se usa `accounts.google.com:aud`; segun la doc de IAM esa clave se evalua contra el claim `azp` y `accounts.google.com:oaud` contra `aud`. Verificar con un ID token real.
15. **Encadenamiento de roles**: `steward-reader` (web identity) asume `persona-*`; AWS limita el encadenamiento a 1 hora de sesion (los roles tienen `MaxSessionDuration` de 1 h).
16. **Athena y Parquet**: las columnas `timestamp` se escriben como `timestamp[us]` (INT64); Athena v3 deberia leerlas, no probado. Si falla, regenerar con `use_deprecated_int96_timestamps=True`.
17. **Rol vinculado al servicio**: el registro con `UseServiceLinkedRole=true` crea `AWSServiceRoleForLakeFormationDataAccess` si no existe (requiere `iam:CreateServiceLinkedRole`).
18. **Los tests de CDK solo validan la forma de la plantilla**, no la semantica real de Lake Formation.
