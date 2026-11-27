# Verificacion del lakehouse (solo lectura)

Comprueba el deploy de los stacks CDK `Steward*` y arma las lineas de entorno que el resto del sistema espera. No crea, modifica ni borra recursos. No abre ni escribe `.env`.

Hay que ejecutarlo desde la raiz del repositorio, despues de `cdk deploy`.

## Instalacion

```powershell
py -m venv infra\aws\verify\.venv
.\infra\aws\verify\.venv\Scripts\python.exe -m pip install -r infra\aws\verify\requirements.txt
```

En Windows el launcher `py` no entra en el venv. Usa el `python.exe` del venv, o instala los requisitos en el interprete que vaya a usar `py`.

## Despues del deploy

Sustituye el sufijo por el mismo `-c suffix=` del deploy. Perfil y region son los de la cuenta sandbox.

```powershell
.\infra\aws\verify\.venv\Scripts\python.exe -m infra.aws.verify.verify_deploy --profile default --region us-east-1 --suffix jdc01
```

Imprime una linea `PASS` o `FAIL` por comprobacion y termina con codigo 0 solo si todas pasan:

- el bucket `altamar-lakehouse-<suffix>` existe, con Block Public Access en los cuatro flags y cifrado por defecto, y cada tabla de `data/catalog/catalog.json` tiene al menos un objeto `.parquet` en su `s3_prefix`;
- existen todas las bases y tablas Glue del catalogo;
- existen los 6 LF-Tags (`capa`, `dominio`, `pais`, `owner`, `pii`, `fin_sensible`) con los valores del catalogo (los conjuntos canonicos de `infra/aws/cdk/model.py`);
- `pan_token` tiene `fin_sensible=restringido`, `cuenta_liquidacion` tiene `fin_sensible=restringido`, `cedula_cliente` tiene `pii=directa`, y cada tabla tiene `pais` y `owner`;
- `steward-reader` no tiene `SELECT`; `steward-grant-executor` tiene `SELECT` con grant option solo por una expresion de LF-Tag que no incluye `bronze`; `IAM_ALLOWED_PRINCIPALS` no tiene permisos en las bases nuevas;
- el workgroup `wg_governance` fuerza la salida a `s3://<bucket>/athena-results/` y el corte de bytes es 10 MB;
- existen los roles `steward-reader`, `steward-grant-executor` y `persona-<id>` de cada usuario de `config/personas.yaml`.

Las llamadas son `Head`/`Get`/`List`/`Describe`.

## Lineas para el entorno

```powershell
.\infra\aws\verify\.venv\Scripts\python.exe -m infra.aws.verify.outputs_to_env --profile default --region us-east-1
```

Imprime por stdout, y solo si encontro todos los outputs:

```
LAKE_BUCKET=...
ATHENA_RESULTS_S3=...
AWS_READER_ROLE_ARN=...
AWS_EXECUTOR_ROLE_ARN=...
AWS_PERSONA_ROLE_PREFIX=...
AWS_REGION=us-east-1
```

`AWS_REGION` es la region del argumento, no un output del stack. Copia las lineas a mano donde corresponda. Este comando no lee ni escribe `.env`.

El mapeo stack / OutputKey / variable esta solo en `STACK_OUTPUTS` dentro de `outputs_to_env.py`. Los OutputKey son los id de `CfnOutput` en el CDK: `BucketName`, `AthenaResultsS3`, `ReaderRoleArn`, `ExecutorRoleArn` y `PersonaRolePrefix`. Stacks: `StewardLakeStorage`, `StewardAthena`, `StewardIam`.

## Tests (sin AWS)

```powershell
.\infra\aws\verify\.venv\Scripts\python.exe -m pytest infra\aws\verify\tests -q
```

Usan botocore Stubber. Lake Formation no hace falta simularlo con moto.
